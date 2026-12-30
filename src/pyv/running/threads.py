"""Runs the threads a call starts in every order worth trying.

Python's own threads are real, so which one runs when is up to the machine, and one run of a
call that starts two of them shows one interleaving out of many. Here the threads still are
real threads, but only one of them runs at a time, and a scheduler decides which. The same call
is made again and again from the same state, each time under a different schedule.

Where a thread can be switched for another. A thread is followed one bytecode at a time, and
before each bytecode that reads or writes something another thread could get at (a global, an
attribute, an item, a call into code pyv can't follow) pyv works out what it is about to touch:
its footprint. Two operations of different threads conflict when they touch the same thing and
one of them writes. A switch is only worth trying before an operation that conflicts with one
some other thread makes, so the places in the code (sites) where that was seen to happen are
the only ones a schedule may switch at. Locks, sleeps and waits are always such places. When a
new site turns out to conflict after schedules that passed it were finished, the search starts
again with it. What pyv can't work out it takes to touch everything.

What an operation works on is told from how the bytecode before it put it on the stack. Another
thread may since have changed what the same expression would give, so the values that were read
from somewhere shared, or that a function returned, are kept until the operation that uses them.

A library's code is never stopped inside of, but for where it takes a lock, waits, or calls the
user's. A step that runs such code is taken to touch anything until it has run, and what the code
was seen to touch then takes the place of that: no other thread runs in between, so the step
finds its place among the others once it is over (`settle`).

Which schedules are run. First every one, leaving out those that only swap two neighbouring
operations that don't conflict (sleep sets): their result is the same. If that takes more than
a budget of executions, the search falls back to a bound on preemptions: how many times a
schedule takes a thread off while it could have carried on. `cover()` says which happened.

`install()` swaps in locks, thread methods and a thread pool that ask the scheduler before
they block. With no scheduler running they do what Python's own do.
"""

import _thread
import abc
import array
import asyncio
import asyncio.constants
import collections
import concurrent.futures
import concurrent.futures.thread
import contextlib
import datetime
import decimal
import dis
import enum
import fractions
import functools
import gc
import io
import itertools
import math
import os
import queue
import selectors
import re
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from types import (
    BuiltinFunctionType,
    CodeType,
    FunctionType,
    GeneratorType,
    GetSetDescriptorType,
    MappingProxyType,
    MemberDescriptorType,
    MethodDescriptorType,
    MethodType,
    MethodWrapperType,
    ModuleType,
    WrapperDescriptorType,
)
from typing import Any

from ..errors import PyvIncompleteError, PyvPythonError, PyvUnsupportedError
from ..memory import outside
from ..memory.state import is_project_file
from . import guard
from .bytecode import (
    _ALIVE,
    _ASKED,
    _BACK,
    _BEGUN,
    _EVERY,
    _FINISH,
    _GATE,
    _HAND,
    _HARMLESS,
    _HEAP_READ,
    _HEAP_WRITE,
    _INTO,
    _LIBRARY,
    _LIBRARY_LIMIT,
    _LIBRARY_TABLES,
    _LOOK,
    _MADE,
    _OWN_FILES,
    _SET,
    _SHUT,
    _SYNC_FILES,
    _TABLES,
    _independent,
    _is_library,
    _is_own,
    _known,
    _library_table,
    _Site,
    _table,
)

# Python's own, kept from before anything is swapped.
_real_lock = _thread.allocate_lock
_real_rlock = threading.RLock
_real_start = threading.Thread.start
_real_join = threading.Thread.join
_real_is_alive = threading.Thread.is_alive
_real_sleep = time.sleep
_real_pool = concurrent.futures.thread.ThreadPoolExecutor
_real_wait = concurrent.futures.wait
_real_as_completed = concurrent.futures.as_completed
_real_select = selectors.DefaultSelector.select
_ident = _thread.get_ident

# The most places one execution may stop to choose a thread, so a thread that spins without
# ever waiting ends the run instead of hanging it.
_STEP_LIMIT = 300_000
# The most executions spent on running a call's threads in every order before the search
# settles for a bound on preemptions, and that bound when nobody names one.
BUDGET = 2000
SWITCHES = 2
# Once a step was run in this many orders, those with at most one switch take turns with the rest: most
# races need no more, and in the order the rest come they can be a long time off.
FEW = 50
# How many waits with a time limit can run out in one execution while something else could
# still have run. Past that, one runs out only when nothing else can happen.
EARLY = 2
_real_monotonic = time.monotonic
_real_lock_kinds = (type(_thread.allocate_lock()), type(_real_rlock()))
# Time that waits with a limit were taken to have waited, in the execution being run.
_skipped = 0.0
# What the executions of one call left out, for `cover`: "library", "early".
_extras: set[str] = set()
# The exceptions a thread may end with, as the action being run is marked.
may_raise: tuple[type, ...] = ()


def _keeper() -> Any:
    """What holds the clock still for the call being made, if a check does. A run with tasks keeps
    a clock of its own, which moves by its timers."""
    held = outside.steady
    return held if getattr(held, "is_waited_on", False) else None


def _clock() -> float:
    """What Python's own queues and conditions read as the time: a wait that ran out its limit
    has to find that the time has passed."""
    held = _keeper()
    return _real_monotonic() + _skipped if held is None else held.now


def _due(limit: Any) -> float:
    """The moment a wait with this time limit runs out, if it begins now."""
    return _clock() + limit if type(limit) is int or type(limit) is float else math.inf


def _pass(due: float) -> None:
    """A wait ran out, so it is the moment it was to, or later, for every thread and for what reads
    the clock. Several that waited at once waited through the same time, and not one after another."""
    global _skipped
    now = _clock()
    if not now < due < math.inf:
        return
    held = _keeper()
    if held is None:
        _skipped += due - now
    else:
        held.now, held.is_asked = due, False


# A wait shorter than this is over at once. It is what a sum comes out wrong by where code works out
# how long is left of a limit that ran out.
_MOMENT = 1e-6


# Said of a call that never ended and asked what time it was.
STILL = (
    "It reads the clock, which moves only where a wait with a time limit runs out, or at a sleep in a step that "
    "has started no thread: a loop that only looks at the time, or sleeps in a thread until some moment, never "
    "gets there. Wait on an event or a condition"
)


def advance(seconds: float) -> None:
    """Lets time pass, in an action: the clock is `seconds` later from here on, in the steps that
    follow as well. The time is then part of the state, so bound how far it goes."""
    if type(seconds) not in (int, float) or not 0 <= seconds < math.inf:
        raise PyvPythonError(f"advance takes the seconds that pass, 0 or more, and not {seconds!r}")
    held, me = outside.steady, _me()
    if held is None or not guard.is_calling():
        raise PyvPythonError("advance(...) moves the clock of a check, so it can only be called in an action while pyv runs it")
    if not getattr(held, "is_waited_on", False):
        raise PyvUnsupportedError("advance(...) can't be used in a model with async actions, where time passes by itself: await asyncio.sleep(...)")
    if me is not None and len(me.scheduler.threads) > 1:
        raise PyvUnsupportedError("advance(...) can't be called once a step has started threads. Call it in an action of its own, or sleep in the thread")
    held.now, held.is_advanced = round(held.now + seconds, 9), True


class ThreadDeadlock(Exception):
    """Threads that wait for each other, or for a lock or a thread that can never come. `where` is
    the line each waits at."""

    def __init__(self, message: str, where: list[str]) -> None:
        super().__init__(message)
        self.where = where


class _Abort(BaseException):
    """Raised inside a thread to unwind it when its execution is being thrown away."""


@dataclass
class Execution:
    # The thread picked at each place where one was chosen to run next. The calling thread is 0.
    schedule: tuple[int, ...]
    # What the call raised, or a thread it started, or a ThreadDeadlock. None when all ended well.
    error: BaseException | None
    # How many threads the call started.
    threads: int
    # Whether threads were still running when the call returned, and were run to their end.
    detached: bool = field(default=False, compare=False)
    # Whether the error ended a thread the call started, where nothing the call does can catch it.
    in_thread: bool = field(default=False, compare=False)
    # What was in view from the start of `_Explorer.queues` and `is_timed`, which add places to
    # choose at: `replay` needs it to follow the schedule.
    learnt: tuple[bool, bool] = field(default=(False, False), compare=False)


# A generator, a coroutine or an async generator: code that is left and gone on with.
_RESUMABLE = 0x20 | 0x80 | 0x200


# What a value turned out to be when it is not an object of the program's.
_UNKNOWN = object()
_FRESH = object()  # made by this very expression, so no other thread has it


class _Text(str):
    """Stands for some string, when which one it is can't be told."""

    __slots__ = ()


_TEXT = _Text()
_STEPPING = object()  # what a `with` of its own steps through: a pool, a generator of the user's
_STEPPING_IN = object()  # or a generator of a library's


class _Many:
    """A value that reads from several objects when it is read: `enumerate(items)`."""

    __slots__ = ("of", "is_paired")

    def __init__(self, of: list[Any], is_paired: bool = False) -> None:
        self.of = of
        self.is_paired = is_paired  # a loop over it is given a new tuple each time


class _Awaited:
    """Stands for what a function of the user's will return, until it does."""

    __slots__ = ("code",)

    def __init__(self, code: CodeType) -> None:
        self.code = code


class _Record:
    """What the values on a frame's stack are that were read from somewhere another thread can
    change, or that a function of the user's returned. By the place in the bytecode that made
    each: (the value, None), or for a method (its function, the object it is bound to)."""

    __slots__ = ("frame", "made", "loops", "is_live", "managers", "touching")

    def __init__(self, frame: Any, is_live: bool = False) -> None:
        self.frame = frame
        self.made: dict[int, Any] = {}
        # For each loop, by where its iterator was made: what going round it touches, and
        # whether each round is given a new tuple. Longer when `iter()` of it may be another.
        self.loops: dict[int, Any] = {}
        # What leaving each `with` block touches, for a library's code.
        self.managers: list[tuple[Any, ...]] = []
        # What the operation the frame is at touches, apart from what is seen as it runs. If it
        # called what runs now by way of code written in C, that goes on when this returns.
        self.touching: tuple[Any, ...] = ()
        # Set for a frame that was under way before anyone looked: what its expressions gave is
        # worked out from what they would give now.
        self.is_live = is_live


_MISSING = object()
_SCALARS = (
    int, float, complex, str, bytes, tuple, frozenset, range, slice, type(None), type, FunctionType, BuiltinFunctionType,
    MethodType, ModuleType, enum.Enum, decimal.Decimal, fractions.Fraction, datetime.date, datetime.time,
    datetime.timedelta, datetime.timezone, type(Ellipsis), type(NotImplemented), re.Pattern, re.Match,
)  # fmt: skip
_CONTAINERS = (list, dict, set, bytearray, collections.deque)
_scalar_kinds: dict[type, bool] = {}
_plain_kinds: dict[type, bool] = {}
_class_kinds: dict[type, str] = {}
_holding_kinds: dict[type, bool] = {}
_truth_kinds: dict[type, bool] = {}

# Where the classes and functions live that stop a thread through pyv's own locks, so a call
# into them needs no more than the object it is made on.
_FUTURE_READERS = ("result", "exception", "done", "cancelled", "running")
_SYNC = ("threading", "queue", "concurrent.futures", "concurrent.futures._base", "concurrent.futures.thread", __name__)
_VALUE_MODULES = ("builtins", "collections", "decimal", "fractions", "datetime", "pathlib", "uuid", "enum")
_FRESH_MAKERS = (list, tuple, dict, set, frozenset, sorted, str, int, float, bool, bytes, bytearray, len, repr, abs, round)
_ALIASES = (enumerate, zip, reversed, iter, map, filter)
# Functions of Python's own whose answer is nothing a thread shares.
_ANSWERS = frozenset((isinstance, issubclass, callable, hash, id, any, all, chr, ord, bin, hex, oct, format, ascii, divmod, hasattr))
# Methods of a string that give another.
_TEXTS = frozenset("capitalize casefold center expandtabs format join ljust lower lstrip replace rjust rstrip strip swapcase title translate upper zfill".split())
# Python's own classes whose objects hold all they are read for themselves.
_HOLDERS = (*_CONTAINERS, array.array, collections.OrderedDict, collections.defaultdict, collections.Counter, io.StringIO, io.BytesIO)
_MIXINS = ("abc", "typing", "collections.abc", "_collections_abc", "contextlib")
# Python's own iterators that read, as they go, just what `gc` says they refer to, and those
# that read nothing but themselves.
_OVER: tuple[type, ...] = tuple(
    type(made)  # type: ignore[var-annotated]
    for made in (
        iter([]), reversed([]), iter(()), iter(set()), iter(bytearray()), iter({}), iter({}.values()), iter({}.items()),
        reversed({}), reversed({}.values()), reversed({}.items()), iter(collections.deque()), reversed(collections.deque()),
        iter(collections.OrderedDict()), enumerate(()), zip(()), map(len, ()), filter(None, ()), itertools.islice((), 1),
    )
)  # fmt: skip
_COUNTING = tuple(type(made) for made in (iter(range(0)), iter(range(1 << 70)), iter(""), iter(b""), itertools.count(), itertools.repeat(0)))
_DICT_VIEWS = tuple(
    type(made)
    for of in (dict[Any, Any](), collections.OrderedDict[Any, Any]())
    for made in (of.keys(), of.values(), of.items())
)
_PURE = frozenset(
    "len isinstance issubclass min max sum abs any all sorted repr hash id callable round divmod pow ord chr bin hex "
    "oct format ascii print iter".split()
)
# Those of them, and of the classes that make a value, that go through what they are given.
_CONSUMERS = (min, max, sum, any, all, sorted, list, tuple, dict, set, frozenset, bytearray, bytes, collections.deque, collections.Counter, collections.OrderedDict)
_READERS = frozenset(
    "index count copy get keys values items union intersection difference symmetric_difference issubset issuperset "
    "isdisjoint most_common elements total __contains__ __getitem__ __len__ __iter__ __eq__ __ne__ __repr__ __str__ "
    "__hash__ __format__ __sizeof__ __reduce__ __reduce_ex__ __lt__ __le__ __gt__ __ge__".split()
)
_VIEWS = ("keys", "values", "items")
# Methods that go through what they are given.
_TAKING = frozenset("join extend extendleft update writelines fromlist".split())
# Methods of Python's events and queues that only look.
_ASKING = frozenset([(threading.Event, "is_set"), *((kind, name) for kind in (queue.Queue, queue.LifoQueue, queue.PriorityQueue) for name in ("qsize", "empty", "full"))])


def _is_scalar(kind: type) -> bool:
    found = _scalar_kinds.get(kind)
    if found is None:
        found = _scalar_kinds[kind] = issubclass(kind, _SCALARS)
    return found


def _is_plain(kind: type) -> bool:
    """Whether attributes of a class's objects are looked up the usual way."""
    found = _plain_kinds.get(kind)
    if found is None:
        found = _plain_kinds[kind] = not any(isinstance(vars(base).get("__getattribute__"), FunctionType) for base in kind.__mro__)
    return found


def _is_project(module: str | None) -> bool:
    loaded = sys.modules.get(module or "")
    return loaded is not None and is_project_file(getattr(loaded, "__file__", None))


def _class_kind(kind: type) -> str:
    """What calling a class does: "value" reads its arguments and makes something new, "own"
    runs the user's code or nothing that matters, "unknown" is anything else."""
    found = _class_kinds.get(kind)
    if found is None:
        module = kind.__module__
        if issubclass(kind, (BaseException, enum.Enum)) or module in _SYNC:
            found = "own"
        elif module in _VALUE_MODULES:
            found = "value"
        elif _is_project(module) and type(kind).__module__ in ("builtins", "abc", "enum"):
            found = "value" if issubclass(kind, _CONTAINERS) else "own"
        elif kind is weakref.ref:
            found = "own"  # it is made without looking at what it is to
        elif (
            type(kind) in (type, abc.ABCMeta)
            and all(base is object or base is tuple or _is_python(base) or base.__module__ in _MIXINS for base in kind.__mro__)
            and (tuple not in kind.__mro__ or isinstance(kind.__new__, FunctionType))
        ):
            found = "library"
        else:
            found = "unknown"
        _class_kinds[kind] = found
    return found


_python_kinds: dict[type, bool] = {}
_FROM_C = (MethodDescriptorType, WrapperDescriptorType, GetSetDescriptorType, BuiltinFunctionType)


def _is_python(kind: type) -> bool:
    """Whether a class was written in Python: all that its methods do is seen as they run."""
    found = _python_kinds.get(kind)
    if found is None:
        file = getattr(sys.modules.get(kind.__module__), "__file__", None) or ""
        found = _python_kinds[kind] = (
            isinstance(kind.__module__, str)
            and file.endswith(".py")
            and not file.startswith(_OWN_FILES)
            and not any(isinstance(raw, _FROM_C) for name, raw in vars(kind).items() if name not in ("__dict__", "__weakref__"))
        )
    return found


