"""Checks a model whose actions are `async def`, by running them as tasks.

Tasks run on a real asyncio event loop that never decides anything for itself. Wherever more
than one thing could happen next, the search tries each: a new call arrives, a waiting task
carries on, a call to the outside world is answered or fails, or time passes.

A task that is halfway through can't be copied, so a state is reached by running its steps
again from the start. That is why every step has to do the same thing each time it is made.
"""

import asyncio
import contextvars
import decimal
import functools
import gc
import heapq
import inspect
import itertools
import logging
import math
import operator
import os
import re
import sys
import types
import warnings
import weakref
from asyncio import events
from collections import deque
from collections.abc import Callable, Coroutine
from types import SimpleNamespace
from typing import Any, NamedTuple

from ..errors import PyvError, PyvIncompleteError, PyvPythonError, PyvUnsupportedError
from ..memory import values
from ..memory.outside import MISSING
from ..memory.state import Snapshot, environments_of, freeze, restore, tracker_of
from ..model import ADDRESS, Model, Predicate, _handed, format_value
from ..search.differences import _differences, _plainly, _where
from ..search.explore import Steady, _only_fills, growth, told_apart, unchanged
from ..search.liveness import _check_liveness, _Graph
from ..search.outcomes import _CHANGED, Throws, _is_sampled, truth
from ..search.places import raised_at, waits_at
from ..search.progress import Progress
from ..search.results import CheckResult, TraceStep, Violation
from . import guard

Choice = tuple[Any, ...]

_ENVIRONMENT = "__pyv_environment__"
# The run that is in progress, if any. Calls on a stand-in ask it what happens to them.
_current: "Run | None" = None

OUTCOMES = ("answers", "raised ConnectionError (injected, before the call ran)", "raised TimeoutError (injected, after the call ran)")


class _Text:
    """A value shown in a trace that couldn't be copied, kept as how it looked."""

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


class _Past(_Text):
    """A task or a future in a state that was kept: how it looked then, and what it said when asked."""

    def __init__(self, future: Any) -> None:
        super().__init__(ADDRESS.sub("", repr(future)))
        self._done: bool = future.done()
        self._cancelled: bool = future.cancelled()
        self._ended = (None, None) if self._cancelled or not self._done else (future._exception, future._result)
        self._asked = future.cancelling() if hasattr(future, "cancelling") else 0

    def done(self) -> bool:
        return self._done

    def cancelled(self) -> bool:
        return self._cancelled

    def cancelling(self) -> int:
        return self._asked

    def exception(self) -> BaseException | None:
        if self._cancelled:
            raise asyncio.CancelledError
        if not self._done:
            raise asyncio.InvalidStateError("Exception is not set.")
        return self._ended[0]

    def result(self) -> Any:
        error = self.exception()
        if error is not None:
            raise error
        return self._ended[1]


class _Memo(dict[Any, Any]):
    """What `copy.deepcopy` has copied so far. The run's futures, tasks and timers can't be copied:
    each is found here as it looks now, before a copy of it is begun and left half made."""

    def __init__(self, known: dict[int, weakref.ref[Any]]) -> None:
        super().__init__()
        self.known = known

    def get(self, key: Any, default: Any = None) -> Any:
        found = super().get(key, self)
        if found is not self:
            return found
        held = self.known.get(key)
        live = held() if held is not None else None
        if live is None:
            return default
        made = self[key] = _Past(live) if asyncio.isfuture(live) else _Text(ADDRESS.sub("", repr(live)))
        return made


_LONG_NUMBER = re.compile(r"([0-9]{9,20})")


def _without_ids(frozen: Any, seen: dict[int, int]) -> Any:
    """What tells a state apart, with each number that is the `id()` of something in the state
    written as which thing that is. The steps to a state are made afresh each time, and what
    they make then lies elsewhere in memory."""
    changed = False
    made: list[Any] = []
    for part in frozen:
        if type(part) is tuple:
            kind = part[0] if len(part) == 2 else None
            if kind == "int" and type(part[1]) is int:
                if part[1] in seen:
                    made.append(("id", seen[part[1]]))
                    changed = True
                    continue
            elif kind == "str" and type(part[1]) is str:
                # A library may write one into a name: f"{name}@{id(owner)}".
                if len(part[1]) > 8 and _LONG_NUMBER.search(part[1]):
                    pieces = _LONG_NUMBER.split(part[1])
                    whose = [seen.get(int(number)) for number in pieces[1::2]]
                    if any(place is not None for place in whose):
                        pieces[1::2] = [(number, place) if place is not None else number for number, place in zip(pieces[1::2], whose)]
                        made.append(("id in", tuple([piece[1] if type(piece) is tuple else ("str", piece) for piece in pieces])))
                        changed = True
                        continue
            else:
                new = _without_ids(part, seen)
                changed = changed or new is not part
                made.append(new)
                continue
        made.append(part)
    return tuple(made) if changed else frozen


def _display(value: Any, known: dict[int, weakref.ref[Any]] | None = None) -> Any:
    # Copied field by field, as every state is: `copy.deepcopy` would run what a class says about
    # copying itself, which is the model's own code and may change the very thing being copied.
    try:
        return values.portray(value, _Memo(known or {}))
    except Exception:
        return _Text(ADDRESS.sub("", format_value(value)))


def environment(stand_in: Any, name: str | None = None) -> Any:
    """Says that an object stands in for something outside the program, such as a database.
    Each `async` call on it becomes a place where other tasks can run first, and a place the
    call can fail: before it happens (ConnectionError) or after it happened (TimeoutError).
    Call it at the top of the model's file. Returns the object."""
    from ..memory.state import _DECLARED

    kind = type(stand_in)
    label = name or kind.__name__
    try:
        vars(stand_in)[_ENVIRONMENT] = label
    except TypeError:
        raise PyvUnsupportedError(f"environment(...) can't mark a {kind.__name__}: it keeps no attributes") from None
    for method in dir(kind):
        original = getattr(kind, method, None)
        if method.startswith("_") or not inspect.iscoroutinefunction(original) or hasattr(original, _ENVIRONMENT):
            continue
        setattr(kind, method, _guarded(method, original))
    _DECLARED.append(("environment", stand_in, None, label))
    _DECLARED.append(("object", stand_in, None, label))
    return stand_in


def _guarded(method: str, original: Callable[..., Coroutine[Any, Any, Any]]) -> Callable[..., Coroutine[Any, Any, Any]]:
    async def call(self: Any, *arguments: Any, **keywords: Any) -> Any:
        label = vars(self).get(_ENVIRONMENT) if hasattr(self, "__dict__") else None
        run = _current
        if label is None or run is None or run.quiet:
            return await original(self, *arguments, **keywords)
        written = [format_value(item) for item in arguments] + [f"{key}={format_value(item)}" for key, item in keywords.items()]
        outcome = await run.wait(f"{label}.{method}({', '.join(written)})")
        if outcome == 1:
            raise _injected(ConnectionError("injected by pyv, before the call ran"))
        result = await original(self, *arguments, **keywords)
        if outcome == 2:
            raise _injected(TimeoutError("injected by pyv, after the call ran"))
        return result

    setattr(call, _ENVIRONMENT, True)
    call.__name__, call.__qualname__ = method, getattr(original, "__qualname__", method)
    return call


def _injected(error: Exception) -> Exception:
    vars(error)["pyv_injected"] = True
    return error


def peek(awaitable: Any) -> Any:
    """Reads a value from a stand-in inside a rule: runs an `async` call to its end at once,
    with no other task running and no failure. `peek(store.get("k"))`."""
    global _current
    run: Any = _current
    quiet = None
    if run is not None:
        quiet, run.quiet = run.quiet, True
    try:
        steps = awaitable.__await__()
        try:
            next(steps)
        except StopIteration as done:
            return done.value
        raise PyvPythonError("peek(...) was given a call that has to wait for something")
    finally:
        if run is not None:
            run.quiet = quiet


# Whose reading of the clock is not the model's: asyncio's own, and the time stamp of a log line.
_CLOCKWORK = tuple(os.path.dirname(str(module.__file__)) + os.sep for module in (asyncio, logging))
# How many rounds of callbacks are run between two steps of tasks before the rest is left
# for a step of its own: a callback can put itself back for as long as no task moves on.
_ROUNDS = 100
# How far the clock moves for a timer that is due now or was due before: about what a real clock
# can tell apart. Waiting for one takes time, however little, so the clock never stands still.
_TICK = 1e-9


