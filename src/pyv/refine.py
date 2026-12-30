"""Types that carry a condition, such as an even integer.

Write one as `Annotated[int, lambda n: n % 2 == 0]`. On a module-level variable the condition is a
rule the checker tests. On a parameter it says which arguments are tried.
"""

import operator
import types
import typing
from collections.abc import Callable
from typing import Any

from .errors import PyvPythonError

BOUNDS = (range, list, tuple, set, frozenset)


class Symmetry:
    """Marks a type whose values are interchangeable: `Annotated[Literal["u1", "u2"], assume.symmetric]`.
    States that differ only by swapping those values around are explored once."""

    def __repr__(self) -> str:
        return "assume.symmetric"


symmetric = Symmetry()


def _is_lambda(item: Any) -> bool:
    return isinstance(item, types.FunctionType) and item.__name__ == "<lambda>"


def _returns_bool(item: Any) -> bool:
    """Whether a named function says, by its return type, that it answers yes or no."""
    said = getattr(item, "__annotations__", {}).get("return")
    if said is bool or said == "bool":
        return True
    return getattr(typing.get_origin(said), "__name__", "") in ("TypeGuard", "TypeIs") or (
        isinstance(said, str) and said.split("[")[0].split(".")[-1] in ("TypeGuard", "TypeIs")
    )


# What the `annotated_types` package, and pydantic's `Field`, write for a limit on a number.
_LIMITS: dict[str, Callable[[Any, Any], Any]] = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}


def _limit(compare: Callable[[Any, Any], Any], limit: Any) -> Callable[[Any], bool]:
    return lambda n: bool(compare(n, limit))


def _foreign(item: Any) -> list[Any] | None:
    """The conditions that a piece of another library's metadata stands for, when pyv knows how
    to read it: `annotated_types.Gt(0)` and the like, and what pydantic's `Field(gt=0)` holds.
    None for anything else."""
    kind = type(item)
    module = (getattr(kind, "__module__", "") or "").split(".")[0]
    if module == "pydantic" and kind.__name__ == "FieldInfo":
        found: list[Any] = []
        for inner in getattr(item, "metadata", ()):
            found.extend(_foreign(inner) or [])
        return found
    if module != "annotated_types":
        return None
    name = kind.__name__
    if name in ("Gt", "Ge", "Lt", "Le"):
        limits = {name.lower(): getattr(item, name.lower(), None)}
    elif name == "Interval":
        limits = {key: getattr(item, key, None) for key in _LIMITS}
    elif name == "MultipleOf":
        step = getattr(item, "multiple_of", None)
        return [lambda n: bool(n % step == 0)] if type(step) is int and step else None
    else:
        return None
    limits = {key: value for key, value in limits.items() if value is not None}
    if not limits or not all(type(value) in (int, float) for value in limits.values()):
        return None
    return [_limit(_LIMITS[key], value) for key, value in limits.items()]


def conditions_of(metadata: Any) -> list[Any]:
    """The conditions among the metadata of an `Annotated[...]`: what limits the type's values.

    Only what was plainly written as a condition counts: a `range` (or a
    list, tuple or set of the values), a lambda, a named function whose return type is `bool`,
    and the numeric limits of `annotated_types` and pydantic's `Field`. Anything else is another
    tool's metadata: a validator that hands back a cleaned-up value, a `Doc(...)`, a marker."""
    found: list[Any] = []
    for item in metadata:
        if is_condition(item):
            found.append(item)
        else:
            found.extend(_foreign(item) or [])
    return found


def passed_over(metadata: Any) -> list[str]:
    """The callable metadata of an `Annotated[...]` that is not taken as a condition, by name."""
    return [
        getattr(item, "__name__", None) or type(item).__name__
        for item in metadata
        if callable(item) and not isinstance(item, (type, Symmetry)) and not is_condition(item) and _foreign(item) is None
    ]


def is_condition(item: Any) -> bool:
    """Whether a piece of Annotated metadata limits the values of its type."""
    if isinstance(item, BOUNDS):
        return True
    return _is_lambda(item) or (isinstance(item, types.FunctionType) and _returns_bool(item))


def satisfies(item: Any, value: Any) -> bool:
    if isinstance(item, BOUNDS):
        return value in item
    answer = item(value)
    if isinstance(answer, bool) or type(answer).__name__ in ("bool_", "bool"):
        return bool(answer)
    name = "the lambda" if _is_lambda(item) else getattr(item, "__name__", repr(item))
    raise PyvPythonError(
        f"A condition in an Annotated[...] type must return True or False, and {name} returned "
        f"{answer!r} for {value!r}. Write it as a comparison, such as `lambda n: n > 0`"
    )