def _runs(function: Any) -> tuple[Any, ...]:
    """What calling a function written in Python touches, apart from what is seen as it runs."""
    code = function.__code__
    if is_project_file(code.co_filename):
        return ()
    return (_LIBRARY,) if _is_library(code, function.__globals__.get("__name__")) else (_HEAP_WRITE,)


def _holds_own(kind: type) -> bool:
    """Whether what a class's objects are read for, by index or in a loop, is kept in the
    object itself or got at by code of the user's, which is followed as it runs."""
    found = _holding_kinds.get(kind)
    if found is None:
        found = _holding_kinds[kind] = all(
            base in _HOLDERS or base is object or base.__module__ in _MIXINS or _is_project(base.__module__) or _is_python(base) for base in kind.__mro__
        )
    return found


def _has_truth(kind: type) -> bool:
    """Whether asking if one of a class's objects is true looks at the object."""
    found = _truth_kinds.get(kind)
    if found is None:
        found = _truth_kinds[kind] = hasattr(kind, "__bool__") or hasattr(kind, "__len__")
    return found


def _unwrap(value: Any) -> tuple[Any, Any]:
    """A callable as the function it runs and the object it runs on, if any."""
    kind = type(value)
    if kind is MethodType:
        return value.__func__, value.__self__
    if kind is BuiltinFunctionType:
        owner = value.__self__
        return value, (None if owner is None or isinstance(owner, ModuleType) else owner)
    return value, None


def _attribute(owner: Any, name: str) -> tuple[Any, Any] | None:
    """What `owner.name` is, found without running any code: (value, None), or for a method
    (function, the object it is bound to). None when that can't be told."""
    if isinstance(owner, ModuleType):
        found = vars(owner).get(name, _MISSING)
        return None if found is _MISSING else _unwrap(found)
    is_class = isinstance(owner, type)
    kind = owner if is_class else type(owner)
    if not is_class and not _is_plain(kind):
        return None
    raw: Any = _MISSING
    for base in kind.__mro__:
        if name in vars(base):
            raw = vars(base)[name]
            break
    how = type(raw)
    if not is_class:
        if raw is not _MISSING and hasattr(how, "__set__"):
            if how is MemberDescriptorType:
                try:
                    return _unwrap(raw.__get__(owner, kind))
                except AttributeError:
                    return None
            return None  # a property, which runs code
        try:
            fields = vars(owner)
        except TypeError:
            fields = None
        if fields is not None and name in fields:
            return _unwrap(fields[name])
    if raw is _MISSING:
        return None
    if how is FunctionType:
        return raw, (None if is_class else owner)
    if how in (MethodDescriptorType, WrapperDescriptorType):
        return None if is_class else (raw, owner)
    if how is staticmethod:
        return _unwrap(raw.__func__)
    if how is classmethod:
        return raw.__func__, kind
    if how is type or not hasattr(how, "__get__"):
        return _unwrap(raw)
    return None


def _value(how: tuple[Any, ...], at: _Record) -> Any:
    """The object a step is about to work on, or _UNKNOWN or _FRESH."""
    kind = how[0]
    if kind == "fast":
        try:
            return at.frame.f_locals[how[1]]
        except KeyError:
            return _UNKNOWN
    if kind == "const":
        return how[1]
    if kind == "build":
        return _Many([_value(part, at) for part in how[1]])
    if kind == "each":
        # What a loop over `enumerate(items)`, `zip(...)` or `d.items()` gives each time is a new tuple.
        found = at.loops.get(how[1][-1]) if how[1][0] == "iter" else None
        return _FRESH if type(found) is tuple and found[1] else _UNKNOWN
    if kind in _MADE:
        pair = _pair(how, at)
        return pair[0] if pair is not None and pair[1] is None else _UNKNOWN
    if kind == "immutable" or kind == "null" or kind == "function" or kind == "generating":
        return _FRESH
    return _UNKNOWN


def _pair(how: tuple[Any, ...], at: _Record) -> tuple[Any, Any] | None:
    """What was made at a place of its own, a method as its function and object. None when
    that can't be told."""
    found = _made(how, at) if at.is_live else at.made.get(how[-1])
    return found if type(found) is tuple else None


def _made(how: tuple[Any, ...], at: _Record) -> Any:
    """What the step that a value comes from gives, asked as it is made. An _Awaited when a
    function of the user's has yet to return it."""
    kind, frame = how[0], at.frame
    if kind == "global" or kind == "name":
        name = how[1]
        if kind == "name" and name in frame.f_locals:
            return _unwrap(frame.f_locals[name])
        found = frame.f_globals.get(name, _MISSING)
        if found is _MISSING:
            found = frame.f_builtins.get(name, _MISSING)
        return None if found is _MISSING else _unwrap(found)
    if kind == "cell":
        found = frame.f_locals.get(how[1], _MISSING)
        return None if found is _MISSING else _unwrap(found)
    if kind == "attr":
        owner = _value(how[1], at)
        if owner is _FRESH and how[2] == "with_traceback":
            return BaseException.with_traceback, _FRESH  # only an exception has one
        if owner is _UNKNOWN or owner is _FRESH or owner is _STEPPING or owner is _STEPPING_IN or type(owner) is _Many:
            return None
        found = _attribute(owner, how[2])
        return _getter(owner, how[2]) if found is None else found
    if kind == "super":
        maker, above, owner = (_value(part, at) for part in how[1:4])
        if maker is not super or not isinstance(above, type) or owner is _UNKNOWN or isinstance(owner, type) or above not in type(owner).__mro__:
            return None
        bases = type(owner).__mro__
        raw = next((vars(base)[how[4]] for base in bases[bases.index(above) + 1 :] if how[4] in vars(base)), None)
        return (raw, owner) if type(raw) in (FunctionType, MethodDescriptorType, WrapperDescriptorType) else None
    if kind == "item":
        owner, key = _value(how[1], at), _value(how[2], at)
        if type(owner) in (dict, list, tuple, str) and type(key) in (int, str, bool, bytes, float):
            try:
                return _unwrap(owner[key])
            except Exception:
                return None
        return None
    if kind == "binary":
        one, other = _value(how[1], at), _value(how[2], at)
        if one is _UNKNOWN or other is _UNKNOWN or type(one) is _Many or type(other) is _Many:
            return None
        if how[3] and one is not _FRESH and type(one) in _CONTAINERS:
            return one, None  # `items += more` changes the list it has and gives it back
        if all(part is _FRESH or type(part).__module__ in _VALUE_MODULES for part in (one, other)):
            return _FRESH, None  # arithmetic on Python's own values makes a new one
        return None
    if kind == "call":
        return _result(how[1], at)
    return None


def _getter(owner: Any, name: str) -> _Awaited | None:
    """For an attribute that is a property of the user's: what runs when it is read."""
    kind = type(owner)
    if isinstance(owner, type) or not _is_plain(kind):
        return None
    raw = next((vars(base)[name] for base in kind.__mro__ if name in vars(base)), None)
    if type(raw) is property and type(raw.fget) is FunctionType:
        return _awaits(raw.fget)
    return None


def _awaits(function: FunctionType) -> _Awaited | None:
    """Waits for what a function returns, if it is the user's and calling it runs it."""
    code = function.__code__
    return _Awaited(code) if not code.co_flags & 0x2A0 and _runs(function) != (_HEAP_WRITE,) else None


def _callee(site: _Site, at: _Record) -> tuple[Any, Any] | None:
    how = site.a
    if how is None:
        return None
    if how[0] in _MADE:
        found = _pair(how, at)
        if type(found) is not tuple:
            return None
    else:
        found = _unwrap(_value(how, at))
    if found[0] is _UNKNOWN or found[0] is _FRESH or found[0] is _STEPPING or found[0] is _STEPPING_IN or type(found[0]) is _Many:
        return None
    return found


def _result(site: _Site | None, at: _Record) -> Any:
    """What a call gives back, for the calls where that says what reading it reads."""
    if site is None or site.kind != "call":
        return None
    found = _callee(site, at)
    if found is None:
        return None
    function, owner = found
    if function is range or function is sys.exc_info:
        return _FRESH, None
    if function is type:
        of = _value(site.args[0], at) if site.args is not None and len(site.args) == 1 else _UNKNOWN
        return None if of is _UNKNOWN or of is _FRESH or of is _STEPPING or of is _STEPPING_IN or type(of) in (_Many, _Text) else (type(of), None)
    if any(function is maker for maker in _FRESH_MAKERS) or type(function) in (BuiltinFunctionType, type) and function in _ANSWERS:
        return _FRESH, None
    if any(function is alias for alias in _ALIASES):
        if site.args is None:
            return None
        parts = [_value(part, at) for part in site.args]
        if function in (map, filter) and not (parts and (type(parts[0]) is FunctionType or isinstance(parts[0], type) or parts[0] is None)):
            return None  # a method, which may change the object it is on
        return _Many([part if _is_open(part) else _UNKNOWN for part in parts], function in (enumerate, zip)), None
    if any(function is made for made in _OWN_MANAGERS):
        return _STEPPING, None
    if type(function) is MethodDescriptorType or type(function) is BuiltinFunctionType:
        if isinstance(owner, dict) and function.__name__ in _VIEWS:
            return _Many([owner], function.__name__ == "items"), None
        if type(owner) in (str, _Text) and function.__name__ in _TEXTS:
            return _TEXT, None
        if owner is not None and function.__name__ == "copy" or type(owner) in (str, _Text, bytes):
            return _FRESH, None
        if type(owner) is re.Pattern and function.__name__ in ("match", "search", "fullmatch") or type(owner) is re.Match:
            return _FRESH, None
    if isinstance(function, type) and issubclass(function, BaseException):
        makers = [next(vars(base)[name] for base in function.__mro__ if name in vars(base)) for name in ("__new__", "__init__")]
        if type(function) is type and not any(isinstance(getattr(maker, "__func__", maker), FunctionType) for maker in makers):
            return _FRESH, None  # no code of anyone's has seen it yet
    if function is BaseException.with_traceback:
        return owner, None
    if type(function) is FunctionType:
        called: Any = function
        code = called.__code__
        if is_project_file(code.co_filename):
            # The body of a generator of the user's is followed as it runs.
            return (_FRESH, None) if code.co_flags & 0x20 else _awaits(called)
        if _runs(called) == (_LIBRARY,):
            return _awaits(called)
        if code is _MANAGING and _is_followed(function) is not None:
            return (_STEPPING if _is_followed(function) else _STEPPING_IN), None
        if function.__module__ == __name__:
            return _FRESH, None  # what a pool's `map` gives, say: going through it stops where it has to
    return None


def _is_open(value: Any) -> bool:
    """Whether what going through a value reads can be told from the value: no code of a class
    stands in between that gives some other object to go through."""
    kind = type(value)
    if value is _UNKNOWN or value is _STEPPING or value is _STEPPING_IN:
        return False
    return value is _FRESH or kind is _Many or _is_scalar(kind) or kind in _HOLDERS or kind in _DICT_VIEWS or kind in _OVER or kind in _COUNTING or (
        kind is GeneratorType and _is_seen(value)
    )


def _is_run(value: Any, name: str, out: list[Any]) -> bool:
    """Whether `value[key]` does nothing but call a method that is seen as it runs, which is
    then put in `out`."""
    if value is _UNKNOWN or value is _FRESH or type(value) is _Many:
        return False
    raw = next((vars(base)[name] for base in type(value).__mro__ if name in vars(base)), None)
    if type(raw) is not FunctionType or _runs(raw) == (_HEAP_WRITE,):
        return False
    out.extend(_runs(raw))
    return True


def _again(site: _Site, at: _Record) -> tuple[Any, ...] | None:
    """Most releases of Python 3.13 ask for an iterator twice in a comprehension, the second time
    of the iterator itself. What a loop over that touches, when it is sure to give itself."""
    if site.a[0] != "iter":
        return None
    found = at.loops.get(site.a[-1])
    return found if type(found) is tuple and len(found) == 2 and _HEAP_WRITE not in found[0] else None


def _round(value: Any) -> Any:
    """What each round of a loop over a value touches, and whether it is given a new tuple.
    An _Awaited when the user's `__iter__` is to say what is gone through."""
    kind = type(value)
    if value is _UNKNOWN:
        return (_HEAP_WRITE,), False
    if kind is _Many and any(part is _UNKNOWN for part in value.of):
        return (_HEAP_WRITE,), value.is_paired
    if not _is_open(value):
        raw = next((vars(base)["__iter__"] for base in kind.__mro__ if "__iter__" in vars(base)), None)
        if type(raw) is FunctionType and raw.__module__ not in _MIXINS and _runs(raw) != (_HEAP_WRITE,):
            return (_runs(raw), False) if raw.__code__.co_flags & 0x20 else (_awaits(raw) or ((_HEAP_WRITE,), False))
        if raw is not None and getattr(raw, "__module__", None) not in _MIXINS and not any(raw is vars(base).get("__iter__") for base in _HOLDERS):
            return (_HEAP_WRITE,), False
    out: list[Any] = []
    _shallow(value, hasattr(kind, "__next__"), out)
    return tuple(out), kind is _Many and value.is_paired


@contextlib.contextmanager
def _managed() -> Iterator[None]:
    yield


# The code of every function made by `contextlib.contextmanager`.
_MANAGING = _managed.__code__


def _is_followed(function: Any) -> bool | None:
    """Whether what `contextlib.contextmanager` made steps through a generator of the user's:
    False for one of a library's, None when that can't be told."""
    of = next((cell.cell_contents for name, cell in zip(_MANAGING.co_freevars, function.__closure__ or ()) if name == "func"), None)
    if type(of) is not FunctionType or not of.__code__.co_flags & 0x20:
        return None
    return True if is_project_file(of.__code__.co_filename) else False if _is_library(of.__code__, of.__globals__.get("__name__")) else None


def _shallow(value: Any, writes: bool, out: list[Any]) -> None:
    """Reading or writing one object, not what it holds."""
    if value is _UNKNOWN:
        out.append(_HEAP_WRITE if writes else _HEAP_READ)
    elif value is _FRESH:
        pass
    elif type(value) is _Many:
        for part in value.of:
            _shallow(part, writes, out)
    elif not _is_scalar(type(value)):
        if _holds_own(type(value)):
            # A dict that makes what is missing (a defaultdict) is changed by being read.
            out.append(("o", id(value), writes or hasattr(type(value), "__missing__")))
        else:
            _through(value, writes, out)


def _is_seen(value: GeneratorType[Any, Any, Any]) -> bool:
    """Whether the body of a generator is seen as it runs."""
    return is_project_file(value.gi_code.co_filename) or _is_library(value.gi_code, value.gi_frame.f_globals.get("__name__") if value.gi_frame is not None else None)


def _through(value: Any, writes: bool, out: list[Any], depth: int = 0) -> None:
    """Reading or writing an object that gets at another: an iterator, which is itself moved
    on, a view of a dict, a memoryview. One that pyv can't see through may touch any object."""
    kind = type(value)
    if kind in _COUNTING:
        out.append(("o", id(value), True))
    elif kind in _DICT_VIEWS:
        for of in gc.get_referents(value):
            out.append(("o", id(of), False))
    elif kind is MappingProxyType:
        out.append(_HEAP_READ)  # of a class, it shows what is set on the class as attributes
    elif kind is memoryview:
        of = value.obj
        if type(of) is bytes:
            return
        out.append(("o", id(of), writes) if type(of) in (bytearray, array.array) else _HEAP_WRITE)
    elif kind is GeneratorType and _is_seen(value):
        out.append(("o", id(value), True))  # its body is seen as it runs
        if not is_project_file(value.gi_code.co_filename):
            out.append(_LIBRARY)
    elif kind in _OVER and depth < 5:
        out.append(("o", id(value), True))
        found = gc.get_referents(value)
        for of in [part for item in found for part in (item if type(item) is tuple else (item,))]:
            if type(of) in _HOLDERS:
                out.append(("o", id(of), False))
            elif hasattr(type(of), "__next__"):
                _through(of, False, out, depth + 1)
            elif type(of) is BuiltinFunctionType and of.__self__ is not None and not isinstance(of.__self__, ModuleType):
                out.append(_HEAP_WRITE)  # a method that `map` calls, which may change its object
            elif not _is_scalar(type(of)) and not isinstance(of, (type, FunctionType)) and not _is_project(type(of).__module__):
                out.append(_HEAP_WRITE)
    else:
        out.append(_HEAP_WRITE)


def _deep(value: Any, out: list[Any], depth: int = 0) -> None:
    """Reading an object and what it holds, as printing or comparing it does."""
    if value is _UNKNOWN:
        out.append(_HEAP_READ)
    elif value is _FRESH:
        pass
    elif type(value) is _Many:
        for part in value.of:
            _deep(part, out, depth)
    else:
        kind = type(value)
        if isinstance(value, (list, tuple, set, frozenset, dict, collections.deque)):
            if not isinstance(value, (tuple, frozenset)):
                out.append(("o", id(value), False))
            if len(value) > 32 or depth > 2:
                out.append(_HEAP_READ)
                return
            for part in [*value.keys(), *value.values()] if isinstance(value, dict) else list(value):
                if isinstance(part, (tuple, frozenset)) or not _is_scalar(type(part)):
                    _deep(part, out, depth + 1)
        elif not _is_scalar(kind):
            if hasattr(kind, "__next__"):
                _shallow(value, True, out)  # reading it moves it on
            out.append(("o", id(value), False))
            out.append(_HEAP_READ)  # its fields, read by a method pyv doesn't follow


