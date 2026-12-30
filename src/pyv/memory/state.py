"""Snapshots of a model's state: finding it, copying it and putting it back.

The state is the variables of the model's file, plus whatever else the file's code can change:
the variables of the project's other files that it imports, class attributes, the variables
of closures, attributes set on functions, and default arguments that can be changed. `values`
has how one value is told from another and copied, and `outside` what a call can change that
isn't the model's own: an attribute of another module, the working directory, a file."""

import array
import ast
import collections
import contextvars
import decimal
import enum
import functools
import gc
import os
import random
import sys
import threading
import weakref
from types import BuiltinFunctionType, FunctionType, MethodType, ModuleType, SimpleNamespace
from typing import Any

from ..errors import PyvPythonError, PyvUnsupportedError
from . import outside, values
from .outside import MISSING
from .values import (
    _NO_PAIRS,
    PLAIN,
    Pairs,
    Unkept,
    _blame,
    _freeze,
    _is_own,
    _is_project_file,
    arrange as arrange,
    cant_rewind as cant_rewind,
    duplicate as duplicate,
    explain as explain,
    fields_of as fields_of,
    freeze as freeze,
    is_code as is_code,
    is_made_module,
    is_object as is_object,
    is_project_file as is_project_file,
    is_users_file as is_users_file,
    pair,
    put_back,
    recopy,
    slot_names as slot_names,
    which,
)

State = dict[str, Any]


ENVIRON = "os.environ"
CWD = "os.getcwd()"
# Values Python keeps one copy of, so two names for one say nothing about sharing.
_SHARED = (type(None), bool, int, float, str, bytes, enum.Enum, tuple, frozenset, *PLAIN)
# Values that can't change, so one seen again in the same place freezes to what it did before.
_STEADY = frozenset((type(None), bool, int, float, str, bytes))
_DATA = frozenset((type(None), bool, int, float, str, bytes, list, tuple, set, frozenset, dict, bytearray))
_DATA_KINDS = (
    functools.partial,
    bool,
    int,
    float,
    str,
    bytes,
    enum.Enum,
    list,
    tuple,
    set,
    frozenset,
    dict,
    bytearray,
    array.array,
    collections.deque,
    *PLAIN,
)
_CODE = (type, FunctionType, BuiltinFunctionType, MethodType)


class Snapshot(dict[Any, Any]):
    """The variables of the model's file by name, with the rest of the state beside them."""

    hidden: dict[str, Any]  # copied, and part of what tells two states apart
    refs: dict[str, Any]  # put back as the same object: code, constants, what can't be copied
    hidden_key: tuple[Any, ...]
    extra: dict[str, Any]  # the hidden values worth showing: those that changed during the run
    # What tells the file's variables apart, when it was worked out as the state was copied.
    named_key: tuple[Any, ...] | None = None
    # What puts the state back into the very lists, dicts and objects it was copied from.
    pairs: Pairs = _NO_PAIRS
    # The name of the module the state is of.
    owner: str | None = None
    # Whether it came from another process, and has yet to be compared with what was sent.
    arrived: bool = False

    def __reduce__(self) -> tuple[Any, ...]:
        # For another process. What is kept as the same object stays behind, by name: the
        # process that gets the state has objects of its own to put there. So do the things the
        # state was copied from that were there before the processes parted: each is sent as
        # its place among them, and the other process puts its own there.
        pairs = self.pairs
        tracker = _tracker_named(self.owner)
        lives = [item() if type(item) is weakref.ref else item for item in pairs.lives]
        anchors = [-1 if live is None or tracker is None else tracker.place_of(live) for live in lives]
        pins = [-1 if tracker is None else tracker.place_of(item) for item in pairs.pins]
        by_id = {id(copy): copy for copy in pairs.copies}
        orders = [[by_id[key], items, size] for key, (items, size) in (pairs.orders or {}).items() if key in by_id]
        sent = (dict(self), self.hidden, self.hidden_key, tuple(self.refs), self.owner)
        return (_rebuild, (*sent, list(pairs.copies), anchors, list(pairs.pins), pins, orders, self.named_key))

    def __deepcopy__(self, memo: dict[Any, Any]) -> "Snapshot":
        pairs = self.pairs
        by_id = {id(copy): copy for copy in pairs.copies}
        orders = [[by_id[key], items, size] for key, (items, size) in (pairs.orders or {}).items() if key in by_id]
        seed = {id(item): item for item in (*pairs.holders, *pairs.pins)}
        named, hidden, copies, orders = recopy((dict(self), self.hidden, list(pairs.copies), orders), seed)
        made = Snapshot(named)
        made.hidden, made.refs, made.hidden_key = hidden, self.refs, self.hidden_key
        made.named_key, made.owner = self.named_key, self.owner
        if pairs is not _NO_PAIRS:
            made.pairs = Pairs(pairs.lives, copies, pairs.holders, pairs.pins, {id(group): (items, size) for group, items, size in orders} or None, pairs.known)
        return made


def _tracker_named(owner: str | None) -> "Tracker | None":
    module = sys.modules.get(owner) if owner else None
    return None if module is None else _TRACKERS.get(module)


def _rebuild(
    named: dict[Any, Any],
    hidden: dict[Any, Any],
    hidden_key: tuple[Any, ...],
    refs: tuple[str, ...],
    owner: str | None = None,
    copies: list[Any] | None = None,
    anchors: list[Any] | None = None,
    pins: list[Any] | None = None,
    pin_anchors: list[Any] | None = None,
    orders: list[Any] | None = None,
    named_key: tuple[Any, ...] | None = None,
) -> Snapshot:
    tracker = _tracker_named(owner)
    based = tracker.based if tracker is not None else (lambda place: None)
    copies, anchors, pins, pin_anchors, orders = copies or [], anchors or [], pins or [], pin_anchors or [], orders or []
    if any(place >= 0 for place in pin_anchors):
        # A sentinel, or a thing a constant holds, is this process's own one.
        seed = {id(item): based(place) for item, place in zip(pins, pin_anchors) if based(place) is not None}
        named, hidden, copies, orders = recopy((named, hidden, copies, orders), seed)
        pins = [seed.get(id(item), item) for item in pins]
    made = Snapshot(named)
    made.hidden, made.hidden_key, made.refs, made.owner = hidden, hidden_key, dict.fromkeys(refs), owner
    made.named_key, made.arrived = named_key, True
    if copies or pins:
        lives = [based(place) for place in anchors]
        sizes = {id(group): (items, size) for group, items, size in orders or ()}
        made.pairs = Pairs(lives, copies, (), pins, sizes or None)
    return made


def shown(state: dict[Any, Any]) -> dict[str, Any]:
    """A state as it is printed: its variables, then any other state that changed in the run."""
    return {**state, **getattr(state, "extra", {})}


_UNSEEN = object()


def _held(value: Any) -> list[Any]:
    """The things a constant holds that a program could tell from others that hold the same."""
    found = values.parts(value, [], set())
    if found or type(value) in values._ATOMIC or isinstance(value, (*values.PLAIN, int, str, bytes, float, tuple, frozenset)):
        return found
    return [value]


