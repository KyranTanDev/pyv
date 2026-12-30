"""Marks that ask the checker to take something on trust.

Everything else in pyv adds a check. Each of these removes one, or leaves part of the search
out, so a pass is only as good as the claim behind the mark. They live under one name so that
searching a file for `assume.` finds every place a result depends on trust:

    from pyv import assume

    @assume.fair
    def collect(): ...
"""

import sys
import types
from collections.abc import Callable, Iterable
from typing import Any

from .errors import PyvPythonError
from .refine import symmetric
from .tags import TAGS, Markable, _tag


class _Marks(types.ModuleType):
    """This module, which says what to write instead when it is called."""

    def __call__(self, *given: Any, **named: Any) -> Any:
        raise PyvPythonError(
            "assume is not called itself. To turn a call down inside an action, write `if not condition: return`. To leave "
            "out the states where a condition is false, mark a function that returns it with @assume.within"
        )


sys.modules[__name__].__class__ = _Marks

__all__ = ["fair", "max_calls", "steps", "strong_fair", "symmetric", "uncalled", "values", "view", "within"]


def fair[F: Markable](function: F) -> F:
    """The action runs eventually, as long as it stays possible."""
    return _tag(function, "fair", "weak")


def strong_fair[F: Markable](function: F) -> F:
    """The action runs eventually, as long as it keeps becoming possible."""
    return _tag(function, "fair", "strong")


def values[F: Markable](**given: Iterable[Any]) -> Callable[[F], F]:
    """The action is called only with these values, listed by parameter, as in
    `@assume.values(customer=["alice", "bob"])`, whatever the parameter's type."""
    if not given:
        raise TypeError("@assume.values takes the values to try by parameter, as in @assume.values(amount=[1, 5])")
    listed = {}
    for name, items in given.items():
        if isinstance(items, (str, bytes)) or not isinstance(items, Iterable):
            raise TypeError(f"@assume.values takes a list of values for {name}, as in {name}=[{items!r}], and was given {items!r}")
        listed[name] = tuple(items)
        if not listed[name]:
            raise TypeError(f"@assume.values was given no values for {name}, so the action would never be called")

    def decorate(function: F) -> F:
        return _tag(function, "values", {**getattr(function, TAGS, {}).get("values", {}), **listed})

    return decorate


def within[F: Markable](function: F) -> F:
    """The condition holds in every state. States where it is false, and everything past them,
    are left out."""
    return _tag(function, "constraint", True)


def steps[F: Markable](function: F) -> F:
    """The condition holds for every step. Steps where it is false are left out. The function
    may take the state before the step."""
    return _tag(function, "action_constraint", True)


def max_calls[F: Markable](most: int) -> Callable[[F], F]:
    """The action runs at most this many times in one run. Calls past that are left out."""

    if type(most) is not int or most < 0:
        raise TypeError("@assume.max_calls takes the most times the action runs, as in @assume.max_calls(2)")

    def decorate(function: F) -> F:
        return _tag(function, "max_calls", most)

    return decorate


def uncalled[F: Markable](function: F) -> F:
    """Nothing outside this file calls the function, so it is not a step. Your actions and
    rules still can call it. The same as a name that starts with an underscore."""
    return _tag(function, "ignore", True)


def view[F: Markable](function: F) -> F:
    """Returns the part of the state that tells two states apart. States with the same view
    are taken to behave the same, and are explored once."""
    return _tag(function, "view", True)