_PLAIN_DESCRIPTORS = (FunctionType, staticmethod, classmethod, property, type)
_made_kinds: dict[tuple[Any, ...], bool] = {}


# What the methods and callbacks are called that Python runs when an object is dropped.
_DROPPED = ("__del__", "remove", "_remove", "__call__")


def _is_property(kind: type, code: Any) -> bool:
    raw = next((vars(base)[code.co_name] for base in kind.__mro__ if code.co_name in vars(base)), None)
    return isinstance(raw, property) and getattr(raw.fget, "__code__", None) is code


_given: dict[Any, str | None] = {}


def _field_given(code: Any) -> str | None:
    """The field that a function gives when `return self.field` is all it does."""
    if code not in _given:
        steps = [item for item in dis.get_instructions(code) if item.opname not in ("RESUME", "CACHE", "NOP")]
        names = [item.opname for item in steps]
        is_plain = names in (["LOAD_FAST_BORROW", "LOAD_ATTR", "RETURN_VALUE"], ["LOAD_FAST", "LOAD_ATTR", "RETURN_VALUE"]) and code.co_argcount == 1
        _given[code] = steps[1].argval if is_plain and steps[0].argval == code.co_varnames[0] else None
    return _given[code]


def _is_made(owner: Any, name: str) -> bool:
    """Whether reading `owner.name` runs code of a library's: a descriptor that is not one of
    Python's built-in kinds nor the user's own."""
    kind = owner if isinstance(owner, type) else type(owner)
    found = _made_kinds.get((kind, name))
    if found is None:
        found = False
        for base in getattr(kind, "__mro__", ()):
            if name in vars(base):
                how = type(vars(base)[name])
                found = (
                    hasattr(how, "__get__")
                    and how not in _PLAIN_DESCRIPTORS
                    and how.__module__ != "builtins"
                    and not _is_project(how.__module__)
                )
                break
        _made_kinds[(kind, name)] = found
    return found


_slot_kinds: dict[tuple[Any, ...], bool] = {}
# The attributes of that kind that Python's own containers have.
_SLOTS = frozenset(name for kind in _HOLDERS for base in kind.__mro__ for name, raw in vars(base).items() if type(raw) is GetSetDescriptorType and name[0] != "_")


def _is_slot(owner: Any, name: str) -> bool:
    """Whether `owner.name` is worked out, by code written in C, from what the object holds:
    `text.closed`. The object's methods change it without setting an attribute."""
    kind = type(owner)
    found = _slot_kinds.get((kind, name))
    if found is None:
        raw = next((vars(base)[name] for base in kind.__mro__ if name in vars(base)), None)
        found = _slot_kinds[(kind, name)] = type(raw) is GetSetDescriptorType and not _is_scalar(kind)
    return found


_lookup_kinds: dict[type, tuple[bool, bool]] = {}


def _holder(owner: Any, name: str, writes: bool) -> int | None:
    """What stands for the object an attribute is kept on: its `__dict__`, which two objects can
    be made to share, or itself for a slot. None when reading or setting the attribute may be
    about anything else: on a class or a module, or by a way of looking it up of its own."""
    kind = type(owner)
    if owner is _UNKNOWN or owner is _FRESH or owner is _STEPPING or owner is _STEPPING_IN or kind is _Many or isinstance(owner, (type, ModuleType)):
        return None
    found = _lookup_kinds.get(kind)
    if found is None:
        plain: Any = object
        is_plain = kind.__getattribute__ is plain.__getattribute__
        found = _lookup_kinds[kind] = (is_plain, is_plain and kind.__setattr__ is plain.__setattr__ and kind.__delattr__ is plain.__delattr__)
    if not found[writes]:
        return None
    raw = next((vars(base)[name] for base in kind.__mro__ if name in vars(base)), None)
    if type(raw) is MemberDescriptorType:
        return id(owner)
    if raw is not None and type(raw) is not property and hasattr(type(raw), "__set__"):
        return None
    try:
        return id(vars(owner))
    except TypeError:
        return id(owner)


def _arguments(site: _Site, at: _Record, out: list[Any], is_consumed: bool = False) -> None:
    """`is_consumed` says that the call goes through what it is given, so that an iterator among
    it, or what may be one, is moved on."""
    if site.args is None:
        out.append(_HEAP_WRITE if is_consumed else _HEAP_READ)
        return
    for part in site.args:
        value = _value(part, at)
        if value is _UNKNOWN and is_consumed:
            out.append(_HEAP_WRITE)
        else:
            _deep(value, out)


def _call(site: _Site, at: _Record, out: list[Any]) -> None:
    """What a call touches, apart from what the user's own code does inside it, which is
    followed as it runs."""
    found = _callee(site, at)
    if found is None:
        out.append(_HEAP_WRITE)
        return
    function, owner = found
    kind = type(function)
    if kind is functools.partial:
        inner = _unwrap(function.func)
        if type(inner[0]) is FunctionType and _runs(inner[0]) != (_HEAP_WRITE,):
            out.extend(_runs(inner[0]))
            return  # it only hands on what it was given
    if owner is not None and type(owner) in _real_lock_kinds:
        raise PyvUnsupportedError(_REAL_LOCK)
    if kind is FunctionType:
        code = function.__code__
        if is_project_file(code.co_filename):
            return
        module = function.__module__
        if module == __name__:
            return  # pyv's own stand-ins stop where they have to
        if code is _MANAGING and _is_followed(function) is not None:
            return  # it makes a generator, and runs none of it
        if module in ("collections.abc", "_collections_abc") and owner is not None and not isinstance(owner, type) and _holds_own(type(owner)):
            # A method that works by calling the user's: `Mapping.get` by `self[key]`.
            out.append(("o", id(owner), True))
            _arguments(site, at, out)
            return
        if module in _SYNC:
            if isinstance(owner, concurrent.futures.Future):
                # Whether a future is done is one thing, and whether it has begun is another,
                # which only `cancel` and `running` can tell.
                name, key = function.__name__, _key(owner)
                out.append(("o", key, name not in _FUTURE_READERS))
                if name not in _FUTURE_READERS or name == "running":
                    out.append(("o", ("begun", key), name != "running"))
            elif owner is not None and not isinstance(owner, type):
                out.append(("o", _key(owner), (type(owner), function.__name__) not in _ASKING))
            elif function.__name__ not in ("current_thread", "get_ident", "main_thread"):
                out.append(_HEAP_READ)
            return
        if code.co_filename.startswith("<") and _is_project(module):
            # A method written for a dataclass: it works on the object and its arguments.
            if owner is not None:
                out.append(("o", id(owner), True))
            out.append(_HEAP_READ)
            _arguments(site, at, out)
            return
        out.extend(_runs(function))
        return
    if function is sys.exc_info:
        return  # a thread's own
    if function is type and site.args is not None and len(site.args) == 1:
        return  # what class an object is of is no part of it that changes but by `__class__`
    if isinstance(function, type):
        if function is weakref.finalize and _FINALIZERS is not None:
            out.append(("o", id(_FINALIZERS), True))  # it is put there, with what it was given
            return
        made = _class_kind(function)
        if made == "unknown":
            out.append(_HEAP_WRITE)
        elif made == "library":
            out.append(_LIBRARY)
        elif made == "value":
            _arguments(site, at, out, function in _CONSUMERS)
        return
    if kind in (BuiltinFunctionType, MethodDescriptorType, WrapperDescriptorType, MethodWrapperType):
        name = function.__name__
        if owner is None and kind is MethodWrapperType:
            owner = function.__self__
        if owner is None:
            module = getattr(function, "__module__", None)
            if module == "builtins":
                if name in ("isinstance", "issubclass", "callable", "id") and site.args is not None:
                    out.append(("a", "__class__", False, None))
                elif name == "len" and site.args and _is_open(_value(site.args[0], at)) and not hasattr(type(_value(site.args[0], at)), "__next__"):
                    _shallow(_value(site.args[0], at), False, out)
                elif name in _PURE:
                    _arguments(site, at, out, function in _CONSUMERS)
                elif name in ("getattr", "hasattr"):
                    out.append(_HEAP_READ)
                    _arguments(site, at, out)
                elif name == "next" and site.args:
                    _shallow(_value(site.args[0], at), True, out)
                else:
                    out.append(_EVERY)
            elif module in ("math", "time", "cmath"):
                _arguments(site, at, out)
            else:
                out.append(_HEAP_WRITE)
            return
        if owner is _FRESH:
            return
        if not _is_scalar(type(owner)):
            is_reader = isinstance(owner, _CONTAINERS) and name in _READERS
            out.append(("o", id(owner), not is_reader))
            if not _holds_own(type(owner)) and type(owner).__module__ in ("builtins", "itertools", "collections"):
                _through(owner, True, out)
            if type(owner) is GeneratorType or type(owner) in (list, collections.deque) and name in ("append", "appendleft"):
                return  # which put away, or hand on, what they are given without looking at it
        _arguments(site, at, out, name in _TAKING)
        return
    if isinstance(getattr(kind, "__call__", None), FunctionType):
        out.extend(_runs(kind.__call__))
        return
    out.append(_HEAP_WRITE)


_REAL_LOCK = (
    "pyv can't run threads in every order around this lock: it is one of Python's own, made "
    "before pyv was looking, so a thread that waits for it can't be stopped. It comes from a "
    "module that was loaded before the model. Load that module from the model's file, or "
    "make the lock there"
)


_with_blocks: dict[Any, list[tuple[Any, ...]] | None] = {}


def _blocks(code: Any) -> list[tuple[Any, ...]] | None:
    """The `with` blocks of a function: for each, how deep it is, the ranges of bytecode in it,
    and where it is entered (None when that is not to be seen)."""
    if code not in _with_blocks:
        try:
            starts = {step.offset: step.opname for step in dis.get_instructions(code)}
            offsets = sorted(starts)
            blocks: dict[int, list[Any]] = {}
            for entry in dis._parse_exception_table(code):  # type: ignore[attr-defined]
                after = offsets[offsets.index(entry.target) + 1] if starts.get(entry.target) == "PUSH_EXC_INFO" else None
                if after is not None and starts.get(after) == "WITH_EXCEPT_START":
                    blocks.setdefault(entry.target, []).append(entry)
            found = []
            for entries in blocks.values():
                enter = offsets[offsets.index(min(entry.start for entry in entries)) - 1]
                ranges = [(entry.start, entry.end) for entry in entries]
                found.append((min(entry.depth for entry in entries), ranges, enter if starts.get(enter) in ("CALL", "BEFORE_WITH") else None))
            _with_blocks[code] = sorted(found, key=lambda item: item[0])
        except Exception:
            _with_blocks[code] = None
    return _with_blocks[code]


def _open_withs(frame: Any, table: dict[int, _Site]) -> list[tuple[Any, ...]] | None:
    """What leaving each `with` block that a frame is in touches, outermost first. None when
    that can't be worked out."""
    blocks = _blocks(frame.f_code)
    if blocks is None:
        return None
    try:
        out = []
        for _, ranges, enter in blocks:
            if not any(start <= frame.f_lasti < end for start, end in ranges):
                continue
            site = table.get(enter)
            if site is None or site.kind != "enter":
                return None
            out.append(_manager(_value(site.a, _Record(frame, True))))
        return out
    except PyvUnsupportedError:
        raise
    except Exception:
        return None


_OWN_MANAGERS: tuple[Any, ...] = ()  # the classes of pyv's own that a `with` can make and use, set below


def _manager(value: Any) -> tuple[Any, ...]:
    """What entering and leaving a `with` block touches, apart from what the user's own code
    does there."""
    if value is _STEPPING:
        return ()  # it stops where it has to
    if value is _STEPPING_IN:
        return (_LIBRARY,)
    if value is _UNKNOWN or value is _FRESH or type(value) is _Many:
        return (_HEAP_WRITE,)
    kind = type(value)
    if kind in _real_lock_kinds:
        raise PyvUnsupportedError(_REAL_LOCK)
    if kind in (_Lock, _RLock, _Pool, threading.Condition) or _is_project(kind.__module__):
        return ()  # a lock says so itself when it is taken and freed
    if kind.__module__ in _SYNC:
        return (("o", _key(value), True),)
    if all(isinstance(getattr(kind, name, None), FunctionType) and _runs(getattr(kind, name)) != (_HEAP_WRITE,) for name in ("__enter__", "__exit__")):
        return (_LIBRARY,)
    return (_HEAP_WRITE,)


def _key(value: Any) -> int:
    """What stands for one of Python's events, queues, semaphores or futures in a footprint:
    the lock at the bottom of it, so whatever way it is reached it is the same thing."""
    for _ in range(5):
        fields = getattr(value, "__dict__", None)
        if not fields:
            break
        inner = next((fields[name] for name in ("_cond", "_condition", "mutex", "_lock", "_block") if fields.get(name) is not None), None)
        if inner is None:
            break
        value = inner
    return id(value)


def _footprint(site: _Site, at: _Record, me: "_Thread") -> tuple[Any, ...]:
    kind = site.kind
    out: list[Any] = []
    if kind == "import":
        if site.args[0] != ("const", 0) or site.b not in sys.modules:
            out.append(_EVERY)
    elif kind == "iterate" and _again(site, at) is not None:
        pass
    elif kind == "iterate" and (found := _value(site.a, at)) is not _UNKNOWN and _is_run(found, "__iter__", out):
        pass
    elif kind == "read" or kind == "iterate":
        _shallow(_value(site.a, at), False, out)
    elif kind == "item" or kind == "through":
        # What pyv can't name may be a dict that makes what is missing, or an iterator.
        found = _value(site.a, at)
        if kind == "through" or not _is_run(found, "__getitem__", out):
            _shallow(found, found is _UNKNOWN or hasattr(type(found), "__next__"), out)
    elif kind == "truth":
        found = _value(site.a, at)
        if found is _UNKNOWN and site.a[0] in _MADE and _pair(site.a, at) is not None:
            pass  # a method, which is always true
        elif found is _UNKNOWN or found is _FRESH or type(found) is _Many or _has_truth(type(found)):
            _shallow(found, False, out)
    elif kind == "set":
        owner = _value(site.a, at)
        out.append(("a", site.b, True, _holder(owner, site.b, True)))
        if site.b in ("__dict__", "__class__"):
            out.append(_HEAP_WRITE)  # what every other attribute of the object is changes with it
        if owner is not _UNKNOWN and owner is not _FRESH and type(owner) is not _Many and _is_slot(owner, site.b):
            out.append(("o", id(owner), True))
    elif kind == "attr":
        owner = _value(site.a, at)
        if owner is not _UNKNOWN and owner is not _FRESH and type(owner) is not _Many and _is_made(owner, site.b):
            # A cached_property, say: reading it runs code pyv doesn't follow, which may
            # call the user's and then keep the answer on the object.
            out.append(("a", site.b, True, None))
            out.append(("o", id(owner), True))
        else:
            out.append(("a", site.b, False, _holder(owner, site.b, False)))
            if owner is _UNKNOWN:
                if site.b in _SLOTS:
                    out.append(_HEAP_READ)
            elif owner is not _FRESH and type(owner) is not _Many and _is_slot(owner, site.b):
                out.append(("o", id(owner), False))
    elif kind == "call":
        _call(site, at, out)
    elif kind == "write":
        found = _value(site.a, at)
        if found is at.frame.f_globals:
            out.append(_EVERY)
        elif not _is_run(found, "__setitem__" if site.flag else "__delitem__", out):
            _shallow(found, True, out)
    elif kind == "binary":
        _shallow(_value(site.a, at), site.flag, out)
        _shallow(_value(site.b, at), False, out)
    elif kind == "compare":
        _deep(_value(site.a, at), out)
        _deep(_value(site.b, at), out)
    elif kind == "deep":
        _deep(_value(site.a, at), out)
    elif kind == "for" or kind == "send":
        if site.a[0] == "iter":
            found = at.loops.get(site.a[-1])
            out.extend(found[0] if type(found) is tuple else (_HEAP_WRITE,))
        else:
            found = _value(site.a, at)
            if found is _UNKNOWN:
                out.append(_HEAP_WRITE)  # an iterator from somewhere else, which this moves on
            else:
                _shallow(found, hasattr(type(found), "__next__"), out)
    elif kind == "enter":
        touched = _manager(_value(site.a, at))
        me.managers.append(touched)
        out.extend(touched)
    elif kind == "exit":
        out.extend(me.managers.pop() if me.managers else (_HEAP_WRITE,))
    else:
        out.append(_EVERY)
    return tuple(out)


