"""What the end of a call means: a rule's answer, an exception that turns a call down, or a failure."""

import dis
import inspect
from dataclasses import dataclass
from typing import Any

from ..errors import PyvPythonError
from ..memory.state import is_users_file
from ..model import format_value
from ..running import guard


_LAZY = "a rule has to give its answer when it is called"


def truth(name: str, value: Any) -> bool:
    """What a rule's result says. It is read as Python reads it in an `if`, except for a result
    that is true whatever the rule meant: a generator, a coroutine, an iterator or a function.
    Such a rule could never fail, so it is an error and not a pass."""
    if value is True or value is False or value is None:
        return bool(value)
    if inspect.iscoroutine(value) or inspect.isawaitable(value) or inspect.isasyncgen(value):
        if inspect.iscoroutine(value):
            value.close()  # so Python doesn't warn that it was never awaited
        raise PyvPythonError(
            f"{name} returned a coroutine, which is always true: {_LAZY}. Write the rule with a plain "
            "`def`, and call nothing in it that needs `await`"
        )
    if inspect.isgenerator(value):
        raise PyvPythonError(
            f"{name} returned a generator, which is always true: {_LAZY}. Put all(...) or any(...) round it"
        )
    if inspect.isroutine(value) or isinstance(value, type) or inspect.ismodule(value):
        raise PyvPythonError(
            f"{name} returned {format_value(value)}, which is always true: {_LAZY}. A function is "
            "called with brackets after its name"
        )
    kind = type(value)
    if hasattr(kind, "__next__") and not hasattr(kind, "__bool__") and not hasattr(kind, "__len__"):
        raise PyvPythonError(
            f"{name} returned a {kind.__name__} object, which is always true: {_LAZY}. Put all(...) or "
            "any(...) round it"
        )
    return bool(value)


def raised_by_model(error: BaseException) -> bool:
    """Whether the code under check raised this itself, with a `raise` statement of its own.
    An error Python raises, such as a KeyError from a missing key, is a bug. So is a failed
    `assert`: that is a check the code makes on itself."""
    if isinstance(error, (AssertionError, SystemExit, guard.Ended, guard.Alarm)):
        # Nor is a call that ends the whole program, or never ends, a way to turn a call down.
        return False
    trace, last = error.__traceback__, None
    while trace is not None:
        trace, last = trace.tb_next, trace
    if last is None:
        return False
    code = last.tb_frame.f_code
    if not is_users_file(code.co_filename) or dis.opname[code.co_code[last.tb_lasti]] != "RAISE_VARARGS":
        return False
    return not isinstance(error, (TypeError, RuntimeError)) or _is_what_was_raised(error, last)


_NO_NAME = object()
# What Python says when a `raise` is of nothing that can be raised.
_NOT_RAISED = (
    "exceptions must derive from BaseException",
    "exception causes must derive from BaseException",
    "No active exception to reraise",
)


def _is_what_was_raised(error: BaseException, trace: Any) -> bool:
    """Whether an error is the one a `raise` names, and not one Python raised in its place:
    `raise Refused` makes a Refused first, and that fails where its `__init__` has to be given
    something."""
    text = str(error)
    if text in _NOT_RAISED or (text.startswith("calling ") and "should have returned an instance of BaseException" in text):
        return False
    frame = trace.tb_frame
    before = [item for item in dis.get_instructions(frame.f_code) if item.offset <= trace.tb_lasti and item.opname != "CACHE"]
    if before.pop().arg == 2 and before and before[-1].opname.startswith("LOAD_"):
        before.pop()  # what follows `from`, when it is only a name
    names = []
    while before and before[-1].opname == "LOAD_ATTR":
        names.append(before.pop().argval)
    if not before or not before[-1].opname.startswith("LOAD_") or not isinstance(before[-1].argval, str):
        return True  # it was made by a call, which came to something
    name, found = before[-1].argval, _NO_NAME
    for place in (frame.f_locals, frame.f_globals, frame.f_builtins):
        if name in place:
            found = place[name]
            break
    for attribute in reversed(names):
        found = inspect.getattr_static(found, attribute, _NO_NAME) if found is not _NO_NAME else found
    return not isinstance(found, type) or isinstance(error, found)


@dataclass
class Throws:
    """Which exceptions that end an action are reported, and which only turn the call down."""

    strict: bool = False
    may_raise: tuple[type, ...] = ()

    def refuses(self, error: BaseException, may_raise: tuple[type, ...]) -> bool:
        if isinstance(error, (guard.Ended, guard.Alarm)):
            return False
        if isinstance(error, (*may_raise, *self.may_raise)):
            return True
        if not isinstance(error, Exception):
            # KeyboardInterrupt, SystemExit, GeneratorExit and the like stop a program: raising
            # one is not a way to turn a call down.
            return False
        return not self.strict and raised_by_model(error)


_CHANGED = (
    "{name} changed the state. A rule only reads it: what it changes would be thrown away, and "
    "the rules after it would see a state the program was never in. Make the change in an action"
)


def _is_sampled(node: int) -> bool:
    """Whether to test, at this state, that the rules left the state alone. A rule that changes
    the state does so nearly every time, so the test is made at the first states and then now
    and again, which keeps it from slowing a long run."""
    return node < 256 or node % 64 == 0
