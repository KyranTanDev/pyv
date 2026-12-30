"""Telling two values apart and copying one: the hashable form of a value that a state is known by,
and a copy of a value that shares nothing that can change with it."""

import array
import asyncio
import collections
import collections.abc
import contextlib
import copyreg
import datetime
import decimal
import enum
import fractions
import functools
import gc
import importlib.util
import io
import itertools
import operator
import pathlib
import pickle
import random
import re
import struct
import sys
import sysconfig
import threading
import types
import typing
import uuid
import weakref
from collections.abc import Callable
from math import copysign
from pathlib import Path
from types import BuiltinFunctionType, FunctionType, MemberDescriptorType, MethodType, ModuleType
from typing import Any

from ..errors import PyvPythonError, PyvUnsupportedError
from . import outside


def is_object(value: Any) -> bool:
    """Whether a value is an instance of a class, kept in state as its fields."""
    if isinstance(value, (type, ModuleType, enum.Enum)) or is_code(value):
        return False
    return hasattr(value, "__dict__")


def is_code(value: Any) -> bool:
    """Whether a value is something to call and nothing more: a function, a class, a method.
    An object of a class that defines `__call__` is data that can be called as well, and what
    its fields hold is state like any other object's."""
    if not callable(value):
        return False
    return isinstance(value, type) or not isinstance(getattr(type(value), "__call__", None), FunctionType)


# Values that are data and can't be changed, kept in a state as they are.
PLAIN: tuple[Any, ...] = (
    complex,
    decimal.Decimal,
    fractions.Fraction,
    datetime.date,
    datetime.time,
    datetime.timedelta,
    datetime.tzinfo,
    uuid.UUID,
    pathlib.PurePath,
    range,
    re.Pattern,
)

_PACKAGE = Path(__file__).resolve().parent.parent
_INSTALLED = [
    Path(found).resolve()
    for found in {sysconfig.get_paths().get(key) for key in ("stdlib", "platstdlib", "purelib", "platlib")}
    if found
]


# Installed packages that are followed as the user's own files are (`--step-into`), by name, and where they are.
stepped: tuple[str, ...] = ()
_stepped_paths: tuple[Path, ...] = ()
_kept_answers: list[Any] = []


def _remembered[F: collections.abc.Callable[..., Any]](function: F) -> F:
    """`functools.cache`, for a function that a type checker goes on knowing by its own type."""
    kept: F = functools.cache(function)  # type: ignore[assignment]
    _kept_answers.append(kept)
    return kept


def _find_package(name: str) -> list[Path]:
    """The files of an installed package or module, found without importing it."""
    top, *rest = name.split(".") if isinstance(name, str) else [""]
    if not all(part.isidentifier() for part in (top, *rest)):
        raise PyvPythonError(f"--step-into takes the name a package is imported by, such as cachetools, and not {name!r}")
    if top in sys.stdlib_module_names or top == "pyv":
        raise PyvUnsupportedError(
            f"pyv can't step into {name}, which it uses itself. Copy its source beside the model under another name, and import that"
        )
    try:
        found = importlib.util.find_spec(top)
    except (ImportError, ValueError):
        found = None
    if found is None:
        raise PyvPythonError(f"--step-into {name}: no package of that name is installed for this Python")
    places = [Path(item) for item in found.submodule_search_locations or ()]
    if rest:
        whole = [place.joinpath(*rest) for place in places]
        places = [place for place in whole if place.is_dir()] or [place.with_suffix(".py") for place in whole if place.with_suffix(".py").is_file()]
    elif not places and found.origin and found.origin.endswith(".py"):
        places = [Path(found.origin)]
    if not places:
        raise PyvPythonError(f"--step-into {name}: there is no Python source for it")
    return [place.resolve() for place in places]


@contextlib.contextmanager
def stepping(names: collections.abc.Iterable[str] | None) -> collections.abc.Iterator[None]:
    """While held, the files of these packages are followed as the user's own are. None changes nothing."""
    global stepped, _stepped_paths
    wanted = stepped if names is None else tuple(dict.fromkeys([names] if isinstance(names, str) else names))
    if wanted == stepped:
        yield
        return
    paths = tuple(path for name in wanted for path in _find_package(name))
    before = stepped, _stepped_paths
    stepped, _stepped_paths = wanted, paths
    _forget_answers()
    try:
        yield
    finally:
        stepped, _stepped_paths = before
        _forget_answers()


def _forget_answers() -> None:
    for kept in _kept_answers:
        kept.cache_clear()


def is_project_file(name: str | None) -> bool:
    """Whether a file is followed as the user's own: it is, or `--step-into` names its package."""
    return _is_project_file(name)


@_remembered
def _is_project_file(name: str | None) -> bool:
    if is_users_file(name):
        return True
    if not _stepped_paths or not name or name.startswith("<"):
        return False
    path = Path(name).resolve()
    return any(root == path or root in path.parents for root in _stepped_paths)


@_remembered
def is_users_file(name: str | None) -> bool:
    """Whether a file is the user's own: not Python's, not an installed package, not pyv."""
    if not name or name.startswith("<"):
        return False
    path = Path(name).resolve()
    if "site-packages" in path.parts or "dist-packages" in path.parts or _PACKAGE in path.parents:
        return False
    return not any(root == path or root in path.parents for root in _INSTALLED)


def is_made_module(name: str, module: Any) -> bool:
    """Whether a module was made by the program as it ran, not read from a file."""
    if (
        not isinstance(module, ModuleType)
        or getattr(module, "__spec__", None) is not None
        or name.startswith("_cython_")  # where extension modules built by Cython share their types
        or getattr(module, "__file__", None) is not None
        or name in ("__main__", "__mp_main__")
        or name.partition(".")[0] == "pyv"
    ):
        return False
    # A part of one of Python's own modules that is written in C, such as `pyexpat.errors`,
    # has no file either.
    parent = sys.modules.get(name.rpartition(".")[0]) if "." in name else None
    return parent is None or _is_project_file(getattr(parent, "__file__", None))


@_remembered
def _is_own(kind: type) -> bool:
    """Whether a class is the user's: written in a file of theirs, or made as the program ran."""
    name = getattr(kind, "__module__", None)
    if vars(kind).get("__pyv_state__"):
        return True  # one of pyv's stand-ins for something that keeps state, such as a cache
    if not isinstance(name, str) or name.partition(".")[0] == "pyv" or name == "builtins":
        return False
    module = sys.modules.get(name)
    if module is None or name == "__main__":
        return True
    found = getattr(module, "__file__", None)
    return is_made_module(name, module) if found is None else _is_project_file(found)


@_remembered
def _slots_of(kind: type) -> tuple[tuple[str, Any], ...]:
    """The fields a class keeps in `__slots__`, its own and the ones it inherits: each one's
    name as Python stores it, and what reads and writes it."""
    found: list[tuple[str, Any]] = []
    for base in kind.__mro__:
        slots = vars(base).get("__slots__", ())
        for name in (slots,) if isinstance(slots, str) else slots:
            if name.startswith("__") and not name.endswith("__"):
                name = f"_{base.__name__.lstrip('_')}{name}"
            slot = vars(base).get(name)
            if isinstance(slot, MemberDescriptorType) and all(name != seen for seen, _ in found):
                found.append((name, slot))
    return tuple(found)


def slot_names(kind: type) -> list[str]:
    """The fields a class keeps in `__slots__`, its own and the ones it inherits."""
    names: list[str] = []
    for base in kind.__mro__:
        slots = vars(base).get("__slots__", ())
        for name in (slots,) if isinstance(slots, str) else slots:
            if name not in ("__dict__", "__weakref__") and name not in names:
                names.append(name)
    return names


def fields_of(value: Any) -> dict[str, Any]:
    """The fields of an object, whether it keeps them in a `__dict__`, in `__slots__` or both."""
    fields = dict(vars(value)) if hasattr(value, "__dict__") else {}
    for name, slot in _slots_of(type(value)):
        if name not in fields:
            try:
                fields[name] = slot.__get__(value)
            except AttributeError:
                pass
    return fields


_WEAKLY = (weakref.WeakValueDictionary, weakref.WeakKeyDictionary, weakref.WeakSet)
_WORD = struct.calcsize("P")


def _adds_only_fields(kind: type, base: type) -> bool:
    """Whether a class makes its objects no bigger than its `__slots__`, a `__dict__` and a list
    of weak references account for. More is something a class written in C keeps to itself, as
    `defaultdict` does the function that makes its missing values."""
    slots = vars(kind).get("__slots__", ())
    count = sum(name not in ("__dict__", "__weakref__") for name in ((slots,) if isinstance(slots, str) else tuple(slots)))
    count += kind.__dictoffset__ > 0 and not base.__dictoffset__
    count += kind.__weakrefoffset__ > 0 and not base.__weakrefoffset__
    return base.__basicsize__ <= kind.__basicsize__ <= base.__basicsize__ + _WORD * count and kind.__itemsize__ == base.__itemsize__


@_remembered
def _is_all_fields(kind: type) -> bool:
    """Whether everything an instance holds is in fields Python can read: no class it comes
    from keeps something more in memory of its own, as a class written in C does."""
    while kind is not object:
        base = kind.__base__
        if base is None or "__module__" not in vars(kind):
            return False
        if not _adds_only_fields(kind, base):
            return False
        kind = base
    return True


class Unkept(PyvUnsupportedError):
    """A value that can't be copied and compared. `kind` is its type."""

    def __init__(self, kind: type) -> None:
        super().__init__(f"pyv can't keep a value of type {kind.__name__} in a model's state yet")
        self.kind = kind


class Unfaithful(Unkept):
    """A value whose copy, made the only way its class offers, is not the same as the value."""


class Unordered(Unkept):
    """A set that can't be built again so that it gives its items in the order it gives them now."""

    def __init__(self, kind: type) -> None:
        super().__init__(kind)
        self.args = (
            "pyv can't put a set back as it was: a call changed it, and it gave its items in an "
            "order pyv can't build again, which comes of what was added to it and taken out before "
            "the run. Use `sorted(...)` where the code goes through the set, or keep a list or a dict",
        )


class Held(Unkept):
    """A lock that is held between calls."""


_HEAP = 1 << 9


@_remembered
def _is_written(kind: type) -> bool:
    """Whether a class is written in Python and adds nothing to the class under it but fields
    Python can read. Whose file it is in makes no difference to how its objects are copied."""
    base = kind.__base__
    if base is None or not kind.__flags__ & _HEAP or "__module__" not in vars(kind):
        return False
    return _adds_only_fields(kind, base)


def _lock_kinds() -> tuple[Any, ...]:
    from ..running import threads

    return (threads._Lock, threads._RLock, type(threading.Lock()), type(threading.RLock()))


def is_free(lock: Any) -> bool:
    """Whether nobody holds a lock."""
    held = getattr(lock, "locked", None)
    if held is not None:
        try:
            return not held()
        except Exception:
            pass
    if hasattr(lock, "_count"):
        return not lock._count
    return "unlocked" in repr(lock)


_ONE_WAY = (types.GeneratorType, types.CoroutineType, types.AsyncGeneratorType, collections.abc.Iterator)


def _is_one_way(kind: type) -> bool:
    """Whether a class is that of generators, or of iterators that alone know where they are. One
    written in Python keeps that in its fields, so its objects are put back like any others."""
    return issubclass(kind, _ONE_WAY) and not issubclass(kind, io.IOBase) and not _is_all_fields(kind)