# Kinds of sites that touch the same whatever other threads do before they are gone on from.
_SETTLED_KINDS = ("name", "super", "enter", "exit", "every", "for", "send")
_RESUME = dis.opmap.get("RESUME")
_MADE_GENERATOR = dis.opmap["RETURN_GENERATOR"]


def _is_resumed(frame: Any) -> bool:
    """Whether a generator goes on from a `yield`, and has not just been started."""
    code, at = frame.f_code.co_code, frame.f_lasti
    if at < 0:
        return False
    return bool(code[at + 1] & 3) if code[at] == _RESUME else code[at] == dis.opmap["YIELD_VALUE"]


def _is_kept(how: tuple[Any, ...]) -> bool:
    """Whether an expression gives the same object for as long as its function doesn't change
    it: one of local variables no other function shares, and constants."""
    return how[0] in ("fast", "const") or (how[0] == "build" and all(_is_kept(part) for part in how[1]))


def _paused(frame: Any, table: dict[int, _Site]) -> _Record:
    """The record of a generator that was made, or at a `yield`, when anyone began to look, with
    the loops it is in: Python 3.15 begins that of `(x for x in items)` as it makes it. Anything may have changed while it waited there but its own local variables, so a
    loop over something else is left as one that can't be told."""
    record = _Record(frame)
    for site in table.values():
        if site.kind == "for" and not site.flag and site.a[0] == "iter" and site.a[-1] < frame.f_lasti < site.b:
            maker = table.get(site.a[-1])
            while maker is not None and maker.kind == "iterate" and maker.a[0] == "iter":
                maker = table.get(maker.a[-1])
            if maker is not None and maker.kind == "iterate" and _is_kept(maker.a):
                try:
                    record.loops[site.a[-1]] = _round(_value(maker.a, record))
                except Exception:
                    pass
    return record


def _under_way(frame: Any, table: dict[int, _Site]) -> _Record:
    """The record of a frame that ran before anyone looked, with the loops it is in."""
    record = _Record(frame, True)
    for offset, site in sorted(table.items()):
        if site.kind == "for" and site.a[0] == "iter" and site.a[-1] < frame.f_lasti < site.b and offset < frame.f_lasti:
            maker = table.get(site.a[-1])
            while maker is not None and maker.kind == "iterate" and maker.a[0] == "iter":
                maker = table.get(maker.a[-1])
            try:
                found = None if site.flag or maker is None else _round(_value(maker.a, record))
            except Exception:
                found = None
            record.loops[site.a[-1]] = found
    now = table.get(frame.f_lasti)
    try:
        if now is not None and now.kind == "call":
            out: list[Any] = []
            _call(now, record, out)
            record.touching = _known(tuple(out))
            if now.gives is not None:
                record.made[now.offset] = _result(now, record)
        waiting = {offset for offset, later in table.items() if offset > frame.f_lasti for offset in later.frees if offset < frame.f_lasti}
        for offset in waiting:
            # What is on the stack already, for what can't have changed since it was put there:
            # a function or a class, and a method of an object in a local variable.
            how = table[offset].gives
            if how is None or how[0] not in ("global", "name", "attr"):
                continue
            made = _made(how, record)
            if type(made) is tuple and (isinstance(made[0], (type, FunctionType, BuiltinFunctionType)) and made[1] is None if how[0] != "attr" else how[1][0] == "fast" and made[1] is not None):
                record.made[offset] = made
        record.managers = _open_withs(frame, table) or []
    except Exception:
        pass
    record.is_live = False
    return record


class _Log:
    """What the threads of one execution touched, to find the sites whose operations conflict."""

    def __init__(self, explorer: "_Explorer") -> None:
        self.explorer = explorer
        self.seen: set[tuple[Any, ...]] = set()
        self.names: dict[str, list[tuple[Any, ...]]] = {}
        self.objects: dict[int, list[tuple[Any, ...]]] = {}
        self.holders: dict[int, list[tuple[Any, ...]]] = {}  # accesses to attributes, by what they are kept on
        self.fields: list[tuple[Any, ...]] = []  # every access to an attribute
        self.heap: list[tuple[Any, ...]] = []  # every access to an object
        self.unnamed: list[tuple[Any, ...]] = []  # every "h"
        self.every: list[tuple[Any, ...]] = []  # every "e"
        self.all: list[tuple[Any, ...]] = []

    def add(self, thread: int, site: _Site, footprint: tuple[Any, ...]) -> None:
        key = (thread, site, footprint)
        if key in self.seen:
            return
        self.seen.add(key)
        for kind, name, writes, *rest in footprint:
            entry = (thread, writes, site)
            if kind == "e":
                against, into = [self.all], self.every
            elif kind == "h":
                against, into = [self.fields, self.heap, self.unnamed, self.every], self.unnamed
            elif kind == "o":
                into = self.objects.setdefault(name, [])
                against = [into, self.holders.get(name, []), self.unnamed, self.every]
                self.heap.append(entry)
            else:
                into = self.names.setdefault(name, [])
                against = [into, self.every] if kind == "g" else [into, self.unnamed, self.every]
                if kind == "a":
                    self.fields.append(entry)
                    if rest[0] is not None:
                        against.append(self.objects.get(rest[0], []))
                        self.holders.setdefault(rest[0], []).append(entry)
            for others in against:
                for other, other_writes, other_site in others:
                    if other != thread and (writes or other_writes):
                        self.explorer.activate(site)
                        self.explorer.activate(other_site)
            into.append(entry)
            self.all.append(entry)


class _Explorer:
    """What the search for one call's schedules has learnt so far."""

    def __init__(self, is_whole: bool = False) -> None:
        # Whether every order is being run, with sleep sets, and not a bounded number of switches.
        self.is_whole = is_whole
        # The sites where a switch is tried.
        self.active: set[_Site] = set()
        # The sites that finished executions went past without trying one.
        self.passed: set[_Site] = set()
        # Set when one of those became active: what was explored so far missed schedules.
        self.is_stale = False
        # For pyv's own tests: a switch is tried everywhere, with nothing left out.
        self.is_brute = False
        # And there with what a step touches not even looked at: at every place a site is.
        self.is_blind = False
        # Set when a pool was handed more work than it has threads, so some of it waits for a
        # thread to be free: from then on, which thread is free first is something to try.
        self.queues = False
        # Set when a thread asked what time it is. From then on a wait with a time limit counts
        # as reading the clock where it begins, and as setting it where it runs out.
        self.is_timed = False

    def activate(self, site: _Site) -> None:
        if site not in self.active:
            self.active.add(site)
            if site in self.passed:
                self.is_stale = True


class _Entry:
    """One place of an execution where more than one thread could have run."""

    __slots__ = ("options", "pick", "staying", "site", "footprints", "asleep", "tried", "wanted", "is_clean")

    def __init__(self, options: tuple[int, ...], pick: int, staying: int | None, site: _Site | None, footprints: dict[int, tuple[Any, ...]], asleep: frozenset[int]) -> None:
        # The threads that could run, the one picked, and the one that was running if it could
        # have carried on (so picking another was a preemption).
        self.options, self.pick, self.staying = options, pick, staying
        # The site the running thread was at. None where it had to stop or a lock was involved.
        self.site = site
        # What each thread was about to do, and the threads there was no use picking: what they
        # would do next was tried before and nothing since has got in its way.
        self.footprints, self.asleep = footprints, asleep
        self.tried = [pick]
        # When every order is run: the threads worth picking here, which are the one picked
        # and those whose next operation was later seen to conflict with what came of it.
        self.wanted = {pick}
        # Whether the running thread touched nothing between the choice before this and this.
        self.is_clean = True


_NOTHING: tuple[Any, ...] = ((), False, False)


class _Thread:
    """One thread the scheduler runs: the calling thread, or one the call started."""

    __slots__ = ("number", "scheduler", "token", "finished", "waiting", "what", "timed", "timed_out", "due", "raw", "pending", "is_taking", "again", "managers", "context", "backs", "doing", "seen", "looked")

    def __init__(self, number: int, scheduler: "_Scheduler") -> None:
        self.number, self.scheduler = number, scheduler
        # Held by whoever keeps this thread from running. The thread runs once it gets it.
        self.token = _real_lock()
        self.token.acquire()
        self.finished = False
        # What the thread waits for, as a function that says whether the wait is over.
        self.waiting: Callable[[], bool] | None = None
        self.what = ""
        self.timed = self.timed_out = False
        self.due = math.inf  # when that wait runs out
        # Above zero while the thread does something of Python's own that must really block.
        self.raw = 0
        # What the thread will touch when it next runs.
        self.pending: tuple[Any, ...] = ()
        self.is_taking = False  # whether that is to take a lock, for as long as it needs
        # Works that out anew: what an object holds, and so what printing or comparing it
        # touches, may have changed since the thread was stopped.
        self.again: Callable[[], tuple[Any, ...]] | None = None
        # For each `with` block the thread is in, what leaving it touches.
        self.managers: list[tuple[Any, ...]] = []
        # What the thread last set out to touch. A wait inside one of Python's own events,
        # queues or futures goes on to touch the same when it is over.
        self.context: tuple[Any, ...] = ()
        # The calls of the user's code made from inside code that is not followed, such as
        # the function a cache was given: each with what the code around it touches.
        self.backs: list[tuple[Any, ...]] = []
        # The step the thread is in, which is over when it next stops: what it was to touch,
        # and whether it frees or takes a lock. And what code of a library's was seen to touch
        # in it, and how much of that there was.
        self.doing: tuple[Any, ...] = _NOTHING
        self.seen: dict[tuple[Any, ...], None] = {}
        self.looked = 0


# Where Python keeps the finalizers there are.
_FINALIZERS = getattr(weakref.finalize, "_registry", None)

_ACTIVE: "_Scheduler | None" = None


def _me() -> _Thread | None:
    """The running thread, when a scheduler is running it."""
    scheduler = _ACTIVE
    if scheduler is None:
        return None
    found = scheduler.by_ident.get(_ident())
    return None if found is None or found.raw else found


@functools.lru_cache(maxsize=4096)
def _exits(code: Any) -> frozenset[int]:
    """Where a generator is left: at each `yield`, and at its end."""
    names = ("YIELD_VALUE", "RETURN_VALUE", "RETURN_CONST")
    return frozenset(item.offset for item in dis.get_instructions(code) if item.opname in names)