class Mortal(Exception):
    """What the model makes turned out to be watched, by a weak reference say, after states had been
    kept that hold their things as if nobody could tell when one goes. The search is made again."""


class ConstantChanged(PyvPythonError):
    """A call changed what a name in capitals holds. `label` is the name, and `how` says what in it changed."""

    def __init__(self, label: str, call: str | None = None, how: str = "") -> None:
        by = (f"changed during the run: {call} changed it" if call else "changed during the run") + how
        super().__init__(
            f"{label} {by}. A name in capitals is a constant, which pyv doesn't copy or put "
            "back: give it a lowercase name to make it state, or for one of a library's, say so at the "
            "top of the model's file with pyv.state(...)"
        )
        self.label, self.how = label, how


def _how(label: str, was: Any, now: Any) -> str:
    """What changed inside a constant, given its frozen form before and after."""
    from ..search.differences import _from_to, _where

    path, before, after = _where(was, now, [label])
    return f" ({_from_to(path, before, after)})"


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


_REBOUND: dict[tuple[Any, ...], frozenset[str]] = {}


def rebound_in(tree: ast.AST) -> set[str]:
    """The names some code in a file sets from inside a function: with `global NAME`, or as an
    attribute (`settings.DEBUG = True`). One in capitals is no constant."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            found.update(node.names)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            found.add(node.attr)
    return found


def _rebound(modules: list[ModuleType]) -> set[str]:
    found: set[str] = set()
    for module in modules:
        name = getattr(module, "__file__", None)
        if not name or not _is_project_file(name):
            continue
        try:
            status = os.stat(name)
            key = (name, status.st_size, status.st_mtime_ns)
            if key not in _REBOUND:
                with open(name, encoding="utf-8", errors="replace") as file:
                    _REBOUND[key] = frozenset(rebound_in(ast.parse(file.read())))
            found |= _REBOUND[key]
        except (OSError, SyntaxError, ValueError):
            continue
    return found


class _Chance:
    """Where the run is in the numbers that `random`, `uuid4`, `secrets` and `os.urandom` give.
    The numbers are fixed, so a call made again gives what it gave; a call that draws some
    moves the run on, so the next call is given others. `check.Steady` deals them."""

    def __init__(self) -> None:
        self.base = 0  # where the run was when the call began
        self.drawn = False  # whether the call has drawn any
        self.dirty = False  # whether any were drawn since the numbers were last set
        self.slow = False  # whether a file holds `random.random` itself, which can't be watched
        self.probe: Any = None

    def position(self) -> int:
        if self.slow and not self.drawn and self.probe is not None and self.probe():
            self.drawn = self.dirty = True
        return self.base + self.drawn

    def put(self, position: int) -> None:
        self.base, self.drawn = position, False


chance = _Chance()
CHANCE = "random numbers drawn"


class _Moment:
    """What the clock said when the call began, in seconds from where every run starts. A wait with
    a time limit that runs out moves the clock on, for the rest of the call. The next call begins
    where this one did, unless the state kept a time from after the wait: then the moment goes with
    the state, and is part of what tells it apart."""

    def __init__(self) -> None:
        self.base = 0.0

    def put(self, moment: float) -> None:
        self.base = moment
        if outside.steady is not None:
            outside.steady.now = moment


moment = _Moment()
CLOCK = "the clock"


def carry(state: "Snapshot", now: float) -> None:
    """Has a state go on from this moment. It is written as `Tracker.capture` writes it."""
    moment.put(now)
    state.hidden[CLOCK] = now
    state.hidden_key = ("tuple", (*[item for item in state.hidden_key[1] if item[1][0] != ("label", CLOCK)], _clock_item(now)))


def _clock_item(now: float) -> tuple[Any, ...]:
    return ("tuple", (("label", CLOCK), ("float", now)))


_DICE = ("random", "getrandbits", "seed", "setstate")


class _Setting:
    """Something Python keeps for the whole program that a call can change: it is put back
    before every call, and is part of a state when it isn't what it was at the start."""

    def __init__(self, label: str, words: tuple[str, ...], read: Any, write: Any, key: Any = None) -> None:
        self.label, self.words, self.read, self.write = label, frozenset(words), read, write
        self.key = key or freeze
        self.base = read()


def _read_decimal() -> tuple[Any, ...]:
    context = decimal.getcontext()
    traps = tuple(sorted(signal.__name__ for signal, on in context.traps.items() if on))
    return (context.prec, context.rounding, context.Emin, context.Emax, context.capitals, context.clamp, traps)


def _write_decimal(value: tuple[Any, ...]) -> None:
    context = decimal.getcontext()
    context.prec, context.rounding, context.Emin, context.Emax, context.capitals, context.clamp = value[:6]
    for signal in list(context.traps):
        context.traps[signal] = signal.__name__ in value[6]


def _write_argv(value: tuple[Any, ...]) -> None:
    sys.argv[:] = value


def _read_filters() -> tuple[Any, ...]:
    import warnings

    return tuple(warnings.filters)


def _write_filters(value: tuple[Any, ...]) -> None:
    import warnings

    filters: Any = warnings.filters  # a list, which its type stub calls a Sequence
    filters[:] = value
    for name in ("_filters_mutated", "_filters_mutated_lock_held"):
        if hasattr(warnings, name):
            try:
                getattr(warnings, name)()
            except Exception:
                pass
            break


def _loggers() -> list[Any]:
    import logging

    found = [item for _, item in sorted(logging.root.manager.loggerDict.items()) if isinstance(item, logging.Logger)]
    return [logging.root, *found]


def _read_logging() -> tuple[Any, ...]:
    import logging

    held = tuple((item.name, item.level, item.disabled, item.propagate, tuple(item.handlers)) for item in _loggers())
    return (logging.root.manager.disable, held)


def _write_logging(value: tuple[Any, ...]) -> None:
    import logging

    logging.root.manager.disable = value[0]
    saved = {name: rest for name, *rest in value[1]}
    for item in _loggers():
        level, disabled, propagate, handlers = saved.get(item.name, (0, False, True, ()))
        if item.level != level:
            item.setLevel(level)
        item.disabled, item.propagate = disabled, propagate
        if tuple(item.handlers) != handlers:
            item.handlers[:] = handlers
    manager: Any = logging.root.manager
    manager._clear_cache()


def _key_logging(value: tuple[Any, ...]) -> tuple[Any, ...]:
    held = tuple((name, level, disabled, propagate, tuple(type(handler).__qualname__ for handler in handlers)) for name, level, disabled, propagate, handlers in value[1])
    return ("logging", value[0], held)


def _read_locale() -> str:
    import locale

    return locale.setlocale(locale.LC_ALL)


def _write_locale(value: str) -> None:
    import locale

    locale.setlocale(locale.LC_ALL, value)


