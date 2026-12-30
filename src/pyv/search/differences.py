"""What sets two states apart, in words: for a trace, and for an error that has two states to show."""

from collections import deque
from typing import Any

from ..memory import values
from ..memory.outside import MISSING
from ..memory.state import Snapshot, State, freeze, shown
from ..model import format_state, format_value


def changes(before: State, after: State) -> str:
    """What a step did to the variables, as a trace prints it: each one it changed, as it is now."""
    one, two = shown(before), shown(after)
    parts: list[str] = []
    for name in dict.fromkeys((*two, *one)):
        was, now = one.get(name, MISSING), two.get(name, MISSING)
        if not _is_changed(was, now):
            continue
        parts += _narrowed(name, was, now)
    if not parts:
        found = _shared(one, two)
        if found is None:
            return "(nothing changed)"
        name, path, old, new = found
        parts.append(f"{format_state({name: two[name]})} ({_from_to(path, old, new)})")
    return ", ".join(parts)


# A value that takes more characters than this is shown by the parts of it that changed, and by so many.
_WIDE, _MOST = 200, 6
# How many objects are looked into for them: each is compared whole.
_LOOKED_INTO = 200


def _narrowed(name: str, was: Any, now: Any) -> list[str]:
    """A value that changed, or for one too long to read through, each part of it that did."""
    plain, alike = [], []
    seen: set[int] = set()
    waiting = deque([(name, was, now)])
    whole = name, now
    while waiting and len(seen) < _LOOKED_INTO:
        name, was, now = waiting.popleft()
        text = format_value(now)
        if len(text) > _WIDE and type(was) is type(now):
            if id(now) in seen:
                continue
            seen.add(id(now))
            before, after = values.inner(was), values.inner(now)
            sides = dict(before), dict(after)
            if len(sides[0]) == len(before) and len(sides[1]) == len(after):  # else two keys are written alike
                inside = [(step, sides[0].get(step, MISSING), sides[1].get(step, MISSING)) for step in dict.fromkeys((*sides[1], *sides[0]))]
                changed = [(name + step, old, new) for step, old, new in inside if _is_changed(old, new)]
                if changed:
                    waiting.extend(changed)
                    continue
        if now is MISSING:
            plain.append(f"no {name}")
        elif format_value(was) != text:
            plain.append(f"{name} = {text}")
        else:
            alike.append(f"{name} = {text if len(text) <= _WIDE else text[:_WIDE] + '...'} ({_out_of_sight(freeze(was), freeze(now))})")
    shown_ones = (plain or alike)[:_MOST]
    if not shown_ones:
        return [format_state(dict([whole]))]
    left = len(plain) + len(alike) - len(shown_ones) + len(waiting)
    return [*shown_ones, f"and {left} more change{'' if left == 1 else 's'} in it"] if left else shown_ones


def _is_changed(was: Any, now: Any) -> bool:
    try:
        return was is not now and bool(freeze(was) != freeze(now))
    except Exception:
        return True  # one that can't be compared is shown again


def _out_of_sight(old: Any, new: Any) -> str:
    """What changed in a value that prints as it did before, given its frozen form then and now."""
    if old[0] == new[0] in ("set", "frozenset") and sorted(old[1], key=repr) == sorted(new[1], key=repr):
        return "the order of its items changed"
    path, was, now = _where(old, new, [])
    return _from_to(path, was, now) if path else "changed, though it prints the same"


def _from_to(path: list[str], was: Any, now: Any) -> str:
    said = _plainly(was), _plainly(now)
    return f"{'.'.join(path)} changed" + (f" from {said[0]} to {said[1]}" if said[0] != said[1] else "")


def _hidden(state: Snapshot) -> dict[str, Any]:
    """The frozen form of each value a state keeps outside the file's variables, by name."""
    return {item[1][0][1]: item[1][1] for item in state.hidden_key[1]}


def _differences(first: State, second: State) -> tuple[str, str]:
    """The parts of two states that differ, written out for each."""
    one, two = ({**state, **getattr(state, "hidden", {})} for state in (first, second))
    names = [name for name in one if name not in two or freeze(one[name]) != freeze(two[name])]
    names += [name for name in two if name not in one]
    if not names:
        return _differ_together(first, second, one, two)

    def write(values: dict[str, Any]) -> str:
        return ", ".join(f"{name} = {format_value(values[name])}" if name in values else f"no {name}" for name in names)

    before, after = write(one), write(two)
    if before == after and names and names[0] in one and names[0] in two:
        # They print alike: what differs is something a class leaves out of how it is written.
        path, was, now = _where(freeze(one[names[0]]), freeze(two[names[0]]), [names[0]])
        after = f"the same but for {'.'.join(path)} ({_plainly(was)}, then {_plainly(now)})"
    return before, after