def cant_rewind(error: Exception) -> bool:
    """Whether what couldn't be kept is a generator or an iterator."""
    kind = getattr(error, "kind", None)
    return kind is not None and _is_one_way(kind)


def inner(value: Any) -> list[tuple[str, Any]]:
    """What a value holds, each with how it is reached from it: `.name`, `[0]`, `['key']`."""
    kind = type(value)
    found: list[tuple[str, Any]] = []
    if issubclass(kind, threading.Thread):
        return found  # what Python keeps in a thread says less than that it is one
    if issubclass(kind, dict):
        found = [(f"[{key!r}]" if type(key) in _NAMES else "[...]", item) for key, item in dict.items(value)]
    for family in (list, tuple, collections.deque):
        if issubclass(kind, family):
            found = [(f"[{place}]", item) for place, item in enumerate(family.__iter__(value))]
    return found if issubclass(kind, type) else found + [(f".{name}", item) for name, item in fields_of(value).items()]


def innermost(label: str, value: Any, error: Exception, attempt: Callable[[Any], Any]) -> tuple[str, Exception]:
    """The way to the innermost thing in a value that can't be kept, with the error for that thing.
    `attempt` raises the error for a value that can't be."""
    seen: set[int] = set()
    is_deeper = True
    while is_deeper and id(value) not in seen and not isinstance(error, Held):
        seen.add(id(value))
        is_deeper = False
        for step, item in inner(value):
            try:
                attempt(item)
            except Unkept as found:
                label, value, error, is_deeper = label + step, item, found, True
                break
            except Exception:
                continue
    return label, error


def explain(label: str, value: Any, error: Exception, attempt: Callable[[Any], Any]) -> PyvUnsupportedError:
    """The error for a variable whose value can't be copied and compared, that names the variable,
    and the way to what in it can't be. `attempt` is what raised the error."""
    path, error = innermost(label, value, error, attempt)
    at = f" ({path})" if path != label else ""
    kind: Any = getattr(error, "kind", None)
    if isinstance(error, Unordered):
        return PyvUnsupportedError(
            f"pyv can't put {label} back as it was: it holds a set{at} that gives its items in an order pyv "
            "can't build again, which comes of what was added to it and taken out before. Use "
            "`sorted(...)` where the code goes through the set, or keep a list or a dict"
        )
    if isinstance(error, Unfaithful):
        return PyvUnsupportedError(
            f"pyv can't keep {label} in a model's state: it holds a {kind.__name__}{at}, and the copy its "
            "class makes of one is not the same as the one copied, so a state put back would not be "
            "the state that was kept. Keep what it holds in a list, dict or object of your own"
        )
    if isinstance(error, Held):
        return PyvUnsupportedError(
            f"pyv can't keep {label} in a model's state: it holds a lock{at} that is still held when a "
            "call is over, and who holds a lock can't be put back. Let the lock go before the call ends"
        )
    if kind is None:
        return PyvUnsupportedError(
            f"pyv can't keep {label} in a model's state: it holds something{at} that can't be copied "
            f"and compared ({str(error).removeprefix('pyv ')}). Keep that in a variable of its own"
        )
    name = "generator" if issubclass(kind, types.GeneratorType) else kind.__name__
    article = "an" if name[:1].lower() in "aeiou" else "a"
    if _is_one_way(kind):
        return PyvUnsupportedError(
            f"pyv can't keep {label} in a model's state: it holds {article} {name}{at}, and a generator or "
            "an iterator can't be rewound to where it was before a call. Keep a list and an index "
            "into it instead, or a list of the calls, and make them again on a new object at each step"
        )
    return PyvUnsupportedError(
        f"pyv can't keep {label} in a model's state: it holds {article} {name}{at}, which can't be copied "
        "and compared. Keep that in a variable of its own, set at the top of the file, or keep a list of the "
        "calls, and make them again on a new object at each step"
    )


def _blame(values: dict[str, Any], attempt: Any, error: Exception) -> Exception:
    """The error to raise when one of some values couldn't be copied or frozen: it names which."""
    if isinstance(error, RecursionError) or (isinstance(error, PyvUnsupportedError) and not isinstance(error, Unkept)):
        return error
    for label, value in values.items():
        try:
            attempt(value)
        except RecursionError:
            return error
        except Exception as found:
            return explain(label, value, found, attempt)
    return error


def freeze(value: Any) -> Any:
    """A hashable value that is equal for two values exactly when they hold the same data,
    shared between the same places."""
    try:
        return _freeze(value, {})
    except RecursionError:
        raise PyvUnsupportedError(
            f"pyv can't keep a {type(value).__name__} nested this deeply in a model's state"
        ) from None


# These hold nothing a program can change: each is the one it is.
_TYPE_VARIABLES = (typing.TypeVar, typing.ParamSpec, typing.TypeVarTuple)
_NAMES = {int: "int", str: "str", bool: "bool", type(None): "NoneType", bytes: "bytes"}
_FREEZERS: dict[type, Any] = {}
# The future written in Python, which asyncio's type stubs leave out.
_PY_FUTURE: Any = vars(asyncio.futures)["_PyFuture"]
# Whether a set was seen whose order may follow the hash seed or its items' addresses.
order_matters = False
_NUMBERS = frozenset((int, bool, float, type(None)))
# The `object()` values a file keeps under a name, by id: the object, and the name it is known by.
_SENTINELS: dict[int, tuple[Any, str]] = {}


def name_sentinel(value: Any, label: str) -> None:
    """Says which name a plain `object()` goes by, so that two of them are two values."""
    _SENTINELS.setdefault(id(value), (value, label))


# The things a constant holds that could be told apart by `is`, by id: the thing, and what it is
# known by. What such a thing holds doesn't say which one it is.
_WHICH: dict[int, tuple[Any, str]] = {}


def tell_apart(value: Any, label: str) -> None:
    _WHICH.setdefault(id(value), (value, label))


def _without_mark(value: Any) -> Any:
    """The frozen form of a value for comparing it with a copy, which is no constant's."""
    global _WHICH
    held, _WHICH = _WHICH, {}
    try:
        return _freeze(value, {})
    finally:
        _WHICH = held


def _tell_library_apart(kind: type) -> None:
    """Does so for the objects of a library's class that the library's own modules name."""
    package = (kind.__module__ or "").partition(".")[0]
    for name, module in sorted(sys.modules.items(), key=lambda item: str(item[0])):
        if name.partition(".")[0] == package and isinstance(module, ModuleType):
            for key, value in list(vars(module).items()):
                if type(value) is kind:
                    tell_apart(value, f"{name}.{key}")


@_remembered
def _is_empty(kind: type) -> bool:
    """Whether objects of a class have no fields at all: it, and each class it comes from, is
    written in Python with `__slots__ = ()`. Like an `object()`, one is only which one it is."""
    bases = kind.__mro__[:-1]
    return (
        bool(bases)
        # `Generic`, which `Protocol` and `class A[T]` come from, is written in C and has none either.
        and all(base is typing.Generic or "__slots__" in vars(base) and base.__flags__ & _HEAP and "__module__" in vars(base) for base in bases)
        and not _slots_of(kind)
        and kind.__dictoffset__ == 0
        and kind.__itemsize__ == 0
        # A weak reference takes a word of the object, or one in front of it.
        and kind.__basicsize__ == object.__basicsize__ + (_WORD if kind.__weakrefoffset__ > 0 else 0)
        and not any("__call__" in vars(base) for base in bases)
    )


def _is_disguised(kind: type) -> bool:
    """Whether objects of a class answer for another object when asked for their fields, as a
    proxy does: what such an object itself holds can't be read the usual way."""
    return any(isinstance(vars(base).get("__dict__"), property) for base in kind.__mro__)


_tolerant = False
_is_reading = False  # what such an object holds is not looked into for more of them: each would double the work
# The reader of the run of tasks that is in progress, if any (`tasks._Reader`). It knows what a
# future, a timer and a waiting function hold, which nothing outside the run can tell.
running: Any = None


def fingerprint(value: Any, seen: dict[int, int] | None = None) -> Any:
    """What can be told of a value that can't be kept as state: its parts frozen as far as they
    can be, and the rest by which object it is. Two that differ show the value was changed.
    None when nothing can be told. `seen` is filled with the things met on the way."""
    global _tolerant, _is_reading
    _tolerant, _is_reading = True, seen is not None  # who wants what was met has no use for a reading
    try:
        return _freeze(value, {} if seen is None else seen)
    except RecursionError:
        raise
    except Exception:
        return None
    finally:
        _tolerant = _is_reading = False


class _Printed(str):
    """How an object prints."""


def _reading(value: Any) -> Any:
    """What an object written in C says it holds: how to pickle it, or else how it prints, which may
    leave things out. None when it says nothing, or not the same thing twice."""
    global _is_reading
    for ask in (lambda: value.__reduce_ex__(4), lambda: value.__getstate__(), lambda: _Printed(repr(value))):
        _is_reading = True
        try:
            told = [_freeze(ask(), {id(value): 0}) for _ in range(2)]
        except Exception:
            continue
        finally:
            _is_reading = False
        if told[0] == told[1] and told[0] != ("NoneType", None):
            return told[0]
    return None


def is_closed(value: Any) -> bool:
    """Whether what a value holds can be told only from how it is pickled. Not one that moves on as it
    is read, such as a counter: a call that depends on it is found by being made twice."""
    if hasattr(type(value), "__next__"):
        return False
    told = fingerprint(value)
    return type(told) is tuple and told[:1] == ("opaque",) and is_readable(value)


def is_readable(value: Any) -> bool:
    """Whether a change to a value that can't be kept as state would show in its `fingerprint`."""
    waiting = [fingerprint(value)]
    while waiting:
        item = waiting.pop()
        if item is None:
            return False
        if type(item) is tuple:
            if item[:1] == ("opaque",):
                if item[-1] is None or item[-1][0] == "_Printed":
                    return False
            else:
                waiting.extend(part for part in item if type(part) is tuple)
    return True


def _freeze(value: Any, seen: dict[int, int]) -> Any:
    """`seen` is the lists, dicts and objects met so far, each with the order it was met in.
    One met again is written as that number: a second name for one list is not a second list."""
    kind = type(value)
    name = _NAMES.get(kind)
    if name is not None:
        return (name, value)
    if kind is float:
        if value:
            # nan is not equal to itself, and two states that hold it are still the same state.
            return ("float", value if value == value else "nan")
        # 0.0 and -0.0 are equal, and they are not the same number.
        return ("float", 0.0) if copysign(1.0, value) > 0 else ("float", "-0.0")
    freezer = _FREEZERS.get(kind)
    if freezer is None:
        freezer = _FREEZERS[kind] = _freezer_for(kind)
    found = freezer(value, seen)
    if id(value) in _WHICH and found[0] != "same":
        # Two constants can hold the same and be two things: `mode is IDLE`.
        return (*found, ("which", _WHICH[id(value)][1]))
    return found


def _items(values: Any, seen: dict[int, int]) -> tuple[Any, ...]:
    return tuple(
        [(name, item) if (name := _NAMES.get(type(item))) is not None else _freeze(item, seen) for item in values]
    )