def _settings() -> list[tuple[str, tuple[str, ...], Any, Any, Any]]:
    return [
        ("decimal.getcontext()", ("decimal", "getcontext", "setcontext", "localcontext", "Context", "prec", "rounding"), _read_decimal, _write_decimal, None),
        ("sys.getrecursionlimit()", ("setrecursionlimit",), sys.getrecursionlimit, sys.setrecursionlimit, None),
        ("sys.argv", ("argv",), lambda: tuple(sys.argv), _write_argv, None),
        ("warnings.filters", ("warnings", "filterwarnings", "simplefilter", "resetwarnings"), _read_filters, _write_filters, lambda value: ("filters", repr(value))),
        ("the logging settings", ("logging", "getLogger", "setLevel", "addHandler", "removeHandler", "basicConfig"), _read_logging, _write_logging, _key_logging),
        ("locale.setlocale()", ("setlocale",), _read_locale, _write_locale, None),
    ]


def _words(code: Any, found: set[str]) -> None:
    """The names a function's code uses, and those of the functions written inside it."""
    found.update(code.co_names)
    for item in code.co_consts:
        if hasattr(item, "co_names"):
            _words(item, found)


_MORTAL_WORDS = frozenset(("weakref", "WeakSet", "WeakValueDictionary", "WeakKeyDictionary", "WeakMethod", "finalize"))


class _Cell:
    """One place outside the file's own variables where a value is kept."""

    __slots__ = ("kind", "owner", "key", "base", "constant", "first", "root")

    def __init__(self, kind: str, owner: Any, key: Any) -> None:
        self.kind, self.owner, self.key = kind, owner, key
        # What it held when pyv first looked. A state says which function or class a name holds
        # only when it isn't this one, and says nothing about an attribute of a module that
        # isn't the user's unless it holds something else.
        self.base: Any = MISSING
        self.constant = kind in ("global", "class") and key.isupper()
        # For a constant: what it held when it was found.
        self.first: Any = _UNSEEN
        # For a place in a class or a function: the variable that one is reached from.
        self.root: str | None = None

    def get(self) -> Any:
        kind = self.kind
        if kind == "object":
            return self.owner
        if kind == "closure":
            try:
                return self.owner.cell_contents
            except ValueError:
                return MISSING
        if kind == "default":
            return self.owner.__defaults__[self.key]
        if kind == "kwdefault":
            return (self.owner.__kwdefaults__ or {}).get(self.key, MISSING)
        if kind == "environ":
            return self.owner.environ()[0]
        if kind == "item":
            return self.owner.get(self.key, MISSING)
        if kind == "contextvar":
            try:
                return self.owner.get()
            except LookupError:
                return MISSING
        if kind == "local":
            return self.owner.__dict__
        if kind == "cwd":
            return outside.cwd()
        if kind == "made":
            module = sys.modules.get(self.owner)
            return MISSING if module is None else vars(module).get(self.key, MISSING)
        return vars(self.owner).get(self.key, MISSING)

    def put(self, value: Any) -> None:
        if self.kind == "object":
            # Code elsewhere holds this very object, so its contents are replaced, not the object.
            if isinstance(self.owner, list):
                self.owner[:] = value
            elif isinstance(self.owner, (dict, set)):
                self.owner.clear()
                self.owner.update(value)
            else:
                vars(self.owner).clear()
                vars(self.owner).update(vars(value))
        elif self.kind == "closure":
            self.owner.cell_contents = value
        elif self.kind == "default":
            defaults = list(self.owner.__defaults__)
            defaults[self.key] = value
            self.owner.__defaults__ = tuple(defaults)
        elif self.kind == "kwdefault":
            self.owner.__kwdefaults__[self.key] = value
        elif self.kind == "environ":
            for name in [name for name in os.environ if name not in value]:
                del os.environ[name]
            for name, text in value.items():
                if os.environ.get(name) != text:
                    os.environ[name] = text
        elif self.kind == "item":
            self.owner[self.key] = value
        elif self.kind == "contextvar":
            self.owner.set(value)
        elif self.kind == "local":
            held = self.owner.__dict__
            held.clear()
            held.update(value)
        elif self.kind == "cwd":
            if outside.cwd() != value:
                outside.go(value)
        elif self.kind == "outside":
            outside.put_back(self.owner, self.key, value)
        elif self.kind == "made":
            if self.owner in sys.modules:
                vars(sys.modules[self.owner])[self.key] = value
        else:
            setattr(self.owner, self.key, value)

    def drop(self) -> None:
        """Puts the place back to holding nothing, or for a place that isn't the user's, to
        what it held when pyv first looked."""
        kind = self.kind
        if kind == "contextvar":
            raise PyvUnsupportedError(
                f"pyv can't put the ContextVar {self.owner.name} back to having no value, which is how "
                "it started. Give it a default, or set it at the top of the file"
            )
        try:
            if kind == "closure":
                del self.owner.cell_contents
            elif kind == "item":
                self.owner.pop(self.key, None)
            elif kind == "local":
                self.owner.__dict__.clear()
            elif kind == "cwd":
                if outside.start is not None and outside.cwd() != outside.start:
                    outside.go(outside.start)
            elif kind == "outside":
                outside.put_back(self.owner, self.key, self.base)
            elif kind == "made":
                if self.owner in sys.modules:
                    vars(sys.modules[self.owner]).pop(self.key, None)
            elif kind not in ("default", "kwdefault", "object", "environ"):
                delattr(self.owner, self.key)
        except (AttributeError, ValueError):
            pass