class _Scheduler:
    def __init__(self, prefix: tuple[int, ...], explorer: _Explorer, inherited: list[_Entry]) -> None:
        self.prefix, self.explorer, self.inherited = prefix, explorer, inherited
        self.log = _Log(explorer)
        self.trail: list[_Entry] = []
        # The sites this execution went past without a switch being tried there.
        self.passed: set[_Site] = set()
        # The threads there is no use picking, each with what it is about to do.
        self.asleep: dict[int, tuple[Any, ...]] = {}
        # Set when only such threads could run: the execution repeats one already made.
        self.is_repeat = False
        # The waits with a time limit that ran out early, and the threads that can go on
        # only by one doing so. `late` is set when one is picked because nothing else can run.
        self.early = 0
        self.naps = 0
        self.spare: set[int] = set()
        self.late = False
        self.threads: list[_Thread] = []
        self.started: list[threading.Thread] = []
        self.by_ident: dict[int, _Thread] = {}
        self.held: set[_Lock] = set()
        # The number of the thread whose own code took each lock last, by the lock's id.
        self.takers: dict[int, int] = {}
        self.records: dict[int, _Record] = {}  # by the id of the frame
        self.aborting = False
        self.failure: BaseException | None = None
        self.in_thread = False
        # Threads that are to go on from a generator's `yield` before another may run.
        self.owed: set[int] = set()
        # Set once the call has returned, and then once only daemon threads that wait are left.
        self.is_returned = self.is_over = False
        # A reason the run itself can't go on, which is no fault of the code under check.
        self.fatal: BaseException | None = None
        self.steps = 0
        self.base: Any = None
        self.is_detached = False
        # Operations made since the last choice was noted, at places where there was none.
        self.unseen = 0
        # When every order is run: what happened before what. Each thread has a clock, which
        # for every thread says how many of its operations came before this thread's next; the
        # last operation of each kind a thread made, with its number, the clock after it,
        # the choice that led to it and its place in the story; and that choice, until an operation has been made since.
        self.is_whole = explorer.is_whole
        self.clocks: dict[int, dict[int, int]] = {0: {}}
        self.last: dict[int, dict[tuple[Any, ...], tuple[Any, ...]]] = {0: {}}
        # Every operation so far, in order: its thread, its number, the clock after it, what it touched.
        self.story: list[tuple[int, int, dict[int, int], tuple[Any, ...]]] = []
        self.fresh: _Entry | None = None
        # The number of the first operation that choice led to: a thread that starts another
        # or has seen one end in the middle of what is one step goes on without a new choice.
        self.first = 0
        self.depends: dict[tuple[Any, ...], bool] = {}

    def adopt(self) -> _Thread:
        found = _Thread(len(self.threads), self)
        self.threads.append(found)
        return found

    def fail(self, error: BaseException) -> None:
        if self.failure is None:
            self.failure = error

    # Tracing: a place to switch before each bytecode of the user's own code that matters.

    def tracer(self, frame: Any, event: str, argument: Any) -> Any:
        if event == "call":
            code = frame.f_code
            table = _TABLES[id(code)] if id(code) in _TABLES else _table(code)
            if table is not None:
                frame.f_trace = self.local
                frame.f_trace_opcodes = True
                frame.f_trace_lines = False
                record = self.records.get(id(frame))
                if record is not None and code.co_flags & 0x2A0 and _is_resumed(frame):
                    record.frame = frame
                elif code.co_flags & 0x2A0 and (_is_resumed(frame) or code.co_code[max(frame.f_lasti, 0)] == _MADE_GENERATOR):
                    self.records[id(frame)] = _paused(frame, _TABLES[id(code)] or {})
                else:
                    self.records[id(frame)] = _Record(frame)
                me = self.by_ident.get(_ident())
                if me is not None and not me.raw:
                    # Not called by the user's own code, which would have touched nothing in
                    # calling: something in between did, and goes on when this returns.
                    after = self.reach((), frame.f_back) if frame.f_back is not None else ()
                    if after or me.context:
                        me.backs.append((frame, after or me.context))
                    me.context = ()
                return self.local
            caller = frame.f_back
            if caller is not None and _TABLES.get(id(caller.f_code)) is not None:
                self.leave(frame, code)
            return self.enter(frame, code)
        return None

    def enter(self, frame: Any, code: Any) -> Any:
        """Code that is not the user's begins to run. A library's is not stopped inside of, and
        what it touches is noted, as part of the step it runs in."""
        me = self.by_ident.get(_ident())
        if me is None or me.raw or me.looked > _LIBRARY_LIMIT or not _is_library(code, frame.f_globals.get("__name__")):
            return None
        if code.co_name in _DROPPED and frame.f_globals.get("__name__") in ("weakref", "_weakrefset"):
            return None  # Python's own notes of what is still there, kept as objects are dropped
        caller = frame.f_back
        if caller is not None and frame.f_globals.get("__name__") == "_weakrefset" and caller.f_code.co_filename.startswith(_SYNC_FILES):
            return None  # Python's list of the threads there are
        if caller is not None and caller.f_code is not _Pool._work.__code__:
            if caller.f_code.co_filename.startswith(_OWN_FILES[0]) or (
                id(caller) not in self.records and _is_library(caller.f_code, caller.f_globals.get("__name__"))
            ):
                return None  # called by pyv itself, or by code that is not looked at
        _extras.add("library")
        _library_table(code)
        record = self.records.get(id(frame))
        if record is not None and code.co_flags & 0x2A0 and _is_resumed(frame):
            record.frame = frame
        else:
            self.records[id(frame)] = _Record(frame)
        # In this order: asking for bytecodes does nothing to a frame that is not traced yet.
        frame.f_trace = self.within
        frame.f_trace_opcodes = True
        frame.f_trace_lines = False
        if not any(access in me.doing[0] for access in (_LIBRARY, _HEAP_WRITE, _EVERY)) and len(self.threads) > 1 and not self.aborting:
            # It was not to be told that the step would come to this: a finalizer, say.
            me.context = self.reach(me.doing[0], frame)
            self.arrive(me, me.context, _INTO)
        return self.within

    def within(self, frame: Any, event: str, argument: Any) -> Any:
        """Follows a library's code from one bytecode to the next."""
        if event == "opcode":
            site = _LIBRARY_TABLES[id(frame.f_code)].get(frame.f_lasti)
            me = self.by_ident.get(_ident())
            if site is None or me is None or me.raw or self.aborting:
                return self.within
            me.looked += 1
            if me.looked > _LIBRARY_LIMIT:
                me.seen[_HEAP_WRITE] = None
                frame.f_trace_opcodes = False
                return None
            record = self.records.get(id(frame))
            if record is None or record.frame is not frame:
                record = self.records[id(frame)] = _Record(frame)
            footprint = site.fixed
            if footprint is None:
                was = me.managers
                me.managers = record.managers
                try:
                    footprint = _footprint(site, record, me)
                except Exception:
                    footprint = (_EVERY,)
                me.managers = was
            record.touching = _known(footprint)
            for access in record.touching:
                me.seen[access] = None
            if site.gives is not None or site.kind == "iterate":
                self.keep(site, record, footprint)
            for offset in site.frees:
                record.made.pop(offset, None)
        elif event == "exception":
            record = self.records.get(id(frame))
            if record is not None:
                record.made.clear()
        elif event == "return":
            self.returns(frame, argument)
        return self.within

    def leave(self, frame: Any, code: Any) -> None:
        """The user's code calls code that is not followed, and may not have looked like it: a
        property of a library's class reads as an attribute, `a[b]` runs a method. What that
        code touches can't be told, so unless the thread said so already it does now."""
        if code.co_name in _DROPPED:
            module = frame.f_globals.get("__name__")
            if code.co_name == "__del__" or module in ("weakref", "_weakrefset"):
                return  # an object was dropped, which can happen between any two bytecodes
        me = self.by_ident.get(_ident())
        if _is_own(code):
            if code.co_filename.startswith(_SYNC_FILES) and code.co_argcount == 1 and me is not None and not me.raw:
                # `barrier.n_waiting`, say. A method says where it stops, and a property doesn't.
                owner = frame.f_locals.get(code.co_varnames[0])
                if _is_property(type(owner), code):
                    me.context = (("o", _key(owner), True),)
                    self.arrive(me, me.context, _INTO)
            return
        if code is weakref.finalize.__init__.__code__ and me is not None and any(access[1] == id(_FINALIZERS) for access in me.context):
            return
        # Code of a library's: run in one piece.
        _extras.add("library")
        if me is None or me.raw or _LIBRARY in me.context or _HEAP_WRITE in me.context or _EVERY in me.context:
            return
        module = frame.f_globals.get("__name__") or ""
        if module in _HARMLESS and code.co_name != "__get__":
            return
        if code.co_filename.startswith("<") and (module.startswith("namedtuple_") or _is_project(module)):
            return  # a method written for a dataclass or a named tuple, whose values the call reads
        name = _field_given(code)
        if name is not None and name in getattr(frame.f_locals.get(code.co_varnames[0]), "__dict__", ()):
            me.context = (*me.context, ("a", name, False, None))
        else:
            me.context = (*me.context, _LIBRARY if _is_library(code, module) else _HEAP_WRITE)
        self.arrive(me, me.context, _INTO)

    def local(self, frame: Any, event: str, argument: Any) -> Any:
        if event == "opcode":
            if self.owed:
                late = self.by_ident.get(_ident())
                if late is not None and late.number in self.owed:
                    self.owed.discard(late.number)
                    if not late.raw and not self.aborting:
                        self.arrive(late, late.context, _BACK)
            site = _TABLES[id(frame.f_code)].get(frame.f_lasti)  # type: ignore[union-attr]
            if site is not None:
                me = self.by_ident.get(_ident())
                if me is not None and not me.raw:
                    record = self.records.get(id(frame))
                    if record is None or record.frame is not frame:
                        record = self.records[id(frame)] = _Record(frame)
                    footprint = site.fixed
                    again = None
                    if footprint is None:
                        footprint = self.look(site, record, me)
                        if site.kind not in _SETTLED_KINDS:
                            again = functools.partial(self.look, site, record, me)
                    me.context = footprint
                    if footprint or self.explorer.is_blind:
                        self.arrive(me, footprint, site, again=again)
                    record.touching = _known(me.context)
                    if site.gives is not None or site.kind == "iterate":
                        self.keep(site, record, me.context)
                    for offset in site.frees:
                        record.made.pop(offset, None)
            elif frame.f_code.co_flags & 0x20 and frame.f_lasti in _exits(frame.f_code):
                self.exits(frame)
        elif event == "exception":
            record = self.records.get(id(frame))
            if record is not None:
                record.made.clear()
        elif event == "return":
            self.returns(frame, argument)
            me = self.by_ident.get(_ident())
            if me is not None and me.backs and me.backs[-1][0] is frame:
                # Back in the code that called this, which pyv doesn't follow: what it does
                # with the answer is a step of its own, and another thread can come before it.
                me.context = me.backs.pop()[1]
                if not me.raw and not self.aborting:
                    if frame.f_code.co_flags & _RESUMABLE:
                        # Python has not left the generator yet. Another thread that went on
                        # with it here would find it neither running nor waiting, and crash
                        # Python 3.13.
                        self.owed.add(me.number)
                    else:
                        self.arrive(me, me.context, _BACK)
        return self.local

    def exits(self, frame: Any) -> None:
        """A generator is about to be left, by a `yield` or its end. Until then another thread
        that goes on with it is told that it is running, so this touches the generator, as the
        step that went into it did."""
        me = self.by_ident.get(_ident())
        if me is None or me.raw:
            return
        if me.backs and me.backs[-1][0] is frame:
            touched = me.backs[-1][1]
        else:
            record = self.records.get(id(frame.f_back))
            touched = record.touching if record is not None and record.frame is frame.f_back else ()
        if touched:
            me.context = touched
            self.arrive(me, touched, _BACK)

    def reach(self, footprint: tuple[Any, ...], frame: Any = None) -> tuple[Any, ...]:
        """What a step touches that begins at something pyv's own code does, a lock being taken
        or a thread waited for. When a library's code did that the step goes on with whatever
        that code does next, up to the user's."""
        frame = frame or sys._getframe(1)
        found: dict[tuple[Any, ...], None] = {}
        while frame is not None and frame is not self.base:
            code = frame.f_code
            record = self.records.get(id(frame))
            if _TABLES.get(id(code)) is not None:
                if found:
                    found.update(dict.fromkeys(record.touching if record is not None else ()))
                break
            if _is_library(code, frame.f_globals.get("__name__")):
                found[_LIBRARY] = None
                if record is not None:
                    found.update(dict.fromkeys(record.touching))
            frame = frame.f_back
        return (*footprint, *found)

    def look(self, site: _Site, record: _Record, me: _Thread) -> tuple[Any, ...]:
        """What the step a thread is at is about to touch."""
        try:
            return _footprint(site, record, me)
        except PyvUnsupportedError as error:
            self.stop(me, error)
        except Exception:
            pass
        return (_EVERY,)

    def keep(self, site: _Site, record: _Record, footprint: tuple[Any, ...]) -> None:
        """Keeps what a step is about to give, for the steps that work on it. No other thread
        runs between this and the step."""
        try:
            if site.kind == "iterate":
                record.loops[site.offset] = _again(site, record) or _round(_value(site.a, record))
            elif site.kind == "exit":
                record.made[site.offset] = None if footprint else (None, None)
            else:
                record.made[site.offset] = _made(site.gives, record)  # type: ignore[arg-type]
        except Exception:
            record.made.pop(site.offset, None)
            record.loops.pop(site.offset, None)

    def returns(self, frame: Any, answer: Any) -> None:
        """A function of the user's returns, or a generator of theirs yields."""
        code = frame.f_code
        if code.co_flags & 0x2A0:
            record = self.records.get(id(frame))
            if record is not None:
                record.made.clear()
                record.frame = None
            return
        self.records.pop(id(frame), None)
        caller = frame.f_back
        record = self.records.get(id(caller)) if caller is not None else None
        if caller is None or record is None or record.frame is not caller:
            return
        at = caller.f_lasti
        awaited = record.made.get(at)
        if type(awaited) is _Awaited and awaited.code is code:
            record.made[at] = _unwrap(answer)
        elif code.co_name == "__exit__" and awaited is not None:
            site = (_TABLES.get(id(caller.f_code)) or _LIBRARY_TABLES.get(id(caller.f_code)) or {}).get(at)
            if site is not None and site.kind == "exit":
                record.made[at] = _unwrap(answer)
        awaited = record.loops.get(at)
        if type(awaited) is _Awaited and awaited.code is code:
            found = _round(answer)
            found = found if type(found) is tuple else ((("o", id(answer), True),), False)
            # An iterator of a class with an `__iter__` in Python may give another one: see `_again`.
            raw = next((vars(base)["__iter__"] for base in type(answer).__mro__ if "__iter__" in vars(base)), None)
            record.loops[at] = (*found, "asks") if type(raw) is FunctionType else found

    def follow(self) -> None:
        """Starts tracing the thread this is called in."""
        sys.settrace(self.tracer)

    def trace_caller(self) -> None:
        """Starts tracing the calling thread, the frames it is already in included."""
        self.follow()
        frame: Any = sys._getframe(1)
        found: list[list[tuple[Any, ...]] | None] = []
        while frame is not None and frame is not self.base:
            code = frame.f_code
            table = _TABLES[id(code)] if id(code) in _TABLES else _table(code)
            is_library = table is None and _is_library(code, frame.f_globals.get("__name__"))
            if is_library:
                table = _library_table(code)
            if table is not None:
                frame.f_trace = self.within if is_library else self.local
                frame.f_trace_opcodes = True
                frame.f_trace_lines = False
                self.records[id(frame)] = _under_way(frame, table)
                if not is_library:
                    found.append(_open_withs(frame, table))
            frame = frame.f_back
        # The `with` blocks the thread was in before anyone looked, outermost first.
        me = self.threads[0]
        if all(blocks is not None for blocks in found):
            me.managers = [block for blocks in reversed(found) for block in blocks or ()] + me.managers

    # Choosing who runs.

    def abort(self, me: _Thread | None) -> None:
        """Throws the execution away: every thread that waits its turn is woken to unwind."""
        self.aborting = True
        for other in self.threads:
            if other is not me and not other.finished:
                try:
                    other.token.release()
                except RuntimeError:
                    pass

    def stop(self, me: _Thread | None, reason: BaseException | None = None) -> None:
        if reason is not None:
            self.fatal = reason
        self.abort(me)
        raise _Abort

    def stuck(self) -> str:
        waits = [
            f"{'the call' if item.number == 0 else f'thread {item.number}'} waits for {item.what}"
            for item in self.threads
            if not item.finished
        ]
        return "nothing can run: " + "; ".join(waits)

    def waits(self) -> list[str]:
        """The line of the user's own that each thread is at, for those that aren't over."""
        from ..search.places import waits_at

        frames = sys._current_frames()
        found = []
        for ident, item in self.by_ident.items():
            line = waits_at(self.outward(frames.get(ident)))
            if line is not None and not item.finished:
                found.append((item.number, line))
        return [f"{'the call' if number == 0 else f'thread {number}'}: {line}" for number, line in sorted(found)]

    def outward(self, frame: Any) -> Iterator[Any]:
        """A frame and those that led to it, as far as the call under check."""
        while frame is not None and frame is not self.base:
            yield frame
            frame = frame.f_back

    def count(self, me: _Thread | None) -> None:
        self.steps += 1
        if self.steps > _STEP_LIMIT:
            self.stop(
                me,
                PyvIncompleteError(
                    f"pyv stopped a call whose threads were still running after {_STEP_LIMIT:,} steps: a "
                    "thread that waits by going round a loop has to sleep or wait on a lock in it, and a thread "
                    "that is never done, such as a daemon that wakes up now and then, has to be ended in the same step"
                    + (f". {STILL}" if getattr(_keeper(), "is_asked", False) else "")
                ),
            )

    def runnable(self) -> list[int]:
        """The threads that can go on. One whose wait has a time limit can, by running out of
        time, a few times in an execution: `spare` has those."""
        found = []
        self.spare.clear()
        for item in self.threads:
            if item.finished:
                continue
            if item.waiting is None or item.waiting():
                found.append(item.number)
            elif item.timed and self.early < EARLY:
                found.append(item.number)
                self.spare.add(item.number)
        return found

    def decide(self, me: _Thread, options: list[int], can_stay: bool, is_active: bool, site: _Site | None, yielding: bool = False) -> _Thread:
        """Picks the thread that runs next where more than one can, and notes the choice."""
        position, mine = len(self.trail), me.number
        entry: _Entry | None = None
        if position < len(self.prefix):
            pick = self.prefix[position]
            if pick not in options:
                self.stop(
                    me,
                    PyvPythonError(
                        f"The threads ran differently this time: thread {pick} was to run next, and only "
                        f"{', '.join(map(str, options))} could. Something the call depends on is outside "
                        "the state pyv keeps"
                    ),
                )
            if position < len(self.inherited):
                entry = self.inherited[position]
                if entry.options != tuple(options):
                    self.stop(
                        me,
                        PyvPythonError(
                            "The threads ran differently this time: other threads could run than before. "
                            "Something the call depends on is outside the state pyv keeps"
                        ),
                    )
                entry.pick = pick
                if self.explorer.is_whole:
                    # The threads tried here before this one have nothing new to show until
                    # something gets in the way of what they were about to do.
                    # What they are about to do is read off them now: an object is not the
                    # same object from one execution to the next.
                    for earlier in entry.tried[:-1]:
                        thread = self.threads[earlier]
                        if thread.again is not None:
                            thread.pending = thread.again()
                        self.asleep[earlier] = thread.pending
        elif can_stay and not is_active:
            pick = mine
        else:
            awake = [number for number in options if number not in self.asleep] if self.asleep else options
            if not awake:
                self.is_repeat = True
                self.stop(me)
            if self.spare:
                # A wait runs out early only where the search asks for it.
                awake = [number for number in awake if number not in self.spare] or sorted(awake, key=lambda number: self.threads[number].due)
            if can_stay and mine in awake:
                pick = mine
            else:
                # After a sleep the next thread along goes, so threads that poll each get a turn.
                later = [number for number in awake if number > mine]
                pick = later[0] if yielding and later else awake[0]
        if entry is None:
            footprints = {number: self.threads[number].pending for number in options}
            entry = _Entry(tuple(options), pick, mine if can_stay else None, site, footprints, frozenset(self.asleep))
        entry.is_clean = not self.unseen
        self.unseen = 0
        self.trail.append(entry)
        self.fresh, self.first = entry, 0
        return self.threads[pick]

    def hand_over(self, me: _Thread, chosen: _Thread) -> None:
        if chosen is me:
            return
        chosen.token.release()
        me.token.acquire()
        if self.aborting:
            raise _Abort

    def wake(self, footprint: tuple[Any, ...]) -> None:
        """A thread is about to do something: the threads it gets in the way of are worth
        picking again."""
        for number in [number for number, other in self.asleep.items() if not _independent(other, footprint)]:
            del self.asleep[number]

    def is_dependent(self, one: tuple[Any, ...], other: tuple[Any, ...]) -> bool:
        found = self.depends.get((one, other))
        if found is None:
            found = self.depends[(one, other)] = not _independent(one, other)
        return found

    def race(self, me: _Thread, footprint: tuple[Any, ...], is_taking: bool = False) -> None:
        """A thread is about to do something. Where another thread did something that
        conflicts with it, and neither had to come first, the other order is worth running
        too: this thread is wanted at the choice that led to the other's operation.
        `is_taking` says that it takes a lock, and waits for as long as that needs."""
        mine = self.clocks[me.number]
        for number, made in self.last.items():
            if number == me.number:
                continue
            seen = mine.get(number, 0)
            latest = None
            for (other, is_release), (count, _, entry, at, first) in made.items():
                # Freeing a lock comes before the taking of it that it makes possible: the
                # two can't be swapped, so the race is with whoever took the lock. Anything
                # else can come before the lock is freed, and find it held: a try that
                # doesn't wait, a wait with a time limit, `locked()`.
                if count > seen and not (is_release and is_taking) and (latest is None or count > latest[0]) and self.is_dependent(other, footprint):
                    latest = (count, entry, at, first)
            if latest is not None and latest[1] is not None:
                entry = latest[1]
                if me.number in entry.options:
                    entry.wanted.add(me.number)
                else:
                    entry.wanted.update(entry.options)
                # That does nothing if this thread is asleep there, and it need not be the one
                # to go first: what a third thread did since may have to come before it.
                firsts = self.firsts(number, latest[3], latest[2], me, footprint)
                if firsts.isdisjoint(entry.wanted) and firsts.isdisjoint(entry.asleep):
                    able = sorted(firsts.intersection(entry.options))
                    entry.wanted.update(able[:1] or entry.options)

    def firsts(self, number: int, count: int, at: int, me: _Thread, footprint: tuple[Any, ...]) -> set[int]:
        """The threads that can go first in an order where this thread's operation comes before
        one that was done, of thread `number`, whose `count`th was the first of that step: of what
        was done since without needing that one, and then this, whatever has nothing before it that
        it needs. All such orders are run if any one of these threads is picked, or has been."""
        since = [item for item in self.story[at + 1 :] if item[2].get(number, 0) < count]
        found: set[int] = set()
        seen: set[int] = set()
        for place, (thread, _, clock, _) in enumerate(since):
            if thread not in seen:
                seen.add(thread)
                if not any(clock.get(other, 0) >= nth for other, nth, _, _ in since[:place]):
                    found.add(thread)
        mine = self.clocks[me.number]
        if me.number not in seen and not any(
            mine.get(other, 0) >= nth or self.is_dependent(did, footprint) for other, nth, _, did in since
        ):
            found.add(me.number)
        return found

    def did(self, me: _Thread, footprint: tuple[Any, ...], is_release: bool = False, is_taking: bool = False) -> None:
        """A thread goes on to do what it was about to. The step is over, and is put in its
        place among the others, when the thread next stops: only then is it known what code of
        a library's touched in it, and until then no other thread runs."""
        me.pending = ()
        me.seen.clear()
        me.looked = 0
        me.doing = (footprint, is_release, is_taking)

    def settle(self, me: _Thread, is_going_on: bool = False) -> None:
        """What a thread did so far takes its place among the operations of all threads. The
        step is over, unless `is_going_on`."""
        footprint, is_release, is_taking = me.doing
        me.doing = (footprint, False, False) if is_going_on and _LIBRARY in footprint else _NOTHING
        if _LIBRARY in footprint or me.seen:
            is_release = is_release and not me.seen
            footprint = tuple(dict.fromkeys((*_known(footprint), *me.seen)))
            me.seen.clear()
        if not footprint:
            return
        if self.asleep:
            self.wake(footprint)
        if not self.is_whole:
            return
        self.race(me, footprint, is_taking)
        mine = self.clocks[me.number]
        for number, made in self.last.items():
            if number != me.number:
                for (other, _), (count, clock, *_) in made.items():
                    if count > mine.get(number, 0) and self.is_dependent(other, footprint):
                        for thread, value in clock.items():
                            if value > mine.get(thread, 0):
                                mine[thread] = value
        count = mine[me.number] = mine.get(me.number, 0) + 1
        clock = dict(mine)
        self.first = self.first or count
        self.last[me.number][(footprint, is_release)] = (count, clock, self.fresh, len(self.story), self.first)
        self.story.append((me.number, count, clock, footprint))
        if not is_going_on:
            self.fresh = None

    def arrive(self, me: _Thread, footprint: tuple[Any, ...], site: _Site | None = None, is_release: bool = False, is_taking: bool = False, again: Callable[[], tuple[Any, ...]] | None = None, free: Callable[[], bool] | None = None) -> None:
        """A thread is about to touch something. Another may run first, if that could matter.
        `again` works out anew what it is about to touch. `free` says, for a thread that takes
        a lock and waits for as long as that needs, whether the lock is free: should another
        take it first, this thread can't run until it is."""
        if self.aborting or len(self.threads) == 1:
            return
        self.settle(me)
        self.count(me)
        me.pending, me.is_taking = footprint, is_taking
        if self.is_whole:
            if _LIBRARY not in footprint:
                self.race(me, footprint, is_taking)
        elif site is not None:
            self.log.add(me.number, site, footprint)
        options = self.runnable()
        if len(options) > 1:
            is_active = self.is_whole or site is None or site in self.explorer.active or self.explorer.is_brute
            if not is_active:
                self.passed.add(site)  # type: ignore[arg-type]
            chosen = self.decide(me, options, True, is_active, site)
            if chosen is not me:
                me.again = again
                me.waiting, me.what = free, "a lock"
                try:
                    self.hand_over(me, chosen)
                finally:
                    me.again = me.waiting = None
                if again is not None:
                    footprint = me.context = again()
        else:
            self.unseen += 1
        self.did(me, footprint, is_release, is_taking)

    def choose(self, me: _Thread) -> _Thread:
        """Picks who runs when the running thread can't: it waits, or it is over."""
        self.settle(me)
        self.count(me)
        runnable = self.runnable()
        if not runnable:
            timed = [item for item in self.threads if not item.finished and item.timed]
            if not timed:
                if self.is_whole:
                    # What these threads wait to do they never will, here. Had they come before
                    # what is in their way, they would have.
                    for item in self.threads:
                        if not item.finished and item.pending:
                            self.race(item, _known(item.pending), item.is_taking)
                if not self.is_returned or not self.ends_daemons(me):
                    self.fail(ThreadDeadlock(self.stuck(), self.waits()))
                    self.stop(me)
                self.is_over = True
                runnable = self.runnable()
            else:
                # Nothing else can happen, so a wait with a time limit ends: the first to run out.
                runnable = [min(timed, key=lambda item: item.due).number]
                self.late = True
        if len(runnable) == 1 and runnable[0] in self.asleep:
            self.is_repeat = True
            self.stop(me)
        return self.decide(me, runnable, False, True, None)

    def ends_daemons(self, me: _Thread) -> bool:
        """Whether all that is left of a step whose call has returned is daemon threads that
        wait. They are ended there, as a worker waiting for its next job is. That unwinds them,
        so it is done only where doing so runs no code of the user's and frees no lock of theirs."""
        left = [item for item in self.threads[1:] if not item.finished]
        objects = {found._pyv: found for found in self.started if getattr(found, "_pyv", None) is not None}  # type: ignore[attr-defined]
        if not left or not all(item in objects and objects[item].daemon for item in left):
            return False
        frames = sys._current_frames()
        numbers = {thread: ident for ident, thread in self.by_ident.items()}
        for item in left:
            frame = frames.get(numbers.get(item, 0))
            is_plain = frame is not None and not any(self.takers.get(id(lock)) == item.number and lock._real.locked() for lock in self.held)
            while is_plain and frame is not None:
                if is_project_file(frame.f_code.co_filename):
                    spans = dis._parse_exception_table(frame.f_code)  # type: ignore[attr-defined]
                    is_plain = not any(span.start <= frame.f_lasti < span.end for span in spans)
                frame = frame.f_back
            if not is_plain:
                self.stop(
                    me,
                    PyvUnsupportedError(
                        f"pyv can't follow thread {item.number} past the step that started it: it is a daemon "
                        f"thread that still waits for {item.what} when the call has returned, inside a `with`, a "
                        "`try` or a lock it holds. End it in the same step, such as by handing it a value that "
                        "tells it to stop, or start and stop it in one action"
                    ),
                )
        _extras.add("ended")
        return True

    def pause(self, me: _Thread, due: float) -> None:
        """A thread that sleeps lets the others go first. Were it free to carry on instead, a
        loop that sleeps until something changes could be gone round without end. The clock moves on
        only where no thread was started: which of several ends its sleep first would be one more
        thing to try every order of, in every model that sleeps."""
        if self.aborting:
            return
        if len(self.threads) == 1:
            _pass(due)
            return
        self.settle(me)
        self.count(me)
        options = self.runnable()
        if options == [me.number]:
            return
        me.pending = self.reach(())
        # The others may be slow, so the sleep can also end before any of them has gone on: a
        # few times in an execution, and only where the search asks for it.
        if self.naps < EARLY:
            self.spare.add(me.number)
        else:
            options.remove(me.number)
            _extras.add("early")
        chosen = self.decide(me, options, False, True, None, True)
        self.naps += chosen is me
        pending = me.pending
        self.hand_over(me, chosen)
        self.did(me, pending)

    def wait(self, me: _Thread, is_over: Callable[[], bool], what: str, timed: Any = False, footprint: tuple[Any, ...] = (), is_taking: bool = False) -> bool:
        """Keeps a thread from running until `is_over()`. `timed` is the time limit of the wait
        in seconds, True for one of no known length, or False. Returns False when the wait
        ran out of time."""
        if self.aborting:
            raise _Abort
        if is_over():
            return True
        is_brief = type(timed) in (int, float) and timed < _MOMENT and _keeper() is not None
        if self.explorer.is_timed and type(timed) in (int, float):
            # When it runs out depends on when it begins, so that is a step of its own.
            footprint = (*(footprint or self.reach(())), _CLOCK_SET if is_brief else _CLOCK_READ)
            self.arrive(me, footprint, _ASKED)
            if is_over():
                return True
        due, now = _due(timed), _clock()
        if is_brief:
            _pass(math.nextafter(now, math.inf) if timed > 0 and due == now else due)
            return False
        is_timed = timed is not False and timed is not None
        footprint = footprint or self.reach(())
        if self.explorer.is_timed and due < math.inf:
            footprint = (*footprint, _CLOCK_SET)
            self.log.add(me.number, _RAN_OUT, (_CLOCK_SET,))
        self.settle(me)
        me.waiting, me.what, me.timed, me.timed_out, me.due = is_over, what, is_timed, False, due
        me.pending, me.is_taking = footprint, is_taking
        if self.is_whole and footprint:
            self.race(me, _known(footprint), is_taking)
        try:
            self.hand_over(me, self.choose(me))
        finally:
            me.waiting, me.timed, me.due = None, False, math.inf
        if not is_over():
            # Picked to go on with nothing to go on for: its time ran out.
            me.timed_out = True
            if self.late:
                self.late = False
            else:
                self.early += 1
                if self.early == EARLY:
                    _extras.add("early")
            _pass(due)
        if footprint:
            self.unseen += 1
        self.did(me, footprint, False, is_taking)
        return not me.timed_out

    # The life of a thread the call starts.

    def body(self, me: _Thread, run: Callable[[], Any], foreign: tuple[Any, ...] = ()) -> None:
        self.by_ident[_ident()] = me
        me.token.acquire()
        if not self.aborting:
            self.follow()
            try:
                if foreign:
                    # What the thread runs is not the user's own function (a cache around
                    # it, say): what that does before and after calling the user's is a step.
                    me.context = foreign
                    self.arrive(me, me.context, _BACK)
                run()
                # Whether it is over is something another thread can ask.
                self.arrive(me, (("o", id(me), True),), _FINISH)
            except _Abort:
                pass
            except SystemExit:
                pass  # how a thread ends itself, which Python lets pass too: the rest goes on
            except BaseException as error:
                # Python ends this thread and lets the rest go on. It doesn't undo what the step
                # did, so this is never a way to turn the call down.
                if not (isinstance(error, Exception) and isinstance(error, may_raise)):
                    self.in_thread = self.in_thread or self.failure is None
                    self.fail(error)
            finally:
                sys.settrace(None)
        me.finished = True
        self.by_ident.pop(_ident(), None)
        if self.aborting:
            return
        try:
            chosen = self.choose(me)
        except _Abort:
            return
        chosen.token.release()

    def shutdown(self) -> None:
        """Ends every thread the call started and frees what they held."""
        self.abort(None)
        for thread in self.started:
            _real_join(thread)
            _settle(thread)
        for lock in list(self.held):
            lock._free()
        self.held.clear()