class _Clock(Steady):
    """The clock of a run with tasks. It notes when the model's code asks what time it is, since
    two moments that differ only in the time are then two states to it."""

    is_waited_on = False

    @property
    def now(self) -> float:
        frame: Any = sys._getframe(1)
        if frame.f_code.co_name == "clock" and not frame.f_back.f_code.co_filename.startswith(_CLOCKWORK):
            self.is_read = True
        return self.moment

    @now.setter
    def now(self, moment: float) -> None:
        self.moment = moment


_REAL_FUTURE: Any = asyncio.Future
_REAL_TASK: Any = asyncio.Task


def _numbered(self: Any) -> int:
    """The hash of a future or task: which one of its loop's it is. A set gives its items by their
    hashes, and one that came from where the future is in memory would differ each time."""
    number = getattr(self, "_pyv_number", None)
    if number is None:
        loop: Any = self.get_loop()
        run = getattr(loop, "run", None)
        if isinstance(run, Run):
            number = next(run.serial)
            run.known[id(self)] = weakref.ref(self)
        else:
            number = loop._pyv_made = getattr(loop, "_pyv_made", 0) + 1  # one that a step runs itself
        self._pyv_number = number
    return int(number)


class _FutureType(type):
    """To the model `_Future` and `_PlainTask` are asyncio's own, so what is one of those is one of these."""

    stands_for: Any = None

    def __instancecheck__(cls, value: Any) -> bool:
        real = cls.__dict__.get("stands_for")
        return super().__instancecheck__(value) if real is None else isinstance(value, real)

    def __subclasscheck__(cls, kind: type) -> bool:
        real = cls.__dict__.get("stands_for")
        return super().__subclasscheck__(kind) if real is None else issubclass(kind, real)


class _Future(asyncio.Future[Any], metaclass=_FutureType):
    """A future known by the order it was made in."""

    stands_for = _REAL_FUTURE

    def __init__(self, *, loop: Any = None) -> None:
        super().__init__(loop=loop)
        hash(self)

    __hash__ = _numbered


_Future.__name__ = _Future.__qualname__ = "Future"


class _PlainTask(asyncio.Task[Any], metaclass=_FutureType):
    """A task, known in the same way, of an event loop that a step runs itself."""

    stands_for = _REAL_TASK
    __hash__ = _numbered


_PlainTask.__name__ = _PlainTask.__qualname__ = "Task"
_GATHERING: Any = vars(asyncio.tasks)["_GatheringFuture"]


def number_futures(is_on: bool) -> None:
    """Has the futures that a model makes itself, those of `gather` and the tasks of any event loop
    known by their order too."""
    asyncio.Future = asyncio.futures.Future = _Future if is_on else _REAL_FUTURE  # type: ignore[misc]
    asyncio.Task = asyncio.tasks.Task = _PlainTask if is_on else _REAL_TASK  # type: ignore[misc]
    if is_on:
        _GATHERING.__hash__ = _numbered
    else:
        del _GATHERING.__hash__


# The task written in Python, which asyncio's type stubs leave out.
_PY_TASK: Any = vars(asyncio.tasks)["_PyTask"]


class _Task(_PY_TASK):  # type: ignore[misc]
    """A task whose place can be read. To the model it is an `asyncio.Task` like any other."""

    def __init__(self, coroutine: Any, number: int, *, loop: Any, name: Any = None, context: Any = None) -> None:
        self._pyv_number = number
        super().__init__(coroutine, loop=loop, name=name or f"Task-{number}", context=context)
        self._log_destroy_pending = False

    @property  # type: ignore[misc]
    def __class__(self) -> type:  # pyright: ignore[reportIncompatibleMethodOverride]
        return asyncio.Task

    def __hash__(self) -> int:
        return self._pyv_number

    if sys.version_info >= (3, 14):

        def __step(self, exc: Any = None) -> None:
            # Takes the place of asyncio's own method of this name, which since Python 3.14 only
            # tells the slower `current_task`, written in Python, and not the one programs get.
            asyncio.tasks._enter_task(self._loop, self)
            try:
                super().__step(exc)
            finally:
                asyncio.tasks._leave_task(self._loop, self)

    def set_name(self, value: object) -> None:
        if value is not None:  # `create_task` sets the name it was not given
            super().set_name(value)


_Task.__name__ = _Task.__qualname__ = "Task"
# What a future of each kind holds of its own, beside what the model's code put on it.
_FUTURE_FIELDS = {"_pyv_number", "_state", "_result", "_exception", "_loop", "_source_traceback", "_cancel_message"}
_FUTURE_FIELDS |= {"_cancelled_exc", "_asyncio_future_blocking", "_log_traceback", "_Future__log_traceback", "_callbacks"}
_FUTURE_FIELDS |= {"_name", "_num_cancels_requested", "_must_cancel", "_fut_waiter", "_coro", "_context"}
_FUTURE_FIELDS |= {"_log_destroy_pending", "_asyncio_awaited_by"}


class _Timer(asyncio.TimerHandle):
    """A timer. Of two that are due at one moment, the one set first goes first: asyncio leaves
    that to how its heap happens to lie, which timers long cancelled have a part in."""

    __slots__ = ("_pyv_number",)
    _pyv_number: int
    _when: float
    _scheduled: bool

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, _Timer):
            return (self._when, self._pyv_number) < (other._when, other._pyv_number)
        return super().__lt__(other)


_Timer.__name__ = _Timer.__qualname__ = "TimerHandle"


class _Loop(asyncio.BaseEventLoop):
    """An event loop that runs nothing until it is told which thing to run."""

    # asyncio's own, which its type stubs leave out.
    _ready: deque[Any]
    _scheduled: list[Any]
    _exception_handler: Any

    def __init__(self, run: "Run") -> None:
        super().__init__()
        self.run = run
        self.set_task_factory(self.make)

    def time(self) -> float:
        if not sys._getframe(1).f_code.co_filename.startswith(_CLOCKWORK):
            self.run.steady.is_read = True
        return self.run.steady.moment

    def __deepcopy__(self, memo: dict[Any, Any]) -> "_Loop":
        return self  # a lock or queue in the state names its loop, which is not data

    def make(self, loop: Any, coroutine: Coroutine[Any, Any, Any], **options: Any) -> asyncio.Task[Any]:
        if options.pop("eager_start", None):
            raise PyvUnsupportedError("pyv can't check code that starts a task eagerly yet: leave out eager_start")
        return self.run.born(coroutine, options)

    def set_task_factory(self, factory: Any) -> None:
        if factory != self.make:
            raise PyvUnsupportedError("pyv makes the tasks of a model itself, so it can't check code that sets a task factory")
        super().set_task_factory(factory)

    def create_future(self) -> asyncio.Future[Any]:
        return _Future(loop=self)

    def call_at(  # type: ignore[override]
        self, when: float, callback: Callable[..., Any], *arguments: Any, context: Any = None
    ) -> asyncio.TimerHandle:
        if when is None:
            raise TypeError("when cannot be None")
        timer = _Timer(when, callback, arguments, self, context)
        timer._pyv_number, timer._scheduled = next(self.run.serial), True
        heapq.heappush(self._scheduled, timer)
        self.run.known[id(timer)] = weakref.ref(timer)
        return timer

    def run_in_executor(self, executor: Any, func: Callable[..., Any], *arguments: Any) -> Any:  # type: ignore[override]
        if any(kind.__name__ == "ProcessPoolExecutor" for kind in type(executor).__mro__):
            raise PyvUnsupportedError("pyv can't check code that hands work to another process (run_in_executor)")
        return self.run.hand_over(func, arguments)

    def call_soon_threadsafe(  # type: ignore[override]
        self, callback: Callable[..., Any], *arguments: Any, context: Any = None
    ) -> asyncio.Handle:
        """What a function handed to a thread calls is run here, in one piece and as a step of
        its own (`Run.hand_over`), so nothing else is at the queue meanwhile. All that asyncio
        does beside `call_soon` is to wake a loop that sleeps, which this one never does."""
        return self.call_soon(callback, *arguments, context=context)

    def _outside(self, *arguments: Any, **keywords: Any) -> Any:
        raise PyvUnsupportedError(
            "pyv can't check code that starts a process or opens a connection itself: hand the "
            "model a stand-in for it with pyv.environment(...)"
        )

    subprocess_exec = subprocess_shell = create_connection = create_server = _outside
    create_unix_connection = create_unix_server = create_datagram_endpoint = _outside
    getaddrinfo = getnameinfo = sock_connect = connect_read_pipe = connect_write_pipe = _outside

    def call_exception_handler(self, context: dict[str, Any]) -> None:
        if self.run.is_over:
            return  # what was left when the run was thrown away
        if self._exception_handler is not None:
            super().call_exception_handler(context)  # the model says itself what becomes of it
        else:
            self.run.unhandled.append(context)

    def _process_events(self, event_list: Any) -> None:  # the loop never waits on real I/O
        pass