class Tracker:
    """Finds, copies and puts back the state a model keeps outside its file's variables."""

    def __init__(self, module: ModuleType, names: tuple[str, ...]) -> None:
        self.module, self.names = module, set(names)
        # The modules the program made as it ran and put in `sys.modules`, by their names there.
        self.made: dict[str, ModuleType] = {}
        self.loaded = len(sys.modules)
        # The modules loaded when the run began. One of the user's files that turns up later
        # was imported by a call, and is followed like a module the program made.
        self.known = set(sys.modules)
        self.known_ids = {id(found): found for found in list(sys.modules.values())}
        self.modules = self.reach()
        self.rebound = _rebound(self.modules)
        # The things that were there before the search began, in an order that is the same in
        # every process that shares the search, and each one's place by id.
        self.base: list[Any] = []
        self.base_index: dict[int, int] = {}
        self.open = True
        # The states the model can start in, and whether pyv holds none of their things (`let_go`).
        self.firsts: list[Snapshot] = []
        self.is_loose = False
        self.named_key: tuple[Any, ...] = ()
        # The constants that hold something that could be changed, with what each held at the start.
        self.soft: list[tuple[str, _Cell, Any]] = []
        self.plain: list[tuple[str, Any, Any]] = []
        self.settings: list[_Setting] = []
        self.special: set[str] = {CHANCE, CLOCK}
        # What to call when a state is put back, to empty a cache that follows from the state.
        self.caches: list[Any] = []
        self.words: set[str] = set()
        self.owned = {found.__name__ for found in self.modules}
        self.labels: dict[tuple[Any, ...], str] = {}
        # The places in each class or function, by the way it is reached.
        self.kept_in: dict[tuple[Any, ...], list[_Cell]] = {}
        self.cells: dict[str, _Cell] = {CWD: _Cell("cwd", None, "")}
        self.live: set[str] = set()
        self.aliases: set[str] = set()
        self.shape: tuple[Any, ...] | None = None
        self.found: dict[str, _Cell] = {}
        # The places found, with what reads each, and what each was last seen to hold.
        self.rows: list[tuple[str, _Cell, Any]] = []
        self.seen: dict[str, tuple[Any, ...] | None] = {}
        # The function or class each place held when last looked at, if it held one.
        self.codes: dict[str, Any] = {}
        # The places whose value was part of the state at some time, and the things the last look
        # through the state met, by id, each with the order it was met in.
        self.kept: set[str] = set()
        self.met: dict[int, int] = {}
        # The attributes of modules that aren't the user's that a call has set.
        self.outer: dict[str, _Cell] = {}
        self.holders: list[Any] = []
        self.constants = {}
        self.is_settled = False
        self.depth = 0
        # Whether the state has a set whose order may follow the hash seed or where things are in memory.
        self.order_matters = False
        # The environment variables are state too. They rarely change, so what was last seen is
        # kept and looked at again only when they differ from it.
        self.environ_first: dict[Any, Any] | None = None
        self.environ_raw: dict[Any, Any] | None = None
        self.environ_value: dict[str, str] = {}
        self.environ_frozen: Any = None
        # What `os.environ` keeps the variables in, as the system writes them.
        self.environ_live: Any = getattr(os.environ, "_data", None)
        if isinstance(self.environ_live, dict):
            self.environ_first = self.environ_raw = dict(self.environ_live)
            self.environ_value = dict(os.environ)
            self.cells[ENVIRON] = _Cell("environ", self, None)
        # What the model's file declared with `state(...)` and `bind(...)` while it was loading.
        self.declared = [item for item in _DECLARED if item[0] != "environment"]
        self.environments = [(owner, label) for kind, owner, _, label in _DECLARED if kind == "environment"]
        self.declared_ids = {id(owner) for kind, owner, _, _ in self.declared if kind == "object"}
        _DECLARED.clear()
        places = self.scan()
        for label, cell in places.items():
            if self.is_constant(cell) and cell.get() is not MISSING and not is_code(cell.get()):
                for number, item in enumerate(_held(cell.get())):
                    values.tell_apart(item, f"{label} {number}")
        for label, cell in places.items():
            if self.is_constant(cell):
                value = cell.get()
                frozen = self.frozen(value)
                if frozen is not MISSING:
                    self.constants[label] = frozen
                    held = _held(value)
                    if held:
                        # The state has the very things a constant holds, so `x is DEFAULT` goes
                        # on being true, and a call that changes one of them is caught.
                        self.soft.append((label, cell, frozen))
                        for item in held:
                            values.pin(item)
                            self.anchor(item)
                elif type(value) is SimpleNamespace:
                    # Not state of its own accord, though a variable that holds it is.
                    try:
                        frozen = _freeze(value, {})
                    except (PyvUnsupportedError, RecursionError):
                        continue
                    self.plain.append((label, value, frozen))
                    values.pin(value)
                    self.anchor(value)
        self.aliases.add(CHANCE)
        self.is_settled = True

    def anchor(self, value: Any) -> None:
        if id(value) not in self.base_index:
            self.base_index[id(value)] = len(self.base)
            self.base.append(value)

    def place_of(self, value: Any) -> int:
        """Where a thing is among those that were there before the search began, or -1."""
        place = self.base_index.get(id(value), -1)
        return place if place >= 0 and self.based(place) is value else -1

    def based(self, place: int) -> Any:
        if not 0 <= place < len(self.base):
            return None
        found = self.base[place]
        return found() if type(found) is weakref.ref else found

    def anchor_pairs(self, pairs: Pairs) -> None:
        for item in (*pairs.lives, *pairs.pins):
            item = item() if type(item) is weakref.ref else item
            if item is not None:
                self.anchor(item)

    def reach(self) -> list[ModuleType]:
        """The model's file, the project's own files that it imports, directly or not, and the
        modules the program made as it ran and put in `sys.modules`."""
        self.made = {
            name: module
            for name, module in list(sys.modules.items())
            if is_made_module(name, module) or (name not in self.known and self.is_late(name, module))
        }
        found: list[ModuleType] = []
        waiting = [*self.made.values(), self.module]
        while waiting:
            module = waiting.pop()
            if any(module is known for known in found):
                continue
            found.append(module)
            for value in list(vars(module).values()):
                other = value if isinstance(value, ModuleType) else sys.modules.get(getattr(value, "__module__", None) or "")
                if (
                    isinstance(other, ModuleType)
                    and other.__name__.partition(".")[0] != "pyv"
                    and _is_project_file(getattr(other, "__file__", None))
                ):
                    waiting.append(other)
        return found

    def is_late(self, name: str, module: Any) -> bool:
        """Whether a module is one of the user's files that a call imported. A new name for a
        module that was there is not: importing `multiprocessing` makes `__mp_main__` one for
        the program that is running, whose classes are none of the model's."""
        if not isinstance(module, ModuleType) or name.partition(".")[0] == "pyv" or module is self.module:
            return False
        if id(module) in self.known_ids:
            return False
        return _is_project_file(getattr(module, "__file__", None))

    def environ(self) -> tuple[dict[str, str], Any]:
        """The environment variables, and their frozen form once they differ from the start."""
        raw = self.environ_live
        if raw != self.environ_raw:
            self.environ_raw, self.environ_value = dict(raw), dict(os.environ)
            self.environ_frozen = None if raw == self.environ_first else freeze(self.environ_value)
        return self.environ_value, self.environ_frozen

    def is_constant(self, cell: _Cell) -> bool:
        return cell.constant

    def is_data(self, value: Any) -> bool:
        kind = type(value)
        if kind in _DATA:
            return True
        if self.declared and any(value is owner for how, owner, _, _ in self.declared if how == "object"):
            return True
        if isinstance(value, _DATA_KINDS):
            return True
        if kind is MethodType:
            # A method of an object: the object is data, and comes with it.
            return not isinstance(value.__self__, (type, ModuleType)) and self.is_data(value.__self__)
        if kind is object:
            return True
        return (kind.__module__ in self.owned or _is_own(kind)) and not is_code(value)

    def ref_key(self, value: Any) -> tuple[Any, ...]:
        """What tells a value that is put back as the same object from another in its place."""
        if isinstance(value, (type, FunctionType)):
            return ("ref", which(value))
        if isinstance(value, _CODE):
            try:
                return ("ref", freeze(value))
            except (PyvUnsupportedError, RecursionError):
                pass
        if isinstance(value, ModuleType):
            return ("ref", "module", value.__name__)
        if values.running is not None:
            # With tasks the steps to a state are made afresh, not put back, and this is made
            # anew with them: what it holds tells it, as far as that can be read.
            return ("ref", type(value).__qualname__, values.running.loosely(value, {}))
        return ("ref", type(value).__qualname__, id(value))

    def frozen(self, value: Any, seen: dict[int, int] | None = None) -> Any:
        """The hashable form of a value, or MISSING for one that can't be copied and compared.
        `seen` is what the rest of the state was found to hold so far."""
        if value is MISSING or not self.is_data(value):
            return MISSING
        try:
            return _freeze(value, {} if seen is None else seen)
        except (PyvUnsupportedError, RecursionError):
            return MISSING

    def unkept(self, label: str, value: Any) -> Exception:
        """The error for something that was state and can't be kept any more."""
        try:
            _freeze(value, {})
        except Unkept as error:
            return values.explain(label, value, error, lambda item: _freeze(item, {}))
        except (PyvUnsupportedError, RecursionError) as error:
            return error
        return PyvUnsupportedError(f"pyv can't keep {label} in a model's state")

    def scan(self) -> dict[str, _Cell]:
        """Every place, as things stand, where the model's code keeps a value.

        Looking through every file, class and function is slow, so the last answer is used
        again for as long as none of them has gained or lost a name."""
        if self.outline(self.holders) == self.shape:
            return self.found
        if len(sys.modules) != self.loaded or any(sys.modules.get(name) is not module for name, module in self.made.items()):
            # A module was loaded or made, or one the program made was taken away.
            self.loaded = len(sys.modules)
            self.modules = self.reach()
            self.owned = {found.__name__ for found in self.modules}
            self.rebound = _rebound(self.modules)
            if outside.depth:
                outside.hook()
        found: dict[str, _Cell] = {}
        words: set[str] = set()
        caches: list[Any] = []
        is_slow = False
        holders: list[Any] = list(self.modules)
        # Each function to look through, with the way it was reached from a module's variables.
        functions: list[tuple[Any, tuple[Any, ...]]] = []
        visited: set[int] = set()
        placed: set[tuple[Any, ...]] = set()
        # What the variable a class or function is reached from is known as.
        roots: dict[str, str] = {}

        def add(label: str, kind: str, owner: Any, key: Any = None, path: tuple[Any, ...] | None = None) -> None:
            """`path` is how a class or function that holds the place was reached. A place is
            known by it, not by the object: a call may make the function or class afresh, and
            what the new one holds is the same place as what the old one held."""
            where = (kind, owner if isinstance(owner, str) else id(owner), key)
            if where in placed:
                return
            placed.add(where)
            identity = where if path is None else (kind, path, key)
            if identity in self.labels and path is not None:
                known = self.cells[self.labels[identity]]
                if known.owner is not owner:
                    known.owner, known.first = owner, _UNSEEN
            if identity not in self.labels:
                taken, number = set(self.labels.values()), 2
                unique = label
                while unique in taken:
                    unique, number = f"{label} #{number}", number + 1
                self.labels[identity] = unique
                cell = self.cells[unique] = _Cell(kind, owner, key)
                if path is not None and kind != "closure":
                    self.kept_in.setdefault(path, []).append(cell)
                cell.constant = cell.constant and key not in self.rebound and id(cell.get()) not in self.declared_ids
                # What was there before the run is where every state starts from. What turns up
                # later was not there: a state that has it differs from one that doesn't.
                cell.base = cell.get() if not self.is_settled else MISSING
            cell = found[self.labels[identity]] = self.cells[self.labels[identity]]
            if path is None:
                roots[label] = self.labels[identity]
            else:
                while isinstance(path[0], tuple):
                    path = path[0]
                cell.root = roots.get(path[1])

        def arrive(owner: Any, path: tuple[Any, ...]) -> None:
            """Notes which class or function is the one reached this way now, for the places
            in it that hold nothing at the moment as well."""
            holders.append(owner)
            for cell in self.kept_in.get(path, ()):
                if cell.owner is not owner:
                    cell.owner, cell.first = owner, _UNSEEN

        def held(label: str, value: Any) -> None:
            """A value that keeps what it holds somewhere of its own, apart from the object."""
            if isinstance(value, contextvars.ContextVar):
                add(f"{label}.get()", "contextvar", value)
            elif isinstance(value, threading.local):
                add(f"{label} in this thread", "local", value)

        for name in self.made:
            add(f"sys.modules[{name!r}]", "item", sys.modules, name)
        for module in self.modules:
            prefix = "" if module is self.module else f"{module.__name__}."
            # A module the program made is known by its name in `sys.modules`: a call may make it
            # afresh, and the new one's variables are the same places as the old one's.
            made = next((name for name, found_made in self.made.items() if found_made is module), None)
            words.update(vars(module))
            for name, value in list(vars(module).items()):
                if _is_dunder(name) or (module is self.module and name in self.names):
                    continue
                if made is None:
                    add(prefix + name, "global", module, name)
                else:
                    add(f"{made}.{name}", "made", made, name)
                    roots[prefix + name] = roots[f"{made}.{name}"]
                held(prefix + name, value)
                way = ("variable", prefix + name)
                if type(value) is object:
                    values.name_sentinel(value, prefix + name)
                    self.anchor(value)
                elif getattr(value, "__self__", None) is random._inst and getattr(value, "__name__", "") in _DICE:
                    is_slow = True
                if isinstance(value, FunctionType):
                    functions.append((value, way))
                elif isinstance(value, type) and value.__module__ in self.owned:
                    classes: list[tuple[type, tuple[Any, ...]]] = [(value, way)]
                    while classes:
                        owner, way = classes.pop()
                        if id(owner) in visited:
                            continue
                        visited.add(id(owner))
                        if "__del__" in vars(owner):
                            values._guard_finalizers(owner)
                        if issubclass(owner, enum.Enum):
                            # A member is the same object in every state; what its value holds can change.
                            for member in list(owner.__members__.values()):
                                inner = member._value_
                                if isinstance(inner, (list, dict, set, bytearray)) or (is_object(inner) and self.is_data(inner)):
                                    add(f"{owner.__qualname__}.{member.name}.value", "object", inner)
                            continue
                        arrive(owner, way)
                        for attribute, item in list(vars(owner).items()):
                            if _is_dunder(attribute) or attribute.startswith("_abc_"):
                                continue
                            if isinstance(item, (staticmethod, classmethod)):
                                functions.append((item.__func__, (way, attribute)))
                            elif isinstance(item, property):
                                parts = enumerate((item.fget, item.fset, item.fdel))
                                functions.extend((part, (way, attribute, index)) for index, part in parts if part)
                            elif isinstance(item, functools.singledispatchmethod):
                                functions.append((item.dispatcher, (way, attribute)))
                            elif isinstance(item, type):
                                add(f"{owner.__qualname__}.{attribute}", "class", owner, attribute, way)
                                if item.__module__ in self.owned:
                                    # A class written inside another keeps its own values too.
                                    classes.append((item, (way, attribute)))
                            elif isinstance(item, FunctionType) or not hasattr(type(item), "__get__") or self.is_data(item):
                                add(f"{owner.__qualname__}.{attribute}", "class", owner, attribute, way)
                                held(f"{owner.__qualname__}.{attribute}", item)
                                if type(item) is object:
                                    values.name_sentinel(item, f"{prefix}{owner.__qualname__}.{attribute}")
                                    self.anchor(item)
                                if isinstance(item, FunctionType):
                                    functions.append((item, (way, attribute)))

        while functions:
            function, way = functions.pop()
            if not isinstance(function, FunctionType) or id(function) in visited:
                continue
            visited.add(id(function))
            functions.append((getattr(function, "__wrapped__", None), (way, "wrapped")))
            code = function.__code__
            called = function.__qualname__.replace(".<locals>", "")
            mine = _is_project_file(code.co_filename)
            if not mine and hasattr(function, "registry") and hasattr(function, "_clear_cache"):
                # A `functools.singledispatch` function keeps what was registered in a dict of
                # its own, and what it worked out from that in a cache.
                register = getattr(function, "register", None)
                inner = dict(zip(register.__code__.co_freevars, register.__closure__ or ())) if isinstance(register, FunctionType) else {}
                try:
                    registry = inner["registry"].cell_contents
                except (KeyError, ValueError):
                    registry = None
                if isinstance(registry, dict):
                    add(f"{called}.registry", "object", registry)
                    caches.append(vars(function)["_clear_cache"])
            for name, cell in zip(code.co_freevars, function.__closure__ or ()):
                try:
                    functions.append((cell.cell_contents, (way, "closure", name)))
                except ValueError:
                    pass
                if mine:
                    add(f"{name} in {called}", "closure", cell, None, (way, name))
            if not mine:
                continue
            _words(code, words)
            arrive(function, way)
            for attribute in list(vars(function)):
                if not attribute.startswith("__"):
                    add(f"{called}.{attribute}", "attr", function, attribute, way)
            defaults = function.__defaults__ or ()
            parameters = code.co_varnames[: code.co_argcount][code.co_argcount - len(defaults) :]
            for index, (name, value) in enumerate(zip(parameters, defaults)):
                if isinstance(value, (list, dict, set)) or type(value).__module__ in self.owned:
                    add(f"{name} default of {called}", "default", function, index, way)
            for name, value in list((function.__kwdefaults__ or {}).items()):
                if isinstance(value, (list, dict, set)) or type(value).__module__ in self.owned:
                    add(f"{name} default of {called}", "kwdefault", function, name, way)
        for kind, owner, key, label in self.declared:
            add(label, kind, owner, key)
        for module, name, base in list(outside.touched.values()):
            identity = ("outside", id(module), name)
            if _is_project_file(getattr(module, "__file__", None)):
                continue  # one of the user's own files, whose variables are followed where they are
            if identity not in self.labels and not any(module is known for known in self.modules):
                label = f"{module.__name__}.{name}"
                while label in self.cells:
                    label += " (set from outside)"
                self.labels[identity] = label
                place = self.cells[label] = self.outer[label] = _Cell("outside", module, name)
                place.base = base
        self.found, self.holders = found, holders
        self.caches, self.words = caches, words
        chance.slow = chance.slow or is_slow
        if words & _MORTAL_WORDS:
            values.mortal = True
        for label, used, read, write, key in _settings():
            if label not in self.special and words & set(used):
                try:
                    self.settings.append(_Setting(label, used, read, write, key))
                except Exception:
                    continue
                self.special.add(label)
        # In the order of their names, so that what tells a state apart is put together the
        # same way in every process that shares a search.
        self.rows = [
            (
                label,
                cell,
                functools.partial(vars(cell.owner).get, cell.key, MISSING) if cell.kind in ("global", "class", "attr") else cell.get,
            )
            # A module the program made is put back before the variables in it.
            for label, cell in sorted(found.items(), key=lambda item: (item[1].kind != "item", item[0]))
        ]
        self.shape = self.outline(holders)
        return found

    def outline(self, holders: list[Any]) -> tuple[Any, ...]:
        """What changes when a place that keeps a value may have come or gone."""
        made = [id(sys.modules.get(name)) for name in self.made] if self.made else ()
        return (len(sys.modules), len(outside.touched), *made, *[len(vars(holder)) for holder in holders])

    def capture(self, state: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any], tuple[Any, ...]]:
        """The values to copy, the values to keep as they are, and what tells this state apart.
        `state` is the file's own variables: what tells those apart is left in `named_key`."""
        if outside.depth:
            if outside.wrote:
                raise PyvUnsupportedError(outside.wrote)
            outside.new_builtins()
        self.scan()
        copied: dict[str, Any] = {}
        refs: dict[str, Any] = {}
        items = []
        seen = self.seen
        named: set[int] | None = None
        is_stale = False
        # The lists, dicts and objects met so far: one that two places hold is one thing.
        met: dict[int, int] = {}
        if not self.order_matters:
            values.order_matters = False
        if state is not None:
            try:
                self.named_key = tuple([_freeze(value, met) for value in state.values()])
            except RecursionError:
                raise PyvUnsupportedError("pyv can't keep a value nested this deeply in a model's state") from None
            except Unkept as error:
                raise _blame(state, freeze, error) from None
        for label, cell, read in self.rows:
            value = read()
            if value is MISSING:
                if cell.kind in ("global", "class", "attr"):
                    if cell.constant and cell.first is not _UNSEEN:
                        raise ConstantChanged(label)
                    is_stale = True  # a name was taken away, and another may have come in its place
                continue
            known = seen.get(label)
            if known is not None and known[0] is value:
                # The same thing as last time, of a kind that can't have changed since.
                if known[1] is MISSING:
                    refs[label] = value
                else:
                    copied[label] = value
                if known[2] is not None:
                    items.append(known[2])
                continue
            code = value if isinstance(value, (FunctionType, type)) else None
            if code is not self.codes.get(label):
                self.codes[label] = code
                is_stale = True  # what it keeps came or went with it: that is to be found, or let go
            if cell.constant:
                if cell.first is _UNSEEN:
                    cell.first = value
                elif value is not cell.first:
                    raise ConstantChanged(label)
            frozen = MISSING if cell.constant else self.frozen(value, met)
            if frozen is MISSING:
                is_data = not cell.constant and self.is_data(value)
                if is_data and label in self.kept:
                    # It was state until now, and would leave the state without a word.
                    raise self.unkept(label, value)
                refs[label] = value
                # Which function or class a name holds is state once it isn't the one it began with.
                item: Any = None if cell.constant or value is cell.base else ("tuple", (("label", label), self.ref_key(value)))
                # What an object holds can change, and with it whether it can be kept.
                # With tasks, `ref_key` reads what is in it.
                is_read = values.running is not None and item is not None and not isinstance(value, (type, FunctionType))
                seen[label] = None if is_data or is_read else (value, MISSING, item)
                if item is not None:
                    items.append(item)
                continue
            item = ("tuple", (("label", label), frozen))
            seen[label] = (value, frozen, item) if type(value) in _STEADY else None
            if cell.base is value and cell.kind != "outside":
                cell.base = MISSING  # it is data, and copied: only the program is to hold it
            self.kept.add(label)
            copied[label] = value
            items.append(item)
            if not isinstance(value, _SHARED):
                if named is None:
                    named = {id(vars(self.module).get(name)) for name in self.names}
                if id(value) in named:
                    # A second way to reach a variable of the file: kept, but not worth showing.
                    self.aliases.add(label)
        if is_stale:
            self.shape = None
            if self.scan() is not None and self.depth < 3:
                self.depth += 1
                try:
                    return self.capture(state)
                finally:
                    self.depth -= 1
        if self.environ_first is not None:
            refs[ENVIRON], frozen = self.environ()
            if frozen is not None:
                items.append(("tuple", (("label", ENVIRON), frozen)))
        if outside.moved and outside.cwd() != outside.start:
            copied[CWD] = outside.cwd()
            items.append(("tuple", (("label", CWD), ("str", outside.cwd()))))
        for label, cell in sorted(self.outer.items()) if self.outer else ():
            value = cell.get()
            if value is cell.base:
                continue
            frozen = ("deleted",) if value is MISSING else self.frozen(value, met)
            if frozen is MISSING:
                refs[label] = value
                items.append(("tuple", (("label", label), self.ref_key(value))))
            else:
                copied[label] = value
                items.append(("tuple", (("label", label), frozen)))
        for label, cell, was in self.soft:
            now = self.frozen(cell.get())
            if now != was:
                raise ConstantChanged(label, how=_how(label, was, now))
        for label, value, was in self.plain:
            now = _freeze(value, {})
            if now != was:
                raise ConstantChanged(label, how=_how(label, was, now))
        for setting in self.settings:
            value = setting.read()
            if value != setting.base:
                refs[setting.label] = value
                items.append(("tuple", (("label", setting.label), setting.key(value))))
        position = chance.position()
        if position:
            # Kept with the state and put back with it, and not part of what tells two states
            # apart: a state reached at two places in the numbers is gone on from at the first.
            copied[CHANCE] = position
        if moment.base:
            copied[CLOCK] = moment.base
            items.append(_clock_item(moment.base))
        self.live = copied.keys() | refs.keys()
        self.met = met
        if values.order_matters:
            self.order_matters = True
        return copied, refs, ("tuple", tuple(items))

    def release(self, copied: dict[str, Any], refs: dict[str, Any], is_again: bool = False) -> None:
        """Puts everything outside the file's variables back as a snapshot had it."""
        if outside.depth:
            if outside.wrote:
                raise PyvUnsupportedError(outside.wrote)
            outside.new_builtins()
        self.scan()
        hits = 0
        for _ in range(8):
            hits, is_stale = 0, False
            for label, cell, read in self.rows:
                want = refs.get(label, MISSING)
                if want is MISSING:
                    want = copied.get(label, MISSING)
                now = read()
                if want is now:
                    hits += want is not MISSING
                    continue
                if want is MISSING:
                    if cell.root is not None and cell.root not in refs and cell.root not in copied:
                        # The class or function itself was not there: a call made it, or imported
                        # its file. It goes as it is, and is whole when a state that has it is back.
                        continue
                    cell.drop()
                else:
                    hits += 1
                    cell.put(want)
                is_stale = is_stale or isinstance(want, (FunctionType, type)) or isinstance(now, (FunctionType, type))
            if not is_stale:
                break
            # A function or class was put back in place of another. The places it keeps values
            # in come with it, so they are looked for again and put back in their turn.
            self.shape = None
            self.scan()
        others = len(copied) + len(refs) - hits
        if self.environ_first is not None and ENVIRON in refs:
            others -= 1
            if self.environ()[0] is not refs[ENVIRON]:
                self.cells[ENVIRON].put(refs[ENVIRON])
        if outside.moved:
            others -= CWD in copied
            self.cells[CWD].put(copied.get(CWD, outside.start))
        for label, cell in self.outer.items():
            want = copied.get(label, refs.get(label, cell.base))
            others -= want is not cell.base
            if cell.get() is not want:
                cell.put(want)
        for setting in self.settings:
            others -= setting.label in refs
            want = refs.get(setting.label, setting.base)
            if setting.read() != want:
                setting.write(want)
        others -= CHANCE in copied
        chance.put(copied.get(CHANCE, 0))
        others -= CLOCK in copied
        moment.put(copied.get(CLOCK, 0.0))
        for clear in self.caches:
            clear()
        if others > 0:
            # The snapshot holds something that isn't there now, such as a variable that a call
            # deleted, so it wasn't among the places just looked at.
            for kept in (refs, copied):  # a module the program made, then the variables in it
                for label, value in kept.items():
                    if label in self.found or label in self.outer or label in (ENVIRON, CWD) or label in self.special:
                        continue
                    place = self.cells.get(label)
                    if place is None:
                        raise PyvUnsupportedError(
                            f"pyv lost track of {label}, which a call made in another process. Run with --workers 1"
                        )
                    if place.get() is not value:
                        place.put(value)
            self.shape = None
            if not is_again:
                # A file that is back brings its classes, and what they hold is put back in turn.
                return self.release(copied, refs, True)
        self.live = copied.keys() | refs.keys()

    def changed_constants(self) -> list[str]:
        return [label for label, frozen in self.constants.items() if self.frozen(self.cells[label].get()) != frozen]


