"""What a call can change that pyv doesn't find by looking through the model's own files: a file
on disk, the working directory, and an attribute of a module the model didn't write.

While a check runs, the functions that write files are stood in for by ones that stop the run,
`os.chdir` by one that remembers it was called, and every module Python has loaded is given a
class that remembers which of its attributes were set. None of it costs anything until a call
does one of these things, and all of it is taken away when the check is over."""

import _io
import builtins
import contextlib
import datetime
import gc
import io
import os
import sys
import time
from collections.abc import Iterator
from types import FunctionType, MethodType, ModuleType
from typing import Any

from ..errors import NO_PROCESS, PyvUnsupportedError


class _Missing:
    """Stands for a variable or attribute that has no value: one that `del` took away."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<deleted>"

    def __reduce__(self) -> str:
        return "MISSING"

    def __copy__(self) -> "_Missing":
        return self

    def __deepcopy__(self, memo: dict[Any, Any]) -> "_Missing":
        return self


MISSING = _Missing()

# How many checks are running, one inside another. Nothing here is in place when it is 0.
depth = 0
# What the first write to a file was, as the message that stops the run.
wrote: str | None = None
# The module attributes set since the check began: the module, the name, and the value before.
touched: dict[tuple[int, str], tuple[ModuleType, str, Any]] = {}
# Whether the working directory was changed since the check began, and where it was then.
moved = False
start: str | None = None
_cwd: str | None = None
_saved: list[tuple[Any, str, Any, Any]] = []
_hooked: list[ModuleType] = []
_builtins: dict[str, Any] = {}
_builtins_seen = 0

_WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_CHANGES = ("remove", "unlink", "rename", "replace", "mkdir", "rmdir", "truncate", "link", "symlink")


_LIBRARY = os.path.dirname(os.__file__) + os.sep


def _is_for_a_process() -> bool:
    """Whether Python itself is getting ready to start a process, which can take a file."""
    frame: Any = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    while frame is not None and frame.f_code.co_filename.startswith(_LIBRARY) and "site-packages" not in frame.f_code.co_filename:
        name = frame.f_globals.get("__name__", "")
        if name.startswith("multiprocessing.") or name == "concurrent.futures.process":
            return True
        frame = frame.f_back
    return False


def _refuse(path: Any, what: str) -> None:
    """Stops the run at a call that is about to change a file."""
    global wrote
    try:
        text = os.fsdecode(path)
    except TypeError:
        text = repr(path)
    if text == os.devnull:
        return
    message = NO_PROCESS if _is_for_a_process() else (
        f"A call {what} {text}. pyv can't put a file back as it was before a call, so it can't "
        "check a model that changes one: the next call would start from what this one left. Keep "
        "what the file holds in a variable while checking, or give the model a stand-in for the file"
    )
    wrote = wrote or message
    raise PyvUnsupportedError(message)


def _guarded_open(real: Any) -> Any:
    def opened(file: Any, mode: Any = "r", *rest: Any, **options: Any) -> Any:
        if depth and not isinstance(file, int) and isinstance(mode, str) and any(letter in mode for letter in "wax+"):
            _refuse(file, "opened a file for writing:")
        return real(file, mode, *rest, **options)

    return opened


def _guarded_os_open(real: Any) -> Any:
    def opened(path: Any, flags: int, *rest: Any, **options: Any) -> Any:
        if depth and isinstance(flags, int) and flags & _WRITING:
            _refuse(path, "opened a file for writing:")
        return real(path, flags, *rest, **options)

    return opened


def _guarded_change(real: Any, name: str) -> Any:
    def change(path: Any, *rest: Any, **options: Any) -> Any:
        if depth and not isinstance(path, int):
            _refuse(path, f"changed the files on disk with os.{name}:")
        return real(path, *rest, **options)

    return change


def _guarded_chdir(real: Any) -> Any:
    def chdir(path: Any) -> None:
        global moved, _cwd
        real(path)
        moved, _cwd = True, None

    return chdir


def cwd() -> str | None:
    """The working directory. It is asked for again only after it was changed."""
    global _cwd
    if _cwd is None:
        _cwd = _real("getcwd")()
    return _cwd


def go(path: str) -> None:
    """Changes the working directory without that counting as the model's doing."""
    global _cwd
    _real("chdir")(path)
    _cwd = None


