"""Decorators that mark what a function means to the checker.

They only attach a label, so a decorated function still runs as normal Python.
"""

import os
from collections.abc import Callable
from typing import Any

TAGS = "__pyv__"

# What a mark can be put on. Each mark gives back the very thing it was given, and says so in
# its type, so a type checker goes on seeing the parameters and the result of what is marked.
type Markable = Callable[..., Any] | staticmethod[..., Any] | classmethod[Any, ..., Any]


# Every function a mark was put on since a file started loading, with the mark's key. The
# loader goes through them once the file has run, so that no mark is left without effect.
MARKED: list[tuple[Any, str]] = []

# How each mark is written, for a message about it.
MARK_NAMES = {
    "invariant": "@invariant",
    "step": "@always",
    "temporal": "@eventually",
    "action": "@action",
    "may_raise": "@may_raise",
    "refines": "@refines",
    "fair": "@assume.fair",
    "constraint": "@assume.within",
    "action_constraint": "@assume.steps",
    "max_calls": "@assume.max_calls",
    "values": "@assume.values",
    "view": "@assume.view",
    "ignore": "@assume.uncalled",
}


def mark_names(tags: dict[str, Any]) -> str:
    """The marks a function carries, as they are written."""
    names = []
    for key, value in tags.items():
        if key == "temporal":
            names.append(f"@{value}")
        elif key == "fair":
            names.append("@assume.fair" if value == "weak" else "@assume.strong_fair")
        elif key in MARK_NAMES:
            names.append(MARK_NAMES[key])
    return " and ".join(names)


def _tag[F: Markable](function: F, key: str, value: Any) -> F:
    name = MARK_NAMES.get(key, "A pyv mark")
    if isinstance(function, type):
        raise TypeError(
            f"{name} was put on the class {function.__name__}. A mark goes on a function: put it on "
            "the methods that are steps or rules"
        )
    if not callable(function) and not isinstance(function, (staticmethod, classmethod)):
        raise TypeError(f"{name} goes on a function, and was given {function!r}")
    tags = getattr(function, TAGS, None)
    if tags is None:
        tags = {}
        try:
            setattr(function, TAGS, tags)
        except (AttributeError, TypeError):
            raise TypeError(
                f"{name} can't be put on {function!r}: write a function with `def` that calls it, and mark that"
            ) from None
    tags[key] = value
    MARKED.append((function, key))
    return function


def eventually[F: Markable](function: F) -> F:
    """The condition becomes true at some point in every run."""
    return _tag(function, "temporal", "eventually")


def always_eventually[F: Markable](function: F) -> F:
    """The condition keeps becoming true, however long the run goes on."""
    return _tag(function, "temporal", "always_eventually")


def eventually_always[F: Markable](function: F) -> F:
    """From some point on, the condition stays true for good."""
    return _tag(function, "temporal", "eventually_always")


def may_raise[F: Markable](*errors: type[BaseException]) -> Callable[[F], F]:
    """The action may end with one of these exceptions. Such a call is turned down, as if it
    had not been made, even when every other exception is reported (`--crashes`)."""

    if not errors or not all(isinstance(error, type) and issubclass(error, BaseException) for error in errors):
        raise TypeError("@may_raise takes the exceptions the action may end with, as in @may_raise(ValueError)")

    def decorate(function: F) -> F:
        return _tag(function, "may_raise", (*getattr(function, TAGS, {}).get("may_raise", ()), *errors))

    return decorate


def leads_to[F: Markable](target: Callable[[], bool]) -> Callable[[F], F]:
    """Whenever the decorated condition is true, `target` becomes true later."""

    if not callable(target):
        raise TypeError("@leads_to takes the function that must follow, as in @leads_to(delivered)")

    def decorate(function: F) -> F:
        _tag(function, "temporal", "leads_to")
        return _tag(function, "target", target)

    return decorate


def always[F: Markable](function: F) -> F:
    """A rule about each step. The function takes the state before the step."""
    return _tag(function, "step", True)


def refines[F: Markable](path: str | os.PathLike[str]) -> Callable[[F], F]:
    """The decorated function returns the variables of the simpler model at `path`, worked out
    from this model's state. Every step must then be a step of that model, or leave those
    variables alone."""

    if not isinstance(path, (str, os.PathLike)):
        raise TypeError('@refines takes the file of the simpler model, as in @refines("design.py")')

    def decorate(function: F) -> F:
        return _tag(function, "refines", path)

    return decorate


def invariant[F: Markable](function: F) -> F:
    """A claim that must be true in every state."""
    return _tag(function, "invariant", True)


def action[F: Markable](function: F) -> F:
    """A step. A public function is one without it; a method needs it when the file has other steps.
    On a class, it marks every public method."""
    marked: Any = function
    if not isinstance(marked, type):
        return _tag(function, "action", True)
    try:
        # Set on the class itself, so one that inherits from a marked class keeps its own.
        setattr(marked, TAGS, {"action": True})
    except TypeError:
        raise TypeError(f"@action can't be put on {marked.__name__}, which is built into Python") from None
    MARKED.append((marked, "action"))
    return function
