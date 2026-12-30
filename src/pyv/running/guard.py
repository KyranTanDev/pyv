"""Keeps a call of the code under check from ending or stalling the run that makes it.

A model's code is real Python, so a call can do what any Python can: go round a loop forever,
wait for a line on stdin, call `sys.exit`, start a process. While a check runs:

- a call that goes on for longer than the time limit is stopped, and comes back as CallTimeout
- `sys.exit` and `os._exit` in a call come back as Exited
- stdin is at its end, so `input()` raises EOFError as it does with nothing to read
- what is logged where the program set up no logging is not printed, at every call the search makes
- starting a process stops the run with an error, as pyv can't follow a second process

The time limit is kept with a timer signal. That needs the main thread of a process on a
system that has `setitimer`, with nobody else using the alarm; anywhere else there is no limit
and the rest still holds.
"""

import contextlib
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Iterator
from typing import Any

from ..errors import NO_PROCESS, PyvUnsupportedError

DEFAULT_TIMEOUT = 10.0

# Python's own, kept from before anything is swapped.
real_exit = os._exit
real_fork = getattr(os, "fork", None)


class Ended(Exception):
    """A call that ended in a way that is no exception of the model's: it reads as what the
    call did, after the call's name."""


class CallTimeout(Ended):
    """The call was still going when its time ran out."""


class Exited(Ended):
    """The call asked for the whole program to stop."""


class Alarm(BaseException):
    """Raised by the timer inside a call that has gone on too long. Not an Exception, so that
    the code under check is unlikely to catch it."""


class _Exit(SystemExit):
    """What `os._exit` raises inside a call."""


def _seconds(limit: float) -> str:
    return f"{limit:g}s"


def describe(label: str, error: BaseException) -> str:
    """What a call that ended with an exception did, as a result says it."""
    if isinstance(error, (Ended, Alarm)):
        return f"{label} {error}"
    if isinstance(error, SystemExit):
        return f"{label} {_exit_text(error)}"
    text = str(error)
    return f"{label} raised {type(error).__name__}: {text}" if text else f"{label} raised {type(error).__name__}"


def _exit_text(error: SystemExit) -> str:
    name = "os._exit" if isinstance(error, _Exit) else "sys.exit"
    code = "" if error.code is None else repr(error.code)
    return f"called {name}({code})"


# Held while a model is loaded or checked. pyv stands in for parts of Python that the
# whole process shares, so a second thread waits its turn. The thread that has it may take it again.
one_at_a_time = threading.RLock()

# How deep in calls of the code under check the main thread is, and a number that changes
# with each one, so the timer can tell a call that is still going from the one after it.
_depth = 0
_serial = 0
# The time one call may take, in seconds. Zero when there is no limit.
_limit = 0.0
_period = 0.0
_watched = -1
_ticks = 0
# How many periods a call is given. It is stopped during the one after.
_PERIODS = 4
# How many times over its limit a call that catches the timer's exception is left to run.
_PATIENCE = 3
_sessions = 0
_interrupted = False


def _on_alarm(number: int, frame: Any) -> None:
    global _watched, _ticks
    if not _depth or _serial != _watched:
        _watched, _ticks = _serial, 0
        return
    _ticks += 1
    if _ticks >= _PERIODS * _PATIENCE:
        # The call catches whatever is raised in it and goes on, so nothing short of this ends it.
        sys.stderr.write(
            f"pyv: a call did not return within {_seconds(_limit)}, and caught every attempt to stop "
            "it (a loop round `except BaseException` or a bare `except`). pyv can't go on\n"
        )
        sys.stderr.flush()
        real_exit(1)
    if _ticks >= _PERIODS:
        # Raised again at each tick for as long as the call goes on, in case it is caught.
        raise Alarm(f"did not return within {_seconds(_limit)}")


def _on_interrupt(number: int, frame: Any) -> None:
    global _interrupted
    _interrupted = True
    raise KeyboardInterrupt


def interrupted() -> bool:
    """Whether the user has asked the run to stop. A KeyboardInterrupt that comes without this
    is one the code under check raised itself."""
    return _interrupted