def _real(name: str) -> Any:
    for owner, saved, original, _ in _saved:
        if owner is os and saved == name:
            return original
    return getattr(os, name)


class _Watched(ModuleType):
    """A module that remembers which of its attributes were set, and what each held before."""

    def __setattr__(self, name: str, value: Any) -> None:
        _note(self, name, value)
        ModuleType.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        _note(self, name, MISSING)
        ModuleType.__delattr__(self, name)

    # The model sees an ordinary module: `mod.__class__`, `repr(type(mod))` and a message that
    # names the type all say `module`. Only `type(mod) is ModuleType` can tell.
    @property
    def __class__(self) -> type:
        return ModuleType

    @__class__.setter
    def __class__(self, kind: type) -> None:
        _SET_CLASS(self, kind)


_SET_CLASS = object.__dict__["__class__"].__set__
_Watched.__name__ = _Watched.__qualname__ = "module"
_Watched.__module__ = "builtins"


def _note(module: ModuleType, name: str, value: Any) -> None:
    key = (id(module), name)
    if key in touched or name.startswith("__"):
        return
    if isinstance(value, ModuleType) and sys.modules.get(f"{module.__name__}.{name}") is value:
        return  # Python itself, naming a package's module on the package as it is imported
    try:
        setter = sys._getframe(2).f_globals.get("__name__", "")
    except ValueError:
        setter = ""
    if isinstance(setter, str) and setter.partition(".")[0] == "pyv":
        return  # pyv's own stand-ins, which it takes away itself
    touched[key] = (module, name, vars(module).get(name, MISSING))


def hook() -> None:
    """Has every module loaded by now remember what is set on it."""
    for name, module in list(sys.modules.items()):
        if getattr(module, "__spec__", None) is None and getattr(module, "__file__", None) is None:
            continue  # made by the program as it ran: its variables are followed like the model's own
        if type(module) is ModuleType and name.partition(".")[0] != "pyv":
            try:
                module.__class__ = _Watched
            except TypeError:
                continue
            _hooked.append(module)


def new_builtins() -> None:
    """Notes the names put in `builtins` by writing to its dict, which no module is asked about."""
    global _builtins_seen
    now = vars(builtins)
    if len(now) == _builtins_seen:
        return
    _builtins_seen = len(now)
    for name in now.keys() - _builtins.keys():
        if not name.startswith("_"):
            touched.setdefault((id(builtins), name), (builtins, name, MISSING))


def unseen() -> str | None:
    """Asked once a search is over and the first state is back: what was changed by a way round
    everything here, so that it was neither part of a state nor put back between calls."""
    if not depth:
        return None
    if start is not None:
        try:
            now = _real("getcwd")()
        except OSError:
            now = None
        if now != cwd():
            return (
                f"The working directory changed to {now} during the run by a way pyv didn't see, such as "
                "`os.chdir` kept under another name before the check began. Call `os.chdir` itself"
            )
    known = {name for module, name, _ in touched.values() if module is builtins}
    for name, value in list(vars(builtins).items()):
        if not name.startswith("_") and name not in known and _builtins.get(name, MISSING) is not value:
            return (
                f"builtins.{name} changed during the run by a way pyv didn't see, such as writing to "
                f"the dict of `builtins`. Set it as an attribute: `builtins.{name} = ...`"
            )
    return None


def put_back(module: ModuleType, name: str, value: Any) -> None:
    """Sets a module's attribute, or takes it away, without that counting as the model's doing."""
    if value is MISSING:
        vars(module).pop(name, None)
    else:
        vars(module)[name] = value


@contextlib.contextmanager
def watching() -> Iterator[None]:
    """In place for as long as a model is being checked."""
    global depth
    depth += 1
    if depth == 1:
        _begin()
    try:
        yield
    finally:
        depth -= 1
        if depth == 0:
            _end()