_TRACKERS: "weakref.WeakKeyDictionary[ModuleType, Tracker]" = weakref.WeakKeyDictionary()
_DECLARED: list[tuple[str, Any, Any, str]] = []


def state(value: Any, name: str | None = None) -> Any:
    """Says that a list, dict, set or object the model's code changes is part of the state,
    when it lives where pyv doesn't look: inside an installed package, say. Call it at the
    top of the model's file. Returns the value."""
    if not isinstance(value, (list, dict, set)) and not hasattr(value, "__dict__"):
        raise PyvUnsupportedError("state(...) takes a list, a dict, a set or an object")
    _DECLARED.append(("object", value, None, name or type(value).__name__))
    return value


def environments_of(module: ModuleType) -> list[tuple[Any, str]]:
    tracker = _TRACKERS.get(module)
    return tracker.environments if tracker else []


def bind(module: ModuleType, **names: Any) -> None:
    """Makes code in another module use a stand-in: `bind(app, redis=fake)` sets `app.redis`.
    Call it at the top of the model's file. The stand-in is put back before every call."""
    for name, value in names.items():
        setattr(module, name, value)
        _DECLARED.append(("global", module, name, f"{module.__name__}.{name}"))


def track(module: ModuleType, names: tuple[str, ...]) -> Tracker:
    """Starts keeping the state a model's code holds outside the named variables."""
    global _LAST
    _TRACKERS[module] = Tracker(module, names)
    _LAST = (None, None)
    return _TRACKERS[module]