def _run(call: Callable[[int], Any], number: int, prefix: tuple[int, ...], explorer: _Explorer, inherited: list[_Entry]) -> tuple[Execution, _Scheduler]:
    global _ACTIVE
    if _ACTIVE is not None:
        raise PyvUnsupportedError("pyv can't run the threads of one call from inside another's")
    global _skipped
    _skipped = 0.0
    learnt = (explorer.queues, explorer.is_timed)
    scheduler = _Scheduler(prefix, explorer, inherited)
    me = scheduler.adopt()
    scheduler.by_ident[_ident()] = me
    scheduler.base = sys._getframe()
    tracing = sys.gettrace()
    error: BaseException | None = None
    # Python looks for rings of dropped objects whenever it has made enough new ones. What then
    # ends, of this execution or of one before it, would run its finalizers in the middle of
    # some step, and not of the same one the next time.
    is_collecting = gc.isenabled()
    gc.disable()
    _ACTIVE = scheduler
    try:
        try:
            call(number)
        except _Abort:
            pass
        except Exception as raised:
            error = raised
        if len(scheduler.threads) > 1 and not scheduler.aborting:
            # The step is over when every thread it started is.
            rest = scheduler.threads[1:]
            scheduler.is_detached = not all(item.finished for item in rest)
            scheduler.is_returned = True
            try:
                scheduler.wait(me, lambda: scheduler.is_over or all(item.finished for item in rest), "its threads to finish")
            except _Abort:
                pass
    finally:
        try:
            scheduler.shutdown()
        finally:
            sys.settrace(tracing)
            _ACTIVE = None
            scheduler.records.clear()
            if is_collecting:
                gc.enable()
    if scheduler.fatal is not None:
        raise scheduler.fatal
    if len(scheduler.trail) < len(prefix) and not scheduler.is_repeat:
        raise PyvPythonError(
            "The threads ran differently this time: the call ended before its schedule did. "
            "Something the call depends on is outside the state pyv keeps"
        )
    schedule = tuple(entry.pick for entry in scheduler.trail)
    if scheduler.in_thread or error is None:
        error = scheduler.failure
    result = Execution(schedule, error, len(scheduler.threads) - 1, scheduler.is_detached, scheduler.in_thread, learnt)
    return result, scheduler


def _next(trail: list[_Entry], explorer: _Explorer, bound: int | None) -> tuple[tuple[int, ...], list[_Entry]] | None:
    """The schedule to run after the one that left this trail: the same up to the last place
    where another thread is still worth picking, and that thread there."""
    used: list[int] = []
    switches = 0
    for entry in trail:
        used.append(switches)
        if entry.staying is not None and entry.pick != entry.staying:
            switches += 1
    active = explorer.active
    for at in range(len(trail) - 1, -1, -1):
        entry = trail[at]
        skipped: tuple[int, ...] = ()
        if bound is not None and not explorer.is_brute:
            if entry.site is not None and entry.site not in active:
                continue
            skipped = _pointless(trail, at, active)
        for other in entry.options:
            if other in entry.tried:
                continue
            if bound is None:
                if other in entry.asleep or other not in entry.wanted:
                    continue
            elif other in skipped or used[at] + (entry.staying is not None and other != entry.staying) > bound:
                continue
            entry.tried.append(other)
            return (*(before.pick for before in trail[:at]), other), trail[: at + 1]
    return None


def _pointless(trail: list[_Entry], at: int, active: set[_Site]) -> tuple[int, ...]:
    """The threads there is no use switching to at a choice, under a bound on switches. When
    the running thread was itself only just picked, at an earlier choice, and has touched
    nothing since that another thread could notice, then switching to a thread now comes to the
    same as having picked that thread there, which is tried anyway and takes no more switches."""
    entry = trail[at]
    running = entry.staying
    if running is None:
        return ()
    while entry.is_clean and at > 0:
        at -= 1
        entry = trail[at]
        if entry.pick != running:
            return ()
        if entry.staying != running:
            # Where the thread was picked. It has done nothing since if it had nothing waiting
            # to be done: it had just been started.
            return entry.options if entry.footprints.get(running) == () else ()
        if entry.site is None or entry.site in active:
            return ()  # it stayed at a place where what it did could be noticed
    return ()


# What the last finished `executions` covered: None when the call started no thread, or the
# bound on switches it ran under (None for every order) and whether threads were left running.
_cover: tuple[int | None, bool, frozenset[str]] | None = None


def cover() -> tuple[int | None, bool, frozenset[str]] | None:
    """What the `executions` that last ran to its end covered, read once: None when the call
    started no thread, or (the bound on switches, None when every order was run; whether the
    call returned with threads still running; what else was left out: "library" when a thread
    ran code outside the user's files, which is not switched inside of, and "early" when
    waits with a time limit ran out early as often as EARLY allows)."""
    global _cover
    found, _cover = _cover, None
    return found


def executions(
    call: Callable[[int], Any],
    reset: Callable[[], None],
    *,
    preemptions: int | None = None,
    limit: int = 10_000,
    budget: int | None = None,
    brute: bool | str = False,
) -> Iterator[Execution]:
    """Makes the call once for each way its threads can be interleaved. `reset()` puts the
    state back before each one, and the state it leaves is there to read after each is yielded.

    With `preemptions` every order is run that takes at most that many switches away from a
    thread that could have carried on. Without, every order is run, and only if that takes more
    than `budget` executions are they run with at most SWITCHES such switches. `cover()` says
    which it was. More than `limit` executions under a bound stop the run. `brute` is for
    pyv's own tests: under a bound, a switch is tried before every operation, and with "blind"
    also before those taken to touch nothing another thread could reach."""
    global _cover
    install()
    _cover = None
    _extras.clear()
    if budget is None:
        budget = BUDGET
    made = [0]
    is_detached = [False]

    def search(explorer: _Explorer, bound: int | None, most: int) -> Iterator[Execution]:
        """Yields the executions. Sets `done` to whether there were no more than `most`."""
        spent = 0
        while True:
            explorer.passed.clear()
            explorer.is_stale = False
            prefix: tuple[int, ...] = ()
            inherited: list[_Entry] = []
            while True:
                if spent >= most:
                    done[0] = False
                    return
                reset()
                result, scheduler = _run(call, made[0], prefix, explorer, inherited)
                made[0] += 1
                spent += 1
                is_detached[0] = is_detached[0] or result.detached
                # One schedule can stand for two orders, when more places to choose at were in view for one.
                if not scheduler.is_repeat and (result.schedule, result.learnt) not in yielded:
                    yielded.add((result.schedule, result.learnt))
                    yield result
                if not result.threads and not scheduler.trail:
                    done[0] = True
                    return
                if explorer.is_stale:
                    break  # a site that earlier executions went past turned out to matter
                explorer.passed |= scheduler.passed
                following = _next(scheduler.trail, explorer, bound)
                if following is None:
                    done[0] = True
                    return
                prefix, inherited = following

    done = [True]
    yielded: set[tuple[tuple[int, ...], tuple[bool, bool]]] = set()
    threads = 0
    bound = preemptions
    if preemptions is None:
        explorer = _Explorer(True)
        simple = search(_Explorer(), 1, budget)
        for count, result in enumerate(search(explorer, None, min(budget, limit)), 1):
            threads = max(threads, result.threads)
            yield result
            if count >= FEW:
                yield from itertools.islice(simple, 1)
        if not done[0]:
            bound = SWITCHES
    if bound is not None:
        explorer = _Explorer()
        explorer.is_brute, explorer.is_blind = bool(brute), brute == "blind"
        for result in search(explorer, bound, limit):
            threads = max(threads, result.threads)
            yield result
        if not done[0]:
            raise PyvIncompleteError(
                f"pyv stopped after {limit:,} ways of interleaving the threads of one call, and there "
                "are more: lower --max-switches, start fewer threads in one call, or do more of the "
                "work under a lock"
            )
    if threads:
        _cover = (bound, is_detached[0], frozenset(_extras))