def _differ_together(first: State, second: State, one: State, two: State) -> tuple[str, str]:
    """The same for two states whose values are alike taken one at a time: what differs is which of
    them are one thing in two places, or something that isn't kept as a value."""
    found = _shared(one, two)
    if found is not None:
        name, path, was, now = found
        return f"{name} = {format_value(one[name])}", f"the same but for {'.'.join(path)} ({_plainly(was)}, then {_plainly(now)})"
    if isinstance(first, Snapshot) and isinstance(second, Snapshot):
        mine, theirs = _hidden(first), _hidden(second)
        for name in [*mine, *theirs]:
            if mine.get(name) != theirs.get(name):
                was, now = (
                    f"{name} = {format_value(state.refs[name])}" if name in state.refs else f"{name} as it was at the start" for state in (first, second)
                )
                return was, now if now != was else f"another {name}"
    return "one state", "another, in a way pyv can't name"


def _shared(one: State, two: State) -> tuple[str, list[str], Any, Any] | None:
    """Where one of two states has a second name for something and the other a thing that only
    looks the same: the variable, the way there and the two parts."""
    met: dict[int, int] = {}
    known: dict[int, int] = {}
    for name in one:
        mine, theirs = values._freeze(one[name], met), values._freeze(two[name], known)
        if mine != theirs:
            return name, *_where(mine, theirs, [name])
    return None


def _where(first: Any, second: Any, path: list[str]) -> tuple[list[str], Any, Any]:
    """Where two frozen values part: the names of the fields on the way there, and the two parts."""
    if isinstance(first, tuple) and isinstance(second, tuple):
        if first and second and isinstance(first[0], str) and first[0] in _FROZEN_KINDS and first[0] != second[0]:
            return path, first, second  # two kinds of value
        if first and first[0] in _HOLDERS and len(first) > 1 and len(first[1]) != len(second[1]):
            return path, first, second
        if len(first) != len(second):
            # The fields of an object, one of which was set or deleted.
            mine, theirs = ({item[0]: item for item in side if _is_field(item)} for side in (first, second))
            name = next((name for name in [*mine, *theirs] if mine.get(name) != theirs.get(name)), None)
            if name is None or len(mine) != len(first) or len(theirs) != len(second):
                return path, first, second
            return _where(mine.get(name, (name, _NO_ITEM)), theirs.get(name, (name, _NO_ITEM)), path)
        for one, two in zip(first, second):
            if one != two:
                if len(first) == 2 and isinstance(first[0], str) and first[0] not in _FROZEN_KINDS:
                    path = [*path, first[0]]
                return _where(one, two, path)
    return path, first, second


def _is_field(item: Any) -> bool:
    return isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) and item[0] not in _FROZEN_KINDS


_NO_ITEM = object()
_HOLDERS = ("list", "tuple", "dict", "set", "frozenset")
_FROZEN_KINDS = frozenset(("int", "str", "bool", "float", "bytes", "NoneType", "list", "tuple", "dict", "set", "frozenset", "object", "weakref", "same", "plain"))


def _plainly(frozen: Any) -> str:
    """A frozen value written shortly, for a message."""
    if isinstance(frozen, tuple) and len(frozen) == 2 and frozen[0] in ("int", "str", "bool", "float", "bytes", "NoneType"):
        return repr(frozen[1])
    if frozen is _NO_ITEM:
        return "not set"
    if isinstance(frozen, tuple) and frozen and frozen[0] == "same":
        return "the same one as elsewhere in the state"
    if isinstance(frozen, tuple) and len(frozen) > 1 and frozen[0] == "object":
        return f"an object of {str(frozen[1]).rpartition('.')[2]}"
    if isinstance(frozen, tuple) and len(frozen) > 1 and frozen[0] in _HOLDERS and isinstance(frozen[1], tuple):
        size = len(frozen[1])
        return f"a {frozen[0]} of {size} item{'' if size == 1 else 's'}"
    text = str(frozen)
    return text if len(text) <= 60 else f"{text[:57]}..."