# The module asked about last and its tracker, which saves looking it up for every call.
_LAST: tuple[ModuleType | None, Tracker | None] = (None, None)


def tracker_of(module: ModuleType) -> Tracker | None:
    global _LAST
    if module is _LAST[0]:
        return _LAST[1]
    tracker = _TRACKERS.get(module)
    _LAST = (module, tracker)
    return tracker


KEPT_APART = "kept apart"


def kept_apart(value: Any) -> bool:
    """Whether a value keeps what it holds somewhere of its own, where pyv finds it: the value
    isn't copied, and what it holds is state all the same."""
    return isinstance(value, (contextvars.ContextVar, threading.local))


def snapshot(module: ModuleType, names: tuple[str, ...]) -> State:
    held = module.__dict__
    # A variable that `del` took away is in the state as a variable with no value.
    named = {name: held.get(name, MISSING) for name in names}
    tracker = tracker_of(module)
    if tracker is None:
        try:
            copied: dict[str, Any] = duplicate(named)
            return copied
        except Exception as error:
            raise _blame(named, duplicate, error) from None
    copied, refs, key = tracker.capture(named)
    try:
        # One copy of everything, so a value reached from two places is still one value.
        (made, hidden), pairs = pair((named, copied))
    except Exception as error:
        raise _blame({**named, **copied}, duplicate, error) from None
    state = Snapshot(made)
    state.hidden, state.refs, state.hidden_key = hidden, refs, key
    state.named_key, state.owner = tracker.named_key, module.__name__
    if pairs is not _NO_PAIRS:
        if (values.mortal or tracker.open) and pairs.lives:
            # These two only carried the values here. Kept, they would keep alive an object that
            # the program has let go of.
            kept = [at for at, live in enumerate(pairs.lives) if live is not named and live is not copied]
            pairs.lives, pairs.copies = [pairs.lives[at] for at in kept], [pairs.copies[at] for at in kept]
        state.pairs = pairs
        if tracker.open:
            tracker.anchor_pairs(pairs)
        elif values.mortal:
            values.remember(pairs)
    if tracker.open:
        tracker.firsts.append(state)
    elif values.mortal and not tracker.is_loose:
        raise Mortal
    return state