def _begin() -> None:
    global start, _cwd, moved, wrote
    wrote, moved = None, False
    try:
        start = _cwd = os.getcwd()
    except OSError:
        start = _cwd = None
    stand_ins: list[tuple[Any, str, Any]] = []
    guarded = _guarded_open(builtins.open)
    stand_ins += [(owner, "open", guarded) for owner in (builtins, io, _io) if getattr(owner, "open", None) is builtins.open]
    stand_ins.append((os, "open", _guarded_os_open(os.open)))
    stand_ins += [(os, name, _guarded_change(getattr(os, name), name)) for name in _CHANGES if hasattr(os, name)]
    if start is not None:
        stand_ins += [(os, name, _guarded_chdir(getattr(os, name))) for name in ("chdir", "fchdir") if hasattr(os, name)]
    for owner, name, stand_in in stand_ins:
        _saved.append((owner, name, getattr(owner, name), stand_in))
    for owner, name, _, stand_in in _saved:
        ModuleType.__setattr__(owner, name, stand_in)
    global _builtins_seen
    _builtins.clear()
    _builtins.update(vars(builtins))
    _builtins_seen = len(_builtins)
    hook()


def _end() -> None:
    global wrote, moved, start, _cwd
    for module in _hooked:
        try:
            module.__class__ = ModuleType
        except TypeError:
            pass
    _hooked.clear()
    for module, name, base in touched.values():
        put_back(module, name, base)
    touched.clear()
    if start is not None:
        try:
            if _real("getcwd")() != start:
                _real("chdir")(start)
        except OSError:
            pass
    for owner, name, original, stand_in in _saved:
        if getattr(owner, name, None) is stand_in:
            setattr(owner, name, original)
    _saved.clear()
    wrote, moved, start, _cwd = None, False, None, None


# The clock. `time.time`, `monotonic` and `perf_counter` are stood in for by functions that give
# the real time until a check holds the clock still, and then the time the check says. They are
# put in place before the model's file is run and stay: a library that takes the clock when it
# is imported (`from time import monotonic`, `def __init__(self, timer=time.monotonic)`) takes
# the stand-in, and so does an object the file makes with it.

EPOCH = 1_700_000_000.0
CLOCKS = ("time", "monotonic", "perf_counter")
on_clock: Any = None  # told that the time is about to be asked for, once a call has threads
steady: Any = None  # the check that holds the clock still, when one is running: its `now` is the time
_real_clocks: dict[int, Any] = {}
_clocks_held = False


def _stand_in(name: str, real: Any) -> Any:
    base = EPOCH if name.removesuffix("_ns") == "time" else 0.0
    if name.endswith("_ns"):

        def clock(_: Any) -> Any:
            held = steady
            if held is None:
                return real()
            held.is_asked = True
            if on_clock is not None:
                on_clock(sys._getframe(1))
            return int((base + held.now) * 1_000_000_000)

    else:

        def clock(_: Any) -> Any:
            held = steady
            if held is None:
                return real()
            held.is_asked = True
            if on_clock is not None:
                on_clock(sys._getframe(1))
            return base + held.now

    clock.__name__ = clock.__qualname__ = name
    clock.__module__ = "time"
    clock.__doc__ = real.__doc__
    clock.__wrapped__ = real  # type: ignore[attr-defined]
    # Bound already, so that it stays what it is as an attribute of a class: `timer = time.monotonic`.
    return MethodType(clock, name)