def _freeze_list(value: list[Any], seen: dict[int, int]) -> Any:
    key = id(value)
    if key in seen:
        return ("same", seen[key])
    seen[key] = len(seen)
    return ("list", _items(value, seen))


def _freeze_tuple(value: tuple[Any, ...], seen: dict[int, int]) -> Any:
    return ("tuple", _items(value, seen))


def _note_order(value: Any) -> None:
    global order_matters
    if len(value) > 1 and any(type(item) not in _NUMBERS and not asyncio.isfuture(item) for item in value):
        order_matters = True


def _freeze_set(value: Any, seen: dict[int, int]) -> Any:
    # The order a set gives its items in is part of what it holds: `next(iter(s))` and
    # `s.pop()` read it, and two sets with the same items can give them in two orders.
    if not order_matters:
        _note_order(value)
    if type(value) is frozenset:
        return ("frozenset", _items(value, seen))
    key = id(value)
    if key in seen:
        return ("same", seen[key])
    seen[key] = len(seen)
    return ("set", _items(value, seen))


def _pairs(value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
    return tuple([(_freeze(key, seen), _freeze(item, seen)) for key, item in value.items()])


def _freeze_dict(value: dict[Any, Any], seen: dict[int, int]) -> Any:
    key = id(value)
    if key in seen:
        return ("same", seen[key])
    seen[key] = len(seen)
    # The order of a dict is part of what it holds: `list(d)` and `d.popitem()` read it.
    return ("dict", _pairs(value, seen))


_FREEZERS.update({list: _freeze_list, tuple: _freeze_tuple, set: _freeze_set, frozenset: _freeze_set, dict: _freeze_dict})


def _inside(value: Any, seen: dict[int, int]) -> Any:
    """For a value that can be reached from two places: what to give if it was met before."""
    key = id(value)
    if key in seen:
        return ("same", seen[key])
    seen[key] = len(seen)
    return None


def _fields(value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
    """The frozen fields of an object, in the order it holds them."""
    kind = type(value)
    found = [(name, _freeze(item, seen)) for name, item in value.__dict__.items()] if hasattr(value, "__dict__") else []
    for name, slot in _slots_of(kind):
        try:
            found.append((name, _freeze(slot.__get__(value), seen)))
        except AttributeError:
            pass
    return tuple(found)


def _label(kind: type) -> str:
    """What a class is known by: two classes of one name in two files are two classes."""
    return f"{kind.__module__}.{kind.__qualname__}"


def _object_freezer(kind: type) -> Any:
    label = _label(kind)
    has_slots = bool(_slots_of(kind))
    # A class made inside a function is no name's: what it holds is part of what its objects are.
    is_local = _is_own(kind) and not _named(kind)

    def frozen(value: Any, seen: dict[int, int]) -> Any:
        key = id(value)
        if key in seen:
            return ("same", seen[key])
        seen[key] = len(seen)
        if has_slots:
            fields = _fields(value, seen)
        else:
            fields = tuple([(name, _freeze(item, seen)) for name, item in value.__dict__.items()])
        if is_local:
            return ("object", label, fields, _freeze_class(kind, seen))
        return ("object", label, fields)

    return frozen


def _try(value: Any, seen: dict[int, int]) -> Any:
    """A frozen value, or for one that can't be frozen, what kind of value it is."""
    try:
        return _freeze(value, seen)
    except PyvUnsupportedError:
        return ("opaque", type(value).__qualname__)


def _named(value: Any) -> bool:
    """Whether a class or function is the one its module and name lead to."""
    found: Any = sys.modules.get(getattr(value, "__module__", None) or "")
    for part in value.__qualname__.split("."):
        found = getattr(found, "__dict__", {}).get(part)
        if isinstance(found, (staticmethod, classmethod)):
            found = found.__func__
    return found is value


_CLASS_NOISE = frozenset(
    ("__dict__", "__weakref__", "__doc__", "__module__", "__qualname__", "__firstlineno__", "__static_attributes__")
)


def _freeze_class(value: type, seen: dict[int, int]) -> Any:
    """A class is the one its name leads to, or for one made inside a function, what it holds:
    two made by the same lines with the same values are the same class."""
    if _named(value):
        return ("class", value.__module__, value.__qualname__)
    was = _inside(value, seen)
    if was is not None:
        return was
    members = tuple((name, _try(item, seen)) for name, item in vars(value).items() if name not in _CLASS_NOISE)
    bases = tuple(_freeze_class(base, seen) for base in value.__bases__ if base is not object)
    return ("class", value.__module__, value.__qualname__, getattr(value, "__firstlineno__", None), bases, members)


def _freeze_function(value: Any, seen: dict[int, int]) -> Any:
    """A function is the one its name leads to, or for one made inside another, the lines it
    was made by and what it took with it: its variables, its defaults and what was set on it."""
    if _named(value):
        return ("function", value.__module__, value.__qualname__)
    code = value.__code__
    if not _is_project_file(code.co_filename) and not (value.__closure__ and running is not None and running.is_lenient):
        return ("function", code.co_filename, code.co_firstlineno, code.co_qualname)
    was = _inside(value, seen)
    if was is not None:
        return was
    cells = tuple([_freeze_cell(cell, seen) for cell in value.__closure__ or ()])
    defaults = tuple([_try(item, seen) for item in value.__defaults__ or ()])
    keywords = tuple([(name, _try(item, seen)) for name, item in (value.__kwdefaults__ or {}).items()])
    held = tuple([(name, _try(item, seen)) for name, item in vars(value).items()])
    return ("function", code.co_filename, code.co_firstlineno, code.co_qualname, cells, defaults, keywords, held)


def _freeze_cell(cell: Any, seen: dict[int, int]) -> Any:
    """A variable that functions made inside another share between them."""
    was = _inside(cell, seen)
    if was is not None:
        return was
    try:
        return ("cell", _try(cell.cell_contents, seen))
    except ValueError:
        return ("cell", "empty")


def which(value: Any) -> tuple[Any, ...]:
    """Which class or function this is, without what it holds: its name, and for one made
    inside a function, the lines that made it and the plain defaults it was given. What it
    holds that can change is found and compared where it is kept."""
    if isinstance(value, type):
        made = None if _named(value) else (getattr(value, "__firstlineno__", None), tuple(which(base) for base in value.__bases__))
        return ("class", value.__module__, value.__qualname__, made)
    if _named(value):
        return ("function", value.__module__, value.__qualname__)
    code = value.__code__
    plain = [*(value.__defaults__ or ()), *(value.__kwdefaults__ or {}).values()]
    given = tuple((type(item).__name__, repr(item)) if type(item) in _NAMES or type(item) is float else None for item in plain)
    return ("function", code.co_filename, code.co_firstlineno, code.co_qualname, given)


def _freeze_builtin(value: Any, seen: dict[int, int]) -> Any:
    owner = getattr(value, "__self__", None)
    held = None if owner is None or isinstance(owner, ModuleType) else _try(owner, seen)
    return ("builtin", getattr(value, "__qualname__", value.__name__), held)


def _freeze_method(value: Any, seen: dict[int, int]) -> Any:
    return ("method", _try(value.__func__, seen), _freeze(value.__self__, seen))


def _behind(value: Any) -> dict[Any, Any]:
    """The dict a `types.MappingProxyType` shows. That of a class is the class's own, which is
    no data."""
    found = gc.get_referents(value)
    if len(found) != 1 or not isinstance(found[0], dict) or "__module__" in found[0]:
        raise Unkept(type(value))
    return found[0]


def _freeze_proxy(value: Any, seen: dict[int, int]) -> Any:
    return ("mappingproxy", _freeze(_behind(value), seen))


def _copy_proxy(value: Any, memo: dict[Any, Any]) -> Any:
    # Nothing in it can be put back but the dict it shows, which is copied and filled as any is.
    made = memo[id(value)] = types.MappingProxyType(_copy(_behind(value), memo))
    _LIVE(value)
    _MADE(made)
    return made


def _freeze_partial(value: Any, seen: dict[int, int]) -> Any:
    return ("partial", _try(value.func, seen), _items(value.args, seen), _pairs(value.keywords, seen))


def _freeze_sentinel(value: Any, seen: dict[int, int]) -> Any:
    """An `object()` holds nothing: it is which one it is. One a file names is that name's, and
    another is told from the rest by where else in the state it turns up."""
    known = _SENTINELS.get(id(value))
    if known is not None:
        return ("object()", known[1])
    was = _inside(value, seen)
    return ("object()",) if was is None else was


def _freeze_future(value: Any, seen: dict[int, int]) -> Any:
    # Something a task waits for. What matters is whether the wait is over, and how.
    if running is not None:
        return running.future(value, seen)
    if not value.done():
        return ("future", "waiting")
    if value.cancelled():
        return ("future", "cancelled")
    if value.exception() is not None:
        return ("future", "raised", type(value.exception()).__name__)
    try:
        return ("future", "done", _freeze(value.result(), seen))
    except (PyvUnsupportedError, RecursionError):
        return ("future", "done", type(value.result()).__name__)


def _freeze_weak(value: Any, seen: dict[int, int]) -> Any:
    """What a weak reference leads to."""
    global mortal
    mortal = True
    target = value()
    if target is None:
        return ("weakref", "dead")
    return ("weakref", _freeze(target, seen))


def _freezer_for(kind: type) -> Any:
    """How values of one type are frozen."""
    name, label = kind.__name__, kind.__qualname__
    own = _is_own(kind)
    if own:
        label = _label(kind)

    fielded = own or _is_written(kind) or kind.__dictoffset__ != 0
    ordered = issubclass(kind, collections.OrderedDict)

    def extras(value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """What an object of a class that adds to a built-in type holds beside what that type holds."""
        return (_fields(value, seen),) if fielded else ()

    def unkept(value: Any, seen: dict[int, int]) -> Any:
        if _tolerant:
            return ("opaque", label, id(value), None if _is_reading else _reading(value))
        if running is not None and running.is_lenient:
            return running.read(value, seen)
        raise Unkept(kind)

    if issubclass(kind, type):
        return _freeze_class
    if _is_disguised(kind) and kind is not outside._Watched:
        return unkept
    if kind in _lock_kinds():

        def lock(value: Any, seen: dict[int, int]) -> Any:
            # A lock nobody holds says nothing more, and is the same lock in every state.
            if not is_free(value):
                if running is not None and running.is_lenient:
                    return ("lock", "held")
                raise Held(kind)
            return ("lock",)

        return lock
    if kind.__module__ == "logging" and name in ("Logger", "RootLogger"):
        return lambda value, seen: ("logger", value.name)
    if kind in _TYPE_VARIABLES:
        return lambda value, seen: ("type variable", value.__name__, id(value))
    if kind is outside._Missing:
        return lambda value, seen: ("deleted",)
    if kind is object:
        return _freeze_sentinel
    if issubclass(kind, ModuleType):
        return lambda value, seen: ("module", value.__name__)
    if issubclass(kind, enum.Enum):
        if issubclass(kind, (int, str, bytes)):
            return lambda value, seen: (name, value)
        return lambda value, seen: ("enum", label, value.name)
    if issubclass(kind, int):
        return lambda value, seen: (name, int.__int__(value), *extras(value, seen))
    if issubclass(kind, str):
        return lambda value, seen: (name, str.__str__(value), *extras(value, seen))
    if issubclass(kind, bytes):
        return lambda value, seen: (name, bytes.__getitem__(value, slice(None)), *extras(value, seen))
    if issubclass(kind, float):
        return lambda value, seen: (name, _freeze(float.__float__(value), seen)[1], *extras(value, seen))
    if kind in (FunctionType, BuiltinFunctionType, MethodType):
        return {FunctionType: _freeze_function, BuiltinFunctionType: _freeze_builtin, MethodType: _freeze_method}[kind]
    if kind is functools.partial:
        return _freeze_partial
    if issubclass(kind, re.Pattern):
        return lambda value, seen: (name, value.pattern, value.flags)
    if issubclass(kind, PLAIN) and not (own and issubclass(kind, datetime.tzinfo)):
        # How it is written says more than whether it is equal: Decimal("1.0") is Decimal("1").
        # The type goes with it: 0j, Decimal("0") and Fraction(0) are equal, and are three values.
        return lambda value, seen: ("plain", _label(kind), repr(value))
    if issubclass(kind, (list, tuple, collections.deque)):
        is_fixed = issubclass(kind, tuple)
        is_deque = issubclass(kind, collections.deque)

        def sequence(value: Any, seen: dict[int, int]) -> Any:
            if not is_fixed or own:
                was = _inside(value, seen)
                if was is not None:
                    return was
            return ("list", _items(value, seen), label, value.maxlen if is_deque else None, extras(value, seen))

        return sequence
    if issubclass(kind, (set, frozenset)):

        def group(value: Any, seen: dict[int, int]) -> Any:
            if not order_matters:
                _note_order(value)
            was = _inside(value, seen)
            if was is not None:
                return was
            return ("set", _items(set.__iter__(value) if isinstance(value, set) else frozenset.__iter__(value), seen), label, extras(value, seen))

        return group
    if issubclass(kind, dict):

        def mapping(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            if was is not None:
                return was
            factory = _try(value.default_factory, seen) if isinstance(value, collections.defaultdict) else None
            # An OrderedDict keeps its order apart from the dict under it: `move_to_end` changes only that.
            items_of: Any = collections.OrderedDict.items if ordered else dict.items
            pairs = items_of(value)
            return ("dict", tuple([(_freeze(key, seen), _freeze(item, seen)) for key, item in pairs]), label, factory, extras(value, seen))

        return mapping
    if issubclass(kind, bytearray):

        def buffer(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            return (name, bytes(value), *extras(value, seen)) if was is None else was

        return buffer
    if issubclass(kind, array.array):

        def numbers(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            return (name, value.typecode, value.tobytes()) if was is None else was

        return numbers
    if issubclass(kind, (asyncio.Future, _PY_FUTURE)):
        return _freeze_future
    if issubclass(kind, asyncio.Handle):
        return lambda value, seen: running.handle(value, seen) if running is not None else unkept(value, seen)
    if issubclass(kind, asyncio.AbstractEventLoop):
        return lambda value, seen: ("loop",)
    if issubclass(kind, weakref.ref):
        return _freeze_weak
    if kind in _WEAKLY:

        def watched(value: Any, seen: dict[int, int]) -> Any:
            global mortal
            mortal = True
            if isinstance(value, weakref.WeakSet):
                return (name, frozenset([_freeze(item, seen) for item in list(value)]))
            return (name, tuple([(_freeze(key, seen), _freeze(item, seen)) for key, item in list(value.items())]))

        return watched
    if kind is threading.local:
        return lambda value, seen: ("object", label, tuple([(key, _freeze(item, seen)) for key, item in value.__dict__.items()]))
    if issubclass(kind, BaseException):

        def error(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            if was is not None:
                return was
            return ("object", label, _fields(value, seen), _items(value.args, seen))

        return error
    if issubclass(kind, threading.Thread):
        return unkept  # a thread is something running, not data: it can't be made to run again
    if kind is random.Random:

        def dice(value: Any, seen: dict[int, int]) -> Any:
            if value is random._inst:
                return ("dice",)  # the one `random.random()` draws from: pyv deals its numbers
            was = _inside(value, seen)
            return (name, value.getstate()) if was is None else was

        return dice
    if kind in (io.StringIO, io.BytesIO):

        def text(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            if was is not None:
                return was
            try:
                return (name, value.getvalue(), value.tell())
            except ValueError:
                raise Unkept(kind) from None

        return text
    if issubclass(kind, _ONE_WAY) and not own and not _is_all_fields(kind):
        return unkept
    call = next((vars(base)["__call__"] for base in kind.__mro__ if "__call__" in vars(base)), None)
    if call is not None and not isinstance(call, FunctionType):
        return unkept  # something to call that isn't written in Python: what it holds can't be read
    if _is_empty(kind):
        if not own:
            _tell_library_apart(kind)

        def empty(value: Any, seen: dict[int, int]) -> Any:
            was = _inside(value, seen)
            return ("object", _label(kind), ()) if was is None else was

        return empty
    has_fields = bool(_slots_of(kind)) or any("__dict__" in vars(base) for base in kind.__mro__) or kind.__dictoffset__ != 0
    if has_fields and (kind is types.SimpleNamespace or _is_all_fields(kind)):
        if not own:
            _tell_library_apart(kind)
        return _object_freezer(kind)
    return unkept


def arrange(frozen: Any, swap: dict[Any, Any]) -> Any:
    """A frozen value with some values swapped for others, in a form that is the same however
    its sets happened to be ordered. Every part is gone through, whatever kind of thing it is
    a part of: one passed over would hold a value that was not swapped with the rest."""
    if type(frozen) is frozenset:
        return frozenset([arrange(item, swap) for item in frozen])
    if type(frozen) is not tuple:
        return frozen
    if not any([type(item) is tuple or type(item) is frozenset for item in frozen]):
        # What is swapped, a string or a member of an enum, is written with nothing inside it.
        return swap.get(frozen, frozen)
    if frozen[0] in ("set", "frozenset") and type(frozen[1]) is tuple and all(map(_is_bare, frozen[1])):
        items = tuple(sorted([arrange(item, swap) for item in frozen[1]], key=repr))
        return (frozen[0], items, *[arrange(item, swap) for item in frozen[2:]])
    return tuple([arrange(item, swap) for item in frozen])


def _is_bare(frozen: Any) -> bool:
    """Whether a frozen value has no list or object in it. Those are numbered in the order they
    were met, and "the same as number 2" is another thing once a set's items change places."""
    if frozen[0] in ("tuple", "frozenset"):
        return all(map(_is_bare, frozen[1]))
    return frozen[0] not in ("same", "object()") and not any([type(item) is tuple for item in frozen])


# Copying
#
# A copy of a state is made once, when the state is first seen, and kept. To go back to the
# state, what the copy holds is put back INTO the lists, dicts and objects it was copied from,
# so each is the same object in every state: `value is SENTINEL`, a dict keyed by `id(job)` and
# a second name for one list all go on working. For that, a copy comes with its pairs: each
# thing that was copied, beside its copy.


def _same(value: Any, memo: dict[Any, Any]) -> Any:
    return value


# Values that can't be changed: a copy of a state holds the very same one.
_ATOMIC: set[type] = {
    type(None),
    bool,
    int,
    float,
    str,
    bytes,
    complex,
    range,
    types.CodeType,
    type(Ellipsis),
    type(NotImplemented),
    property,
    outside._Missing,
    ModuleType,
    outside._Watched,
    *_TYPE_VARIABLES,
}
_COPIERS: dict[type, Any] = {}
# How what a copy holds is put back into the thing it was copied from, by the copy's type.
_FILLERS: dict[type, Any] = {}

# What the copy being made has paired so far: each thing copied, and its copy.
_LIVES: list[Any] = []
_COPIES: list[Any] = []
# The functions, classes and closure variables that are in the copy as themselves.
_HOLDERS: list[Any] = []
# The sentinels and the things a constant holds, which are in the copy as themselves.
_PINS: list[Any] = []
# For a set that doesn't give its items in the same order when it is built again plainly: by
# the id of its copy, the copies of its items in the right order, and how big to make its table.
_ORDERS: dict[int, tuple[list[Any], int]] = {}
_LIVE, _MADE = _LIVES.append, _COPIES.append
# What a name in capitals holds that could be changed: by id, the thing itself. It is never
# copied, so the state has the very object the constant has.
_PINNED: dict[int, Any] = {}
# Whether what the model makes can die: it has a `__del__` or a weak reference. Then the things
# copied are remembered weakly, so that one the program drops goes when it would.
mortal = False
# Whether to keep a `__del__` of the model's from running: true while pyv puts a state back.
quiet = False
# The copies of things that have a `__del__`, by id. A copy going away is not the program's doing.
_COPY_IDS: set[int] = set()
# Whether sets are built without looking at their order: for a copy of a copy.
_plain_sets = False


def _clear() -> None:
    _LIVES.clear()
    _COPIES.clear()
    _HOLDERS.clear()
    _PINS.clear()
    _ORDERS.clear()


def _duplicate(value: Any, seed: dict[Any, Any] | None = None) -> Any:
    memo: dict[Any, Any] = {} if seed is None else dict(seed)
    made = _copy(value, memo)
    if "weak" in memo:
        # A weak reference should lead to the copy of what it led to, when that was copied too.
        # Which things were is known only now, so the copy is made again knowing it.
        _clear()
        memo = {**(seed or {}), "strong": {key for key in memo if type(key) is int}}
        made = _copy(value, memo)
    return made


def duplicate(value: Any) -> Any:
    """A copy of a value that shares nothing that can change with it. Something reached from
    two places in the value is one thing in the copy too.

    An object of one of the user's classes is copied field by field, whatever the class says
    about copying itself: a `__deepcopy__` that gives a fresh object would make every state
    look like the first."""
    try:
        return _duplicate(value)
    finally:
        _clear()


def portray(value: Any, memo: dict[Any, Any]) -> Any:
    """A copy to show a value by, which is never put back. `memo` says what to show for some
    of the things in it, by id."""
    global _plain_sets
    kept, _plain_sets = _plain_sets, True
    try:
        return _copy(value, memo)
    finally:
        _plain_sets = kept
        _clear()


def spare(value: Any, is_kept: bool = False) -> Any:
    """A copy to hand to the model's code, which may do with it as it likes. What a constant
    holds is copied as well, where `duplicate` gives the thing itself. With `is_kept` the
    program has it from here on, and a `__del__` runs when it drops it."""
    global _PINNED
    held, _PINNED = _PINNED, {}
    try:
        made = _duplicate(value)
        if is_kept and _COPY_IDS:
            _COPY_IDS.difference_update(map(id, _COPIES))
        return made
    finally:
        _PINNED = held
        _clear()


class Pairs:
    """What goes with a copy so that it can be put back into the things it was copied from."""

    __slots__ = ("lives", "copies", "holders", "pins", "orders", "known")

    def __init__(self, lives: Any, copies: Any, holders: Any, pins: Any, orders: Any, known: Any = ()) -> None:
        self.lives, self.copies, self.holders, self.pins, self.orders = lives, copies, holders, pins, orders
        # The places among the lives of things whose `id()` the state holds as a number.
        self.known = known


_NO_PAIRS = Pairs((), (), (), (), None)
_WEAKABLE: dict[type, bool] = {}
# The lists and dicts that something pyv doesn't look into holds as well, by id (`state.let_go`):
# those stay the same ones, and dropping one in a call would not let go of what it holds.
_HELD_OUTSIDE: dict[int, Any] = {}


def _weaken(value: Any) -> Any:
    kind = type(value)
    can = _WEAKABLE.get(kind)
    if can is None:
        can = _WEAKABLE[kind] = kind.__weakrefoffset__ != 0 and not isinstance(value, (type, FunctionType, ModuleType))
    return weakref.ref(value) if can else value


def _parts_of(value: Any) -> Any:
    """What a thing that was copied holds, as far as that is copied with it."""
    kind = type(value)
    if kind is list:
        return value
    if kind is dict:
        return itertools.chain(value, value.values())
    if isinstance(value, bytearray):
        return ()
    found: list[Any] = list(fields_of(value).values())
    if isinstance(value, dict):
        found += [*dict.keys(value), *dict.values(value)]
    elif isinstance(value, BaseException):
        found += value.args
    elif isinstance(value, types.MappingProxyType):
        found.append(_behind(value))
    elif isinstance(value, (list, tuple, set, frozenset, collections.deque)):
        found += _native_of(kind).__iter__(value)  # type: ignore[attr-defined]
    return found


def loosen(lives: list[Any]) -> list[Any]:
    """What a state remembers the things it was copied from by, when what the model makes can die.
    Python lets go of a thing in the call that drops it, so pyv must not be what keeps it: a
    thing is remembered weakly. A list or a dict can't be. One that holds nothing but plain data
    is held, since nobody can tell when it goes, and in place of any other there is None: it is
    made afresh when the state is put back."""
    plain: set[int] = set()

    def is_plain(item: Any) -> bool:
        kind = type(item)
        if kind in _ATOMIC or id(item) in plain or isinstance(item, type):
            return True
        if kind is FunctionType:
            return not item.__closure__
        return kind in (tuple, frozenset) and all(map(is_plain, item))

    found: list[Any] = []
    # What a thing holds was copied after it, so going backwards it has been looked at before.
    for value in reversed(lives):
        remembered = _weaken(value)
        if remembered is value and type(value) not in _HOLDER_KINDS and not isinstance(value, type):
            if all(map(is_plain, _parts_of(value))):
                plain.add(id(value))
            elif _HELD_OUTSIDE.get(id(value)) is not value:
                remembered = None
        found.append(remembered)
    found.reverse()
    return found


_HOLDER_KINDS = (FunctionType, types.CellType)
# Below this a number is no address.
_LOW = 1 << 16


def _known(lives: list[Any], copies: list[Any]) -> frozenset[int]:
    """The places of the things whose `id()` is a number somewhere in what was copied."""
    numbers: set[int] = set()

    def look(items: Any) -> None:
        for item in items:
            kind = type(item)
            if kind is int:
                if item > _LOW:
                    numbers.add(item)
            elif kind is tuple:
                look(item)

    for copy in copies:
        if type(copy) is _Record:
            held = copy.held
            look((held,) if copy.what == "cell" else held.values() if copy.what == "class" else ())
        elif type(copy) not in (MethodType, BuiltinFunctionType):
            look(_parts_of(copy))
    return frozenset([at for at, live in enumerate(lives) if id(live) in numbers]) if numbers else frozenset()


def remember(pairs: Pairs) -> None:
    """Keeps pyv from being what holds the things a state was copied from (`loosen`)."""
    lives = pairs.lives
    pairs.known = _known(lives, pairs.copies)
    pairs.lives = loosen(lives)
    for at in pairs.known:
        if pairs.lives[at] is None:
            pairs.lives[at] = lives[at]  # made afresh, it would have another `id()`
    for at, copy in enumerate(pairs.copies) if pairs.orders else ():
        if pairs.orders.get(id(copy), (None, 0))[1] == -1:
            pairs.lives[at] = lives[at]  # a set that only it itself can stand for


def pair(value: Any) -> tuple[Any, Pairs]:
    """A copy of a value, as `duplicate` makes it, with what puts it back."""
    try:
        made = _duplicate(value)
        if not (_COPIES or _PINS):
            return made, _NO_PAIRS
        pairs = Pairs(_LIVES[:], _COPIES[:], _HOLDERS[:] if _HOLDERS else (), _PINS[:] if _PINS else (), dict(_ORDERS) if _ORDERS else None)
        return made, pairs
    finally:
        _clear()


def put_back(value: Any, pairs: Pairs) -> Any:
    """Puts what a copy holds back into the things it was copied from, and gives the value the
    copy was made of: the same lists, dicts and objects, holding what they held then."""
    global _unproven
    lives, copies = pairs.lives, pairs.copies
    memo: dict[Any, Any] = {}
    fresh: set[int] = set()
    _unproven = []
    try:
        if mortal or any(item is None for item in lives):
            lives, fresh = _resolve(pairs)
        memo = dict(zip(map(id, copies), lives))
        if pairs.holders:
            memo.update(zip(map(id, pairs.holders), pairs.holders))
        if pairs.orders:
            memo["orders"] = pairs.orders
        memo["strong"] = memo
        fillers = _FILLERS
        for at, copy in enumerate(copies):
            if at in fresh and type(copy) in (list, dict):
                continue  # it was made holding what the copy holds
            filler = fillers.get(type(copy))
            if filler is None:
                _COPIERS.setdefault(type(copy), _copier_for(type(copy)))
                filler = fillers.setdefault(type(copy), _fill_nothing)
            if filler is not _fill_nothing:
                filler(memo[id(copy)], copy, memo)
        made = _copy(value, memo)
        for proof in _unproven:
            _prove(*proof)
        return made
    finally:
        _unproven = None
        memo.clear()  # it holds itself, which would keep all of it until the next collection
        _clear()


def _resolve(pairs: Pairs) -> tuple[list[Any], set[int]]:
    """The things a copy was made of, with one made afresh for each that is gone, and the places
    of those: it died, it can't be remembered (`loosen`), or the copy came from another process."""
    global _plain_sets
    lives, copies = list(pairs.lives), pairs.copies
    found = [item() if type(item) is weakref.ref else item for item in lives]
    _KEPT[:] = found  # kept until the caller has put them where they belong
    fresh = {at for at, item in enumerate(found) if item is None}
    if not fresh:
        return found, fresh
    if pairs.known and not fresh.isdisjoint(pairs.known):
        gone = type(copies[min(fresh & pairs.known)]).__name__
        raise PyvUnsupportedError(
            f"pyv can't put a state back: it holds the id() of a {gone} that a call let go of, and the one made "
            "in its place has another id(). Keep the object itself, or a number of your own for it"
        )
    memo: dict[Any, Any] = {id(copy): live for copy, live in zip(copies, found) if live is not None}
    if pairs.holders:
        memo.update(zip(map(id, pairs.holders), pairs.holders))
    memo["strong"] = memo
    _plain_sets = True
    try:
        for index, copy in enumerate(copies):
            if found[index] is None:
                made = _copy(copy, memo)
                _COPY_IDS.discard(id(made))  # it is the program's own from here on, not a copy
                found[index] = made
    finally:
        _plain_sets = False
        memo.clear()
    if mortal:
        # A list or dict is made afresh every time: held here, it would keep what it holds.
        pairs.lives = [_remade(item, was) if at in fresh else was for at, (item, was) in enumerate(zip(found, lives))]
    else:
        pairs.lives = found
    _KEPT[:] = found
    return found, fresh


def _remade(value: Any, was: Any) -> Any:
    remembered = _weaken(value)
    return was if remembered is value else remembered


_KEPT: list[Any] = []


def _copy(value: Any, memo: dict[Any, Any]) -> Any:
    kind = type(value)
    if kind in _ATOMIC:
        return value
    found = memo.get(id(value))
    if found is not None:
        return found
    if _PINNED and id(value) in _PINNED:
        memo[id(value)] = value
        _PINS.append(value)
        return value
    copier = _COPIERS.get(kind)
    if copier is None:
        copier = _COPIERS[kind] = _copier_for(kind)
        if copier is _same:
            _ATOMIC.add(kind)
    return copier(value, memo)


def _soft(value: Any, memo: dict[Any, Any]) -> Any:
    """A copy, or for a value that can't be copied, the value: it is kept as the same object."""
    try:
        return _copy(value, memo)
    except Unkept:
        return value


def _fill_nothing(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
    """For a thing that can't be changed: it holds what it held."""


def _copy_list(value: list[Any], memo: dict[Any, Any]) -> list[Any]:
    made: list[Any] = []
    memo[id(value)] = made
    _LIVE(value)
    _MADE(made)
    atomic = _ATOMIC
    made.extend([item if type(item) in atomic else _copy(item, memo) for item in value])
    return made


def _fill_list(live: list[Any], copy: list[Any], memo: dict[Any, Any]) -> None:
    atomic = _ATOMIC
    live[:] = [item if type(item) in atomic else _copy(item, memo) for item in copy]


def _copy_dict(value: dict[Any, Any], memo: dict[Any, Any]) -> dict[Any, Any]:
    made: dict[Any, Any] = {}
    memo[id(value)] = made
    _LIVE(value)
    _MADE(made)
    atomic = _ATOMIC
    for key, item in value.items():
        made[key if type(key) in atomic else _copy(key, memo)] = item if type(item) in atomic else _copy(item, memo)
    return made


def _fill_dict(live: dict[Any, Any], copy: dict[Any, Any], memo: dict[Any, Any]) -> None:
    atomic = _ATOMIC
    live.clear()
    for key, item in copy.items():
        live[key if type(key) in atomic else _copy(key, memo)] = item if type(item) in atomic else _copy(item, memo)


class _Pad:
    """Takes a place in a set's table while the set is built, to make the table the right size."""

    __slots__ = ("place",)

    def __init__(self, place: int) -> None:
        self.place = place

    def __hash__(self) -> int:
        return self.place


_SET_BASE = sys.getsizeof(set())
_SET_ENTRY = 2 * _WORD
# The biggest table a set is built to: past this, building one for every state costs too much.
_TABLE_LIMIT = 1 << 16


def _build_set(target: Any, items: list[Any], size: int) -> None:
    """Fills an empty set so that it gives its items in the order they are listed. `size` is how
    much memory its table had, when building it plainly doesn't give that order: a set that
    grew and then lost most of its items keeps the big table, and its order with it."""
    if not size:
        set.update(target, items)
        return
    if type(size) is _Slots:
        plan = _plan(tuple(map(hash, items)), size)
        if plan is None:
            raise Unordered(type(target))
        _follow(target, items, size, *plan)
        return
    slots = max(8, (size - _SET_BASE) // _SET_ENTRY)
    mask = slots - 1
    taken: set[int] = set()
    for item in items:
        home = hash(item) & mask
        taken.update((home + step) & mask for step in range(-1, 11))
    pads = []
    for place in range(slots):
        if sys.getsizeof(target) >= size:
            break
        if place not in taken:
            pad = _Pad(place)
            pads.append(pad)
            set.add(target, pad)
    set.update(target, items)
    for pad in pads:
        set.discard(target, pad)


class _Slots(int):
    """How many places the table of a set has that is built place by place, as `_plan` says."""


def _probes(code: int, mask: int) -> collections.abc.Iterator[int]:
    """The places of a table where Python looks for an item with this hash, in order."""
    rest, place = code & ((1 << (8 * _WORD)) - 1), code & mask
    while True:
        yield from range(place, place + 10 if place + 9 <= mask else place + 1)
        rest >>= 5
        place = (place * 5 + 1 + rest) & mask


# By the hashes of a set's items in the order it gives them, and the size of its table.
_PLANS: dict[tuple[Any, ...], tuple[list[int], list[int]] | None] = {}


def _plan(codes: tuple[int, ...], slots: int) -> tuple[list[int], list[int]] | None:
    """Where in a table of this size items with these hashes lie when the set gives them in this
    order: the place of each, and the other places that have to have been used before.

    A set gives its items in the order of their places. Python looks for an item along a way
    that follows from its hash, up to the first place never used, so every place before an
    item's own on its way is one that is used, or was: one whose item was taken out still counts."""
    key = (slots, codes)
    if key in _PLANS:
        return _PLANS[key]
    mask, count = slots - 1, len(codes)
    # Python makes a bigger table once three fifths of the places are used.
    room = (mask * 3 - 1) // 5
    at: list[int] = []
    needs: list[tuple[int, ...]] = []
    tries = 20_000

    def place(low: int) -> bool:
        nonlocal tries
        number = len(at)
        if number == count:
            return True
        passed: list[int] = []
        for spot in _probes(codes[number], mask):
            tries -= 1
            if tries < 0 or len(passed) > room:
                return False
            if spot not in passed:
                if spot > low and spot <= mask - (count - number - 1):
                    at.append(spot)
                    needs.append(tuple(passed))
                    # Places further on that something passes may yet be those of items to come.
                    used = {*at, *itertools.chain(*needs)}
                    behind = sum(1 for other in used if other <= spot)
                    if max(len(used), behind + count - number - 1) <= room and place(spot):
                        return True
                    at.pop()
                    needs.pop()
                passed.append(spot)
        return False

    found = None
    if place(-1):
        others = sorted({*itertools.chain(*needs)} - {*at})
        # A table is made this big by adding a fourth of its places at once, or more, and no
        # fewer than the five that don't fit in the smallest table.
        least = max(5, slots // 4) if slots > 8 else 0
        spare = (spot for spot in range(slots) if spot not in at and spot not in others)
        found = (at, others + list(itertools.islice(spare, max(0, least - len(others) - count))))
    if len(_PLANS) > 10_000:
        _PLANS.clear()
    _PLANS[key] = found
    return found


def _follow(target: Any, items: list[Any], slots: int, at: list[int], others: list[int]) -> None:
    """Fills an empty set as `_plan` says: something is put in every place first, and then each
    item takes the place of what was put in its own, the one place on its way that is free."""
    holders = [_Pad(spot) for spot in at]
    pads = [_Pad(spot) for spot in others]
    things = holders + pads
    if slots > 8:
        # Adding a dict's keys makes room for all of them at once.
        set.update(target, dict.fromkeys(things[: slots // 2 - 1]))
        things = things[slots // 2 - 1 :]
    for thing in things:
        set.add(target, thing)
    for holder, item in zip(holders, items):
        set.discard(target, holder)
        set.add(target, item)
    for pad in pads:
        set.discard(target, pad)


# For a small set that isn't rebuilt by adding its items in the order it gives them: by the
# hashes of its items in that order, the order to add them in, or None when there is none.
_RECIPES: dict[tuple[Any, ...], tuple[int, ...] | None] = {}
_SEARCH_LIMIT = 8
_PLAN_LIMIT = 200


def _order(value: Any, made: Any, items: list[Any], lives: list[Any]) -> None:
    """Finds how a set is built to give its items in the order it gives them now, and notes it
    for a set that isn't built plainly. `items` are the copies of `lives`, in that order."""
    is_ = operator.is_
    if all(map(is_, items, lives)):
        # The items are their own copies, so the copy shows what building plainly gives.
        if all(map(is_, set.__iter__(made), lives)):
            return
    else:
        trial: set[Any] = set()
        trial.update(lives)
        if all(map(is_, trial, lives)):
            if not all(map(is_, set.__iter__(made), items)):
                _ORDERS[id(made)] = (items, 0)
            return
    size = sys.getsizeof(value)
    count = len(lives)
    if count <= _SEARCH_LIMIT:
        # Items that fall in the same place of the table come out in an order that follows from
        # which went in first: some order of adding them gives the order they are in now.
        key = tuple(map(hash, lives))
        if key not in _RECIPES:
            _RECIPES[key] = None
            for order in itertools.permutations(range(count)):
                trial = set()
                trial.update([lives[place] for place in order])
                if all(map(is_, trial, lives)):
                    _RECIPES[key] = order
                    break
        known = _RECIPES[key]
        if known is not None:
            _ORDERS[id(made)] = ([items[place] for place in known], 0)
            return
    if (size - _SET_BASE) // _SET_ENTRY <= _TABLE_LIMIT:
        trial = set()
        _build_set(trial, lives, size)
        if len(trial) == count and all(map(is_, trial, lives)):
            _ORDERS[id(made)] = (items, size)
            return
        slots = _Slots(max(8, (size - _SET_BASE) // _SET_ENTRY))
        if count <= _PLAN_LIMIT and _plan(tuple(map(hash, lives)), slots) is not None:
            trial = set()
            _build_set(trial, lives, slots)
            if len(trial) == count and all(map(is_, trial, lives)):
                _ORDERS[id(made)] = (items, slots)
                return
    # No way was found to build it. It can still be put back for as long as the set itself is
    # left as it is, which is the usual case for one with a long past: only a call that changes
    # it, undone later, needs it built again.
    _ORDERS[id(made)] = (items, -1)


def _copy_set(value: set[Any], memo: dict[Any, Any]) -> set[Any]:
    made: set[Any] = set()
    memo[id(value)] = made
    _LIVE(value)
    _MADE(made)
    if value:
        lives = list(value)
        atomic = _ATOMIC
        items = [item if type(item) in atomic else _copy(item, memo) for item in lives]
        made.update(items)
        if len(items) > 1 and not _plain_sets:
            _order(value, made, items, lives)
    return made


def _fill_set(live: set[Any], copy: set[Any], memo: dict[Any, Any]) -> None:
    atomic = _ATOMIC
    orders = memo.get("orders")
    known = orders.get(id(copy)) if orders else None
    items, size = known if known is not None else (set.__iter__(copy), 0)
    wanted = [item if type(item) in atomic else _copy(item, memo) for item in items]
    if size < 0:
        if len(live) == len(wanted) and all(map(operator.is_, set.__iter__(live), wanted)):
            return  # as it was kept: nothing to build
        raise Unordered(type(live))
    set.clear(live)
    _build_set(live, wanted, size)


def _copy_frozenset(value: frozenset[Any], memo: dict[Any, Any]) -> frozenset[Any]:
    atomic = _ATOMIC
    items = [item if type(item) in atomic else _copy(item, memo) for item in value]
    if all(map(operator.is_, items, value)):
        return value  # nothing in it can change, and it keeps the order it gives its items in
    made = frozenset(items)
    memo[id(value)] = made
    _LIVE(value)
    _MADE(made)
    return made


def _copy_tuple(value: tuple[Any, ...], memo: dict[Any, Any]) -> tuple[Any, ...]:
    atomic = _ATOMIC
    items = [item if type(item) in atomic else _copy(item, memo) for item in value]
    found: tuple[Any, ...] | None = memo.get(id(value))
    if found is not None:
        return found  # the tuple is inside something that it holds
    if all(new is old for new, old in zip(items, value)):
        return value
    made = tuple(items)
    memo[id(value)] = made
    return made


def _copy_bytearray(value: bytearray, memo: dict[Any, Any]) -> bytearray:
    made = memo[id(value)] = bytearray(value)
    _LIVE(value)
    _MADE(made)
    return made


def _fill_bytearray(live: bytearray, copy: bytearray, memo: dict[Any, Any]) -> None:
    if live != copy:
        live[:] = copy


def _copy_method(value: Any, memo: dict[Any, Any]) -> Any:
    made = memo[id(value)] = MethodType(_soft(value.__func__, memo), _copy(value.__self__, memo))
    _LIVE(value)
    _MADE(made)
    return made


def _copy_builtin(value: Any, memo: dict[Any, Any]) -> Any:
    """A function written in C is itself, and a method of an object, such as `items.add`, is
    that method of the object's copy."""
    owner = value.__self__
    if owner is None or isinstance(owner, (type, ModuleType)):
        return value
    held = _soft(owner, memo)
    if held is owner:
        return value
    for base in type(owner).__mro__:
        # The class may have a method of its own by the name: the one wanted is this very one.
        found = vars(base).get(value.__name__)
        if type(found) is types.MethodDescriptorType and found.__get__(owner) == value:
            made = memo[id(value)] = found.__get__(held)
            if _FILLERS.get(type(held)) is not None:
                # The object is the same one when a state is put back, and so is its method.
                _LIVE(value)
                _MADE(made)
            return made
    raise Unkept(type(value))


def _copy_partial(value: Any, memo: dict[Any, Any]) -> Any:
    keywords = {name: _copy(item, memo) for name, item in value.keywords.items()}
    made = functools.partial(_soft(value.func, memo), *[_copy(item, memo) for item in value.args], **keywords)
    if vars(value):
        vars(made).update({name: _soft(item, memo) for name, item in vars(value).items()})
    memo[id(value)] = made
    _LIVE(value)
    _MADE(made)
    return made


def _copy_sentinel(value: Any, memo: dict[Any, Any]) -> Any:
    memo[id(value)] = value
    _PINS.append(value)
    return value


class _Record:
    """What a function, a class or a closure variable held when a state was copied. The copy
    has the function itself, and this beside it."""

    __slots__ = ("what", "held")

    def __init__(self, what: str) -> None:
        self.what = what
        self.held: Any = None

    def __reduce__(self) -> Any:
        raise TypeError("a function made inside another, or a class made inside a function, can't be handed to another process")


_EMPTY = object()


def _copy_function(value: Any, memo: dict[Any, Any]) -> Any:
    """A function is the same object in every state. One made inside another has things of
    its own that can change, which are copied and put back: the variables it took with it, its
    defaults, and what was set on it. Those of a function a name leads to are found where
    they are kept, by `state.Tracker`."""
    memo[id(value)] = value
    if not _is_project_file(value.__code__.co_filename) or _named(value):
        return value
    record = _Record("function")
    _LIVE(value)
    _MADE(record)
    _HOLDERS.append(value)
    for cell in value.__closure__ or ():
        if id(cell) not in memo:
            _copy_cell(cell, memo)
    defaults, keywords, held = value.__defaults__, value.__kwdefaults__, vars(value)
    record.held = (
        None if defaults is None else tuple([_soft(item, memo) for item in defaults]),
        None if keywords is None else {name: _soft(item, memo) for name, item in keywords.items()},
        {name: _soft(item, memo) for name, item in held.items()} if held else None,
    )
    return value


def _copy_cell(cell: Any, memo: dict[Any, Any]) -> Any:
    memo[id(cell)] = cell
    record = _Record("cell")
    _LIVE(cell)
    _MADE(record)
    _HOLDERS.append(cell)
    try:
        record.held = _soft(cell.cell_contents, memo)
    except ValueError:
        record.held = _EMPTY
    return cell


def _is_class_noise(name: str) -> bool:
    return name in _CLASS_NOISE or (name.startswith("__") and name.endswith("__")) or name.startswith("_abc_")


def _copy_class(value: Any, memo: dict[Any, Any]) -> Any:
    """A class is the same object in every state. What one made inside a function holds is
    copied and put back; what a class that a name leads to holds is found by `state.Tracker`."""
    memo[id(value)] = value
    if issubclass(value, enum.Enum) or not _is_own(value) or _named(value):
        return value
    record = _Record("class")
    _LIVE(value)
    _MADE(record)
    _HOLDERS.append(value)
    for base in value.__bases__:
        if base is not object and id(base) not in memo:
            _copy_class(base, memo)
    record.held = {name: _soft(item, memo) for name, item in vars(value).items() if not _is_class_noise(name)}
    return value


def _fill_record(live: Any, record: _Record, memo: dict[Any, Any]) -> None:
    what, held = record.what, record.held
    if what == "cell":
        try:
            now = live.cell_contents
        except ValueError:
            now = _EMPTY
        if held is _EMPTY:
            if now is not _EMPTY:
                del live.cell_contents
            return
        want = _soft(held, memo)
        if want is not now:
            live.cell_contents = want
    elif what == "function":
        defaults, keywords, attributes = held
        if defaults is not None:
            defaults = tuple([_soft(item, memo) for item in defaults])
            now = live.__defaults__
            if now is None or len(now) != len(defaults) or not all(map(operator.is_, now, defaults)):
                live.__defaults__ = defaults
        elif live.__defaults__ is not None:
            live.__defaults__ = None
        if keywords is not None:
            now = live.__kwdefaults__
            if now is None:
                now = live.__kwdefaults__ = {}
            wanted = {name: _soft(item, memo) for name, item in keywords.items()}
            if list(now) != list(wanted) or not all(map(operator.is_, now.values(), wanted.values())):
                now.clear()
                now.update(wanted)
        elif live.__kwdefaults__ is not None:
            live.__kwdefaults__ = None
        own = vars(live)
        if attributes or own:
            own.clear()
            own.update({name: _soft(item, memo) for name, item in (attributes or {}).items()})
    else:
        own = vars(live)
        for name, item in held.items():
            want = _soft(item, memo)
            if own.get(name, _EMPTY) is not want:
                type.__setattr__(live, name, want)
        for name in list(own):
            if name not in held and not _is_class_noise(name):
                type.__delattr__(live, name)


_FILLERS[_Record] = _fill_record


def _copy_weakref(value: Any, memo: dict[Any, Any]) -> Any:
    global mortal
    mortal = True
    target = value()
    strong = memo.get("strong")
    if strong is None:
        memo["weak"] = True
    if target is None or strong is None or id(target) not in strong:
        return value
    return weakref.ref(_copy(target, memo))


def _weak(item: Any, memo: dict[Any, Any]) -> Any:
    """What a weak collection's copy holds in place of a thing: its copy, where it was copied."""
    global mortal
    mortal = True
    strong = memo.get("strong")
    if strong is None:
        memo["weak"] = True
        return item
    return _copy(item, memo) if id(item) in strong else item


def _copy_weak_values(value: Any, memo: dict[Any, Any]) -> Any:
    made = memo[id(value)] = weakref.WeakValueDictionary()
    for key, item in list(value.items()):
        made[_copy(key, memo)] = _weak(item, memo)
    return made


def _copy_weak_keys(value: Any, memo: dict[Any, Any]) -> Any:
    made = memo[id(value)] = weakref.WeakKeyDictionary()
    for key, item in list(value.items()):
        made[_weak(key, memo)] = _copy(item, memo)
    return made


def _copy_weak_set(value: Any, memo: dict[Any, Any]) -> Any:
    made = memo[id(value)] = weakref.WeakSet()
    for item in list(value):
        made.add(_weak(item, memo))
    return made


def _copy_local(value: Any, memo: dict[Any, Any]) -> Any:
    made = memo[id(value)] = threading.local()
    for key, item in value.__dict__.items():
        made.__dict__[key] = _copy(item, memo)
    return made


def _fill(value: Any, made: Any, memo: dict[Any, Any], slots: tuple[Any, ...]) -> None:
    """Copies an object's fields into its copy, without calling anything the class defines."""
    atomic = _ATOMIC
    held = getattr(value, "__dict__", None)
    if held:
        target = made.__dict__
        for name, item in held.items():
            target[name] = item if type(item) in atomic else _copy(item, memo)
    for _, slot in slots:
        try:
            item = slot.__get__(value)
        except AttributeError:
            continue
        slot.__set__(made, item if type(item) in atomic else _copy(item, memo))


def _refill(live: Any, copy: Any, memo: dict[Any, Any], slots: tuple[Any, ...]) -> None:
    """Puts the fields a copy holds back into the object it was copied from."""
    atomic = _ATOMIC
    held = getattr(copy, "__dict__", None)
    if held is not None:
        target = live.__dict__
        if target or held:
            target.clear()
            for name, item in held.items():
                target[name] = item if type(item) in atomic else _copy(item, memo)
    for _, slot in slots:
        try:
            item = slot.__get__(copy)
        except AttributeError:
            try:
                slot.__delete__(live)
            except AttributeError:
                pass
            continue
        slot.__set__(live, item if type(item) in atomic else _copy(item, memo))


def _guard_finalizers(kind: type) -> None:
    """Keeps a `__del__` of the model's from running when it is a copy that goes away, or when
    pyv is putting a state back: neither is the program dropping the object."""
    global mortal
    for base in kind.__mro__:
        original = vars(base).get("__del__")
        if not isinstance(original, FunctionType) or hasattr(original, "__pyv_del__") or not (_is_own(base) or _is_written(base)):
            continue

        def __del__(self: Any, original: Any = original) -> None:
            if id(self) in _COPY_IDS:
                _COPY_IDS.discard(id(self))
            elif not quiet:
                original(self)

        __del__.__pyv_del__ = original  # type: ignore[attr-defined]
        try:
            type.__setattr__(base, "__del__", __del__)
        except TypeError:
            continue
        mortal = True


def _native_of(kind: type) -> type:
    """The first class an object's class comes from that isn't written in Python."""
    return next(base for base in kind.__mro__ if not (_is_own(base) or _is_written(base)))


def _instance_ways(kind: type) -> tuple[Any, Any]:
    """How to copy an instance of one of the user's classes, or of a list, dict or set that
    isn't the plain kind, and how to put the copy back into it. A copy is made the way the
    first class that isn't the user's makes one, and filled field by field."""
    native: Any = _native_of(kind)
    slots = _slots_of(kind)
    new = native.__new__
    has_finalizer = any("__del__" in vars(base) for base in kind.__mro__ if _is_own(base) or _is_written(base))
    if has_finalizer:
        _guard_finalizers(kind)
    is_local = _is_own(kind) and not _named(kind)

    def begin(value: Any, made: Any, memo: dict[Any, Any]) -> None:
        memo[id(value)] = made
        _LIVE(value)
        _MADE(made)
        if has_finalizer:
            _COPY_IDS.add(id(made))
        if is_local and id(kind) not in memo:
            _copy_class(kind, memo)

    if has_finalizer or is_local:

        def plain(value: Any, memo: dict[Any, Any]) -> Any:
            made = new(kind)
            begin(value, made, memo)
            _fill(value, made, memo, slots)
            return made

    else:

        def plain(value: Any, memo: dict[Any, Any]) -> Any:
            made = memo[id(value)] = new(kind)
            _LIVE(value)
            _MADE(made)
            _fill(value, made, memo, slots)
            return made

    def fill_plain(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
        _refill(live, copy, memo, slots)

    def sequence(value: Any, memo: dict[Any, Any]) -> Any:
        made = new(kind)
        begin(value, made, memo)
        if native is collections.deque:
            collections.deque.__init__(made, (), value.maxlen)
        native.extend(made, [_copy(item, memo) for item in native.__iter__(value)])
        _fill(value, made, memo, slots)
        return made

    def fill_sequence(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
        native.clear(live)
        native.extend(live, [_copy(item, memo) for item in native.__iter__(copy)])
        _refill(live, copy, memo, slots)

    pairs_of: Any = collections.OrderedDict.items if issubclass(native, collections.OrderedDict) else dict.items

    def mapping(value: Any, memo: dict[Any, Any]) -> Any:
        made = new(kind)
        begin(value, made, memo)
        if issubclass(native, collections.defaultdict):
            collections.defaultdict.__init__(made, value.default_factory)
        elif issubclass(native, collections.OrderedDict):
            collections.OrderedDict.__init__(made)
        for key, item in pairs_of(value):
            native.__setitem__(made, _copy(key, memo), _copy(item, memo))
        _fill(value, made, memo, slots)
        return made

    def fill_mapping(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
        native.clear(live)
        if issubclass(native, collections.defaultdict):
            live.default_factory = _soft(copy.default_factory, memo)
        for key, item in pairs_of(copy):
            native.__setitem__(live, _copy(key, memo), _copy(item, memo))
        _refill(live, copy, memo, slots)

    def group(value: Any, memo: dict[Any, Any]) -> Any:
        made = new(kind)
        begin(value, made, memo)
        lives = list(set.__iter__(value))
        items = [_copy(item, memo) for item in lives]
        set.update(made, items)
        if len(items) > 1 and not _plain_sets:
            _order(value, made, items, lives)
        _fill(value, made, memo, slots)
        return made

    def fill_group(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
        _fill_set(live, copy, memo)
        _refill(live, copy, memo, slots)

    def whole(value: Any, memo: dict[Any, Any]) -> Any:
        # A tuple, number or string can't be filled in once made, so what it holds comes first.
        if native in (tuple, frozenset):
            made = new(kind, [_copy(item, memo) for item in native.__iter__(value)])
        elif native is bytes:
            made = new(kind, bytes.__getitem__(value, slice(None)))
        else:
            made = new(kind, getattr(native, f"__{native.__name__}__")(value))
        begin(value, made, memo)
        _fill(value, made, memo, slots)
        return made

    def error(value: Any, memo: dict[Any, Any]) -> Any:
        made = new(kind, *[_copy(item, memo) for item in value.args])
        begin(value, made, memo)
        _fill(value, made, memo, slots)
        return made

    def fill_error(live: Any, copy: Any, memo: dict[Any, Any]) -> None:
        live.args = tuple([_copy(item, memo) for item in copy.args])
        _refill(live, copy, memo, slots)

    def rebuilt(value: Any, memo: dict[Any, Any]) -> Any:
        # A class that adds to one written in C, which alone knows what it holds.
        try:
            reduce = native.__reduce__ if native.__reduce__ is not object.__reduce__ else None
            made: Any = reduce(value) if reduce else native.__reduce_ex__(value, 4)
            return _rebuild_from(value, memo, *made)
        except RecursionError:
            raise
        except Exception:
            raise Unkept(kind) from None

    for family, copier, filler in (
        ((list, collections.deque, bytearray), sequence, fill_sequence),
        ((dict,), mapping, fill_mapping),
        ((set,), group, fill_group),
        ((tuple, frozenset, int, float, str, bytes, complex), whole, fill_plain),
        ((BaseException,), error, fill_error),
    ):
        if issubclass(native, family):
            if copier is mapping and native not in (dict, collections.defaultdict, collections.OrderedDict):
                return rebuilt, None
            if copier in (sequence, group, whole) and native not in family:
                return rebuilt, None
            return copier, filler
    if native.__new__ is object.__new__ and native.__reduce_ex__ is object.__reduce_ex__ and native.__reduce__ is object.__reduce__:
        if not hasattr(native, "__deepcopy__") and _is_all_fields(kind):
            return plain, fill_plain
    return rebuilt, None


def _rebuild_from(
    value: Any, memo: dict[Any, Any], make: Any, arguments: tuple[Any, ...] = (), held: Any = None, items: Any = None, pairs: Any = None, setter: Any = None
) -> Any:
    """Makes a copy from what a class says rebuilds one of its objects, as `copy.deepcopy` does,
    but with what the object holds copied pyv's way."""
    memo.setdefault("alive", []).append((arguments, held))
    made = make(*[_copy(item, memo) for item in arguments])
    memo[id(value)] = made
    if held is not None:
        held = _copy(held, memo)
        if setter is not None:
            setter(made, held)
        elif hasattr(made, "__setstate__"):
            made.__setstate__(held)
        else:
            fields, slots = held if isinstance(held, tuple) and len(held) == 2 else (held, None)
            if fields is not None:
                made.__dict__.update(fields)
            for name, item in (slots or {}).items():
                setattr(made, name, item)
    for item in items or ():
        made.append(_copy(item, memo))
    for key, item in pairs or ():
        made[_copy(key, memo)] = _copy(item, memo)
    return made


def _copy_never(value: Any, memo: dict[Any, Any]) -> Any:
    raise Unkept(type(value))


def _copy_foreign(value: Any, memo: dict[Any, Any]) -> Any:
    """Copies a value of a class that isn't the user's, the way the class says to."""
    kind = type(value)
    try:
        deep = getattr(kind, "__deepcopy__", None)
        if deep is not None:
            made = deep(value, memo)
        else:
            reduce = copyreg.dispatch_table.get(kind)
            found: Any = reduce(value) if reduce is not None else value.__reduce_ex__(4)
            if isinstance(found, str):
                return value
            made = _rebuild_from(value, memo, *found)
    except RecursionError:
        raise
    except Exception:
        raise Unkept(kind) from None
    if made is not value:
        memo[id(value)] = made
        # The class made the copy, with code of its own: it is a copy only if it holds the same.
        if _unproven is None:
            _prove(made, value)
        else:
            _unproven.append((made, value))
    return made


# While a state is put back: the copies made by a class's own code, with what each is a copy of.
# What they lead to is not all filled in yet, so they are compared once it is.
_unproven: list[tuple[Any, Any]] | None = None


def _prove(made: Any, value: Any) -> None:
    try:
        same = _without_mark(made) == _without_mark(value)
    except RecursionError:
        raise
    except Exception:
        same = True  # it can't be compared, and so is not part of what tells states apart
    if not same:
        raise Unfaithful(type(value))


def _copier_for(kind: type) -> Any:
    """How values of one type are copied. How a copy is put back is noted beside it."""
    own = _is_own(kind)
    if issubclass(kind, type):
        return _copy_class
    if _is_disguised(kind) and kind is not outside._Watched:
        return _copy_never
    if issubclass(kind, (enum.Enum, ModuleType, asyncio.AbstractEventLoop)):
        return _same
    if kind is FunctionType:
        return _copy_function
    if kind is types.CellType:
        return _copy_cell
    if kind is object or _is_empty(kind):
        return _copy_sentinel
    if not own and issubclass(kind, PLAIN):
        return _same
    if kind is MethodType:
        _FILLERS[kind] = _fill_nothing
        return _copy_method
    if kind is BuiltinFunctionType:
        _FILLERS[kind] = _fill_nothing
        return _copy_builtin
    if kind is functools.partial:
        _FILLERS[kind] = _fill_nothing
        return _copy_partial
    if issubclass(kind, threading.Thread) or (not own and _is_one_way(kind)):
        return _copy_never
    if kind is weakref.ref:
        return _copy_weakref
    if kind in (weakref.WeakValueDictionary, weakref.WeakKeyDictionary, weakref.WeakSet):
        return {weakref.WeakValueDictionary: _copy_weak_values, weakref.WeakKeyDictionary: _copy_weak_keys, weakref.WeakSet: _copy_weak_set}[kind]
    if kind is threading.local:
        return _copy_local
    if kind in _lock_kinds() or (kind.__module__ == "logging" and kind.__name__ in ("Logger", "RootLogger")):
        return _same
    if kind is random.Random:
        return lambda value, memo: value if value is random._inst else _copy_foreign(value, memo)
    if own or kind in (collections.deque, collections.defaultdict, collections.OrderedDict, bytearray):
        copier, filler = _instance_ways(kind)
        if filler is not None:
            _FILLERS[kind] = filler
        return copier
    if _is_written(kind):
        # A class of a library's, written in Python: copied field by field like the user's own,
        # and not the way it says to pickle one, which runs its code and may leave things out.
        copier, filler = _instance_ways(kind)
        if filler is not None:
            _FILLERS[kind] = filler
            return copier
    return _copy_foreign


_FREEZERS[types.MappingProxyType] = _freeze_proxy
_COPIERS[types.MappingProxyType] = _copy_proxy
_FILLERS[types.MappingProxyType] = _fill_nothing
_COPIERS.update({bytearray: _copy_bytearray, list: _copy_list, dict: _copy_dict, set: _copy_set, frozenset: _copy_frozenset, tuple: _copy_tuple})
_FILLERS.update({bytearray: _fill_bytearray, list: _fill_list, dict: _fill_dict, set: _fill_set, frozenset: _fill_nothing})


# Handing to another process
#
# A state goes to another process pickled. Pickle asks a class how to write its objects down,
# and what a class answers may leave a field out, so an object is written here as it is copied:
# what the built-in type under it holds, and then its fields.


class Packer(pickle.Pickler):
    """Writes values down so that reading them gives what `_copy` would."""

    def reducer_override(self, value: Any) -> Any:
        kind = type(value)
        way = _PACKERS.get(kind)
        if way is None:
            way = _PACKERS[kind] = _packer_for(kind)
        return way(value)


_PACKERS: dict[type, Any] = {}


def _pack_plainly(value: Any) -> Any:
    return NotImplemented


def _pack_never(value: Any) -> Any:
    raise pickle.PicklingError(f"a {type(value).__name__} is the same one in every state, and another process has its own")


def _packer_for(kind: type) -> Any:
    """How a value of one type is written down: pickle's own way for all but the objects that
    are copied field by field."""
    if kind in _lock_kinds():
        return _pack_never
    copier = _COPIERS.get(kind)
    if copier is None:
        copier = _COPIERS[kind] = _copier_for(kind)
    if copier is _same:
        return _pack_plainly
    if kind in (type, FunctionType, BuiltinFunctionType, MethodType, functools.partial, object):
        return _pack_plainly
    if not (_is_own(kind) or _is_written(kind)) or (kind.__module__ or "").partition(".")[0] == "pyv" and not _is_own(kind):
        return _pack_plainly
    if issubclass(kind, (type, enum.Enum, threading.Thread, weakref.ref)) or kind in _WEAKLY or _is_disguised(kind):
        return _pack_plainly
    native: Any = _native_of(kind)
    if _instance_ways(kind)[1] is None:

        def rebuilt(value: Any) -> Any:
            # A class that adds to one written in C, which alone knows what it holds.
            return native.__reduce__(value) if native.__reduce__ is not object.__reduce__ else native.__reduce_ex__(value, 4)

        return rebuilt
    slots = _slots_of(kind)
    is_mapping, is_group = issubclass(native, dict), native is set
    is_listed = issubclass(native, (list, collections.deque, bytearray))

    def fielded(value: Any) -> Any:
        first: Any = ()
        held: Any = None
        if is_mapping:
            pairs = collections.OrderedDict.items(value) if issubclass(native, collections.OrderedDict) else dict.items(value)
            held = (list(pairs), getattr(value, "default_factory", None) if issubclass(native, collections.defaultdict) else None)
        elif is_group:
            held = list(set.__iter__(value))
        elif is_listed:
            held = (list(native.__iter__(value)), value.maxlen if issubclass(native, collections.deque) else None)
        elif issubclass(native, BaseException):
            first = value.args
        elif native in (tuple, frozenset):
            first = (tuple(native.__iter__(value)),)
        elif native is bytes:
            first = (bytes.__getitem__(value, slice(None)),)
        elif native is not object:
            first = (getattr(native, f"__{native.__name__}__")(value),)
        filled = []
        for name, slot in slots:
            try:
                filled.append((name, slot.__get__(value)))
            except AttributeError:
                pass
        return _unpack_start, (kind, *first), (held, getattr(value, "__dict__", None), filled), None, None, _unpack_fill

    return fielded


def _unpack_start(kind: type, *first: Any) -> Any:
    return _native_of(kind).__new__(kind, *first)


def _unpack_fill(made: Any, parts: tuple[Any, ...]) -> None:
    """Fills in an object read from another process, calling nothing that its class defines."""
    held, fields, filled = parts
    kind = type(made)
    native = _native_of(kind)
    if issubclass(native, dict):
        pairs, factory = held
        if issubclass(native, collections.defaultdict):
            collections.defaultdict.__init__(made, factory)
        elif issubclass(native, collections.OrderedDict):
            collections.OrderedDict.__init__(made)
        for key, item in pairs:
            native.__setitem__(made, key, item)
    elif native is set:
        set.update(made, held)
    elif issubclass(native, (list, collections.deque, bytearray)):
        items, most = held
        if issubclass(native, collections.deque):
            collections.deque.__init__(made, (), most)
        native.extend(made, items)
    if fields:
        made.__dict__.update(fields)
    if filled:
        slots = dict(_slots_of(kind))
        for name, item in filled:
            slots[name].__set__(made, item)


def recopy(value: Any, seed: dict[Any, Any] | None = None) -> Any:
    """A copy of a copy: of a state that was kept, or that came from another process. `seed` has,
    by id, what to put in place of some of the things in it."""
    global _plain_sets
    _plain_sets = True
    try:
        return _duplicate(value, seed)
    finally:
        _plain_sets = False
        _clear()


def parts(value: Any, found: list[Any], seen: set[int]) -> list[Any]:
    """The lists, dicts, sets and objects a value is or holds: what of it could be changed."""
    if id(value) in seen or type(value) in _NAMES or isinstance(value, (float, type, FunctionType, ModuleType, enum.Enum)):
        return found
    seen.add(id(value))
    if isinstance(value, (list, set, collections.deque)):
        found.append(value)
        items: Any = list(value)
    elif isinstance(value, bytearray):
        found.append(value)
        return found
    elif isinstance(value, dict):
        found.append(value)
        items = [*value, *value.values()]
    elif isinstance(value, (tuple, frozenset)):
        items = list(value)
    elif (hasattr(value, "__dict__") or _slots_of(type(value))) and _is_own(type(value)):
        found.append(value)
        items = list(fields_of(value).values())
    else:
        return found
    for item in items:
        parts(item, found, seen)
    return found


def pin(value: Any) -> None:
    """Says a thing is held by a constant: a state has the thing itself, not a copy of it."""
    _PINNED[id(value)] = value