def let_go(module: ModuleType) -> None:
    """Makes the program the only one to hold the things its starting states were copied from, so
    that each goes in the call that drops it, as it does in Python (`values.loosen`)."""
    tracker = tracker_of(module)
    if tracker is None or tracker.is_loose or not tracker.firsts:
        return
    tracker.is_loose = True
    dropped: dict[int, Any] = {}
    places: list[tuple[Pairs, int, int]] = []
    for pairs in [state.pairs for state in tracker.firsts if state.pairs.lives]:
        lives = pairs.lives
        values.remember(pairs)
        for at in [at for at, now in enumerate(pairs.lives) if now is None]:
            dropped[id(lives[at])] = lives[at]
            places.append((pairs, at, id(lives[at])))
    for place, item in enumerate(tracker.base):
        if id(item) in dropped:
            tracker.base_index.pop(id(item), None)
            tracker.base[place] = None
        else:
            tracker.base[place] = values._weaken(item)
    lives = None
    if not dropped:
        return
    # A list that something pyv doesn't look into holds as well, such as a library's own variable,
    # has to stay the same list. The variables are given fresh ones: what is still held is held there.
    restore(module, tracker.firsts[0])
    gc.collect()
    waiting = list(dropped.values())
    alone: list[Any] = [[]]
    dropped = {}
    nobody = sys.getrefcount(alone[0])
    count = -1
    while count != len(waiting):
        count = len(waiting)
        for at in reversed(range(count)):
            if sys.getrefcount(waiting[at]) == nobody:
                del waiting[at]
    values._HELD_OUTSIDE.update({id(item): item for item in waiting})
    for pairs, at, key in places:
        if key in values._HELD_OUTSIDE:
            pairs.lives[at] = values._HELD_OUTSIDE[key]
    for item in waiting:
        tracker.anchor(item)