def replay(call: Callable[[int], Any], schedule: tuple[int, ...], learnt: tuple[bool, bool] = (False, False)) -> Execution:
    """Makes the call once, with its threads run in the order a schedule gives. `learnt` is that
    of the execution the schedule is from."""
    install()
    explorer = _Explorer()
    explorer.queues, explorer.is_timed = learnt
    return _run(call, 0, tuple(schedule), explorer, [])[0]


def describe(schedule: tuple[int, ...]) -> str:
    """A schedule as a trace prints it: the threads in the order they got to run."""
    turns = [number for index, number in enumerate(schedule) if index == 0 or schedule[index - 1] != number]
    return f"threads {' '.join(map(str, turns))}" if turns else ""


# What takes the place of Python's own, once installed.


# A `with` on a Condition goes through these to its lock, which is the user's all the same.
_PASSING = (threading.Condition.__enter__.__code__, threading.Condition.__exit__.__code__)


_WAITING = threading.Condition.wait.__code__


def _is_inside() -> int:
    """Whose lock is being worked on: 0 for one the user's code takes or frees, 1 for one that
    Python's own code (an Event, a Queue, a Future) is using on itself, 2 for one a Condition
    waits with, which is part of the wait."""
    frame: Any = sys._getframe(2)
    while frame is not None:
        code = frame.f_code
        if code is _WAITING:
            return 2
        if code.co_filename != __file__ and code not in _PASSING:
            return 1 if (_TABLES[id(code)] if id(code) in _TABLES else _table(code)) is None else 0
        frame = frame.f_back
    return 1


def _touch(value: Any, site: _Site, footprint: tuple[Any, ...] | None = None) -> None:
    """pyv's own code is about to work on an event, a queue, a future or a pool that threads
    share: another thread may run first."""
    me = _me()
    if me is not None:
        me.context = me.scheduler.reach((("o", _key(value), True),) if footprint is None else footprint)
        me.scheduler.arrive(me, me.context, site)


class _Lock:
    """A lock that asks the scheduler before it blocks, and is Python's own otherwise."""

    __slots__ = ("_real", "_owner", "__weakref__")

    def __init__(self) -> None:
        self._real = _real_lock()
        self._owner: Any = None  # the reentrant lock built on this one, if any

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        me = _me()
        if me is None:
            due = _due(timeout) if blocking and timeout > 0 and _QUICK == _ident() else math.inf
            if self._real.acquire(blocking, timeout):
                return True
            _pass(due)
            return False
        if timeout == 0:
            blocking, timeout = False, -1  # asks without waiting, whichever way it is put
        scheduler = me.scheduler
        inside = _is_inside()
        if inside and (inside == 2 or _LIBRARY not in me.context and any(access[0] == "o" and access[1] == id(self) for access in me.context)):
            # Taken by one of Python's own events, queues or futures, for as long as it looks
            # at itself. The call on it was the step: this is only somewhere it may wait.
            footprint = me.context
        else:
            # The user's own lock, or one inside something that code pyv doesn't follow uses
            # without having said so: taking it is a step.
            footprint = (("o", id(self), True),)
            if inside:
                footprint = me.context = scheduler.reach(footprint)  # and then whatever that code does
            if not (blocking and self in scheduler.held and self._real.locked()):
                # A lock that is held is only waited for, which is no step of its own.
                is_patient = blocking and timeout < 0
                free = (lambda: not self._real.locked()) if is_patient and not self._real.locked() else None
                scheduler.arrive(me, footprint, is_taking=is_patient, free=free)
        if not self._real.acquire(False):
            if not blocking:
                return False
            if scheduler.aborting:
                raise _Abort
            if self not in scheduler.held:
                # Held by a thread no scheduler runs, which frees it in its own time.
                return self._real.acquire(blocking, timeout)
            is_timed = timeout is not None and timeout >= 0
            if not scheduler.wait(me, lambda: not self._real.locked(), "a lock", timeout if is_timed else False, footprint, not is_timed):
                return False
            if not self._real.acquire(False):
                raise _Abort
        scheduler.held.add(self)
        scheduler.takers[id(self)] = -1 if inside else me.number
        return True

    def release(self) -> None:
        me = _me()
        if me is not None:
            if not _is_inside():
                # Another thread may run while the lock is still held.
                me.scheduler.arrive(me, (("o", id(self), True),), None, True)
            else:
                self.noted(me)
            self._real.release()
            me.scheduler.held.discard(self)
        else:
            self._real.release()
            if _ACTIVE is not None:
                _ACTIVE.held.discard(self)

    def noted(self, me: _Thread) -> None:
        """Code that is not stopped inside of frees the lock, as part of the step it is in."""
        if not any(access[0] == "o" and access[1] == id(self) for access in me.context):
            me.seen[("o", id(self), True)] = None

    def release_held(self, owner: Any) -> None:
        """Frees the lock under a reentrant one. Another thread may run first, and finds the
        reentrant lock still held by this one."""
        me = _me()
        if me is not None and not _is_inside():
            me.scheduler.arrive(me, (("o", id(self), True),), None, True)
        elif me is not None:
            self.noted(me)
        owner._count, owner._holder = 0, None
        self._real.release()
        if me is not None:
            me.scheduler.held.discard(self)
        elif _ACTIVE is not None:
            _ACTIVE.held.discard(self)

    def locked(self) -> bool:
        me = _me()
        if me is not None and not _is_inside():
            me.scheduler.arrive(me, me.scheduler.reach((("o", id(self), False),)))
        return self._real.locked()

    def _free(self) -> None:
        """Frees a lock left held by an execution that was thrown away."""
        if self._owner is not None:
            self._owner._holder, self._owner._count = None, 0
        try:
            self._real.release()
        except RuntimeError:
            pass

    def _at_fork_reinit(self) -> None:
        real: Any = self._real
        real._at_fork_reinit()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *error: Any) -> None:
        self.release()

    acquire_lock, release_lock, locked_lock = acquire, release, locked

    def __repr__(self) -> str:
        return f"<{'locked' if self._real.locked() else 'unlocked'} lock>"


class _RLock:
    """A lock its holder can take again, built on the lock above."""

    def __init__(self) -> None:
        self._block = _Lock()
        self._block._owner = self
        self._holder: int | None = None
        self._count = 0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        me = _ident()
        if self._holder == me:
            self._count += 1
            return True
        if not self._block.acquire(blocking, timeout):
            return False
        self._holder, self._count = me, 1
        return True

    def release(self) -> None:
        if self._holder != _ident():
            raise RuntimeError("cannot release un-acquired lock")
        if self._count == 1:
            # The lock is given up below, and until then it is this thread's.
            self._block.release_held(self)
        else:
            self._count -= 1

    def locked(self) -> bool:
        return self._block.locked()

    def _is_owned(self) -> bool:
        return self._holder == _ident()

    def _recursion_count(self) -> int:
        return self._count if self._holder == _ident() else 0

    # What a Condition uses to let go of the lock while it waits, however deep it is held.

    def _release_save(self) -> tuple[int, int | None]:
        if not self._count:
            raise RuntimeError("cannot release un-acquired lock")
        saved = (self._count, self._holder)
        self._block.release_held(self)
        return saved

    def _acquire_restore(self, saved: tuple[int, int | None]) -> None:
        self._block.acquire()
        self._count, self._holder = saved

    def _at_fork_reinit(self) -> None:
        self._block._at_fork_reinit()
        self._holder, self._count = None, 0

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *error: Any) -> None:
        self.release()

    def __repr__(self) -> str:
        return f"<reentrant lock held {self._count} deep>"


class NeedsScheduler(BaseException):
    """Raised in place of starting a thread, while a call is being made the quick way."""


# The thread that is making a call the quick way, which stops at the first thread it starts.
_QUICK: int | None = None
_needed = False


def quick(call: Callable[[], Any]) -> Any:
    """Makes a call with no scheduler, which costs nothing. If the call goes to start a thread
    it stops there with NeedsScheduler, and is to be made again with `executions`."""
    global _QUICK, _needed
    _QUICK = _ident()
    _needed = False
    try:
        return call()
    finally:
        _QUICK = None
        if _needed:
            # Whatever the call did after it was told: it may have caught the signal, or its
            # cleanup may have raised something of its own on the way out.
            raise NeedsScheduler


class Over:
    """A thread that is over, as a plain record: what the program put on the Thread object and
    its name, and nothing of the machine's. The object of a thread a step started becomes one
    when the step ends, so a model that keeps it in its state can have it copied and compared."""

    _name = "Thread"
    _daemonic = False

    name = property(lambda self: self._name)
    daemon = property(lambda self: self._daemonic)
    ident = native_id = property(lambda self: None)

    def is_alive(self) -> bool:
        return False

    def join(self, timeout: float | None = None) -> None:
        return None

    def start(self) -> None:
        raise RuntimeError("threads can only be started once")

    def run(self) -> None:
        return None

    def getName(self) -> str:
        return self._name

    def isDaemon(self) -> bool:
        return self._daemonic

    def __repr__(self) -> str:
        return f"<{type(self).__name__}({self._name}, stopped)>"


# What a Thread object keeps for Python's sake: none of it is the program's data.
_THREAD_FIELDS = frozenset(vars(threading.Thread(name="pyv"))) | {
    "_pyv", "run", "_target", "_args", "_kwargs", "_handle", "_os_thread_handle", "_tstate_lock", "_is_stopped", "_context",
}  # fmt: skip
_NUMBERED = re.compile(r"^Thread-\d+")
_over_kinds: dict[type, type | None] = {}


def _over_kind(kind: type) -> type | None:
    """The class of the record of a thread of some class: the same methods, and not a Thread."""
    if kind not in _over_kinds:
        fields: dict[str, Any] = {}
        for base in reversed(kind.__mro__):
            if base is not object and base is not threading.Thread:
                fields.update({name: value for name, value in vars(base).items() if name not in ("__dict__", "__weakref__")})
        fields.pop("run", None)
        fields.setdefault("__module__", __name__)
        try:
            _over_kinds[kind] = type(kind.__name__, (Over,), fields)
        except TypeError:
            _over_kinds[kind] = None
    return _over_kinds[kind]


def _settle(thread: threading.Thread) -> None:
    """Turns the object of a thread that is over into a record of one. Only where that can't
    be done is it left a Thread, which a model can't keep in its state."""
    fields = vars(thread)
    if "_pyv" not in fields:
        return
    kind = _over_kind(type(thread))
    if kind is None:
        return
    name, is_daemon = fields.get("_name", "Thread"), fields.get("_daemonic", False)
    kept = {key: value for key, value in fields.items() if key not in _THREAD_FIELDS}
    try:
        thread.__class__ = kind
    except TypeError:
        return
    fields.clear()
    fields.update(kept)
    # Python numbers threads as they are made, which is not the same from one run to the next.
    fields.update(_name=_NUMBERED.sub("Thread", name), _daemonic=is_daemon)


def _start(self: threading.Thread) -> None:
    global _needed
    if getattr(getattr(self, "_target", None), "__module__", None) == "subprocess":
        # On Windows these carry the pipes of a process. They wait for it, where no turn can end,
        # and touch nothing else, so they run beside the threads that take turns.
        return _start_beside(self)
    me = _me()
    if me is None:
        if _QUICK is not None and _QUICK == _ident():
            _needed = True
            raise NeedsScheduler
        from . import tasks

        if tasks._current is not None and threading.current_thread() is threading.main_thread():
            raise PyvUnsupportedError(
                "pyv can't check an async action that starts a thread: the thread would run "
                "outside the steps pyv takes. Hand the work over with asyncio.to_thread or "
                "run_in_executor, which pyv runs as a step, or start the thread in an action "
                "that is not async. When a library starts it, call the library with asyncio.run in an "
                "action that is not async"
            )
        return _real_start(self)
    scheduler = me.scheduler
    target = getattr(self, "_target", None)
    if (getattr(target, "__module__", None) or "").startswith(("concurrent.futures", "multiprocessing")):
        raise PyvUnsupportedError(
            "pyv can't run the threads of this pool in every order: it was made before pyv was "
            "looking, or is not a ThreadPoolExecutor. Make the pool in the model's own file, or "
            "start the threads with threading.Thread"
        )
    if getattr(self, "_pyv", None) is not None or vars(self)["_started"].is_set():
        return _real_start(self)  # started twice, which Python refuses in its own words
    found = scheduler.adopt()
    # What the starting thread did so far comes before anything the new one does.
    scheduler.settle(me, True)
    scheduler.clocks[found.number] = dict(scheduler.clocks[me.number])
    scheduler.last[found.number] = {}
    run = self.run
    aim = target if type(self).run is threading.Thread.run else type(self).run
    aim = getattr(aim, "__func__", aim)
    foreign: tuple[Any, ...] = () if aim is None else (_HEAP_WRITE,)
    if type(aim) is FunctionType:
        foreign = () if aim.__module__ == __name__ else _runs(aim)
    self.run = lambda: scheduler.body(found, run, foreign)  # type: ignore[method-assign]
    self._pyv = found  # type: ignore[attr-defined]
    # Python waits here until the thread is up, which it is before it asks for its turn.
    me.raw += 1
    try:
        if len(scheduler.threads) == 2:
            scheduler.trace_caller()
        _real_start(self)
    except BaseException:
        found.finished = True
        raise
    finally:
        me.raw -= 1
    scheduler.started.append(self)


def _start_beside(self: threading.Thread) -> None:
    me = _me()
    if me is None:
        return _real_start(self)
    me.raw += 1
    try:
        _real_start(self)
    finally:
        me.raw -= 1


def _join(self: threading.Thread, timeout: float | None = None) -> None:
    me = _me()
    found = getattr(self, "_pyv", None)
    if me is None or found is None or found.scheduler is not me.scheduler:
        return _real_join(self, timeout)
    if found is me:
        raise RuntimeError("cannot join current thread")
    scheduler = me.scheduler
    footprint: tuple[Any, ...] = ()
    if timeout is not None:
        # It can give up before the thread is over, so whether it is over is asked, not waited for.
        footprint = scheduler.reach((("o", id(found), False),))
        scheduler.arrive(me, footprint, _ALIVE)
    if scheduler.wait(me, lambda: found.finished, f"thread {found.number} to finish", timeout, footprint):
        # The look at whether it is over could have come before the end. What follows can't.
        scheduler.settle(me, True)
        mine = scheduler.clocks[me.number]
        for thread, value in scheduler.clocks[found.number].items():
            if value > mine.get(thread, 0):
                mine[thread] = value
        me.raw += 1
        try:
            _real_join(self)
        finally:
            me.raw -= 1


def _is_alive(self: threading.Thread) -> bool:
    found = getattr(self, "_pyv", None)
    if found is not None and found.scheduler is _ACTIVE:
        me = _me()
        if me is not None and me is not found:
            me.scheduler.arrive(me, me.scheduler.reach((("o", id(found), False),)), _ALIVE)
        return not found.finished
    return _real_is_alive(self)


# The clock, as something threads share, and the place where a wait sets it.
_CLOCK_READ, _CLOCK_SET = ("o", id(_real_monotonic), False), ("o", id(_real_monotonic), True)
_RAN_OUT = _Site("ran out")


def _asked(frame: Any) -> None:
    """A thread is about to be told the time: another may run first, whose wait runs out."""
    me = _me()
    if me is None or me.raw:
        return
    explorer = me.scheduler.explorer
    if not explorer.is_timed:
        explorer.is_timed = explorer.is_stale = True
    code = frame.f_code
    if (_TABLES[id(code)] if id(code) in _TABLES else _table(code)) is None:
        me.seen[_CLOCK_READ] = None  # a library's code, which is not stopped inside of
    else:
        me.context = (_CLOCK_READ,)
        me.scheduler.arrive(me, me.context, _ASKED)


def _sleep(seconds: float) -> None:
    """Moves the clock on in place of taking the time, and lets other threads go first."""
    me = _me()
    if (me is None and _keeper() is None) or not isinstance(seconds, (int, float)) or not 0 <= seconds < math.inf:
        return _real_sleep(seconds)
    if me is None:
        return _pass(_clock() + seconds)
    me.scheduler.pause(me, _clock() + seconds)


