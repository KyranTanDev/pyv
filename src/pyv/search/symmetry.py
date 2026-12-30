"""Tells whether swapping a symmetric type's values round is safe for a state.

`assume.symmetric` on `Literal["left", "right"]` says those two strings are interchangeable.
The search then treats two states as one when swapping the strings turns one into the other.
A string in a state doesn't say which type it came from, though: a variable that holds
`"left"` for some other reason would be swapped as well, and two states that really differ
would be merged. So the strings are swapped only when every place that holds one is typed as
the symmetric type. Where some place isn't, the search goes on without the reduction.

Members of an enum carry their class, so they need none of this.
"""

import collections
import types
import typing
from typing import Any

from ..memory.state import fields_of, freeze, is_object, slot_names
from ..refine import Symmetry

_ALIAS = getattr(typing, "TypeAliasType", ())
_QUALIFIERS = tuple(
    item
    for item in (getattr(typing, name, None) for name in ("Final", "ClassVar", "Required", "NotRequired", "ReadOnly"))
    if item is not None
)


def string_groups(groups: list[tuple[Any, ...]]) -> list[frozenset[str]]:
    """The symmetric groups whose values are plain strings."""
    return [frozenset(group) for group in groups if all(type(value) is str for value in group)]


def _holds(frozen: Any, wanted: set[Any]) -> bool:
    """Whether a frozen value has one of the wanted frozen values anywhere inside it."""
    try:
        if frozen in wanted:
            return True
    except TypeError:
        pass
    if isinstance(frozen, (tuple, frozenset)):
        return any(_holds(item, wanted) for item in frozen)
    return False


class Places:
    """Looks through a state for a symmetric string in a place whose type doesn't say it is one."""

    def __init__(self, groups: list[frozenset[str]], hints: dict[str, Any], class_hints: Any) -> None:
        self.groups = groups
        self.everything = frozenset().union(*groups) if groups else frozenset()
        self.frozen = {freeze(value) for value in self.everything}
        self.hints = hints
        self.class_hints = class_hints

    def group_of(self, hint: Any) -> frozenset[str] | None:
        """The group a type stands for, when it is marked symmetric."""
        if typing.get_origin(hint) is not typing.Annotated:
            return None
        base, *metadata = typing.get_args(hint)
        if not any(isinstance(item, Symmetry) for item in metadata):
            return self.group_of(base)
        while isinstance(base, _ALIAS):
            base = base.__value__
        if typing.get_origin(base) is typing.Literal:
            values = frozenset(value for value in typing.get_args(base) if type(value) is str)
            return values if values in self.groups else None
        return None

    def untyped(self, value: Any) -> bool:
        """Whether a value with no type to go by holds one of the strings."""
        if value is None or type(value) in (bool, int, float):
            return False
        if type(value) is str:
            return value in self.everything
        try:
            return _holds(freeze(value), self.frozen)
        except RecursionError:
            raise
        except Exception:
            return True  # what can't be looked through can't be vouched for

    def stray(self, value: Any, hint: Any, seen: set[int] | None = None) -> bool:
        """Whether a value holds one of the strings somewhere its type doesn't call symmetric."""
        if value is None or type(value) in (bool, int, float):
            return False
        seen = set() if seen is None else seen
        while True:
            if isinstance(hint, _ALIAS):
                hint = hint.__value__
            elif isinstance(hint, typing.NewType):
                hint = hint.__supertype__
            elif typing.get_origin(hint) in _QUALIFIERS and typing.get_args(hint):
                hint = typing.get_args(hint)[0]
            else:
                break
        group = self.group_of(hint)
        if type(value) is str:
            if value not in self.everything:
                return False
            if group is not None:
                return value not in group
            if typing.get_origin(hint) in (typing.Union, types.UnionType):
                return not any(value in (self.group_of(arm) or ()) for arm in typing.get_args(hint))
            return True
        if typing.get_origin(hint) is typing.Annotated:
            hint = typing.get_args(hint)[0]
            return self.stray(value, hint, seen)
        origin, inner = typing.get_origin(hint), typing.get_args(hint)
        if origin in (typing.Union, types.UnionType):
            arms = [arm for arm in inner if self._fits(value, arm)]
            if not arms:
                return self.untyped(value)
            # With more than one type the value could be, every one of them has to vouch for it.
            return any(self.stray(value, arm, seen) for arm in arms)
        kind = type(value)
        if kind in (list, set, frozenset, collections.deque) and len(inner) == 1 and self._fits(value, hint):
            return any(self.stray(item, inner[0], seen) for item in value)
        if kind is tuple and inner and self._fits(value, hint):
            if len(inner) == 2 and inner[1] is Ellipsis:
                return any(self.stray(item, inner[0], seen) for item in value)
            if len(inner) == len(value):
                return any(self.stray(item, item_hint, seen) for item, item_hint in zip(value, inner))
            return self.untyped(value)
        if kind in (dict, collections.OrderedDict, collections.defaultdict) and len(inner) == 2 and self._fits(value, hint):
            return any(self.stray(key, inner[0], seen) or self.stray(item, inner[1], seen) for key, item in value.items())
        if (is_object(value) or slot_names(kind)) and not isinstance(value, (list, tuple, dict, set, frozenset, str, bytes)):
            # An object's fields are read with the types its own class gives them.
            if id(value) in seen:
                return False
            seen.add(id(value))
            hints = self.class_hints(kind)
            return any(self.stray(item, hints.get(name), seen) for name, item in fields_of(value).items())
        return self.untyped(value)

    @staticmethod
    def _fits(value: Any, hint: Any) -> bool:
        """Whether a value could be of a type, going by what kind of thing it is."""
        while isinstance(hint, _ALIAS):
            hint = hint.__value__
        if typing.get_origin(hint) is typing.Annotated:
            return Places._fits(value, typing.get_args(hint)[0])
        if hint is None or hint is type(None):
            return value is None
        if typing.get_origin(hint) is typing.Literal:
            return any(type(value) is type(item) and value == item for item in typing.get_args(hint))
        origin = typing.get_origin(hint) or hint
        try:
            return isinstance(origin, type) and isinstance(value, origin)
        except TypeError:
            return False

    def gap(self, state: dict[str, Any], view: Any = None, has_view: bool = False, module: Any = None) -> str | None:
        """The name of a place that holds one of the strings without a type that says so. None
        when there is none, and swapping the strings round is safe for this state."""
        if has_view:
            # A view gives what tells states apart. Each part is read with the type of the
            # variable it is, where it is one, and otherwise with what the view says it returns.
            parts = view if type(view) is tuple else (view,)
            for part in parts:
                name = next((name for name in state if getattr(module, name, None) is part), None) if module else None
                if self.stray(part, self.hints.get(name) if name else None):
                    return name or "what the @assume.view function returns"
            return None
        for name, value in state.items():
            if self.stray(value, self.hints.get(name)):
                return name
        hidden = getattr(state, "hidden_key", None)
        if hidden is not None and _holds(hidden, self.frozen):
            return "something kept outside the file's variables"
        return None