def _is_default(variable: contextvars.ContextVar[Any], item: Any) -> bool:
    """Whether a ContextVar holds what it gives when it was never set. Putting one back sets it, so
    what it was at the start may be there or not, and `get` gives the same."""
    try:
        return contextvars.Context().run(variable.get) is item
    except LookupError:
        return False


class _Reader:
    """Writes down what only a run with tasks can tell of a value: where a waiting function has
    got to, what a future came to and what a timer will call. `values._freeze` asks it.

    A state is one of the model's own (`is_lenient` false), where a value that can't be read is an
    error, or what the tasks and the loop hold, where it is written as its kind and noted."""

    def __init__(self, run: "Run") -> None:
        self.run, self.is_lenient = run, False
        # The kinds of things met that can't be read.
        self.missed: list[str] = []

    def loosely(self, value: Any, seen: dict[int, int]) -> Any:
        kept, self.is_lenient = self.is_lenient, True
        try:
            return values._freeze(value, seen)
        except values.Unkept:
            return self.miss(value)
        finally:
            self.is_lenient = kept

    def miss(self, value: Any) -> tuple[Any, ...]:
        self.missed.append(type(value).__name__)
        return ("opaque", type(value).__name__)

    def until(self, moment: float) -> float:
        """How long it is to a moment. Unless the code reads the clock, two states that differ in
        the time alone are one, and so are two whose sums came out a rounding error apart."""
        steady = self.run.steady
        return moment - steady.moment if steady.is_read else round(moment - steady.moment, 9)

    def calls(self, callbacks: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """What is called when a future is done, in order."""
        return tuple([(self.loosely(call, seen), self.context(context, seen)) for call, context in callbacks or ()])

    def context(self, context: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        if not context:
            return ()
        held = [
            (variable.name, item)
            for variable, item in context.items()
            if (type(item) is not decimal.Context or repr(item) != _DECIMAL) and not _is_default(variable, item)
        ]
        return tuple(sorted([(name, self.loosely(item, seen)) for name, item in held], key=repr)) if held else ()

    def extras(self, value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """What a future carries beside its own fields, such as the children of a `gather`."""
        held = getattr(value, "__dict__", None)
        if held is None:
            # A future written in C shows its attributes to nobody but the garbage collector.
            came_to = value._result if value.done() and not value.cancelled() and value._exception is None else None
            held = next((item for item in gc.get_referents(value) if type(item) is dict and item is not came_to), {})
        return tuple([(name, self.loosely(item, seen)) for name, item in held.items() if name not in _FUTURE_FIELDS])

    def future(self, value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        number = getattr(value, "_pyv_number", None) if type(value) is _Task else None
        if number is not None and value is self.run.tasks.get(number) and not value.done():  # type: ignore[union-attr]
            return ("task", number)  # what it is doing is written with the tasks
        was: tuple[Any, ...] | None = values._inside(value, seen)
        if was is not None:
            return was
        extras = self.extras(value, seen)
        if not value.done():
            return ("future", "waiting", self.calls(value._callbacks, seen), extras)
        if value.cancelled():
            return ("future", "cancelled", self.loosely(value._cancel_message, seen), extras)
        if value._exception is not None:
            return ("future", "raised", self.loosely(value._exception, seen), value._log_traceback, extras)
        return ("future", "done", self.loosely(value._result, seen), extras)

    def handle(self, value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        was: tuple[Any, ...] | None = values._inside(value, seen)
        if was is not None:
            return was
        if value._cancelled:
            return ("handle", "cancelled")
        due = getattr(value, "_scheduled", False)
        if not due and not any(value is waiting for waiting in self.run.loop._ready):
            return ("handle", "over")
        when = self.until(value._when) if due else None
        return ("handle", when, self.loosely(value._callback, seen), self.loosely(value._args, seen), self.context(value._context, seen))

    def read(self, value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """A value that is no data: something halfway through, or written in C."""
        kind = type(value)
        if kind in _HALFWAY:
            return self.place(value, seen)
        if kind is types.CellType:
            cell: tuple[Any, ...] = values._freeze_cell(value, seen)
            return cell
        if kind is contextvars.Context:
            return ("context", self.context(value, seen))
        if kind is types.MethodWrapperType:
            return ("wrapper", value.__name__, self.loosely(value.__self__, seen))
        if kind in (types.WrapperDescriptorType, types.MethodDescriptorType, types.ClassMethodDescriptorType, types.GetSetDescriptorType):
            return ("wrapper", value.__qualname__)
        if kind in (types.CodeType, types.FrameType, types.TracebackType):
            return ("code",)
        if kind is decimal.Context:
            return ("decimal", repr(value))
        if kind is contextvars.Token:
            return ("token", value.var.name, self.loosely(value.old_value, seen) if value.old_value is not contextvars.Token.MISSING else None)
        if kind.__name__ in _AWAITABLES and not hasattr(value, "__dict__"):
            # What it waits on is in no attribute, only among the things it keeps alive.
            return ("await", kind.__name__, tuple([self.loosely(item, seen) for item in gc.get_referents(value)]))
        if hasattr(kind, "__next__") and kind.__module__ in ("builtins", "itertools", "collections", "_collections"):
            return self.iterator(value, seen)
        return self.miss(value)

    def iterator(self, value: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """How far one of Python's own iterators has got: how it would be made again from there."""
        was: tuple[Any, ...] | None = values._inside(value, seen)
        if was is not None:
            return was
        name = type(value).__name__
        if name == "callable_iterator":
            return self.miss(value)  # it stops when what it calls says so, and nothing in it moves
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                made = value.__reduce__()
            return ("iterator", name, tuple([self.loosely(part, seen) for part in made[1:]]))
        except Exception:
            left = operator.length_hint(value, -1)
            return ("iterator", name, left) if left >= 0 else self.miss(value)

    def place(self, owner: Any, seen: dict[int, int]) -> tuple[Any, ...]:
        """Where a function that waits has got to: the line, its variables, and what it was in
        the middle of working out, which is in no variable: the things its loops go through,
        `total` in `total + await price()`, and the function it waits for in its turn."""
        was: tuple[Any, ...] | None = values._inside(owner, seen)
        if was is not None:
            return was
        frame = next((getattr(owner, name) for name in ("cr_frame", "gi_frame", "ag_frame") if hasattr(owner, name)), None)
        if frame is None:
            return ("place", "over")
        held = tuple([(name, self.loosely(value, seen)) for name, value in frame.f_locals.items()])
        rest = [item for item in gc.get_referents(owner) if type(item) not in (types.CodeType, types.FrameType)]
        return ("place", frame.f_code.co_qualname, frame.f_lasti, held, tuple([self.loosely(item, seen) for item in rest]))


_HALFWAY = (types.CoroutineType, types.GeneratorType, types.AsyncGeneratorType)
_AWAITABLES = ("async_generator_asend", "async_generator_athrow", "anext_awaitable", "coroutine_wrapper", "FutureIter")


def _freeze_timeout(value: Any, seen: dict[int, int]) -> Any:
    """`asyncio.timeout` keeps the moment it runs out at: what counts is how far off that is."""
    was = values._inside(value, seen)
    if was is not None:
        return was
    reader = values.running
    return (
        "timeout",
        tuple(
            [
                (name, ("until", reader.until(item)) if name == "_when" and item is not None and reader else values._freeze(item, seen))
                for name, item in vars(value).items()
            ]
        ),
    )


values._FREEZERS[asyncio.Timeout] = _freeze_timeout
# Python makes this one the first time a sum is done with decimals, so it says nothing.
_DECIMAL = repr(decimal.Context())


class Failure(NamedTuple):
    """An exception that nothing in the model dealt with: what it did, whose it was and where it
    came from, when that had to be read before anything else ran."""

    error: BaseException
    owner: int | None
    message: str
    where: tuple[str, ...] = ()


class Step(NamedTuple):
    """A step that was made: how to print it, what it counts as for fairness, the exception it
    ended a call or an action's task with, and those that callbacks and other tasks ended with."""

    label: str
    kind: int
    failure: Failure | None = None
    others: tuple[Failure, ...] = ()


def _called(callback: Any) -> str:
    while isinstance(callback, functools.partial):
        callback = callback.func
    return f"{getattr(callback, '__qualname__', None) or type(callback).__name__}()"


class Run:
    """One run of the model from a starting state, along one schedule."""

    def __init__(self, engine: "Engine", first: int) -> None:
        global _current
        self.engine, self.steady = engine, engine.steady
        restore(engine.model.module, engine.model.initials[first])
        self.steady.now, self.steady.is_read = 0.0, False
        self.steady.reset()
        self.is_over = False
        self.unhandled: list[dict[str, Any]] = []
        self.known: dict[int, weakref.ref[Any]] = {}
        self.serial = itertools.count(1)
        self.loop = _Loop(self)
        # Tasks by number. The actions' own tasks take 1 up to max_tasks; tasks the code
        # starts are numbered after those, in the order they were made, and let go once over.
        self.tasks: dict[int, asyncio.Task[Any]] = {}
        self.titles: dict[int, str] = {}
        self.owners: dict[int, int] = {}
        self.spawned = engine.max_tasks
        self.starting: int | None = None
        # The tasks the code made that have not run yet, each with the task that made it.
        self.fresh: dict[int, int | None] = {}
        # The tasks the code made that ended with an exception, and what they were called.
        self.failed: list[tuple[weakref.ref[Any], str]] = []
        self.waits: dict[int, tuple[asyncio.Future[Any], str]] = {}
        # The functions handed to a thread (to_thread, run_in_executor) that have not run yet.
        self.jobs: dict[int, tuple[asyncio.Future[Any], Callable[..., Any], tuple[Any, ...], str]] = {}
        self.faults = 0
        self.counts = [0] * len(engine.model.actions)
        self.quiet = False
        # Set by `choices` when the limit on tasks kept a call from starting.
        self.is_cut = False
        self.reader = values.running = _Reader(self)
        # The tasks that wait inside something that can't be read, found by `key`.
        self.opaque: set[int] = set()
        _current = self

    # Tasks

    def born(self, coroutine: Coroutine[Any, Any, Any], options: dict[str, Any]) -> asyncio.Task[Any]:
        if self.starting is not None:
            number, self.starting = self.starting, None
        else:
            self.spawned += 1
            number = self.spawned
            self.fresh[number] = self.number_of(asyncio.current_task(self.loop))
        task = self.tasks[number] = _Task(coroutine, number, loop=self.loop, **options)
        self.known[id(task)] = weakref.ref(task)
        return task

    def number_of(self, task: Any) -> int | None:
        return task._pyv_number if type(task) is _Task and task._loop is self.loop else None

    def moves(self, handle: Any) -> int | None:
        """The number of the task a handle carries on. One that only calls a method of a task,
        such as `call_later(1, task.cancel)`, is a callback like any other."""
        callback = handle._callback
        if handle._cancelled or getattr(callback, "__name__", None) not in ("__step", "__wakeup"):
            return None
        return self.number_of(getattr(callback, "__self__", None))

    def ready(self) -> dict[int, Any]:
        """The tasks that can carry on, each with the step it would take, in asyncio's order."""
        found: dict[int, Any] = {}
        for handle in self.loop._ready:
            number = self.moves(handle)
            if number is not None:
                found[number] = handle
        return found

    def offered(self) -> list[int]:
        """The tasks that may go next. Which of several that waited is woken first is up to
        whatever woke them, so each is tried. A task that has only just been made waits for
        nothing: it goes before those made after it, and before the task that made it goes on."""
        found, held, is_first = [], set(), True
        for number in self.ready():
            if number in self.fresh:
                if is_first:
                    found.append(number)
                is_first = False
                held.add(self.fresh[number])
            elif number not in held:
                found.append(number)
        return found

    def turn(self, handle: Any) -> None:
        ready = self.loop._ready
        del ready[next(place for place, waiting in enumerate(ready) if waiting is handle)]
        is_step = self.moves(handle) is not None
        events._set_running_loop(self.loop)
        try:
            try:
                # Under the time limit for one call, as a task's step is one.
                guard.call(handle._run)
            except guard.Exited as error:
                # A task that calls sys.exit keeps it as what it ended with, and is reported.
                task: Any = getattr(handle._callback, "__self__", None)
                if is_step and task.done():
                    return
                self.unhandled.append({"exception": error, "handle": handle})
            except KeyboardInterrupt as error:
                if guard.interrupted() or is_step:
                    raise
                self.unhandled.append({"exception": error, "handle": handle})
        finally:
            events._set_running_loop(None)

    def is_blocked(self) -> bool:
        """Whether a callback is next in the loop's queue: one that put itself back."""
        ready = self.loop._ready
        while ready and ready[0]._cancelled:
            ready.popleft()
        return bool(ready) and self.moves(ready[0]) is None

    def settle(self) -> None:
        """Runs the callbacks that are next in the loop's queue, and the ones those add. One that
        was queued behind a task's step waits for that step, as it does in asyncio. A callback
        that puts itself back is run once and then left for a step of its own."""
        seen: list[tuple[Any, ...]] = []
        for _ in range(_ROUNDS):
            batch = list(itertools.takewhile(lambda handle: handle._cancelled or self.moves(handle) is None, self.loop._ready))
            if not batch:
                return
            ran = []
            for handle in batch:
                if handle._cancelled:
                    self.loop._ready.popleft()
                    continue
                if (handle._callback, handle._args) in seen:
                    return
                ran.append((handle._callback, handle._args))
                self.turn(handle)
            seen += ran

    async def wait(self, text: str) -> int:
        """A task's call on a stand-in stops here until the search says what happens to it."""
        number = self.number_of(asyncio.current_task(self.loop))
        if number is None:
            return 0
        answer = self.loop.create_future()
        self.waits[number] = (answer, text)
        try:
            outcome: int = await answer
            return outcome
        finally:
            # Cancelled, or timed out, before an answer came.
            if self.waits.get(number, (None,))[0] is answer:
                del self.waits[number]

    def timers(self) -> list[Any]:
        """The timers that are set, in the order the loop would run them."""
        waiting = list(self.loop._scheduled)
        ordered = [heapq.heappop(waiting) for _ in range(len(waiting))]
        return [timer for timer in ordered if not timer._cancelled]

    def waits_at(self, stuck: list[int]) -> list[str]:
        """The line of the user's own that each of some tasks waits at."""
        found = ((number, waits_at(_within(self.tasks[number].get_coro()))) for number in stuck)
        return [f"task {number}: {line}" for number, line in found if line is not None]

    def live(self) -> list[int]:
        return sorted(number for number, task in self.tasks.items() if not task.done())

    def hand_over(self, function: Any, arguments: tuple[Any, ...]) -> asyncio.Future[Any]:
        """A function is handed to a thread. It is not run on one: it runs in one piece, as a
        step of its own that the search may take at any later moment, so the tasks can do
        anything before it, and nothing while it runs."""
        self.engine.handed_over = True
        shown: Any = function
        given = arguments
        while isinstance(shown, functools.partial) and not shown.keywords:
            # asyncio.to_thread wraps the function to keep its context variables.
            if getattr(shown.func, "__name__", "") == "run" and shown.args and callable(shown.args[0]):
                shown, given = shown.args[0], (*shown.args[1:], *given)
            else:
                shown, given = shown.func, (*shown.args, *given)
        name = getattr(shown, "__qualname__", None) or getattr(shown, "__name__", None) or type(shown).__name__
        # Where an object is in memory is no part of the state, and differs in the next run.
        text = ADDRESS.sub("", f"{name}({', '.join(format_value(item) for item in given)})")
        answer = self.loop.create_future()
        number = next(n for n in range(1, len(self.jobs) + 2) if n not in self.jobs)
        self.jobs[number] = (answer, function, arguments, text)
        return answer

    # Steps

    def choices(self) -> list[Choice]:
        found: list[Choice] = []
        model, ready, timers = self.engine.model, self.offered(), self.timers()
        busy = sum(1 for number in self.live() if number <= self.engine.max_tasks)
        for index, action in enumerate(model.actions):
            if action.max_calls is not None and self.counts[index] >= action.max_calls:
                continue
            if action.is_async and busy >= self.engine.max_tasks:
                # A call the limit on tasks kept from starting.
                self.engine.cut_tasks = self.is_cut = True
                continue
            found.extend(("start", index, call) for call in range(len(self.engine.calls[index])))
        found.extend(("resume", number) for number in sorted(ready))
        for number in sorted(self.waits):
            if self.waits[number][0].done():
                continue  # the call was cancelled, and nobody hears the answer any more
            outcomes = 3 if self.faults < self.engine.max_faults else 1
            found.extend(("settle", number, outcome) for outcome in range(outcomes))
        found.extend(("thread", number) for number in sorted(self.jobs))
        if self.is_blocked():
            found.append(("turn",))
        if timers and (not ready or timers[0]._when <= self.steady.moment):
            found.append(("time",))
        return found

    def allows(self, choice: Choice) -> bool:
        """Whether a step can be made here. Time can pass while tasks are ready, too: the search
        lets it only where they go round and round until it does."""
        return choice in self.choices() or (choice == ("time",) and bool(self.timers()))

    def take(self, choice: Choice, is_new: bool = False) -> Step:
        """Makes one step. `is_new` says that the search is making it for the first time."""
        self.steady.reset()
        self.unhandled.clear()
        step = self.make(choice)
        for number in [number for number, task in self.tasks.items() if number > self.engine.max_tasks and task.done()]:
            self.let_go(number, is_new)
        return step._replace(others=tuple(self.lost()))

    def let_go(self, number: int, is_new: bool) -> None:
        """A task the code made is over. Only the model may hold on to it from here: asyncio
        reports an exception nobody looked at when the last one who could have lets go."""
        task, title = self.tasks.pop(number), self.name(number)
        if task.cancelled() or not task._log_traceback:
            return
        self.failed.append((weakref.ref(task), title))
        del task
        if is_new and self.failed[-1][0]() is not None:
            gc.collect()  # its frames may hold the task in a ring

    def lost(self) -> list[Failure]:
        """What asyncio was left with: the exception of a callback, and one of a task or a future
        that went away before anything looked at it."""
        found = []
        for context in self.unhandled:
            error = context.get("exception")
            if isinstance(error, PyvError):
                raise error
            if error is None or getattr(error, "pyv_injected", False):
                continue
            if "handle" in context:
                callback = context["handle"]._callback
                found.append(Failure(error, None, guard.describe(f"the callback {_called(callback)}", error)))
            else:
                future = context.get("future")
                title = f"{_called_by(future)} [task {future._pyv_number}]" if type(future) is _Task else "a future"
                found.append(Failure(error, None, f"{guard.describe(title, error)}{_UNSEEN}"))
        self.unhandled.clear()
        return found

    def unseen(self) -> list[Failure]:
        """The exceptions of tasks the model still holds that nothing has looked at so far."""
        held = [(task(), title) for task, title in self.failed]
        return [
            Failure(task._exception, None, f"{guard.describe(f'{title} [task {task._pyv_number}]', task._exception)}{_UNSEEN}")
            for task, title in held
            if task is not None and task._log_traceback and not getattr(task._exception, "pyv_injected", False)
        ]

    def make(self, choice: Choice) -> Step:
        model, kind = self.engine.model, choice[0]
        if kind == "start":
            action = model.actions[choice[1]]
            label, arguments = self.engine.calls[choice[1]][choice[2]]
            self.counts[choice[1]] += 1
            if not action.is_async:
                try:
                    guard.call(action.run, (_handed(arguments, True),))
                except PyvError:
                    raise
                except BaseException as error:
                    if isinstance(error, KeyboardInterrupt) and guard.interrupted():
                        raise  # the user's Ctrl-C, not a `raise KeyboardInterrupt` of the model's
                    return Step(label, choice[1], Failure(error, choice[1], guard.describe(label, error), _compared(error)))
                self.settle()
                return Step(label, choice[1])
            number = next(n for n in range(1, self.engine.max_tasks + 1) if n not in self.live())
            self.starting = number
            self.tasks.pop(number, None)
            self.titles[number], self.owners[number] = label, choice[1]
            events._set_running_loop(self.loop)
            try:
                self.loop.create_task(action.run(_handed(arguments, True)))
            finally:
                events._set_running_loop(None)
            return self.advance(number, f"{label} [task {number}]", choice[1])
        if kind == "resume":
            number = choice[1]
            title = self.titles.get(number) or self.name(number)
            return self.advance(number, f"{title} resumes [task {number}]", self.engine.kind(f"task {number} resumes"))
        if kind == "settle":
            number, outcome = choice[1], choice[2]
            answer, text = self.waits.pop(number)
            self.faults += outcome > 0
            answer.set_result(outcome)
            self.settle()
            return Step(f"I/O answers [task {number}]: {text} {OUTCOMES[outcome]}", self.engine.kind(f"I/O for task {number}"))
        if kind == "thread":
            number = choice[1]
            answer, function, handed, text = self.jobs.pop(number)
            label, counted = f"thread runs [thread {number}]: {text}", self.engine.kind(f"thread {number} runs")
            result, wrong = None, None
            try:
                result = guard.call(function, handed)
            except PyvError:
                raise
            except guard.Ended as raised:
                # It ends the program, or never ends: no answer for the task to deal with.
                return Step(label, counted, Failure(raised, None, guard.describe(text, raised)))
            except BaseException as raised:
                if isinstance(raised, KeyboardInterrupt) and guard.interrupted():
                    raise
                wrong = raised
            if not answer.done():  # the task that asked may have been cancelled meanwhile
                if wrong is None:
                    answer.set_result(result)
                else:
                    answer.set_exception(wrong)
            self.settle()
            return Step(label, counted)
        if kind == "turn":
            self.settle()
            return Step("the event loop runs its callbacks", self.engine.kind("the event loop turns"))
        due, waiting = self.timers()[0]._when, self.loop._scheduled
        self.steady.now = due if due > self.steady.moment else max(self.steady.moment + _TICK, math.nextafter(self.steady.moment, math.inf))
        while waiting and (waiting[0]._cancelled or waiting[0]._when <= self.steady.moment):
            timer = heapq.heappop(waiting)
            timer._scheduled = False
            if not timer._cancelled:
                self.loop._ready.append(timer)
        self.settle()
        return Step(f"time passes to +{self.steady.moment:g}s", self.engine.kind("time passes"))

    def name(self, number: int) -> str:
        return self.titles[number] if number in self.titles else self.titles.setdefault(number, _called_by(self.tasks[number]))

    def advance(self, number: int, label: str, kind: int) -> Step:
        handle = self.ready().get(number)
        task: Any = self.tasks[number]
        if handle is None:
            raise PyvError(f"pyv lost task {number}; this is a bug in pyv")
        self.name(number)
        self.fresh.pop(number, None)
        try:
            self.turn(handle)
        except PyvError:
            raise
        except BaseException as error:
            # asyncio lets a KeyboardInterrupt or SystemExit through once the task has it.
            if (isinstance(error, KeyboardInterrupt) and guard.interrupted()) or not task.done():
                raise
        where = _compared(task._exception) if task.done() else ()
        self.settle()
        if not task.done() or task.cancelled() or task._exception is None:
            return Step(label, kind)
        ended = task._exception
        if getattr(ended, "pyv_injected", False):
            return Step(f"{label}: the task ended with the injected {type(ended).__name__}", kind)
        if number > self.engine.max_tasks and isinstance(ended, Exception) and not isinstance(ended, guard.Ended):
            # Whoever waits for the task gets the exception, and may well deal with it.
            return Step(f"{label}: the task ended with {type(ended).__name__}", kind)
        task.exception()  # so that asyncio takes it for seen
        return Step(label, kind, Failure(ended, self.owners.get(number), guard.describe(label, ended), where))

    # What a state is

    def key(self) -> tuple[Any, ...]:
        """Everything that can change what happens next. All of it is written in one go, so that
        a list, a future or a timer that two places hold is the same thing in both: which task is
        first in line for a lock is told by whose future is first in the lock's own queue."""
        model, reader = self.engine.model, self.reader
        module = model.module
        tracker: Any = tracker_of(module)
        reader.missed.clear()
        self.opaque.clear()
        if model.view is None:
            _, _, hidden = tracker.capture({name: vars(module).get(name, MISSING) for name in model.state_names})
            seen, held = tracker.met, (*tracker.named_key, hidden)
        else:
            tracker.capture()
            seen, viewed = {}, guard.call(model.view)
            try:
                held = (values._freeze(viewed, seen),)
            except (values.Unkept, RecursionError):
                held = (freeze(viewed),)  # says what is wrong with it
        try:
            told: tuple[Any, ...] = _without_ids((held, *self.under_way(seen)), seen)
            return told
        except RecursionError:
            raise PyvUnsupportedError("pyv can't keep what a task holds in a model's state: it is nested too deeply") from None

    def under_way(self, seen: dict[int, int]) -> tuple[Any, ...]:
        """What the tasks, the loop and the outside world are in the middle of."""
        reader, loosely = self.reader, self.reader.loosely
        ready, tasks = self.ready(), []
        for number in self.live():
            task: Any = self.tasks[number]
            missed = len(reader.missed)
            step = ready.get(number)
            tasks.append(
                (
                    number,
                    self.titles.get(number),
                    None if step is None else loosely(step._args, seen),
                    (task._must_cancel, task._num_cancels_requested, loosely(task._cancel_message, seen)),
                    loosely(task._fut_waiter, seen),
                    loosely(task._coro, seen),
                    reader.calls(task._callbacks, seen),
                    reader.context(task._context, seen),
                    reader.extras(task, seen),
                )
            )
            if len(reader.missed) > missed:
                self.opaque.add(number)
        waits = tuple([(number, text, loosely(answer, seen)) for number, (answer, text) in sorted(self.waits.items()) if not answer.done()])
        jobs = tuple([(number, text, loosely((answer, function, given), seen)) for number, (answer, function, given, text) in sorted(self.jobs.items())])
        timers = tuple([(reader.until(timer._when), reader.handle(timer, seen)) for timer in self.timers()])
        capped = tuple(self.counts[index] for index, action in enumerate(self.engine.model.actions) if action.max_calls is not None)
        faults = self.faults if waits or self.engine.has_stand_ins else 0
        self.engine.unread.update(reader.missed)
        return (tuple(tasks), self.queue(seen), waits, timers, capped, faults, jobs, self.steady.moment if self.steady.is_read else None)

    def queue(self, seen: dict[int, int]) -> tuple[Any, ...]:
        """The loop's queue, as far as its order counts: the callbacks and the tasks that have
        not run yet, in order, and between them the tasks that are ready, which go in any order."""
        found: list[Any] = [set()]
        for handle in self.loop._ready:
            number = self.moves(handle)
            if number is not None and number not in self.fresh:
                found[-1].add(number)
            elif not handle._cancelled:
                found += [("fresh", number, self.fresh[number]) if number is not None else self.reader.handle(handle, seen), set()]
        return tuple([tuple(sorted(part)) if type(part) is set else part for part in found])

    def shown(self) -> Snapshot:
        model = self.engine.model
        tracker: Any = tracker_of(model.module)
        copied, _, hidden = tracker.capture()
        held = vars(model.module)
        state = Snapshot({name: _display(held.get(name, MISSING), self.known) for name in model.state_names})
        state.hidden = {label: _display(value, self.known) for label, value in copied.items()}
        state.refs, state.hidden_key = {}, hidden
        if self.steady.moment:
            state["time"] = _Text(f"+{self.steady.moment:g}s")
        return state

    def close(self) -> None:
        global _current
        self.is_over = True
        # What a task that is thrown away does on the way out (a `finally` that awaits, an
        # `__aexit__` that asks for the loop) is of no account: the next run starts afresh.
        events._set_running_loop(self.loop)
        try:
            # One that ends may start others on its way out, which are thrown away in their turn.
            closed: set[int] = set()
            while waiting := [number for number in self.tasks if number not in closed]:
                closed.update(waiting)
                for task in [self.tasks[number] for number in waiting]:
                    if not task.done():
                        self.throw_away(task)
        finally:
            events._set_running_loop(None)
        self.loop._ready.clear()
        self.loop._scheduled.clear()
        self.loop.close()
        self.known.clear()
        _current = values.running = None


    @staticmethod
    def throw_away(task: Any) -> None:
        coroutine, context = task.get_coro(), task.get_context()
        for _ in range(100):
            try:
                # In the task's own context: a ContextVar set there on the way out is not set here.
                context.run(coroutine.close)
            except RuntimeError:
                continue  # it awaited again in place of ending: once more
            except KeyboardInterrupt:
                if guard.interrupted():
                    raise
            except BaseException:
                pass
            return


def _compared(error: BaseException | None) -> tuple[str, ...]:
    """Where a failed `assert` is, with what it compared: read before another step changes that."""
    return tuple(raised_at(error, True)) if isinstance(error, AssertionError) else ()


def _where_raised(failure: Failure) -> list[str]:
    return list(failure.where) or raised_at(failure.error)


def _within(coroutine: Any) -> list[Any]:
    """The frames of a function that waits, from the innermost out."""
    frames: list[Any] = []
    while coroutine is not None:
        kind = next((name for name in ("cr", "gi", "ag") if hasattr(coroutine, f"{name}_frame")), None)
        if kind is None:
            break
        if getattr(coroutine, f"{kind}_frame") is not None:
            frames.append(getattr(coroutine, f"{kind}_frame"))
        coroutine = getattr(coroutine, "gi_yieldfrom" if kind == "gi" else f"{kind}_await")
    return frames[::-1]


def _called_by(task: Any) -> str:
    return f"{getattr(task.get_coro(), '__name__', 'task')}()"


_UNSEEN = ", and nothing looked at it"


def _write(choice: Choice, model: Model) -> str:
    if choice[0] == "start":
        return f"start {model.actions[choice[1]].name} {choice[2]}"
    return " ".join(str(part) for part in choice)


def _read(text: str, model: Model) -> list[Choice]:
    names = {action.name: index for index, action in enumerate(model.actions)}
    choices: list[Choice] = []
    for part in filter(None, (part.strip() for part in text.split(";"))):
        words = part.split()
        try:
            if words[0] == "start":
                choices.append(("start", names[words[1]], int(words[2])))
            elif words[0] in ("init", "resume", "thread"):
                choices.append((words[0], int(words[1])))
            elif words[0] == "settle":
                choices.append(("settle", int(words[1]), int(words[2])))
            elif words[0] in ("time", "turn"):
                choices.append((words[0],))
            else:
                raise KeyError(words[0])
        except (KeyError, IndexError, ValueError):
            raise PyvPythonError(f"pyv can't read the step {part!r} of the schedule") from None
    if not choices or choices[0][0] != "init":
        raise PyvPythonError("A schedule starts with a step such as `init 0`")
    return choices


# A call to a stand-in holds the run it is part of while it waits.
values._FREEZERS[Run] = lambda value, seen: ("run",)


class Engine:
    def __init__(self, model: Model, throws: Throws, steady: Steady, max_tasks: int, max_faults: int) -> None:
        self.model, self.throws, self.steady = model, throws, steady
        self.max_tasks, self.max_faults = max_tasks, max_faults
        self.calls = [list(action.calls()) for action in model.actions]
        self.has_stand_ins = bool(environments_of(model.module))
        self.graph = _Graph(model)
        self.left_out = told_apart(model)
        # Whether the limit on tasks kept a call from starting, and whether a function was
        # handed to a thread: a result says what it took on trust.
        self.cut_tasks = self.handed_over = False
        # The kinds of things a waiting task held that couldn't be read, and the exceptions of
        # tasks the model kept that nothing had looked at when every task was over.
        self.unread: set[str] = set()
        self.unseen: set[str] = set()
        self.takes_before = {rule.name: bool(inspect.signature(rule.function).parameters) for rule in model.action_constraints}
        # Tasks that are ready do carry on, calls are answered and time does pass.
        self.graph.weak = list(self.graph.weak)
        rule = "assume.symmetric" if model.symmetric else "@refines" if model.refinements else None
        if rule is not None:
            raise PyvUnsupportedError(f"pyv can't use {rule} in a model with async actions or stand-ins yet")

    def kind(self, name: str) -> int:
        names = self.graph.action_names
        if name not in names:
            names.append(name)
            self.graph.weak.append(len(names) - 1)
        return names.index(name)

    def play(self, schedule: tuple[Choice, ...]) -> Run:
        run = Run(self, schedule[0][1])
        for choice in schedule[1:]:
            if not run.allows(choice):
                run.close()
                raise PyvPythonError(
                    f"The step `{_write(choice, self.model)}` can't be taken here: the model ran differently "
                    "from the last time these steps were made. Something it depends on is outside the "
                    "state pyv keeps, such as a file or the real clock."
                )
            run.take(choice)
        return run

    def failed(self, failure: Failure) -> bool:
        """Whether an exception that ended a call, a task or a callback is a failure of the check."""
        if isinstance(failure.error, PyvError):
            raise failure.error  # something pyv can't check, which is no fault of the model's
        may_raise = self.model.actions[failure.owner].may_raise if failure.owner is not None else ()
        return not self.throws.refuses(failure.error, may_raise)

    # What is checked of a step and of a state, the same in a search and when a schedule is replayed.
    # `trace` gives the steps so far, for a violation.

    def test(self, rule: Predicate | SimpleNamespace, trace: Callable[[], list[TraceStep]], *arguments: Any) -> bool:
        try:
            return truth(rule.name, guard.call(rule.function, arguments))
        except PyvError:
            raise
        except KeyboardInterrupt:
            if guard.interrupted():
                raise
            raise _Stop(Violation("exception", rule.name, f"{rule.name} raised KeyboardInterrupt", trace())) from None
        except Exception as error:
            raise _Stop(Violation("exception", rule.name, guard.describe(rule.name, error), trace(), where=raised_at(error, True))) from error

    def check_step(self, step: Step, trace: Callable[[], list[TraceStep]]) -> None:
        """Stops at an exception that nothing dealt with, or a change that can't be undone. `trace` is the steps before this one."""
        for failure in (*([step.failure] if step.failure else []), *step.others):
            if self.failed(failure):
                raise _Stop(Violation("exception", step.label, failure.message, [*trace(), TraceStep(step.label, None)], where=_where_raised(failure)))
        unchanged(self.model.module, self.left_out, step.label)

    def check_rules(self, before: SimpleNamespace, trace: Callable[[], list[TraceStep]]) -> None:
        for rule in self.model.step_properties:
            if not self.test(rule, trace, before):
                raise _Stop(Violation("step", rule.name, f"{rule.name} is violated by a step", trace()))

    def check_state(self, trace: Callable[[], list[TraceStep]]) -> None:
        for invariant in self.model.invariants:
            if not self.test(invariant, trace):
                raise _Stop(Violation("invariant", invariant.name, f"{invariant.name} is violated", trace()))

    def check_end(
        self, stuck: list[int], unseen: list[Failure], deadlock: bool, trace: Callable[[], list[TraceStep]], waits: Callable[[], list[str]]
    ) -> None:
        """For a state nothing leads out of: `stuck` is the tasks that wait in it, `unseen` the
        exceptions that nothing will look at now. `waits` gives the lines the tasks wait at."""
        if deadlock:
            raise _Stop(Violation("deadlock", "deadlock", "Deadlock: nothing can happen from this state", trace(), where=waits()))
        if stuck:
            message = f"Deadlock: task {', '.join(map(str, stuck))} waits for something that can never happen"
            raise _Stop(Violation("deadlock", "deadlock", message, trace(), where=waits()))
        for failure in unseen:
            if self.failed(failure):
                raise _Stop(Violation("exception", "exception", failure.message, trace(), where=_where_raised(failure)))


def _assumed(engine: Engine, max_tasks: int, max_faults: int) -> list[str]:
    """What a run with tasks left untried, one sentence each."""
    lines = []
    if engine.cut_tasks:
        # Said only when the limit kept a call from starting: otherwise nothing rests on it.
        lines.append(f"no more than {max_tasks} async action{'' if max_tasks == 1 else 's'} run at once (--max-tasks)")
    if engine.handed_over:
        lines.append(
            "a function handed to a thread (to_thread, run_in_executor) runs in one piece, at any "
            "later moment: nothing else runs in the middle of it"
        )
    if engine.unread:
        lines.append(
            f"what a waiting task holds of the kind {', '.join(sorted(engine.unread))} can't be read: "
            "states that differ in that alone were taken for one"
        )
    if environments_of(engine.model.module):
        lines.append(
            f"no more than {max_faults} call{'' if max_faults == 1 else 's'} on a stand-in "
            f"fail{'s' if max_faults == 1 else ''} in one run (--max-faults)"
        )
    return lines


def explore(
    model: Model,
    throws: Throws,
    steady: Steady,
    max_states: int,
    max_tasks: int,
    max_faults: int,
    replay: str | None,
    deadlock: bool,
    progress: Progress,
) -> CheckResult:
    engine = Engine(model, throws, steady, max_tasks, max_faults)
    kind, steady.__class__ = type(steady), _Clock
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        try:
            if replay is not None:
                result = _replay(engine, _read(replay, model), deadlock)
            else:
                result = _explore(engine, max_states, deadlock, progress)
            result.assumed = _assumed(engine, max_tasks, max_faults)
            if result.ok:
                result.notes.extend(f"{text}, in a state the run reached with every task over" for text in sorted(engine.unseen))
            return result
        finally:
            steady.__class__ = kind
            gc.unfreeze()
            restore(model.module, model.initial)


def _rules(model: Model) -> list[str]:
    return [*(rule.name for rule in (*model.invariants, *model.step_properties)), *(rule.name for rule in model.temporal)]


class _Stop(Exception):
    def __init__(self, violation: Violation) -> None:
        super().__init__(violation.message)
        self.violation = violation


def _explore(engine: Engine, max_states: int, deadlock: bool, progress: Progress) -> CheckResult:
    model, graph = engine.model, engine.graph

    def why() -> str:
        return growth(graph.states, "how far the running tasks have got")

    progress.follow(graph.depths, why)
    schedules: list[tuple[Choice, ...]] = []
    options: list[list[Choice]] = []
    cuts: list[bool] = []  # the states where the limit on tasks kept a call from starting
    late: list[bool] = []  # those with a timer that is set, and a task that is ready to go first
    unseen: list[list[Failure]] = []
    left_out: set[int] = set()  # those with a step that an assumption leaves out
    keys: list[tuple[Any, ...]] = []
    ids: dict[tuple[Any, ...], int] = {}
    futures = [(item.function, item.name) for item in model.temporal]
    futures += [(item.target, item.name) for item in model.temporal if item.target is not None]
    for function, _ in futures:
        graph.truths[id(function)] = []
    generated = settled = 0
    schedule: tuple[Choice, ...] = ()

    def add(run: Run, key: tuple[Any, ...], state: Snapshot, parent: tuple[int, str] | None) -> int:
        node = len(graph.states)
        ids[key] = node
        keys.append(key)
        schedules.append(schedule)
        run.is_cut = False
        options.append(run.choices())
        cuts.append(run.is_cut)
        late.append(("time",) not in options[node] and bool(run.timers()))
        unseen.append(run.unseen())
        if unseen[node] and not run.live() and not run.timers():
            engine.unseen.update(failure.message for failure in unseen[node] if engine.failed(failure))
        graph.states.append(state)
        graph.parents.append(parent)
        graph.depths.append(graph.depths[parent[0]] + 1 if parent else 0)
        graph.edges.append([])
        graph.unchanged.append([])
        if parent is None:
            graph.roots.append(node)
        if node >= max_states:
            raise PyvIncompleteError(
                f"pyv stopped after {max_states:,} distinct states: bound the model with "
                "@assume.max_calls or @assume.within, or raise --max-states" + why()
            )
        engine.check_state(lambda: graph.trace_to(node))
        for function, name in futures:
            graph.truths[id(function)].append(engine.test(SimpleNamespace(function=function, name=name), lambda: graph.trace_to(node)))
        if _is_sampled(node) and (model.invariants or futures):
            only_read(run, key, state)
        return node

    def only_read(run: Run, key: tuple[Any, ...], state: Snapshot) -> None:
        """Stops when a rule changed the state it was asked about, but for a value it worked out
        and kept, as a library's lazy property does."""
        if run.key() != key and not _only_fills(state, run.shown()):
            raise PyvPythonError(_CHANGED.format(name="A rule"))

    def finish(violation: Violation | None) -> CheckResult:
        from ..search.explore import _show_hidden

        tracked = _show_hidden(graph, violation)
        written = "; ".join(_write(choice, model) for choice in schedule) if schedule else None
        return CheckResult(
            violation is None, generated, len(graph.states), max(graph.depths, default=0), violation, _rules(model), written, tracked, graph
        )

    def follow(node: int, choice: Choice) -> None:
        """Makes one step from a state, and keeps what it leads to."""
        nonlocal generated, schedule
        progress.look()
        run = engine.play(schedules[node])
        try:
            if run.key() != keys[node]:
                raise PyvPythonError(
                    f"The steps `{'; '.join(_write(item, model) for item in schedules[node])}` reached a "
                    f"different state the second time they were made: {_apart(run, graph.states[node], keys[node])}. "
                    "Something the model depends on is outside the state pyv keeps, such as a file or the real clock."
                )
            schedule = (*schedules[node], choice)
            step = run.take(choice, is_new=True)
            label, kind = step.label, step.kind
            generated += 1
            engine.check_step(step, lambda: graph.trace_to(node))
            if step.failure is not None and choice[0] == "start":
                # The call was turned down, as if it had not been made.
                graph.unchanged[node].append((kind, label))
                return
            key = run.key()

            def trace() -> list[TraceStep]:
                return [*graph.trace_to(node), TraceStep(label, run.shown())]

            if key == keys[node]:
                if choice[0] == "resume" and choice[1] in run.opaque:
                    raise PyvUnsupportedError(
                        f"pyv can't tell whether {label} got anywhere: the task waits inside something "
                        "whose place pyv can't read (an iterator or an awaitable written in C), and "
                        "nothing else in the state changed. Keep what it counts in a variable"
                    )
                graph.unchanged[node].append((kind, label))
                return
            before = SimpleNamespace(**graph.states[node])
            is_asked = _is_sampled(generated) and bool(model.constraints or model.action_constraints or model.step_properties)
            shown: Any = run.shown() if is_asked else None
            if not all(engine.test(rule, trace) for rule in model.constraints) or not all(
                engine.test(rule, trace, *([before] if engine.takes_before[rule.name] else [])) for rule in model.action_constraints
            ):
                left_out.add(node)
                return
            engine.check_rules(before, trace)
            if is_asked:
                only_read(run, key, shown)
            target = ids.get(key)
            if target is None:
                target = add(run, key, run.shown(), (node, label))
                queue.append((target, options[target]))
            graph.edges[node].append((kind, label, target))
        finally:
            run.close()

    # The states to go on from, each with the steps to make from it.
    queue: deque[tuple[int, list[Choice]]] = deque()
    try:
        for first in range(len(model.initials)):
            schedule = (("init", first),)
            run = Run(engine, first)
            try:
                generated += 1
                start = TraceStep("start", run.shown())
                if not all(engine.test(rule, lambda: [start]) for rule in model.constraints):
                    continue  # left out, as a step to it would be
                key = run.key()
                if key not in ids:
                    node = add(run, key, run.shown(), None)
                    queue.append((node, options[node]))
            finally:
                run.close()
        if not queue:
            names = " and ".join(rule.name for rule in model.constraints)
            raise PyvPythonError(f"No state the model can start in is one that {names} allows, so there is nothing to check")
        while queue:
            if len(keys) >= settled * 1.25 + 200:
                # The states kept so far stay to the end. The collector would go through all of
                # them each time it looks for a task that nothing holds any more.
                settled = len(keys)
                gc.collect()
                gc.freeze()
            node, choices = queue.popleft()
            for choice in choices:
                follow(node, choice)
            if not (graph.edges[node] or cuts[node] or late[node]):
                # Where more could happen if more tasks were allowed, it is no deadlock of the model's.
                schedule = schedules[node]
                stuck = _waiting(options[node], keys[node])

                def waits() -> list[str]:
                    run = engine.play(schedules[node])
                    try:
                        return run.waits_at(stuck)
                    finally:
                        run.close()

                engine.check_end(stuck, [] if node in left_out else unseen[node], deadlock, lambda: graph.trace_to(node), waits)
            if not queue:
                for node in _going_round(graph, late, len(model.actions)):
                    late[node] = False
                    queue.append((node, [("time",)]))
        schedule = ()
        return finish(_check_liveness(graph))
    except _Stop as stop:
        return finish(stop.violation)


# What `Run.under_way` writes down of a task, after its number, and of the rest.
_OF_A_TASK = (
    "the call it is", "what it is woken with", "how it was cancelled", "what it waits for", "where it has got to",
    "what is called when it is over", "its ContextVars", "what is set on it",
)
_OF_THE_REST = (
    "the event loop's queue", "the calls on stand-ins", "the timers", "how often an action ran",
    "how many calls failed", "the functions handed to a thread", "the time",
)


def _apart(run: Run, was: Any, key: tuple[Any, ...]) -> str:
    """What differs between a state as it was reached first, with its key, and the one a run is in."""
    model, now, again = run.engine.model, run.shown(), run.key()
    if again[0] != key[0]:
        if model.view is not None:
            path, one, two = _where(key[0][0], again[0][0], [])
            return f"what {model.view.__name__} gives{''.join(f' at {name}' for name in path[-1:])} ({_plainly(one)}, then {_plainly(two)})"
        sides = [{**dict(zip(model.state_names, held)), **{item[1][0][1]: item[1][1] for item in held[-1][1]}} for held in (key[0], again[0])]
        first, second = sides
        name = next(name for name in [*first, *second] if first.get(name) != second.get(name))
        told = [{name: held[name]} if name in held else {} for held in ({**state, **state.hidden} for state in (was, now))]
        if any(told) and freeze(told[0]) != freeze(told[1]):
            return ", then ".join(_differences(*told))
        return f"{name} ({', then '.join(_plainly(side.get(name, 'not there')) for side in sides)})"
    if again[1] != key[1]:
        for one, two in zip(key[1], again[1]):
            for what, before, after in zip(_OF_A_TASK, one[1:], two[1:]):
                if before != after:
                    path, before, after = _where(before, after, [])
                    named = f": {'.'.join(path)}" if path else ""
                    return f"in task {one[0]}, {what}{named} ({_plainly(before)}, then {_plainly(after)})"
        return "which tasks are still going"
    return next(what for what, one, two in zip(_OF_THE_REST, key[2:], again[2:]) if one != two)


def _going_round(graph: _Graph, late: list[bool], actions: int) -> list[int]:
    """The states whose tasks go round until time passes, as `while not done: await sleep(0)`
    does: a timer is set, a task is always ready, and no steps of theirs lead anywhere else."""
    sources: dict[int, list[int]] = {}
    for node, edges in enumerate(graph.edges):
        for kind, _, target in edges:
            if kind >= actions:
                sources.setdefault(target, []).append(node)
    found = {node for node, is_late in enumerate(late) if not is_late}
    work = list(found)
    while work:
        for node in sources.get(work.pop(), ()):
            if node not in found:
                found.add(node)
                work.append(node)
    return [node for node in range(len(late)) if node not in found]


def _waiting(choices: list[Choice], key: tuple[Any, ...]) -> list[int]:
    """The tasks of a state that are still going, when nothing at all can happen next."""
    return [] if choices else [task[0] for task in key[1]]


def _replay(engine: Engine, schedule: list[Choice], deadlock: bool) -> CheckResult:
    """Runs one schedule, checking after each step what the search checks."""
    model, graph = engine.model, engine.graph
    if schedule[0][1] >= len(model.initials):
        raise PyvPythonError(f"The model has no starting state {schedule[0][1]}")
    run = Run(engine, schedule[0][1])
    steps = [TraceStep("start", run.shown())]
    violation = None

    def trace() -> list[TraceStep]:
        return list(steps)

    try:
        engine.check_state(trace)
        for choice in schedule[1:]:
            if not run.allows(choice):
                raise PyvPythonError(f"The step `{_write(choice, model)}` can't be taken at this point of the schedule")
            step = run.take(choice, is_new=True)
            engine.check_step(step, trace)
            steps.append(TraceStep(step.label, run.shown()))
            engine.check_rules(SimpleNamespace(**(steps[-2].state or {})), trace)
            engine.check_state(trace)
        key, run.is_cut = run.key(), False
        choices = run.choices()
        if not run.is_cut and all(_changes_nothing(engine, schedule, choice, key) for choice in choices):
            stuck = _waiting(choices, key)
            engine.check_end(stuck, run.unseen(), deadlock, trace, lambda: run.waits_at(stuck))
    except _Stop as stop:
        violation = stop.violation
    finally:
        run.close()
    graph.states, graph.parents, graph.depths = [step.state or {} for step in steps], [None] * len(steps), [0] * len(steps)
    graph.edges, graph.unchanged = [[] for _ in steps], [[] for _ in steps]
    written = "; ".join(_write(choice, model) for choice in schedule)
    return CheckResult(
        violation is None, len(steps), len(steps), len(steps) - 1, violation, _rules(model), written, [], graph, replayed=steps
    )


def _changes_nothing(engine: Engine, schedule: list[Choice], choice: Choice, key: tuple[Any, ...]) -> bool:
    """Whether a step from the state at the end of a schedule leaves it as it is."""
    run = engine.play(tuple(schedule))
    try:
        step = run.take(choice)
        return (step.failure is not None and choice[0] == "start") or run.key() == key
    finally:
        run.close()