class _Pool(concurrent.futures.Executor):
    """A ThreadPoolExecutor whose work is done by threads the scheduler runs. Each piece of
    work gets a thread of its own, which begins when fewer than `max_workers` others are at
    work and everything handed in before it has begun: what a pool's threads do, without one
    of them waiting for work in code the scheduler can't stop. With no scheduler running it
    is Python's own pool."""

    def __init__(self, max_workers: int | None = None, thread_name_prefix: str = "", initializer: Any = None, initargs: tuple[Any, ...] = ()) -> None:
        if max_workers is None:
            max_workers = min(32, (os.cpu_count() or 1) + 4)
        if max_workers <= 0:
            raise ValueError("max_workers must be greater than 0")
        if initializer is not None and not callable(initializer):
            raise TypeError("initializer must be a callable")
        self._max_workers = max_workers
        self._thread_name_prefix = thread_name_prefix or "ThreadPoolExecutor"
        self._initializer, self._initargs = initializer, initargs
        self._threads: list[threading.Thread] = []
        self._line: list[int] = []  # the work that has not begun, in the order it was handed in
        self._working = 0
        self._handed = 0
        self._shutdown = False
        self._broken = False
        self._real: Any = None

    def _own(self) -> Any:
        if self._real is None:
            self._real = _real_pool(self._max_workers, self._thread_name_prefix, self._initializer, self._initargs)
        return self._real

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> concurrent.futures.Future[Any]:
        me = _me()
        if me is None:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            try:
                real: concurrent.futures.Future[Any] = self._own().submit(fn, *args, **kwargs)
                return real
            except NeedsScheduler:
                self._real = None  # left half made: the call is made again from the start
                raise
        # Handing in work after the pool was shut down is refused, so the two can't be swapped.
        _touch(self, _HAND, (("o", id(self), False),))
        if self._broken:
            raise concurrent.futures.thread.BrokenThreadPool("A thread initializer failed, the thread pool is not usable anymore")
        if self._shutdown:
            raise RuntimeError("cannot schedule new futures after shutdown")
        self._handed += 1
        if self._handed > self._max_workers:
            _extras.add("pool")
        explorer = me.scheduler.explorer
        if self._handed > self._max_workers and not explorer.queues:
            # Work can now wait for a thread, so which piece of work ends first is something
            # to try: the call is run in every order again, with that in view.
            explorer.queues = explorer.is_stale = True
        if self._handed > self._max_workers and self._initializer is not None:
            raise PyvUnsupportedError(
                "pyv can't run a pool with an initializer that is handed more work than it has "
                "threads: it gives each piece of work a thread of its own, which the initializer "
                "would run in again. Give the pool as many threads as it gets work, or do the "
                "initializer's work in the work itself"
            )
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        future._pyv_number = next(_numbers)  # type: ignore[attr-defined]
        index = self._handed
        self._line.append(index)
        self._threads = [thread for thread in self._threads if not isinstance(thread, Over)]
        thread = threading.Thread(
            target=self._work, args=(index, future, fn, args, kwargs), name=f"{self._thread_name_prefix}_{(index - 1) % self._max_workers}"
        )
        self._threads.append(thread)
        thread.start()
        return future

    def _work(self, index: int, future: concurrent.futures.Future[Any], fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[Any, Any]) -> None:
        me = _me()
        if me is None:
            return  # the run it was part of is over
        scheduler = me.scheduler
        # Work begins once enough of the work before it has ended, in whichever order that
        # ended: beginning depends on each ending, and on nothing else.
        is_gated = scheduler.explorer.queues
        ended = (("o", ("ended", id(self), index), True),) if is_gated else ()
        begins = tuple(("o", ("ended", id(self), before), False) for before in range(1, index)) if is_gated else ()

        def can_begin() -> bool:
            return future._state != "PENDING" or (self._working < self._max_workers and self._line[0] == index)

        if begins and can_begin():
            me.context = begins
            scheduler.arrive(me, begins, _GATE)
        scheduler.wait(me, can_begin, "a free thread of its pool", False, begins)
        self._line.remove(index)
        if future._state != "PENDING":
            future.set_running_or_notify_cancel()
            return
        self._working += 1
        try:
            if self._initializer is not None:
                try:
                    self._initializer(*self._initargs)
                except _Abort:
                    raise
                except BaseException:
                    self._broken = True
                    _touch(future, _SET)
                    future.set_exception(concurrent.futures.thread.BrokenThreadPool("A thread initializer failed, the thread pool is not usable anymore"))
                    return
            key = _key(future)
            # That it has begun is all this says: only `cancel` and `running` can tell.
            _touch(future, _BEGUN, (("o", ("begun", key), True), ("o", key, False)))
            if not future.set_running_or_notify_cancel():
                return
            me.context = ()
            try:
                result = fn(*args, **kwargs)
            except _Abort:
                raise
            except BaseException as error:
                _touch(future, _SET)
                future.set_exception(error)
            else:
                _touch(future, _SET)
                future.set_result(result)
        finally:
            if ended and not scheduler.aborting:
                me.context = ended
                scheduler.arrive(me, ended, _GATE)  # a thread is free, for the work that waits
            self._working -= 1

    def map(
        self, fn: Callable[..., Any], *iterables: Any, timeout: float | None = None, chunksize: int = 1, buffersize: int | None = None
    ) -> Iterator[Any]:
        if buffersize is not None:
            # New in Python 3.14, and refused in the words Python uses.
            if sys.version_info < (3, 14):
                raise TypeError("Executor.map() got an unexpected keyword argument 'buffersize'")
            if not isinstance(buffersize, int):
                raise TypeError("buffersize must be an integer or None")
            if buffersize < 1:
                raise ValueError("buffersize must be None or > 0")
        if _me() is None:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            try:
                more: dict[str, Any] = {} if buffersize is None else {"buffersize": buffersize}
                given: Iterator[Any] = self._own().map(fn, *iterables, timeout=timeout, chunksize=chunksize, **more)
                return given
            except NeedsScheduler:
                self._real = None
                raise
        end = None if timeout is None else timeout + _clock()
        # With a buffer, the rest is taken and handed out as the results are asked for.
        rest = zip(*iterables)
        futures = collections.deque(self.submit(fn, *arguments) for arguments in itertools.islice(rest, buffersize))
        futures.reverse()

        def results() -> Iterator[Any]:
            try:
                while futures:
                    if buffersize and (arguments := next(rest, None)):
                        futures.appendleft(self.submit(fn, *arguments))
                    future = futures.pop()
                    _touch(future, _LOOK, (("o", _key(future), False),))
                    yield future.result() if end is None else future.result(end - _clock())
            finally:
                for future in futures:
                    future.cancel()

        return results()

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        if self._real is not None and _me() is None:
            self._real.shutdown(wait, cancel_futures=cancel_futures)
        _touch(self, _SHUT)
        self._shutdown = True
        threads = [thread for thread in self._threads if not isinstance(thread, Over)]
        if cancel_futures:
            for thread in threads:
                future = thread._args[1] if getattr(thread, "_args", None) else None  # type: ignore[attr-defined]
                if future is not None and future._state == "PENDING":
                    _touch(future, _SHUT, (("o", _key(future), True), ("o", ("begun", _key(future)), True)))
                    future.cancel()
        if wait:
            for thread in threads:
                if not isinstance(thread, Over) and getattr(thread, "_pyv", None) is not None:
                    thread.join()
            self._threads.clear()


_Pool.__name__ = _Pool.__qualname__ = "ThreadPoolExecutor"
_OWN_MANAGERS = (_Pool, _Lock, _RLock)
_numbers = itertools.count(1)
_SETTLED = ("CANCELLED", "CANCELLED_AND_NOTIFIED", "FINISHED")


def _in_order(futures: Any) -> list[concurrent.futures.Future[Any]]:
    """Futures in the order they were handed to a pool. Python's own `wait` and `as_completed`
    go through them by where they are in memory, which is not the same from run to run, and
    under a scheduler every run of a schedule has to take the same steps."""
    found = list(dict.fromkeys(futures))
    found.sort(key=lambda future: getattr(future, "_pyv_number", 0))
    return found


def _until(me: _Thread, futures: list[concurrent.futures.Future[Any]], is_enough: Callable[[], bool], timeout: float | None) -> bool:
    """Looks at some futures, which is a step, and waits until enough of them are done. False
    when the wait timed out."""
    footprint = me.scheduler.reach(tuple(("o", _key(future), False) for future in futures))
    me.context = footprint
    me.scheduler.arrive(me, footprint, _LOOK)
    return me.scheduler.wait(me, is_enough, "futures to be done", timeout, footprint)


def _wait(fs: Any, timeout: float | None = None, return_when: str = concurrent.futures.ALL_COMPLETED) -> Any:
    me = _me()
    if me is None:
        return _real_wait(fs, timeout, return_when)
    futures = _in_order(fs)

    def is_enough() -> bool:
        done = [future for future in futures if future._state in _SETTLED]
        if return_when == concurrent.futures.FIRST_COMPLETED:
            return bool(done)
        if return_when == concurrent.futures.FIRST_EXCEPTION:
            if any(future._state == "FINISHED" and future._exception is not None for future in done):
                return True
        return len(done) == len(futures)

    _until(me, futures, is_enough, timeout)
    done = {future for future in futures if future._state in _SETTLED}
    return concurrent.futures._base.DoneAndNotDoneFutures(done, set(futures) - done)


def _as_completed(fs: Any, timeout: float | None = None) -> Iterator[concurrent.futures.Future[Any]]:
    if _me() is None:
        return _real_as_completed(fs, timeout)
    return _completed(_in_order(fs), timeout)


def _completed(futures: list[concurrent.futures.Future[Any]], timeout: float | None) -> Iterator[concurrent.futures.Future[Any]]:
    # Of the futures found done at one look, the one handed in first is given first. One that
    # was done before another is given before it in the order where the look comes in between.
    while futures:
        me = _me()
        if me is None:
            yield from _real_as_completed(futures, timeout)
            return
        if not _until(me, futures, lambda: any(future._state in _SETTLED for future in futures), timeout):
            raise TimeoutError(f"{len(futures)} futures unfinished")
        found = next(future for future in futures if future._state in _SETTLED)
        futures.remove(found)
        yield found


# Where an event loop that a thread runs looks for what was handed to it, and waits for more.
_POLL = _Site("poll")


def _select(self: Any, timeout: float | None = None) -> list[Any]:
    """An event loop waits here, in a call that nothing can stop. When only its own threads can wake
    it, as `call_soon_threadsafe` does, or a timer, it waits as for a lock: the scheduler runs the
    others, and a timer moves the clock on. One that waits for a socket or a process waits for real."""
    me, is_quick = _me(), _QUICK is not None and _QUICK == _ident()
    if not (me or is_quick):
        return _real_select(self, timeout)
    loops = [_loop_woken(key.data) for key in list(self.get_map().values())]
    if None in loops:
        return _real_select(self, timeout)
    is_waiting = timeout is None or timeout > 0
    if me is None:
        found = _real_select(self, 0)
        if found or not is_waiting:
            return found
        if timeout is None or _keeper() is None:
            return _real_select(self, timeout)
        _pass(_due(timeout))
        return []
    me.context = footprint = me.scheduler.reach(tuple(("o", id(loop._csock), True) for loop in loops))
    me.scheduler.arrive(me, footprint, _POLL)
    if is_waiting:
        for loop in loops:
            vars(loop).pop("call_soon_threadsafe", None)
        try:
            me.scheduler.wait(me, lambda: bool(_real_select(self, 0)), "its event loop to be given work", False if timeout is None else timeout, footprint)
        except _Abort:
            if me.scheduler.is_over:
                for loop in loops:
                    loop.call_soon_threadsafe = _refuse_work
            raise
    return _real_select(self, 0)


def _refuse_work(*given: Any, **named: Any) -> Any:
    raise PyvUnsupportedError(
        "pyv can't hand work to an event loop that a daemon thread of an earlier step ran: a thread "
        "ends with the step that started it. Start the thread and use its loop in one action"
    )


def _loop_woken(data: Any) -> Any:
    """The event loop that a selector watches the wake-up socket of, given what it keeps for
    that. None for anything else it watches. Another thread wakes the loop by writing to `_csock`."""
    call: Any = getattr(data[0], "_callback", None) if type(data) is tuple and data else None
    return call.__self__ if getattr(call, "__name__", None) == "_read_from_self" and hasattr(call.__self__, "_csock") else None


def _windows_policy() -> Any:
    """What makes the event loops on Windows: a private name since Python 3.14. None elsewhere."""
    events: Any = getattr(asyncio, "windows_events", None)
    return events and (getattr(events, "_DefaultEventLoopPolicy", None) or events.DefaultEventLoopPolicy)


_installed = False


def install() -> None:
    """Swaps in the locks, thread methods and thread pool above. Locks and pools made before
    this are Python's own, so a model's file has to be loaded after it."""
    global _installed
    if _installed:
        return
    from . import tasks

    _installed = True
    tasks.number_futures(True)
    _saved["locks"] = (threading.Lock, threading._allocate_lock, threading.RLock)  # type: ignore[attr-defined]
    threading.Lock = _Lock  # type: ignore[assignment]
    threading._allocate_lock = _Lock  # type: ignore[attr-defined]
    threading.RLock = _RLock  # type: ignore[assignment]
    threading.Thread.start = _start  # type: ignore[method-assign]
    threading.Thread.join = _join  # type: ignore[method-assign]
    threading.Thread.is_alive = _is_alive  # type: ignore[method-assign]
    time.sleep = _sleep  # type: ignore[assignment]
    outside.on_clock = _asked
    # Locks made straight from `_thread`, the queue written in C that waits where nothing can
    # stop it, and the clock that Python's queues and conditions time their waits by.
    _saved["raw"] = (_thread.allocate_lock, queue.SimpleQueue, queue.time, threading._time)  # type: ignore[attr-defined]
    _thread.allocate_lock = _Lock  # type: ignore[assignment]
    queue.SimpleQueue = queue._PySimpleQueue  # type: ignore[misc,attr-defined]
    queue.time = threading._time = _clock  # type: ignore[attr-defined]
    concurrent.futures.ThreadPoolExecutor = _Pool  # type: ignore[misc,assignment]
    concurrent.futures.thread.ThreadPoolExecutor = _Pool  # type: ignore[misc,assignment]
    concurrent.futures.wait = concurrent.futures._base.wait = _wait
    concurrent.futures.as_completed = concurrent.futures._base.as_completed = _as_completed
    selectors.DefaultSelector.select = _select  # type: ignore[method-assign]
    # Windows' usual event loop waits in a call of its own, where `_select` can't reach it.
    if policy := _windows_policy():
        _saved["loop"] = policy._loop_factory
        policy._loop_factory = asyncio.SelectorEventLoop
    # `asyncio.run` gives its own threads this long to end. Without it their end is waited for.
    _saved["join"] = asyncio.constants.THREAD_JOIN_TIMEOUT
    asyncio.constants.THREAD_JOIN_TIMEOUT = None  # type: ignore[assignment,misc]


_saved: dict[str, Any] = {}
_held = 0


def uninstall() -> None:
    """Puts Python's own locks and thread methods back. What was made meanwhile goes on working."""
    global _installed
    if not _installed:
        return
    from . import tasks

    _installed = False
    tasks.number_futures(False)
    threading.Lock, threading._allocate_lock, threading.RLock = _saved.pop("locks")  # type: ignore[attr-defined]
    threading.Thread.start = _real_start  # type: ignore[method-assign]
    threading.Thread.join = _real_join  # type: ignore[method-assign]
    threading.Thread.is_alive = _real_is_alive  # type: ignore[method-assign]
    time.sleep = _real_sleep
    outside.on_clock = None
    _thread.allocate_lock, queue.SimpleQueue, queue.time, threading._time = _saved.pop("raw")  # type: ignore[misc,attr-defined]
    concurrent.futures.ThreadPoolExecutor = _real_pool  # type: ignore[misc]
    concurrent.futures.thread.ThreadPoolExecutor = _real_pool  # type: ignore[misc]
    concurrent.futures.wait = concurrent.futures._base.wait = _real_wait
    concurrent.futures.as_completed = concurrent.futures._base.as_completed = _real_as_completed
    selectors.DefaultSelector.select = _real_select  # type: ignore[method-assign]
    if policy := _windows_policy():
        policy._loop_factory = _saved.pop("loop")
    asyncio.constants.THREAD_JOIN_TIMEOUT = _saved.pop("join")  # type: ignore[misc]
    _TABLES.clear()
    _with_blocks.clear()


@contextlib.contextmanager
def held() -> Iterator[None]:
    """Installed for as long as a model is being loaded or checked, and no longer, so the rest
    of the program that uses pyv keeps Python's own."""
    global _held
    was = _installed
    _held += 1
    install()
    try:
        yield
    finally:
        _held -= 1
        if not _held and not was:
            uninstall()