def held_by_a_function(module: ModuleType, before: State, after: State, call: str) -> None:
    """Stops the run when a call let go of a function made inside another, and with it of something
    whose end the program can see. A function is the same one in every state, so pyv goes on
    holding it and what it took with it. The module must be in the state `after`."""
    if not values.mortal or not isinstance(before, Snapshot) or not isinstance(after, Snapshot):
        return
    kept = {id(item) for item in (*after.pairs.holders, *after.refs.values())}
    dropped = [
        item
        for item in (*before.pairs.holders, *before.refs.values())
        if type(item) is FunctionType and item.__closure__ and id(item) not in kept
    ]
    tracker = tracker_of(module)
    if not dropped or tracker is None:
        return
    lives = (item() if type(item) is weakref.ref else item for item in after.pairs.lives)
    there = {id(item) for item in lives}
    met: dict[int, int] = {}
    values.fingerprint(dropped, met)
    for item in before.pairs.lives:
        item = item() if type(item) is weakref.ref else None
        if item is None or id(item) not in met or id(item) in there:
            continue
        if id(item) in tracker.met or hasattr(type(item), "__del__"):
            raise PyvUnsupportedError(
                f"{call} let go of a function made inside another, which holds a {type(item).__name__} that has "
                "a __del__ or a weak reference to it. pyv keeps every such function, so what happens when the "
                f"{type(item).__name__} goes would not be seen. Keep it in an object in place of the function"
            )


def restore(module: ModuleType, state: State) -> None:
    held = module.__dict__
    tracker = tracker_of(module)
    if tracker is None or not isinstance(state, Snapshot):
        for name, value in duplicate(dict(state)).items():
            if value is MISSING:
                held.pop(name, None)
            else:
                held[name] = value
        return
    is_mortal = values.mortal
    if is_mortal and not tracker.is_loose:
        if not tracker.open:
            raise Mortal
        tracker.open = False
        let_go(module)
    tracker.open = False
    if is_mortal:
        # What goes away while a state is put back was dropped by pyv, not by the program.
        values.quiet = True
    try:
        named, hidden = put_back((dict(state), state.hidden), state.pairs)
        for name, value in named.items():
            if value is MISSING:
                held.pop(name, None)
            else:
                held[name] = value
        tracker.release(hidden, state.refs)
        if values._KEPT:
            values._KEPT.clear()
    finally:
        if is_mortal:
            gc.collect(1)
            values.quiet = False


def freeze_live(module: ModuleType, names: tuple[str, ...]) -> tuple[Any, ...]:
    """What `freeze_state` gives for the state the module is in now, without copying it."""
    held = module.__dict__
    named = {name: held.get(name, MISSING) for name in names}
    tracker = tracker_of(module)
    if tracker is None:
        return freeze_state(named, names)
    key = tracker.capture(named)[2]
    return (*tracker.named_key, key)


def freeze_state(state: State, names: tuple[str, ...]) -> tuple[Any, ...]:
    """What tells one state from another: its variables, then the rest of its state."""
    if isinstance(state, Snapshot) and state.named_key is not None and len(state.named_key) == len(names):
        return (*state.named_key, state.hidden_key)
    met: dict[int, int] = {}
    try:
        key = tuple([_freeze(state[name], met) for name in names])
    except RecursionError:
        raise PyvUnsupportedError("pyv can't keep a value nested this deeply in a model's state") from None
    except Unkept as error:
        raise _blame({name: state[name] for name in names}, freeze, error) from None
    return (*key, state.hidden_key) if isinstance(state, Snapshot) else key