def call(function: Callable[..., Any], positional: Any = (), keywords: Any = None) -> Any:
    """Makes one call of the code under check. Raises CallTimeout when the call goes past the
    time limit, and Exited when it calls `sys.exit` or `os._exit`."""
    global _depth, _serial
    depth = _depth
    try:
        try:
            _serial += 1
            _depth = depth + 1
            return function(*positional, **(keywords or {}))
        finally:
            _depth = depth
    except Alarm as alarm:
        _depth = depth  # the timer may have gone off before the line above
        raise CallTimeout(str(alarm)) from None
    except SystemExit as error:
        _depth = depth
        raise Exited(_exit_text(error)) from error


def is_calling() -> bool:
    """Whether a call of the code under check is under way."""
    return _depth > 0


def restart() -> None:
    """Starts the timer again in a process forked from one that had it: a timer isn't handed on."""
    if _period:
        signal.setitimer(signal.ITIMER_REAL, _period, _period)


def _exit(code: int = 0) -> None:
    if _depth and threading.current_thread() is threading.main_thread():
        raise _Exit(code)
    real_exit(code)


def _no_process(*arguments: Any, **keywords: Any) -> Any:
    raise PyvUnsupportedError(NO_PROCESS)


def _can_time() -> bool:
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        return False
    try:
        # Someone else's alarm, such as a test runner's own time limit, is left alone.
        return signal.getsignal(signal.SIGALRM) in (signal.SIG_DFL, signal.SIG_IGN, None) and signal.getitimer(
            signal.ITIMER_REAL
        ) == (0.0, 0.0)
    except (ValueError, OSError):
        return False


@contextlib.contextmanager
def no_input() -> Iterator[None]:
    """Stdin is at its end for as long as this is held, so nothing waits for a line."""
    kept = sys.stdin
    try:
        empty = open(os.devnull, encoding="utf-8")
    except OSError:
        yield
        return
    sys.stdin = empty
    try:
        yield
    finally:
        sys.stdin = kept
        empty.close()


@contextlib.contextmanager
def session(timeout: float | None = DEFAULT_TIMEOUT) -> Iterator[None]:
    """Held for as long as a check runs. `timeout` is the seconds one call may take; None or 0
    is no limit. A session inside another changes nothing."""
    global _sessions, _limit, _period, _watched, _ticks, _interrupted
    if _sessions:
        _sessions += 1
        try:
            yield
        finally:
            _sessions -= 1
        return
    if timeout is not None and (timeout != timeout or timeout < 0):
        raise PyvUnsupportedError("The time one call may take is a number of seconds, or 0 for no limit")
    _sessions, _interrupted = 1, False
    kept: list[tuple[Any, str, Any]] = []
    alarm = interrupt = None
    is_main = threading.current_thread() is threading.main_thread()
    try:
        with no_input():
            kept.append((os, "_exit", os._exit))
            os._exit = _exit  # type: ignore[assignment]
            if real_fork is not None:
                kept.append((os, "fork", os.fork))
                os.fork = _no_process
            kept.append((logging, "lastResort", logging.lastResort))
            logging.lastResort = logging.NullHandler()
            import multiprocessing.process as processes

            kept.append((processes.BaseProcess, "start", processes.BaseProcess.start))
            processes.BaseProcess.start = _no_process  # type: ignore[method-assign]
            if is_main and signal.getsignal(signal.SIGINT) is signal.default_int_handler:
                interrupt = signal.signal(signal.SIGINT, _on_interrupt)
            if timeout and _can_time():
                _limit, _period = float(timeout), float(timeout) / _PERIODS
                _watched, _ticks = -1, 0
                alarm = signal.signal(signal.SIGALRM, _on_alarm)
                signal.setitimer(signal.ITIMER_REAL, _period, _period)
            yield
    finally:
        if _period:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, alarm if alarm is not None else signal.SIG_DFL)
        _limit = _period = 0.0
        if interrupt is not None:
            signal.signal(signal.SIGINT, interrupt)
        for owner, name, value in reversed(kept):
            setattr(owner, name, value)
        _sessions = 0