def _stand_in_now(name: str, real: Any) -> Any:
    """`now`, `utcnow` or `today` of a class of `datetime`, as a class method."""

    def clock(kind: Any, *given: Any, **named: Any) -> Any:
        held = steady
        if held is None:
            return real(kind, *given, **named)
        zone = [*given, *named.values()]
        if len(zone) > (name == "now") or named.keys() - {"tz"} or not isinstance(zone[0] if zone else None, (datetime.tzinfo, type(None))):
            return real(kind, *given, **named)  # which says what is wrong with them
        held.is_asked = True
        if on_clock is not None:
            on_clock(sys._getframe(1))
        moment = EPOCH + held.now
        if name == "utcnow":
            return kind.fromtimestamp(moment, datetime.UTC).replace(tzinfo=None)
        return kind.fromtimestamp(moment, *zone)

    clock.__name__, clock.__qualname__, clock.__doc__ = name, f"datetime.{name}", real.__doc__
    clock.__module__ = "datetime"
    return classmethod(clock)


def _hold_datetime() -> None:
    """Has `datetime.now` ask the clock that is held. The class is written in C and has to stay the very
    same one, since code compares types with it, so its own table of methods is written to. Where Python
    doesn't let that be done, `datetime.now` goes on giving the real time."""
    try:
        import ctypes

        for kind in (datetime.date, datetime.datetime):
            table = next((item for item in gc.get_referents(vars(kind)) if type(item) is dict), None)
            if table is None or "fromtimestamp" not in table:
                continue
            for name in ("now", "utcnow", "today"):
                if name in table:
                    table[name] = _stand_in_now(name, table[name])
            ctypes.pythonapi.PyType_Modified(ctypes.py_object(kind))
    except (ImportError, AttributeError):
        return


def _stand_in_date(name: str, real: Any) -> Any:
    """One of the functions of `time` that take a moment, and mean this one when they are given none."""
    first = name in ("localtime", "gmtime", "ctime")

    def clock(_: Any, *given: Any) -> Any:
        held = steady
        if held is None or len(given) > (0 if first or name == "asctime" else 1) and given[-1] is not None:
            return real(*given)
        held.is_asked = True
        if on_clock is not None:
            on_clock(sys._getframe(1))
        now = EPOCH + held.now
        if first:
            return real(now)
        return real(*given[:1], _real_localtime(now)) if name == "strftime" else real(_real_localtime(now))

    clock.__name__ = clock.__qualname__ = name
    clock.__module__ = "time"
    clock.__doc__ = real.__doc__
    # Bound already, so that it stays what it is as an attribute of a class: `converter = time.gmtime`.
    return MethodType(clock, name)


_real_localtime = time.localtime


def hold_clocks() -> None:
    """Puts the stand-ins in place, once, wherever the real clocks are kept by name or as the
    default of a parameter."""
    global _clocks_held
    if _clocks_held:
        return
    _clocks_held = True
    _hold_datetime()

    swap: dict[int, Any] = {}
    for name in [*CLOCKS, *(f"{name}_ns" for name in CLOCKS)]:
        real = getattr(time, name)
        made = _stand_in(name, real)
        _real_clocks[id(real)] = real
        swap[id(real)] = made
        ModuleType.__setattr__(time, name, made)
    for name in ("localtime", "gmtime", "ctime", "asctime", "strftime"):
        real = getattr(time, name)
        swap[id(real)] = _stand_in_date(name, real)
        _real_clocks[id(real)] = real
        ModuleType.__setattr__(time, name, swap[id(real)])

    def defaults(function: Any) -> None:
        held = getattr(function, "__defaults__", None)
        if held and any(id(item) in swap for item in held):
            function.__defaults__ = tuple(swap.get(id(item), item) for item in held)
        named = getattr(function, "__kwdefaults__", None)
        if named:
            for key, item in named.items():
                if id(item) in swap:
                    named[key] = swap[id(item)]

    for label, module in list(sys.modules.items()):
        if module is time or label.partition(".")[0] == "pyv" or not isinstance(module, ModuleType):
            continue
        try:
            names = list(vars(module).items())
        except Exception:
            continue
        for name, value in names:
            if id(value) in swap:
                ModuleType.__setattr__(module, name, swap[id(value)])
            elif type(value) is FunctionType:
                defaults(value)
            elif isinstance(value, type) and getattr(value, "__module__", None) == label:
                for item in list(vars(value).values()):
                    if type(item) is FunctionType:
                        defaults(item)
