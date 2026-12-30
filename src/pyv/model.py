"""Reads a Python file as a model: its state, actions, invariants and properties."""

import ast
import collections.abc
import contextlib
import dataclasses
import datetime
import decimal
import dis
import enum
import fractions
import functools
import importlib
import importlib.util
import inspect
import itertools
import linecache
import math
import re
import sys
import traceback
import types
import tokenize
import typing
import weakref
from collections.abc import Callable, Container, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import PyvError, PyvPythonError, PyvUnsupportedError
from .memory.state import (
    KEPT_APART,
    State,
    cant_rewind,
    duplicate,
    explain,
    fields_of,
    freeze,
    freeze_state,
    is_code,
    is_object,
    is_project_file,
    is_users_file,
    kept_apart,
    rebound_in,
    restore,
    slot_names,
    snapshot,
    track,
)
from .memory.values import PLAIN, Unkept, innermost, is_closed, is_readable, spare, stepping
from .memory import values as _values
from .refine import BOUNDS, Symmetry, conditions_of, passed_over, satisfies
from .running import guard
from .tags import MARKED, TAGS, mark_names

# The values tried for a type that names no finite set of its own.
STRING_VALUES = ("", "a", "b")
INTEGER_VALUES = (-3, -2, -1, 0, 1, 2, 3)
FLOAT_VALUES = (-1.5, 0.0, 0.5, 2.0)
# The folder pyv's own code is in.
_HERE = Path(__file__).resolve().parent
# The most calls of one action that are tried from each state.
CALL_LIMIT = 1_000_000


_WEAK = (weakref.ref, weakref.WeakValueDictionary, weakref.WeakKeyDictionary, weakref.WeakSet)


def format_state(state: dict[str, Any]) -> str:
    """A state on one line, as messages and reports print it."""
    return ", ".join(f"{name} = {format_value(value)}" for name, value in state.items())


# Where an object is in memory, as Python writes it. What is printed is a copy, so two objects could
# show one address, and one object another at every step.
ADDRESS = re.compile(r" at 0x[0-9a-fA-F]+")

# How an object that has no `__repr__` of its own is printed.
_PLAIN_REPR: Any = object.__repr__


def format_value(value: Any, inside: tuple[int, ...] = ()) -> str:
    """A value as a trace prints it. `inside` is the objects and lists this one is held by."""
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    kind = type(value)
    if kind is types.FunctionType:
        return f"<function {value.__qualname__}>"  # without the address, which differs every run
    if kind in _WEAK:
        # Python prints these as a memory address, which says nothing and differs every run.
        if kind is weakref.ref:
            return "weakref(gone)" if value() is None else f"weakref({format_value(value(), inside)})"
        held = dict(value.items()) if hasattr(value, "items") else set(value)
        return f"{kind.__name__}({format_value(held, inside) if held else ''})"
    # A class without its own __repr__ would print as a memory address.
    if kind is collections.defaultdict and isinstance(value.default_factory, type):
        return f"defaultdict({value.default_factory.__name__}, {format_value(dict(value), inside)})"
    is_plain = kind.__repr__ is _PLAIN_REPR and (hasattr(value, "__dict__") or slot_names(kind))
    if not is_plain and kind not in (list, tuple, dict, set, frozenset):
        try:
            # A `__repr__` of the model's may change what it prints, and this may be a state
            # that is kept or a value to be tried again: it is given a copy.
            if kind in _UNCHANGING or isinstance(value, PLAIN):
                return repr(value)
            return ADDRESS.sub("", repr(_handed(value)))
        except RecursionError:
            raise
        except Exception:
            # A `__repr__` of the model's that raises must not lose the trace it is printed in.
            for family in (dict, list, set):
                if issubclass(kind, family) and id(value) not in inside:
                    # What it holds says more than its fields.
                    return f"{kind.__name__}({format_value(family(_ITEMS[family](value)), (*inside, id(value)))})"
            if not (hasattr(value, "__dict__") or slot_names(kind)):
                return f"<{kind.__name__}>"
            is_plain = True
    if id(value) in inside:
        # A value that holds itself is printed once, and named where it comes round again.
        return f"<{kind.__name__} ...>" if is_plain else "..."
    inside = (*inside, id(value))
    if is_plain:
        fields = ", ".join(
            f"{name}={format_value(item, inside)}" for name, item in fields_of(value).items() if not name.startswith("__")
        )
        return f"{kind.__name__}({fields})"
    # A list of such objects would print each one's address, and one that holds itself needs
    # the same care, so the lists, dicts and sets Python prints are written out here.
    if kind is dict:
        return "{" + ", ".join(f"{format_value(key, inside)}: {format_value(item, inside)}" for key, item in value.items()) + "}"
    parts = [format_value(item, inside) for item in value]
    if kind is list:
        return f"[{', '.join(parts)}]"
    if kind is tuple:
        return f"({', '.join(parts)}{',' if len(parts) == 1 else ''})"
    if not parts:
        return repr(value)
    parts = sorted(parts) if not all(isinstance(item, (int, float)) for item in value) else [format_value(item) for item in sorted(value)]
    return f"{{{', '.join(parts)}}}" if kind is set else f"frozenset({{{', '.join(parts)}}})"


# How to go through a dict, a list or a set whatever its class makes of `items` and `__iter__`.
_ITEMS: dict[type, Callable[[Any], Any]] = {dict: dict.items, list: list.__iter__, set: set.__iter__}
_UNCHANGING = frozenset((bool, int, float, str, bytes, type(None)))


def _handed(value: Any, is_kept: bool = False) -> Any:
    """A copy of a value, field by field, for the model's code to have. One that can't be
    copied is handed over itself."""
    try:
        return spare(value, is_kept)
    except Unkept:
        return value


_ATOMS = (bool, int, float, str, bytes, enum.Enum, type(None))


def _one_of(values: tuple[Any, ...]) -> str:
    """Values as a sentence lists them: `1, 5 or 20`, and a long list by its ends."""
    if len(values) > 6:
        return f"{format_value(values[0])}, {format_value(values[1])}, ... or {format_value(values[-1])} ({len(values):,} values)"
    *most, last = map(format_value, values)
    return f"{', '.join(most)} or {last}" if most else last


@dataclass
class Action:
    name: str
    function: Callable[..., Any]
    parameters: tuple[tuple[str, tuple[Any, ...]], ...]
    fairness: str | None = None
    hints: dict[str, Any] = field(default_factory=dict)
    # How each parameter is passed: "positional", "keyword", "*" or "**".
    passing: dict[str, str] = field(default_factory=dict)
    # Exceptions the action may end with, and the most times it runs. None is no limit.
    may_raise: tuple[type, ...] = ()
    max_calls: int | None = None
    is_async: bool = False
    # The parameters whose values `@assume.values(name=[...])` lists, with those values.
    listed: dict[str, tuple[Any, ...]] = field(default_factory=dict)

    def calls(self) -> Iterator[tuple[str, dict[str, Any]]]:
        names = [name for name, _ in self.parameters]
        for values in itertools.product(*(domain for _, domain in self.parameters)):
            label = f"{self.name}({', '.join(format_value(value) for value in values)})"
            if not all(isinstance(value, _ATOMS) for value in values):
                # A list handed to one call must not be the list handed to the next.
                values = _handed(values, True)
            yield label, dict(zip(names, values))

    def run(self, arguments: dict[str, Any]) -> Any:
        """Calls the function. For an async action, this gives the coroutine to run."""
        positional: list[Any] = []
        keywords: dict[str, Any] = {}
        for name, value in arguments.items():
            how = self.passing.get(name, "keyword")
            if how == "positional":
                positional.append(value)
            elif how == "*":
                positional.extend(value)
            elif how == "**":
                keywords.update(value)
            else:
                keywords[name] = value
        return guard.call(self.function, positional, keywords)


@dataclass
class Predicate:
    name: str
    function: Callable[..., Any]
    # For a rule that comes from a variable's type: the variable.
    variable: str | None = None


@dataclass
class Mapping:
    """A function that gives a simpler model's variables, and the file of that model."""

    name: str
    function: Callable[[], Any]
    path: Path


@dataclass
class Temporal:
    name: str
    kind: str
    function: Callable[[], Any]
    target: Callable[[], Any] | None = None


@dataclass
class Model:
    name: str
    path: Path
    source: str
    module: types.ModuleType
    state_names: tuple[str, ...]
    initial: State
    # Every state the model can start in. More than one when a variable has a type but no value.
    initials: list[State] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    invariants: list[Predicate] = field(default_factory=list)
    constraints: list[Predicate] = field(default_factory=list)
    step_properties: list[Predicate] = field(default_factory=list)
    temporal: list[Temporal] = field(default_factory=list)
    # Steps where one of these is false are left unexplored. Each may take the state before.
    action_constraints: list[Predicate] = field(default_factory=list)
    # Returns what tells two states apart, when that is less than the whole state.
    view: Callable[[], Any] | None = None
    # Groups of values that are interchangeable.
    symmetric: list[tuple[Any, ...]] = field(default_factory=list)
    refinements: list[Mapping] = field(default_factory=list)
    # Public functions marked as never called from outside, so not steps.
    uncalled: list[str] = field(default_factory=list)
    # Things a reader should know about how the file was read.
    notes: list[str] = field(default_factory=list)
    left_out: tuple[str, ...] = ()
    # Those of them that say so little that a change to them would not be seen.
    unseen: list[str] = field(default_factory=list)
    # Installed packages that are followed as the user's own files are.
    step_into: tuple[str, ...] = ()
    # The user's own modules that loading the file brought in, by name.
    imports: dict[str, types.ModuleType] = field(default_factory=dict, repr=False)

    @contextlib.contextmanager
    def importing(self) -> Iterator[None]:
        """The folders the file's own imports were found in are searched for as long as this is
        held, so an `import` inside a function finds what one at the top of the file does."""
        global _busy
        package = _package_of(self.path)
        added = [*([str(package[0])] if package else []), str(self.path.parent)]
        sys.path[0:0] = added
        # Another model loaded since may have a helper file of the same name.
        before = dict(sys.modules)
        sys.modules.update(self.imports)
        _busy += 1
        try:
            yield
        finally:
            _busy -= 1
            _BROUGHT.update(_brought_since({**before, **self.imports}))
            for name in self.imports:
                if name in before:
                    sys.modules[name] = before[name]
            for item in added:
                if item in sys.path:
                    sys.path.remove(item)

    def describe(self) -> str:
        parts = [
            ("state", self.state_names),
            ("starts", [f"{len(self.initials)} states"] if len(self.initials) > 1 else []),
            ("actions", [action.name for action in self.actions]),
            ("invariants", [predicate.name for predicate in self.invariants]),
            (
                "properties",
                [*(rule.name for rule in self.step_properties), *(item.name for item in self.temporal)],
            ),
            ("refines", [mapping.path.name for mapping in self.refinements]),
        ]
        return "\n".join(f"  {label}: {', '.join(names)}" for label, names in parts if names)

    def assumptions(self) -> list[str]:
        """What a result takes on trust, one sentence each."""
        lines = [f"{rule.name} is true: states where it isn't are left out" for rule in self.constraints]
        lines += [
            f"{rule.name} is true of every step: steps where it isn't are left out"
            for rule in self.action_constraints
        ]
        lines += [f"{name} is never called from outside this file" for name in self.uncalled]
        lines += [
            f"{action.name} is called only with {name} = {_one_of(values)}"
            for action in self.actions
            for name, values in action.listed.items()
        ]
        for action in self.actions:
            names = [name for name in action.hints if name in dict(action.parameters)]
            for index, name in enumerate(names):
                for other in names[index + 1 :]:
                    if _changeable(action.hints[name]) & _changeable(action.hints[other]):
                        lines.append(f"{action.name} is never handed one object as both {name} and {other}")
        lines += [
            f"{action.name} is called at most {action.max_calls} time{'' if action.max_calls == 1 else 's'}"
            for action in self.actions
            if action.max_calls is not None
        ]
        if self.temporal:
            for action in self.actions:
                if action.fairness is not None:
                    while_ = "stays" if action.fairness == "weak" else "keeps becoming"
                    lines.append(f"{action.name} runs eventually, as long as it {while_} possible")
        if self.view is not None:
            lines.append(f"states with the same {self.view.__name__} behave the same")
        for group in self.symmetric:
            names = [format_value(value) for value in group]
            lines.append(f"{', '.join(names[:-1])} and {names[-1]} are interchangeable")
        return lines


# How many times a type that names itself is followed: `type Tree = int | list[Tree]` gives
# numbers, and lists of numbers and of empty lists.
_DEPTH = 2
_following: dict[int, int] = {}
# What was said while types were read, for the notes of the model being loaded.
_said: list[str] = []


def _changeable(hint: Any) -> set[Any]:
    """The classes and kinds of collection a type names whose values can be told apart or changed."""
    if isinstance(hint, type) and not typing.get_args(hint):
        plain = (bool, int, float, complex, str, bytes, tuple, frozenset, enum.Enum, type(None))
        return set() if issubclass(hint, plain) or hint in _SAMPLES else {hint}
    origin = typing.get_origin(hint)
    if origin is typing.Literal:
        return set()
    inner = typing.get_args(hint)[:1] if origin is typing.Annotated else typing.get_args(hint)
    found = {kind for item in inner for kind in _changeable(item)}
    return found | {origin} if origin in (list, dict, set) else found


def _hidden_conditions(hint: Any) -> bool:
    """Whether a type has a condition further in, as `Annotated[int, range(3)] | None` does."""
    if typing.get_origin(hint) is typing.Literal:
        return False
    if typing.get_origin(hint) is typing.Annotated:
        base, *metadata = typing.get_args(hint)
        return bool(conditions_of(metadata)) or _hidden_conditions(base)
    return any(_hidden_conditions(item) for item in typing.get_args(hint))


def _same_value(one: Any, other: Any) -> bool:
    """Whether two values are one value to try. `1`, `True` and `1.0` are three, as they are
    three states, and `0.0` and `-0.0` are two."""
    if type(one) is not type(other):
        return False
    try:
        return bool(freeze(one) == freeze(other))
    except RecursionError:
        raise
    except Exception:
        return bool(one == other)


def _distinct(values: Iterable[Any]) -> tuple[Any, ...]:
    """The values without repeats, where `1` and `True` are not repeats of each other."""
    kept: list[Any] = []
    seen: set[Any] = set()
    for value in values:
        try:
            key = (type(value), freeze(value))
            hash(key)
        except RecursionError:
            raise
        except Exception:
            if not any(_same_value(value, other) for other in kept):
                kept.append(value)
            continue
        if key not in seen:
            seen.add(key)
            kept.append(value)
    return tuple(kept)


def _few_enough(where: str, count: int, what: str) -> None:
    if count > CALL_LIMIT:
        raise PyvUnsupportedError(
            f"pyv can't list the values of {where}: {what} is {count:,} values, and it tries at most "
            f"{CALL_LIMIT:,}. Use a narrower type or, for a parameter, list the values with @assume.values(name=[...])"
        )


def _is_named(hint: Any) -> bool:
    """Whether a type has a name it could use for itself: a `type X = ...` or a class."""
    if isinstance(hint, _ALIAS) or typing.is_typeddict(hint):
        return True
    return isinstance(hint, type) and hint.__module__ != "builtins" and not issubclass(hint, enum.Enum)


def get_domain(hint: Any, where: str) -> tuple[Any, ...]:
    """The values a parameter of this type ranges over."""
    if not _is_named(hint):
        return _domain(hint, where)
    # A type that names itself has no end of values: it is followed a few levels down.
    depth = _following.get(id(hint), 0)
    if depth >= _DEPTH:
        return ()
    _following[id(hint)] = depth + 1
    try:
        return _domain(hint, where)
    finally:
        if depth:
            _following[id(hint)] = depth
        else:
            del _following[id(hint)]


class _Absent:
    """Stands for a key of a TypedDict that is left out."""


def _unqualified(hint: Any) -> Any:
    """A TypedDict field's type without `Required`, `NotRequired` or `ReadOnly` round it."""
    while typing.get_origin(hint) in _QUALIFIERS:
        hint = typing.get_args(hint)[0]
    return hint


def _filtered(values: tuple[Any, ...], conditions: list[Any], where: str) -> tuple[Any, ...]:
    kept = []
    for value in values:
        try:
            if all(satisfies(condition, value) for condition in conditions):
                kept.append(value)
        except (PyvError, RecursionError):
            raise
        except Exception as error:
            raise PyvPythonError(
                f"The condition in the type of {where} raised {type(error).__name__}: {error} for the value "
                f"{format_value(value)}. A condition is asked about every value of its type"
            ) from error
    return tuple(kept)


def _domain(hint: Any, where: str) -> tuple[Any, ...]:
    origin = typing.get_origin(hint)
    # A name for another type has that type's values.
    if isinstance(hint, typing.NewType):
        return get_domain(hint.__supertype__, where)
    if isinstance(hint, _ALIAS):
        return get_domain(hint.__value__, where)
    if isinstance(hint, typing.TypeVar):
        if hint.__constraints__:
            return get_domain(typing.Union[hint.__constraints__], where)
        if hint.__bound__ is not None:
            return get_domain(hint.__bound__, where)
        raise _no_values(where, f"the type variable {hint.__name__} stands for any type at all", _NARROW)
    if origin is typing.Final and typing.get_args(hint):
        return get_domain(typing.get_args(hint)[0], where)
    if origin in _AS_LIST and typing.get_args(hint):
        listed: Any = list
        return get_domain(listed[typing.get_args(hint)[0]], where)
    if origin in _AS_DICT and len(typing.get_args(hint)) == 2:
        mapped: Any = dict
        return get_domain(mapped[typing.get_args(hint)], where)
    if origin in _AS_SET and typing.get_args(hint):
        grouped: Any = frozenset
        return get_domain(grouped[typing.get_args(hint)[0]], where)
    if origin is typing.Annotated:
        base, *metadata = typing.get_args(hint)
        bounds = next((tuple(item) for item in metadata if isinstance(item, BOUNDS)), None)
        values = get_domain(base, where) if bounds is None else _distinct(bounds)
        conditions = [item for item in conditions_of(metadata) if not isinstance(item, BOUNDS)]
        for name in passed_over(metadata):
            _say_passed_over(name, where)
        return _filtered(values, conditions, where)
    if origin is typing.Literal:
        return _distinct(typing.get_args(hint))
    if origin in (typing.Union, types.UnionType):
        # `1`, `True` and `1.0` are equal and are three values: each is tried.
        return _distinct(value for inner in typing.get_args(hint) for value in get_domain(inner, where))
    if origin is tuple:
        inner = typing.get_args(hint)
        if inner == ((),):
            inner = ()  # how older Pythons write tuple[()]
        if Ellipsis not in inner and (inner or hint is not tuple):
            domains = [get_domain(item, where) for item in inner]
            _few_enough(where, math.prod(len(domain) for domain in domains), "every tuple of its items")
            return tuple(itertools.product(*domains))
        if len(inner) == 2:
            items = get_domain(inner[0], where)
            _few_enough(where, len(items) ** _LONGEST, f"every tuple of up to {_LONGEST} of its {len(items):,} items")
            return tuple(_sequences(items))
    if origin is list and typing.get_args(hint):
        items = get_domain(typing.get_args(hint)[0], where)
        _few_enough(where, len(items) ** _LONGEST, f"every list of up to {_LONGEST} of its {len(items):,} items")
        return tuple(list(chosen) for chosen in _sequences(items))
    if origin in (set, frozenset) and typing.get_args(hint):
        items = _hashable(get_domain(typing.get_args(hint)[0], where), where)
        _few_enough(where, len(items) ** _LONGEST, f"every set of up to {_LONGEST} of its {len(items):,} items")
        return tuple(
            origin(chosen)
            for size in range(_LONGEST + 1)
            for chosen in itertools.combinations(items, size)
            if len(set(chosen)) == size  # 1 and True can't both be in one set
        )
    if origin is dict and len(typing.get_args(hint)) == 2:
        keys = _hashable(get_domain(typing.get_args(hint)[0], where), where)
        values = get_domain(typing.get_args(hint)[1], where)
        _few_enough(where, (len(keys) * max(len(values), 1)) ** _LONGEST, f"every dict of up to {_LONGEST} of its {len(keys):,} keys")
        return tuple(
            dict(zip(chosen, picked))
            for size in range(_LONGEST + 1)
            for chosen in itertools.combinations(keys, size)
            if len(set(chosen)) == size  # nor can both be keys of one dict
            for picked in itertools.product(values, repeat=size)
        )
    if typing.is_typeddict(hint):
        fields = _hints(hint)
        optional: frozenset[str] = getattr(hint, "__optional_keys__", frozenset())
        domains = []
        for name, item in fields.items():
            values = get_domain(_unqualified(item), where)
            # A key that may be left out is tried both ways: there with each value, and not there.
            domains.append((_Absent, *values) if name in optional else values)
        _few_enough(where, math.prod(len(domain) for domain in domains), f"every {hint.__name__}")
        return tuple(
            {name: value for name, value in zip(fields, values) if value is not _Absent}
            for values in itertools.product(*domains)
        )
    if isinstance(hint, type) and (dataclasses.is_dataclass(hint) or (issubclass(hint, tuple) and hasattr(hint, "_fields"))):
        fields = _hints(hint)
        if dataclasses.is_dataclass(hint):
            # What __init__ takes: the fields, and what is handed on to __post_init__ (InitVar).
            fields = {
                name: item.type if isinstance(item, dataclasses.InitVar) else item
                for name in _init_names(hint)
                for item in [fields.get(name)]
                if item is not None
            }
        domains = [get_domain(item, where) for item in fields.values()]
        _few_enough(where, math.prod(len(domain) for domain in domains), f"every {hint.__name__}")
        made = []
        for values in itertools.product(*domains):
            try:
                made.append(hint(**dict(zip(fields, _handed(values, True)))))
            except Exception:
                continue  # the class turned this combination down
        return tuple(made)
    if hint is bool:
        return (False, True)
    if hint is type(None) or hint is None:
        return (None,)
    if isinstance(hint, type) and issubclass(hint, enum.Flag):
        # Flags are made to be joined, so every combination is a value, and so is none of them.
        members = [member for member in hint if member.value and not member.value & (member.value - 1)]
        _few_enough(where, 2 ** len(members), f"every combination of the {len(members)} flags of {hint.__name__}")
        try:
            return _distinct(
                [
                    functools.reduce(lambda one, other: one | other, chosen, hint(0))
                    for size in range(len(members) + 1)
                    for chosen in itertools.combinations(members, size)
                ]
            )
        except Exception:
            return tuple(hint)  # a Flag that refuses a combination has only its members
    if isinstance(hint, type) and issubclass(hint, enum.Enum):
        return tuple(hint)
    if hint is str:
        return STRING_VALUES
    if hint is int:
        return INTEGER_VALUES
    if hint is float:
        return FLOAT_VALUES
    try:
        if hint in _SAMPLES:
            return _SAMPLES[hint]
    except TypeError:
        pass  # a hint that can't be looked up is none of them
    if hint is typing.Any or hint is object:
        raise _no_values(where, f"{'Any' if hint is typing.Any else 'object'} is every value there is", _NARROW)
    if origin is collections.abc.Callable or hint in (typing.Callable, collections.abc.Callable):
        raise _no_values(
            where,
            "pyv doesn't make up functions to pass",
            "Take a name instead, as an Enum or a string, and have the action look the function up; "
            "or write one action for each function",
        )
    if getattr(hint, "_is_protocol", False):
        raise _no_values(
            where,
            f"{hint.__name__} is a Protocol, which says what an object can do and not which objects there are",
            "Name the classes to try, such as `Circle | Square`, each with an __init__ that gives its parameters types",
        )
    if isinstance(hint, type) and inspect.isabstract(hint) and hint not in _NEEDS_ITEMS:
        raise _no_values(
            where,
            f"{hint.__name__} is an abstract class, so there are no objects of it to make",
            "Name the classes to try, such as `Circle | Square`, each with an __init__ that gives its parameters types",
        )
    if hint in _NEEDS_ITEMS or origin in _NEEDS_ITEMS:
        name = getattr(origin or hint, "__name__", str(hint))
        raise _no_values(where, f"{name} doesn't say what it holds", f"Say what, as in {_NEEDS_ITEMS[origin or hint]}")
    instances = _instances(hint, where)
    if instances is not None:
        return instances
    raise PyvUnsupportedError(
        f"pyv can't list the values of {where}: use bool, an Enum, int, str or a class whose "
        "__init__ gives each parameter a type or, for a parameter, list the values with @assume.values(name=[...])"
    )


def _say_passed_over(name: str, where: str) -> None:
    text = (
        f"{name} in the type of {where} is not taken as a condition on the value, so it leaves no value "
        "out and adds no rule. A condition is a lambda, a function whose return type is bool "
        "or range(...)"
    )
    if text not in _said:
        _said.append(text)


def _init_names(hint: type) -> list[str]:
    """The names a dataclass's __init__ takes, in order."""
    try:
        return [name for name in inspect.signature(hint).parameters]
    except (TypeError, ValueError):
        return [item.name for item in dataclasses.fields(hint) if item.init]


_QUALIFIERS = tuple(
    item for item in (getattr(typing, name, None) for name in ("Required", "NotRequired", "ReadOnly")) if item is not None
)
_NARROW = (
    "Give it the type of what is really passed: bool, an Enum, int, str, a class of yours, or "
    "several joined with |. For a parameter, @assume.values(name=[...]) lists the values instead"
)
# `type X = ...`
_ALIAS = typing.TypeAliasType
# The types from collections.abc that a list, a dict or a set stands in for.
_AS_LIST = (collections.abc.Sequence, collections.abc.MutableSequence, collections.abc.Iterable, collections.abc.Collection)
_AS_DICT = (collections.abc.Mapping, collections.abc.MutableMapping)
_AS_SET = (collections.abc.Set, collections.abc.MutableSet)
_NEEDS_ITEMS: dict[Any, str] = {
    list: "list[int]",
    tuple: "tuple[int, str] or tuple[int, ...]",
    set: "set[int]",
    frozenset: "frozenset[int]",
    dict: "dict[str, int]",
    **{kind: "Sequence[int]" for kind in _AS_LIST},
    **{kind: "Mapping[str, int]" for kind in _AS_DICT},
    **{kind: "Set[int]" for kind in _AS_SET},
}
# A few small values for each type of Python's that has no end of them.
_SAMPLES: dict[Any, tuple[Any, ...]] = {
    bytes: (b"", b"a", b"b"),
    complex: (0j, 1 + 0j, 1j, -1.5 + 2j),
    decimal.Decimal: tuple(map(decimal.Decimal, ("-1.5", "0", "0.1", "2"))),
    fractions.Fraction: (fractions.Fraction(-3, 2), fractions.Fraction(0), fractions.Fraction(1, 2), fractions.Fraction(2)),
    datetime.date: (datetime.date(2024, 1, 1), datetime.date(2024, 2, 29), datetime.date(2024, 12, 31)),
    datetime.datetime: (
        datetime.datetime(2024, 1, 1),
        datetime.datetime(2024, 2, 29, 12, 30),
        datetime.datetime(2024, 12, 31, 23, 59, 59),
    ),
    datetime.time: (datetime.time(0, 0), datetime.time(12, 30), datetime.time(23, 59, 59)),
    datetime.timedelta: (
        datetime.timedelta(days=-1),
        datetime.timedelta(0),
        datetime.timedelta(seconds=1),
        datetime.timedelta(days=1),
    ),
}


def _no_values(where: str, why: str, instead: str) -> PyvUnsupportedError:
    return PyvUnsupportedError(f"pyv can't list the values of {where}: {why}. {instead}")


def _instances(hint: Any, where: str) -> tuple[Any, ...] | None:
    """Every object of a class of the user's own that its __init__ makes from its parameters'
    types. None when the class isn't one that can be made this way."""
    start = getattr(hint, "__init__", None)
    if not isinstance(hint, type) or hint.__module__ == "builtins" or start is object.__init__:
        return None
    try:
        parameters = list(inspect.signature(hint).parameters.values())
    except (TypeError, ValueError):
        return None
    fields = _hints(start)
    needed = [item for item in parameters if item.default is item.empty]
    if any(item.kind not in (item.POSITIONAL_OR_KEYWORD, item.KEYWORD_ONLY) or item.name not in fields for item in needed):
        return None
    made = []
    for values in itertools.product(*(get_domain(fields[item.name], where) for item in needed)):
        try:
            made.append(hint(**dict(zip((item.name for item in needed), _handed(values, True)))))
        except Exception:
            continue  # the class turned this combination down
    return tuple(made)


# The longest list, set or dict that is tried for a type that could hold any number of items.
_LONGEST = 3
_KEYWORDS = ("a", "b")


def _sequences(items: tuple[Any, ...]) -> Iterator[tuple[Any, ...]]:
    for size in range(_LONGEST + 1):
        yield from itertools.product(items, repeat=size)


def _underlying(value: Any) -> Any:
    """The function that a module-level name's value calls when it is called: the value itself,
    or the function under `functools.cache`, `lru_cache` or `staticmethod`. None for anything
    else."""
    if isinstance(value, staticmethod):
        value = value.__func__
    elif isinstance(value, functools._lru_cache_wrapper) or vars(type(value)).get("__pyv_state__"):
        # Python's own cache, or the one pyv puts in its place for the model's functions.
        value = getattr(value, "__wrapped__", None)
    if not inspect.isfunction(value):
        return None
    try:
        inner = inspect.unwrap(value)
    except ValueError:
        return value
    return inner if inspect.isfunction(inner) else value


def _is_context_manager(function: Any) -> bool:
    """Whether a function was made by `contextlib.contextmanager` or `asynccontextmanager`."""
    code = getattr(function, "__code__", None)
    return code is not None and code.co_filename == contextlib.__file__ and code.co_name == "helper"


def _hashable(items: tuple[Any, ...], where: str) -> tuple[Any, ...]:
    try:
        for item in items:
            hash(item)
        return _distinct(items)
    except TypeError:
        raise PyvUnsupportedError(f"pyv can't list the values of {where}: a set's items and a dict's keys must be hashable") from None


def _get_parameters(
    function: Callable[..., Any], hints: dict[str, Any], name: str | None = None, listed: dict[str, tuple[Any, ...]] | None = None
) -> tuple[tuple[tuple[str, tuple[Any, ...]], ...], dict[str, str]]:
    """The values to try for each parameter, and how each is handed to the function. `name` is
    what the file calls the step, which a decorator can leave different from the function's own.
    `listed` is the values given by hand for some of them, which stand in for the type's."""
    listed = listed or {}
    parameters, passing = [], {}
    own: str = getattr(function, "__name__", None) or name or "the step"
    name = name or own
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        raise PyvUnsupportedError(
            f"pyv can't tell what parameters {name} takes. Write a function with `def` that gives each "
            "parameter a type and makes the call"
        ) from None
    for parameter in signature.parameters.values():
        where = f"parameter {parameter.name} of {name}"
        if parameter.name not in hints and parameter.name not in listed:
            if own != name.rpartition(".")[2] and inspect.isfunction(function) and getattr(function, "__closure__", None):
                # `go` is now `inner`: a decorator's wrapper, which says nothing of what `go` takes.
                raise PyvUnsupportedError(
                    f"pyv can't tell what parameters {name} takes: a decorator wraps it in {own}, which "
                    f"hides them (pyv can't call {own} with *args or **kwargs). Put "
                    "@functools.wraps(function) on the wrapper inside the decorator: that carries the "
                    "parameters, their types and pyv's marks across"
                )
            if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
                raise PyvUnsupportedError(
                    f"pyv can't call {name} with *args or **kwargs: give {'*' if parameter.kind is parameter.VAR_POSITIONAL else '**'}"
                    f"{parameter.name} a type, such as int, so pyv knows which values to try"
                )
            raise PyvPythonError(
                f"Give {where} a type, so pyv knows which values to try, or list them with "
                f"@assume.values({parameter.name}=[...]). If {name} is a helper and not a "
                f"step, name it _{name} or mark it @assume.uncalled"
            )
        is_listed = parameter.name in listed
        values = _distinct(listed[parameter.name]) if is_listed else get_domain(hints[parameter.name], where)
        if not values and parameter.default is parameter.empty and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise PyvPythonError(
                f"The type of {where} has no values among those pyv tries, so {name} "
                f"would never be called. Widen the type, or list the values with @assume.values({parameter.name}=[...])"
            )
        if parameter.kind is parameter.VAR_POSITIONAL:
            values, passing[parameter.name] = tuple(_sequences(values)), "*"
        elif parameter.kind is parameter.VAR_KEYWORD:
            # A name that another parameter takes can't be given twice.
            taken = {other.name for other in signature.parameters.values() if other.kind is not other.POSITIONAL_ONLY}
            free = [word for word in (*_KEYWORDS, "c", "d", "e", *(f"key{number}" for number in range(9))) if word not in taken]
            words = free[: len(_KEYWORDS)]
            values = tuple(
                dict(zip(keys, picked))
                for size in range(len(words) + 1)
                for keys in itertools.combinations(words, size)
                for picked in itertools.product(values, repeat=size)
            )
            passing[parameter.name] = "**"
        else:
            passing[parameter.name] = "keyword" if parameter.kind is parameter.KEYWORD_ONLY else "positional"
            default = parameter.default
            if not is_listed and default is not parameter.empty and not any(_same_value(value, default) for value in values):
                # What a call that leaves the parameter out gets is a value to try as well.
                values = (*values, default)
        parameters.append((parameter.name, values))
    unknown = [item for item in listed if item not in signature.parameters]
    if unknown:
        takes = f"takes {', '.join(signature.parameters)}" if signature.parameters else "takes no parameters"
        raise PyvPythonError(f"@assume.values lists values for {', '.join(unknown)}, and {name} {takes}")
    calls = math.prod(len(values) for _, values in parameters)
    if calls > CALL_LIMIT:
        sizes = ", ".join(f"{name} has {len(values):,}" for name, values in parameters)
        raise PyvUnsupportedError(
            f"pyv can't call {name} every way its types allow: that is {calls:,} calls "
            f"from each state ({sizes} values), and it tries at most {CALL_LIMIT:,}. List fewer "
            "values for a parameter with @assume.values(name=[...])"
        )
    return tuple(parameters), passing


def _as_action(name: str, function: Callable[..., Any], hints: dict[str, Any], tags: dict[str, Any]) -> Action:
    inner = _underlying(function) or function
    if inspect.isgeneratorfunction(inner) or inspect.isasyncgenfunction(inner):
        if _is_context_manager(function):
            raise PyvPythonError(
                f"{name} is a context manager (@contextmanager), so calling it runs none of its code "
                f"until something enters it with `with`. Call it from an action that does, and name it "
                f"_{name} or mark it @assume.uncalled"
            )
        raise PyvPythonError(
            f"{name} is a generator, so calling it runs none of its code. Call it from an "
            f"action that goes through what it yields, and name it _{name} or mark it "
            "@assume.uncalled"
        )
    listed = tags.get("values", {})
    parameters, passing = _get_parameters(function, hints, name, listed)
    return Action(
        name,
        function,
        parameters,
        tags.get("fair"),
        hints,
        passing,
        tuple(tags.get("may_raise", ())),
        tags.get("max_calls"),
        inspect.iscoroutinefunction(inner) or inspect.iscoroutinefunction(function),
        listed,
    )


def _written_hints(owner: Any) -> dict[str, Any]:
    """The annotations as they were written, which may be text still to be read."""
    try:
        return dict(inspect.get_annotations(owner))
    except Exception:
        pass
    if sys.version_info >= (3, 14):
        try:
            # Python reads an annotation only when asked, and that can fail on a missing name.
            import annotationlib

            return dict(annotationlib.get_annotations(owner, format=annotationlib.Format.FORWARDREF))
        except Exception:
            pass
    return {}


def resolve_hints(owner: Any) -> tuple[dict[str, Any], dict[str, Exception]]:
    """The types written on a function, class or module, and, for each that can't be worked
    out, why not. One type that names something missing when the file runs, such as an import
    kept under `if TYPE_CHECKING:`, doesn't take the others with it."""
    try:
        return typing.get_type_hints(owner, include_extras=True), {}
    except RecursionError:
        raise
    except Exception:
        pass
    found: dict[str, Any] = {}
    failed: dict[str, Exception] = {}
    places: list[tuple[Any, dict[str, Any], dict[str, Any] | None]]
    if isinstance(owner, type):
        places = [
            (base, vars(sys.modules.get(base.__module__, types.ModuleType("none"))), dict(vars(base)))
            for base in reversed(owner.__mro__)
            if base is not object
        ]
    elif isinstance(owner, types.ModuleType):
        places = [(owner, vars(owner), None)]
    else:
        inner = owner
        while hasattr(inner, "__wrapped__"):
            inner = inner.__wrapped__
        places = [(owner, getattr(inner, "__globals__", {}), None)]
    for place, names, local in places:
        own = vars(place).get("__annotations__") if isinstance(place, type) else None
        written = own if isinstance(own, dict) else _written_hints(place)
        for name, text in written.items():
            probe = types.SimpleNamespace(
                __annotations__={name: text}, __type_params__=getattr(place, "__type_params__", ())
            )
            try:
                found[name] = typing.get_type_hints(probe, globalns=names, localns=local, include_extras=True)[name]
                failed.pop(name, None)
            except RecursionError:
                raise
            except Exception as error:
                failed[name] = error
    return found, failed


def _hints(owner: Any) -> dict[str, Any]:
    return resolve_hints(owner)[0]


def _parameter_hints(name: str, function: Callable[..., Any]) -> dict[str, Any]:
    """The types of a step's parameters. A parameter whose type can't be worked out is an
    error, since pyv wouldn't know which values to try; a return type that can't is left out."""
    hints, failed = resolve_hints(function)
    try:
        taken = list(inspect.signature(function).parameters)
    except (TypeError, ValueError):
        taken = []
    listed = _marks_of(function).get("values", {})
    for parameter in taken:
        if parameter in failed and parameter not in listed:
            error = failed[parameter]
            raise PyvPythonError(
                f"pyv can't read the type of parameter {parameter} of {name}: {type(error).__name__}: {error}. "
                "A name imported only under `if TYPE_CHECKING:` isn't there when the file runs: import it "
                "for real, so pyv knows which values to try"
            )
    return hints


def _written(body: list[ast.stmt]) -> dict[str, str]:
    return {
        statement.target.id: ast.unparse(statement.annotation)
        for statement in body
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)
    }


def _checker_only(tree: ast.Module) -> set[str]:
    """The names the file imports only under `if TYPE_CHECKING:`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for inner in ast.walk(node):
                if isinstance(inner, (ast.Import, ast.ImportFrom)):
                    names.update((alias.asname or alias.name).split(".")[0] for alias in inner.names)
    return names


def _typed_rules(tree: ast.Module, module: types.ModuleType, state_names: tuple[str, ...]) -> list[Predicate]:
    """A rule for each variable or field whose type carries a condition, such as
    `x: Annotated[int, range(3)]`."""
    classes = {node.name: _written(node.body) for node in tree.body if isinstance(node, ast.ClassDef)}
    rules = []

    def add(path: tuple[str, ...], hint: Any, text: str) -> None:
        further = typing.get_args(hint)[0] if typing.get_origin(hint) is typing.Annotated else hint
        if _hidden_conditions(further):
            note = (
                f"the type of {'.'.join(path)} ({text}) has a condition inside it, on an item or on a value "
                "that may be None, and that condition is not checked. Write it as a rule marked @invariant"
            )
            if note not in _said:
                _said.append(note)
        if typing.get_origin(hint) is not typing.Annotated:
            return
        conditions = tuple(conditions_of(typing.get_args(hint)[1:]))
        for name in passed_over(typing.get_args(hint)[1:]):
            _say_passed_over(name, f"the variable {'.'.join(path)}")
        if not conditions:
            return

        def holds() -> bool:
            value = getattr(module, path[0])
            for part in path[1:]:
                value = getattr(value, part)
            return all(satisfies(condition, value) for condition in conditions)

        dotted = ".".join(path)
        rules.append(Predicate(f"{dotted}: {text}", holds, dotted))

    def visit(path: tuple[str, ...], value: Any, seen: set[int]) -> None:
        if not is_object(value) or id(value) in seen:
            return
        seen.add(id(value))
        hints = _hints(type(value))
        for name, item in vars(value).items():
            texts = (classes.get(base.__name__, {}).get(name) for base in type(value).__mro__)
            add((*path, name), hints.get(name), next(filter(None, texts), "its type"))
            visit((*path, name), item, seen)

    (hints, failed), texts = resolve_hints(module), _written(tree.body)
    seen: set[int] = set()
    for name in state_names:
        if name in failed and getattr(failed[name], "name", None) in _checker_only(tree):
            # A type imported only for the type checker is a class, not a condition: say that no
            # rule comes from it and go on.
            text = (
                f"the type written on {name} ({texts.get(name, 'its type')}) is imported only under "
                "`if TYPE_CHECKING:`, so pyv can't read it and no rule comes from it"
            )
            if text not in _said:
                _said.append(text)
            continue
        if name in failed:
            # Its type would have been a rule: left out without a word, the rule is never checked.
            raise PyvPythonError(
                f"pyv can't work out the type written on {name} ({texts.get(name, 'its type')}): "
                f"{guard.describe('reading it', failed[name])}. Name a type the file can see when "
                "it runs, or take the type off"
            )
        add((name,), hints.get(name), texts.get(name, "its type"))
        visit((name,), getattr(module, name), seen)
    return rules


def _symmetric(hint: Any, found: list[tuple[Any, ...]]) -> None:
    """Collects the groups of interchangeable values named anywhere in a type."""
    if typing.get_origin(hint) is typing.Annotated:
        base, *metadata = typing.get_args(hint)
        if any(isinstance(item, Symmetry) for item in metadata):
            group = get_domain(base, "a symmetric type")
            if not all(isinstance(value, (str, enum.Enum)) for value in group):
                raise PyvPythonError("A symmetric type lists strings or the members of an enum")
            if group not in found:
                found.append(group)
        hint = base
    for inner in typing.get_args(hint):
        if not isinstance(inner, (str, int, enum.Enum, type(None))):
            _symmetric(inner, found)


def _assigned_names(tree: ast.Module, typed: Container[str] = ()) -> list[str]:
    """The names given a value at the top of the file, and those in `typed`, in the file's order."""
    names: list[str] = []

    def add(target: ast.expr) -> None:
        if isinstance(target, ast.Name) and target.id not in names:
            names.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                add(element)

    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                add(target)
        elif isinstance(statement, ast.AnnAssign) and (
            statement.value is not None or getattr(statement.target, "id", "") in typed
        ):
            add(statement.target)
        elif isinstance(statement, ast.AugAssign):
            add(statement.target)
    return names


def _is_state(name: str, value: Any, rebound: Any = frozenset()) -> bool:
    """`rebound` is the names the file's code sets from inside a function (`global NAME`): one
    of those is state even in capitals, since it is plainly not a constant."""
    if (name.startswith("__") and name.endswith("__")) or (name.isupper() and name not in rebound):
        return False
    if isinstance(value, (types.ModuleType, types.UnionType, types.GenericAlias)):
        return False
    if callable(value):
        # An object that can be called is state all the same, when its class is written in
        # Python, the user's or a library's: a mock, a circuit breaker, a retrier. Left out, what
        # a call does to it would stay behind in every other state.
        if is_code(value) or type(value).__module__.partition(".")[0] in ("pyv", "typing", "typing_extensions"):
            return False
    return typing.get_origin(value) is None and not isinstance(value, Symmetry)


def _package_of(path: Path) -> tuple[Path, str] | None:
    """For a file inside a package: the folder the package is in, and the package's dotted name.
    A folder is a package when it has an `__init__.py`."""
    folder, parts = path.parent, []
    while (folder / "__init__.py").is_file() and folder.name.isidentifier() and folder.parent != folder:
        parts.append(folder.name)
        folder = folder.parent
    if not parts or not path.stem.isidentifier() or path.stem == "__init__":
        return None
    return folder, ".".join(reversed(parts))


def _import_package(root: Path, dotted: str, folder: Path) -> types.ModuleType | None:
    """The package a model's file is part of, imported as Python would. None when it can't be
    had: the file is then run by itself, as one outside a package is."""

    def is_this(found: Any) -> bool:
        return any(Path(item).resolve() == folder for item in getattr(found, "__path__", ()))

    top = dotted.split(".")[0]
    known = sys.modules.get(top)
    if known is not None and (root / top).resolve() not in [Path(item).resolve() for item in getattr(known, "__path__", ())]:
        if not is_users_file(getattr(known, "__file__", None)):
            return None  # the name belongs to Python or to an installed package
        # A package of the same name from another folder, loaded for another model.
        for name in [name for name in sys.modules if name == top or name.startswith(top + ".")]:
            del sys.modules[name]
    try:
        found = importlib.import_module(dotted)
    except RecursionError:
        raise
    except Exception:
        return None
    return found if is_this(found) else None


def _own_frames(error: BaseException) -> list[str]:
    """The lines of a traceback that are the user's: not pyv's, nor the import system's."""
    frames = [
        frame
        for frame in traceback.extract_tb(error.__traceback__)
        if not frame.filename.startswith("<frozen ") and _HERE not in Path(frame.filename).parents
    ]
    return [line.rstrip("\n") for line in traceback.format_list(frames)]


def _syntax_text(error: SyntaxError) -> str:
    where = f"{Path(error.filename).name}, " if error.filename else ""
    lines = [f"{where}line {error.lineno}: {error.msg}"]
    if error.text:
        text = error.text.rstrip("\n")
        lines.append(f"    {text.lstrip()}")
        if error.offset:
            lines.append("    " + " " * max(error.offset - 1 - (len(text) - len(text.lstrip())), 0) + "^")
    return "\n".join(lines)


def _load_error(path: Path, error: BaseException) -> PyvPythonError:
    """What went wrong while a model's file ran, with the lines of the user's own it went through."""
    if isinstance(error, SyntaxError):
        return PyvPythonError(f"pyv can't read {path.name}: it imports a file Python can't read: {_syntax_text(error)}")
    if isinstance(error, SystemExit):
        said = f"called sys.exit({'' if error.code is None else repr(error.code)}) while it was being loaded"
    else:
        text = str(error)
        said = f"raised {type(error).__name__}{f': {text}' if text else ''} while it was being loaded"
    hint = ""
    if isinstance(error, ImportError) and "relative import" in str(error):
        hint = (
            "\nA relative import needs the file to be part of a package: its folder, and each one above "
            "it that is part of the package, needs an __init__.py"
        )
    return PyvPythonError("\n".join([f"pyv can't load {path.name}: it {said}", *_own_frames(error)]) + hint)


def _load_module(path: Path, source: str) -> types.ModuleType:
    """Runs the file as a module. It is compiled from the text that was read, so the running
    code can't be an older cached copy of what the rest of pyv reads.

    A file inside a package is run as the module of that package it is, so that its relative
    imports work. Any other gets a name of pyv's, which can't be taken for a module of Python's."""
    name = f"pyv_model_{path.stem.replace('.', '_').replace('-', '_')}"
    added = [str(path.parent)]
    package, parent = _package_of(path), None
    if package is not None:
        added.insert(0, str(package[0]))
    sys.path[0:0] = added
    try:
        try:
            code = compile(source, str(path), "exec")
            if package is not None:
                parent = _import_package(*package, path.parent)
            module = types.ModuleType(name if package is None or parent is None else f"{package[1]}.{path.stem}")
            module.__file__ = str(path)
            module.__spec__ = importlib.util.spec_from_file_location(module.__name__, path)
            if package is not None and parent is not None:
                module.__package__ = package[1]
            sys.modules[module.__name__] = module
            with guard.no_input():
                exec(code, module.__dict__)
        except (PyvError, RecursionError, KeyboardInterrupt):
            raise
        except SyntaxError as error:
            if error.filename == str(path):
                raise PyvPythonError(f"pyv can't read {_syntax_text(error)}") from None
            raise _load_error(path, error) from error
        except (Exception, SystemExit) as error:
            raise _load_error(path, error) from error
    finally:
        for item in added:
            sys.path.remove(item)
    if parent is not None:
        setattr(parent, path.stem, module)
    return module


def _held(value: Any, found: dict[int, Any]) -> dict[int, Any]:
    """The lists, dicts and objects that a value is or holds, by id."""
    if isinstance(value, (list, dict)) or is_object(value):
        if id(value) in found:
            return found
        found[id(value)] = value
    if isinstance(value, (list, tuple, set, frozenset)):
        items: Any = value
    elif isinstance(value, dict):
        items = value.values()
    else:
        items = vars(value).values() if is_object(value) else ()
    for item in items:
        _held(item, found)
    return found


def _is_own_object(module: types.ModuleType, value: Any) -> bool:
    """Whether a value is an object of a class the user wrote, in the model's file or another
    of theirs."""
    kind = type(value)
    if not (is_object(value) or slot_names(kind)) or isinstance(value, enum.Enum):
        return False
    return _is_own_class(module, kind)


def _is_own_class(module: types.ModuleType, kind: type) -> bool:
    owner = sys.modules.get(kind.__module__)
    return kind.__module__ == module.__name__ or is_users_file(getattr(owner, "__file__", None))


def _held_objects(module: types.ModuleType, state_names: tuple[str, ...]) -> Iterator[tuple[str, str | None, Any]]:
    """The objects the file keeps: in a variable, or one level down in a variable's list, tuple
    or dict. Each comes with how the file reaches it, such as `counter` or `counters[0]`, and
    for one inside a list or dict, the test that it is still there."""
    for variable in state_names:
        value = getattr(module, variable)
        if _is_own_object(module, value):
            yield variable, None, value
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                if _is_own_object(module, item):
                    yield f"{variable}[{index}]", f"{index} < len({variable})", item
        elif isinstance(value, dict):
            for key, item in value.items():
                if type(key) in (str, int, bool) and _is_own_object(module, item):
                    yield f"{variable}[{key!r}]", f"{key!r} in {variable}", item


def _method_steps(
    module: types.ModuleType, state_names: tuple[str, ...], only_marked: bool
) -> list[tuple[str, Callable[..., Any], dict[str, Any], tuple[Any, ...]]]:
    """The public methods of the objects the file keeps in variables, each as a function of the
    file that calls it: `counter.increment` becomes `def increment(): counter.increment()`."""
    made = []
    for target, present, value in _held_objects(module, state_names):
        seen: set[str] = set()
        # @action on a class marks the methods the user wrote, and not those of a library's class
        # it is built on.
        marked = [base for base in type(value).__mro__ if _tags(base).get("action")]
        for base in type(value).__mro__:
            if base is object or base.__module__ == "builtins":
                continue
            for name, method in vars(base).items():
                if name.startswith("_") or name in seen:
                    continue
                seen.add(name)
                # A class method or a static method is called through the object as any other is.
                function = method.__func__ if isinstance(method, (classmethod, staticmethod)) else method
                tags = {**getattr(function, TAGS, {}), **getattr(method, TAGS, {})}
                if not inspect.isfunction(function) or tags.get("ignore"):
                    continue
                if any(key in tags for key in _RULE_TAGS):
                    continue  # a rule about the object, not something it does
                if only_marked and not tags.get("action") and not (marked and _is_own_class(module, base)):
                    continue
                skipped = 0 if isinstance(method, staticmethod) else 1
                step = _caller(module, f"{target}.{name}", function, skipped, present)
                made.append((f"{target}.{name}", step, tags, (function, method, *marked)))
    return made


def _classes_of(module: types.ModuleType) -> Iterator[type]:
    """The classes the file defines, and the classes inside them."""
    seen: set[int] = set()

    def walk(kind: type) -> Iterator[type]:
        if id(kind) in seen:
            return
        seen.add(id(kind))
        yield kind
        for item in list(vars(kind).values()):
            if isinstance(item, type) and item.__module__ == module.__name__:
                yield from walk(item)

    for value in list(vars(module).values()):
        if isinstance(value, type) and value.__module__ == module.__name__:
            yield from walk(value)


def _reader(module: types.ModuleType, target: str, present: str | None, taken: list[str]) -> Callable[..., Any]:
    """A function of the file that gives what `target(...)` returns: a rule written as a method,
    asked of the object the file keeps. An object that has left its list breaks no rule."""
    label = "".join(letter if letter.isalnum() else "_" for letter in target).strip("_")
    call = f"{target}({', '.join(taken)})"
    text = f"def {label}({', '.join(taken)}):\n    return {call}{f' if {present} else True' if present else ''}\n"
    place = f"<pyv rule {module.__name__}.{label}>"
    linecache.cache[place] = (len(text), None, text.splitlines(keepends=True), place)
    scope: dict[str, Any] = {}
    exec(compile(text, place, "exec"), module.__dict__, scope)
    made: Callable[..., Any] = scope[label]
    made.__module__ = module.__name__
    return made


def _class_rules(
    module: types.ModuleType, state_names: tuple[str, ...]
) -> Iterator[tuple[str, Callable[..., Any], dict[str, Any], tuple[Any, ...]]]:
    """The functions written inside a class that carry a rule's mark, each as a function to call
    with the name a result gives it. A static method, a class method and a function that takes
    no `self` are rules as they stand (`Rules.small`). A method is a rule about each object of
    its class that the file keeps (`counter.small`)."""
    held = list(_held_objects(module, state_names))
    for kind in _classes_of(module):
        for attr, item in list(vars(kind).items()):
            function = item.__func__ if isinstance(item, (staticmethod, classmethod)) else item
            if not inspect.isfunction(function):
                continue
            tags = {**_tags(function), **_tags(item)}
            if not any(key in tags for key in _RULE_TAGS):
                continue
            label = f"{kind.__qualname__}.{attr}"
            taken = list(inspect.signature(function).parameters)
            sources = (function, item)
            if isinstance(item, classmethod):
                yield label, getattr(kind, attr), tags, sources
            elif isinstance(item, staticmethod) or not taken or taken[0] != "self":
                yield label, function, tags, sources
            else:
                places = [
                    (target, present)
                    for target, present, value in held
                    if isinstance(value, kind) and getattr(type(value), attr, None) is function
                ]
                if not places:
                    raise PyvPythonError(
                        f"{label} is marked {mark_names(tags)}, but no variable of the file holds a "
                        f"{kind.__name__} when it is loaded, so there is no object to ask it of. Keep one in a "
                        "module-level variable, or make the rule a @staticmethod or a function of the file"
                    )
                for target, present in places:
                    own = dict(tags)
                    follows = tags.get("target")
                    if inspect.isfunction(follows) and any(other is follows for other in vars(kind).values()):
                        own["target"] = _reader(module, f"{target}.{follows.__name__}", present, [])
                    yield f"{target}.{attr}", _reader(module, f"{target}.{attr}", present, taken[1:]), own, sources


def _caller(
    module: types.ModuleType, target: str, function: Any, skipped: int = 0, present: str | None = None, bound: frozenset[str] = frozenset()
) -> Callable[..., Any]:
    """A function of the file that makes one call: `target(...)`, with the parameters `function`
    takes after the first `skipped` and but for those in `bound`. With `present`, the call is
    made only while that holds: an object that has left its list has no step to take."""
    parameters = [item for item in list(inspect.signature(function).parameters.values())[skipped:] if item.name not in bound]
    taken: list[str] = []
    given: list[str] = []
    starred: dict[Any, str] = {inspect.Parameter.VAR_POSITIONAL: "*", inspect.Parameter.VAR_KEYWORD: "**"}
    for item in parameters:
        if item.kind is item.KEYWORD_ONLY and not any(part == "*" or part.startswith("*") for part in taken):
            taken.append("*")
        stars = starred.get(item.kind, "")
        taken.append(stars + item.name)
        given.append(f"{item.name}={item.name}" if item.kind is item.KEYWORD_ONLY else stars + item.name)
    if any(item.kind is item.POSITIONAL_ONLY for item in parameters):
        last = max(index for index, item in enumerate(parameters) if item.kind is item.POSITIONAL_ONLY)
        taken.insert(last + 1, "/")
    is_async = inspect.iscoroutinefunction(function)
    label = "".join(letter if letter.isalnum() else "_" for letter in target).strip("_")
    call = f"{'await ' if is_async else ''}{target}({', '.join(given)})"
    body = f"    if {present}:\n        {call}\n" if present else f"    {call}\n"
    text = f"{'async ' if is_async else ''}def {label}({', '.join(taken)}):\n{body}"
    place = f"<pyv step {module.__name__}.{label}>"
    linecache.cache[place] = (len(text), None, text.splitlines(keepends=True), place)
    scope: dict[str, Any] = {}
    exec(compile(text, place, "exec"), module.__dict__, scope)
    step = scope[label]
    step.__module__ = module.__name__
    step.__defaults__ = tuple(
        item.default
        for item in parameters
        if item.kind in (item.POSITIONAL_OR_KEYWORD, item.POSITIONAL_ONLY) and item.default is not item.empty
    ) or None
    step.__kwdefaults__ = {
        item.name: item.default for item in parameters if item.kind is item.KEYWORD_ONLY and item.default is not item.empty
    } or None
    hints = _parameter_hints(target, function)
    made: Callable[..., Any] = step
    made.__annotations__ = {item.name: hints[item.name] for item in parameters if item.name in hints}
    return made


_STEP_TAGS = ("action", "fair", "may_raise", "max_calls", "values")
# The marks that make a function a rule, or part of how the search is run, and not a step.
_RULE_TAGS = ("invariant", "step", "temporal", "constraint", "action_constraint", "view", "refines")


def _tags(item: Any) -> dict[str, Any]:
    """The marks on a function, or on the staticmethod or classmethod round one."""
    try:
        tags = vars(item).get(TAGS) if hasattr(item, "__dict__") else getattr(item, TAGS, None)
    except Exception:
        return {}
    return tags if isinstance(tags, dict) else {}


def _marks_of(value: Any) -> dict[str, Any]:
    """The marks a module-level name's value carries, wherever among its wrappers they were put."""
    inner = value.__func__ if isinstance(value, (staticmethod, classmethod)) else None
    return {**_tags(inner), **_tags(value)} if inner is not None else _tags(value)


def _reads(code: types.CodeType) -> set[str]:
    """The names of the file's that a function reads, in itself or in one written inside it."""
    found = {item.argval for item in dis.get_instructions(code) if item.opname == "LOAD_GLOBAL"}
    return found.union(*(_reads(part) for part in code.co_consts if isinstance(part, types.CodeType)))


def _helper_notes(actions: list[Action], functions: dict[str, Any]) -> list[str]:
    """What to say of a function that is an action only since its name has no `_`, and that other steps
    of the file call too: a helper, more often than not. `functions` is the file's own that are no rules."""
    reads = {name: _reads(inspect.unwrap(function).__code__) for name, function in functions.items()}
    notes = []
    for action in actions:
        name = action.name
        users = [user for user, names in reads.items() if name in names and user != name]
        if users and name in functions and not _marks_of(functions[name]):
            notes.append(
                f"{name} is an action, called at any moment, and {' and '.join(users[:2])} "
                f"use{'s' if len(users) == 1 else ''} it as well. If it is only a helper, name it _{name} or mark it "
                "@assume.uncalled; if not, mark it @action"
            )
    return notes


def _top_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements that run when the file does: not those inside a function or a class."""
    for statement in body:
        yield statement
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for part in ("body", "orelse", "finalbody"):
            yield from _top_level(getattr(statement, part, []) or [])
        for handler in getattr(statement, "handlers", []):
            yield from _top_level(handler.body)
        for case in getattr(statement, "cases", []):
            yield from _top_level(case.body)


def _refuse_lazy(name: str, function: Any, tags: dict[str, Any]) -> None:
    """A rule has to give its answer when it is called. An `async def` gives a coroutine and a
    function with `yield` gives a generator: both count as true whatever the rule says."""
    inner = _underlying(function) or function
    mark = mark_names({key: item for key, item in tags.items() if key in _RULE_TAGS}) or "a rule"
    if inspect.iscoroutinefunction(inner) or inspect.iscoroutinefunction(function):
        raise PyvPythonError(
            f"{name} is marked {mark} and is an `async def`, so calling it gives a coroutine, which is "
            "never True or False. Write it with a plain `def`; pyv.peek(...) reads an async stand-in inside one"
        )
    if inspect.isgeneratorfunction(inner) or inspect.isasyncgenfunction(inner):
        raise PyvPythonError(
            f"{name} is marked {mark} and has a `yield` in it, so calling it gives a generator, which is "
            "never True or False. Return the answer, as in `return all(...)`"
        )


def _code_of(item: Any) -> Any:
    inner = item.__func__ if isinstance(item, (staticmethod, classmethod)) else item
    inner = getattr(inner, "__func__", inner)
    try:
        inner = inspect.unwrap(inner)
    except Exception:
        pass
    return getattr(inner, "__code__", None)


def _refuse_unused_marks(
    model: "Model",
    marked: list[Any],
    used: set[int],
    exported: Any,
    decorators: set[str],
) -> None:
    """Stops at a mark that changes nothing. A mark says what a function means to pyv, so one
    that pyv would pass over is a rule nobody checks or a step nobody takes."""
    module, path = model.module, str(model.path)
    named = {id(value): name for name, value in vars(module).items()}
    candidates = [*marked, *(value for value in list(vars(module).values()) if _underlying(value) is not None)]
    for item in candidates:
        tags = _marks_of(item)
        own = [found for found in (_tags(item), _tags(getattr(item, "__func__", None))) if found]
        if not own or any(id(found) in used for found in own) or set(tags) <= {"ignore"}:
            continue
        if isinstance(item, type):
            if item.__module__ == module.__name__:
                raise PyvPythonError(_why_unused_class(model, item))
            continue
        code = _code_of(item)
        if code is None or (code.co_filename != path and id(item) not in named):
            continue  # a mark in another file, on something this file doesn't use by name
        raise PyvPythonError(_why_unused(model, item, tags, code, named.get(id(item)), exported, decorators))


def _why_unused_class(model: "Model", kind: type) -> str:
    head = f"The class {kind.__qualname__} is marked @action, but pyv would not use the mark: "
    if any(isinstance(value, kind) for _, _, value in _held_objects(model.module, model.state_names)):
        return head + "it has no public method that can be a step"
    return head + (
        f"no variable of the file holds a {kind.__qualname__} when it is loaded, so its methods are not steps. "
        "Keep one in a module-level variable"
    )


def _why_unused(model: "Model", item: Any, tags: dict[str, Any], code: Any, bound: str | None, exported: Any, decorators: set[str]) -> str:
    module, path = model.module, str(model.path)
    qualified = getattr(item, "__qualname__", None) or getattr(getattr(item, "__func__", None), "__qualname__", None) or code.co_name
    short = qualified.rpartition(".")[2]
    marks = mark_names(tags) or "a pyv mark"
    shown = bound or qualified.replace(".<locals>", "")
    head = f"{shown} (line {code.co_firstlineno}) is marked {marks}, but pyv would not use the mark: "
    if code.co_filename != path:
        return head + (
            f"it comes from {Path(code.co_filename).name}, and a function of another file is read only when "
            "this file's __all__ lists it"
        )
    if short == "<lambda>" and bound is None:
        return head + "the lambda is given no name at the top of the file. Write it as a function with `def`"
    if "<locals>" in qualified and bound is None:
        outer = qualified.split(".<locals>")[0]
        return head + (
            f"it is written inside the function {outer}, and pyv reads marks only on the functions at the "
            "top of the file and on methods. Move it out"
        )
    if "." in qualified and "<locals>" not in qualified and bound is None:
        owner = qualified.rpartition(".")[0]
        kind = next((kind for kind in _classes_of(module) if kind.__qualname__ == owner), None)
        if kind is None or not any(isinstance(value, kind) for _, _, value in _held_objects(module, model.state_names)):
            return head + (
                f"no variable of the file holds a {owner} when it is loaded, so its methods are not steps. "
                "Keep one in a module-level variable"
            )
        return head + (
            f"{short} is not a step. A method is a step when it is marked @action, or when the file has no "
            "function that is a step: mark it, or its class, @action as well"
        )
    name = bound or short
    now = vars(module).get(name)
    if name in decorators:
        return head + f"the file uses {name} as a decorator, and a decorator is never a step or a rule"
    if now is not item:
        other = _code_of(now)
        if other is not None and other is not code and other.co_filename == path and other.co_name == name:
            return head + f"line {other.co_firstlineno} defines {name} again, so this one is never used"
        if callable(now):
            hides = getattr(now, "__name__", type(now).__name__)
            return head + (
                f"a decorator written above the mark wraps the function in {hides}, which hides the mark. Put "
                "@functools.wraps(function) on the wrapper inside the decorator, or write pyv's mark on top"
            )
        return head + f"nothing called {name} is a function once the file has run"
    if exported is not None and name not in exported:
        return head + "__all__ doesn't list it, and a file with __all__ exports only the names in it. Add it to __all__"
    if name.startswith("_"):
        return head + (
            "its name starts with an underscore, which makes it a helper that pyv never calls. Rename it, "
            "or take the mark off"
        )
    return head + "nothing in the file makes it a step or a rule"


def _why_not_a_step(module: types.ModuleType, name: str, value: Any) -> str | None:
    """Why a public name that can be called is not a step, for the note that says so. None for
    what nobody would take for one: a class, a type, a module."""
    if isinstance(value, (type, types.ModuleType, types.GenericAlias, types.UnionType, Symmetry)):
        return None
    if typing.get_origin(value) is not None or type(value).__module__ in ("typing", "typing_extensions"):
        return None
    if isinstance(value, classmethod):
        return "a classmethod outside a class can't be called"
    if not callable(value):
        return None
    wrap = f"write `def {name}(...)` with typed parameters that makes the call"
    owner = getattr(value, "__self__", None)
    if isinstance(value, (types.MethodType, types.BuiltinMethodType)) and owner is not None and not isinstance(owner, types.ModuleType):
        return (
            f"it is a method of one {type(owner).__name__}, and each state is given its own copy of that "
            f"object: {wrap}"
        )
    if isinstance(value, functools.partial):
        return f"it is a partial of something that isn't a function of yours: {wrap}"
    if inspect.isfunction(value):
        if is_users_file(value.__code__.co_filename):
            return f"it is a function of {Path(value.__code__.co_filename).name}: list it in __all__ to make it a step"
        return f"it is a function of {value.__module__}: {wrap}"
    if inspect.isbuiltin(value) or type(value).__module__ in ("builtins", "operator", "functools", "_functools", "_operator"):
        return f"pyv can't tell which values to hand it: {wrap}"
    if _is_own_object(module, value):
        return f"it holds a {type(value).__name__}, a class of another file: {wrap}"
    return f"it holds a {type(value).__name__}, which pyv doesn't know how to call: {wrap}"


def _partial_step(module: types.ModuleType, name: str, value: Any) -> tuple[Callable[..., Any], dict[str, Any]] | None:
    """A step for a public name the file gives a `functools.partial` of a function: the call
    `name(...)` with the parameters still to be given. None when it is a partial of anything else."""
    function, given = value, 0
    keywords: set[str] = set()
    while isinstance(function, functools.partial):
        given, keywords = given + len(function.args), keywords | set(function.keywords)
        function = function.func
    if isinstance(function, types.MethodType):
        function, given = function.__func__, given + 1
    if not inspect.isfunction(function) or not is_users_file(function.__code__.co_filename):
        return None
    inner = inspect.unwrap(function)
    if inspect.isgeneratorfunction(inner) or inspect.isasyncgenfunction(inner):
        return function, {}  # refused as a generator, in the words used for any other
    names = [item.name for item in inspect.signature(function).parameters.values() if item.kind is not item.VAR_POSITIONAL]
    bound = frozenset(names[:given]) | frozenset(keywords)
    tags = {key: item for key, item in getattr(function, TAGS, {}).items() if key in _STEP_TAGS}
    if "values" in tags:
        tags["values"] = {key: item for key, item in tags["values"].items() if key not in bound}
    return _caller(module, name, function, bound=bound), tags


def _call_step(module: types.ModuleType, name: str, value: Any) -> tuple[Callable[..., Any], dict[str, Any]] | None:
    """A step for a public variable that holds an object to call, of a class the file defines:
    the call `name(...)`. None for anything else."""
    kind = type(value)
    method = getattr(kind, "__call__", None)
    if kind.__module__ != module.__name__ or not inspect.isfunction(method) or not _is_own_object(module, value):
        return None
    tags = {key: item for key, item in getattr(method, TAGS, {}).items() if key in (*_STEP_TAGS, "ignore")}
    return _caller(module, name, method, skipped=1), tags


# The user's own modules that loading models has brought in and that are still in `sys.modules`,
# and how many checks are under way: a model loaded during one is a design that the model being
# checked `@refines`, and may share its files.
_BROUGHT: dict[str, types.ModuleType] = {}
_busy = 0


def _own_file(module: Any) -> str | None:
    """The file of a module that is one of the user's."""
    file = vars(module).get("__file__") if isinstance(module, types.ModuleType) else None
    return file if isinstance(file, str) and is_project_file(file) else None


def _brought_since(before: dict[str, Any]) -> dict[str, types.ModuleType]:
    return {name: module for name, module in list(sys.modules.items()) if before.get(name) is not module and _own_file(module)}


@contextlib.contextmanager
def _own_imports(path: Path) -> Iterator[dict[str, types.ModuleType]]:
    """While a model's file runs, its imports find the files beside it as they are now: not what
    an earlier model left behind, nor a file of the same name in another folder. Gives the dict
    that holds, afterwards, the user's modules that the file brought in."""
    package = _package_of(path)
    roots = [*([package[0]] if package else []), path.parent]
    aside: dict[str, Any] = {}
    others: dict[str, bool] = {}

    def is_other(top: str) -> bool:
        file = _own_file(sys.modules.get(top))
        for root in roots:
            for found in (root / top / "__init__.py", root / f"{top}.py"):
                if found.is_file():
                    return file is not None and Path(file).resolve() != found.resolve()
        return False

    if not _busy:
        for name, module in _BROUGHT.items():
            if sys.modules.get(name) is module:
                del sys.modules[name]
        _BROUGHT.clear()
    for name, module in list(sys.modules.items()):
        top = name.partition(".")[0]
        if name == "__main__" or not _own_file(module):
            continue
        if top not in others:
            # A package that is stepped into is loaded afresh, as the file's own modules are.
            others[top] = is_other(top) or not _busy and not is_users_file(_own_file(module))
        if others[top]:
            aside[name] = module
    for name in aside:
        del sys.modules[name]
    importlib.invalidate_caches()
    before = dict(sys.modules)
    brought: dict[str, types.ModuleType] = {}
    try:
        yield brought
    finally:
        brought.update(_brought_since(before))
        _BROUGHT.update(brought)
        sys.modules.update(aside)


def load_model(path: str | Path, *, step_into: str | Iterable[str] | None = None) -> Model:
    """Reads a file, which runs it, and gives the model `check` and `render_graph` take.

    `step_into` names installed packages whose code is followed as the file's own is: its threads
    are stopped inside it, and what its modules keep is part of the state."""
    with guard.one_at_a_time, stepping(step_into):
        model = _load_steadily(path)
        model.step_into = _values.stepped
        return model


def _load_steadily(path: str | Path) -> Model:
    from .memory import caches
    from .running import threads
    from .search.explore import Loading

    try:
        # Held while the file runs, so that a lock it makes is one whose waits pyv can put off.
        from .memory import outside

        outside.hold_clocks()  # before the file runs: what it imports may take the clock as it loads
        with threads.held(), caches.held(), Loading(), _own_imports(Path(path).resolve()) as brought:
            model = _load_model(path)
        model.imports = brought
        return model
    except RecursionError:
        raise PyvUnsupportedError(
            f"pyv can't read {Path(path).name}: a value in its state is nested too deeply to follow"
        ) from None


def _unkept(module: types.ModuleType, name: str) -> str | None:
    """What a variable is that can't be part of the state, since its value can't be copied and
    compared: a lock or an open file, say. Such a value is put back as the same object."""
    value = getattr(module, name)
    if kept_apart(value):
        return KEPT_APART
    if type(value).__name__ in ("lock", "RLock", "_Lock", "_RLock"):
        return "lock"  # a lock of the file's own says nothing a state needs, and is left as it is

    def attempt(item: Any) -> None:
        freeze(item)
        duplicate(item)

    try:
        attempt(value)
        return None
    except RecursionError:
        raise
    except Exception as error:
        if "nested" in str(error):
            raise
        is_holder = isinstance(value, (list, tuple, dict, set, frozenset)) or type(value).__module__ == module.__name__
        if (is_holder and not callable(value)) or cant_rewind(error):
            raise explain(name, value, error, attempt) from None
        if "Lock" in type(value).__name__:
            return type(value).__name__.strip("_").lower()
        path, inner = innermost(name, value, error, attempt)
        kind = getattr(inner, "kind", None)
        return type(value).__name__ + (f" that holds a {kind.__name__} ({path})" if path != name and kind else "")


def _load_model(path: str | Path) -> Model:
    path = Path(path).resolve()
    if not path.is_file():
        raise PyvPythonError(f"pyv can't find {path}")
    try:
        # As Python reads it: UTF-8, or what a coding line at the top says.
        with tokenize.open(path) as file:
            source = file.read()
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        raise PyvPythonError(f"pyv can't read {_syntax_text(error)}") from None
    except (ValueError, OSError) as error:
        raise PyvPythonError(f"pyv can't read {path.name}: {error}") from None
    del _said[:]
    _following.clear()
    first_mark = len(MARKED)
    try:
        module = _load_module(path, source)
    finally:
        # Every function the file put a mark on as it ran, to see that each mark is used.
        marked = [item for item, _ in MARKED[first_mark:]]
        del MARKED[first_mark:]

    # A variable with a type but no value starts as every value of its type.
    open_names = {
        statement.target.id: get_domain(hint, f"the variable {statement.target.id}")
        for statement in tree.body
        if isinstance(statement, ast.AnnAssign)
        and statement.value is None
        and isinstance(statement.target, ast.Name)
        and not hasattr(module, statement.target.id)
        and not statement.target.id.isupper()
        for hint in [_hints(module).get(statement.target.id)]
        if hint is not None
    }
    for name, values in open_names.items():
        if not values:
            raise PyvPythonError(f"The type of {name} has no values to start from")
        setattr(module, name, values[0])
    rebound = rebound_in(tree)
    state_names = tuple(
        name
        for name in _assigned_names(tree, set(open_names))
        if hasattr(module, name) and (name in open_names or _is_state(name, getattr(module, name), rebound))
    )
    unkept = {name: reason for name in state_names for reason in [_unkept(module, name)] if reason}
    state_names = tuple(name for name in state_names if name not in unkept)
    track(module, state_names)
    initials = []
    for values in itertools.product(*open_names.values()):
        for name, value in zip(open_names, _handed(values, True)):
            setattr(module, name, value)
        initials.append(snapshot(module, state_names))
    initial = initials[0]
    restore(module, initial)
    freeze_state(initial, state_names)

    stem = path.name.removesuffix(".py")
    model_name = "".join(part.capitalize() for part in stem.replace("-", "_").split("_")) or "Model"
    model = Model(model_name, path, source, module, state_names, initial, initials)
    # The variables left out of the state with a note: a call that changes one stops the run.
    model.left_out = tuple(name for name, kind in unkept.items() if kind is not KEPT_APART)
    # And a constant that is itself such a thing, written in C: the rest of them are looked at as they are.
    model.left_out += tuple(
        name
        for name in _assigned_names(tree, set())
        if name.isupper() and name not in state_names and name not in unkept and is_closed(getattr(module, name, None))
    )
    for name, kind in unkept.items():
        if kind is KEPT_APART:
            continue  # a ContextVar or threading.local: what it holds is state, found where it is kept
        value = getattr(module, name)
        is_seen = "lock" in kind.lower() or is_readable(value)
        model.notes.append(
            f"{name} is a {kind}, which can't be copied and compared, so it isn't part of the state: "
            f"every call is handed the same one, and {'a call that changes it stops the run' if is_seen else 'what a call does to it is not undone'}"
        )
        if not is_seen:
            model.unseen.append(name)
    model.invariants.extend(_typed_rules(tree, module, state_names))

    exported = getattr(module, "__all__", None)
    # The names the file gives a function with `def`, whatever a decorator has made of it since.
    defined = {node.name for node in _top_level(tree.body) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def is_own(name: str, value: Any) -> bool:
        """Whether a name holds a function of this file: a plain one, or one under
        `functools.cache`, `lru_cache` or `staticmethod`, which is called the same way."""
        inner = _underlying(value)
        if inner is None:
            return False
        return getattr(value, "__module__", inner.__module__) == module.__name__ or (
            name in defined and not inspect.isbuiltin(value)
        )

    for name, value in vars(module).items():
        if inspect.isfunction(value) and value.__code__.co_filename.startswith(str(_HERE)) and value.__qualname__.endswith("<locals>.decorate"):
            # `@leads_to` with no target hands back the decorator, and the function is gone.
            raise PyvPythonError(
                f"{name}: a mark that takes something in brackets was written without it. Write it as "
                "@leads_to(target), @may_raise(ValueError), @refines(\"design.py\") or @assume.max_calls(2)"
            )
    functions = [(name, value) for name, value in vars(module).items() if is_own(name, value)]
    # A function of another file of the user's is a step only when __all__ lists it.
    imported = [
        (name, value)
        for name, value in vars(module).items()
        if inspect.isfunction(value)
        and not is_own(name, value)
        and not name.startswith("_")
        and is_users_file(value.__code__.co_filename)
    ]
    functions += [(name, value) for name, value in imported if exported is not None and name in exported]
    targets = {id(_marks_of(function)["target"]) for _, function in functions if "target" in _marks_of(function)}

    # A function the file uses as a decorator takes a function, so it is no step.
    decorators = {
        used.id
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        for item in node.decorator_list
        for used in [item.func if isinstance(item, ast.Call) else item]
        if isinstance(used, ast.Name)
    }

    # The marks that were put to use, by the dict that holds them: a wrapper made with
    # functools.wraps shares its function's.
    used: set[int] = set()
    # The names that were read as a step, a rule or a helper.
    handled: set[str] = set()

    def use(*items: Any) -> None:
        for item in items:
            for found in (_tags(item), _tags(getattr(item, "__func__", None))):
                if found:
                    used.add(id(found))

    def add_rule(name: str, function: Callable[..., Any], tags: dict[str, Any]) -> bool:
        """Files a function under the rule its mark makes it. False when it carries no such mark."""
        kinds = [key for key in _RULE_TAGS if tags.get(key)]
        if not kinds:
            return False
        if len(kinds) > 1 or any(key in tags for key in _STEP_TAGS):
            raise PyvPythonError(
                f"{name} is marked {mark_names(tags)}. A function is one thing to pyv: a rule of one kind, "
                "or a step. Write a function for each"
            )
        _refuse_lazy(name, function, tags)
        takes = len(inspect.signature(function).parameters)
        if tags.get("step"):
            if takes != 1:
                raise PyvPythonError(f"{name}: an @always function takes the state before the step")
            model.step_properties.append(Predicate(name, function))
        elif tags.get("action_constraint"):
            if takes > 1:
                raise PyvPythonError(f"{name}: an @assume.steps function takes the state before, or nothing")
            model.action_constraints.append(Predicate(name, function))
        elif tags.get("view") or tags.get("refines"):
            if takes != 0:
                raise PyvPythonError(f"{name}: an @assume.view or @refines function can't take parameters")
            if tags.get("view"):
                if model.view is not None:
                    raise PyvPythonError(f"{path.name} has two @assume.view functions; a model has one")
                model.view = function
            else:
                model.refinements.append(Mapping(name, function, (path.parent / tags["refines"]).resolve()))
        elif "temporal" in tags or tags.get("constraint"):
            if takes != 0:
                raise PyvPythonError(f"{name}: a property or an @assume.within function can't take parameters")
            if tags.get("constraint"):
                model.constraints.append(Predicate(name, function))
            else:
                if tags.get("target") is not None:
                    _refuse_lazy(f"{getattr(tags['target'], '__name__', 'the target')}, which {name} leads to,", tags["target"], tags)
                model.temporal.append(Temporal(name, tags["temporal"], function, tags.get("target")))
        else:
            if takes != 0:
                raise PyvPythonError(f"{name}: an @invariant function can't take parameters")
            model.invariants.append(Predicate(name, function))
        return True

    for name, function in functions:
        is_exported = name in exported if exported is not None else not name.startswith("_")
        tags = _marks_of(function)
        handled.add(name)
        # A function that another leads to is read where it is named, unless it has a mark of its own.
        if not is_exported or name in decorators or (id(function) in targets and not tags):
            continue
        use(function)
        if tags.get("ignore"):
            if len(tags) > 1:
                raise PyvPythonError(f"{name}: an @assume.uncalled function can't carry another mark")
            model.uncalled.append(name)
            continue
        if add_rule(name, function, tags):
            continue
        if id(function) in targets:
            continue
        hints = _parameter_hints(name, function)
        for hint in hints.values():
            _symmetric(hint, model.symmetric)
        model.actions.append(_as_action(name, function, hints, tags))

    # A public name for a function with some of its arguments filled in (functools.partial), or
    # for an object of one of the file's classes that can be called, is a step as a function is.
    for name, value in list(vars(module).items()):
        is_exported = name in exported if exported is not None else not name.startswith("_")
        if not is_exported or name in decorators or name.isupper() or name in handled or isinstance(value, type):
            continue
        if inspect.isfunction(value):
            continue
        if isinstance(value, functools.partial):
            found = _partial_step(module, name, value)
            inner: Any = value
            while isinstance(inner, functools.partial):
                inner = inner.func
            sources: tuple[Any, ...] = (getattr(inner, "__func__", inner),)
        else:
            found = _call_step(module, name, value) if name in state_names else None
            sources = (getattr(type(value), "__call__", None),)
        if found is None:
            continue
        step, tags = found
        handled.add(name)
        use(*sources)
        if tags.get("ignore"):
            model.uncalled.append(name)
            continue
        hints = dict(step.__annotations__)
        for hint in hints.values():
            _symmetric(hint, model.symmetric)
        model.actions.append(_as_action(name, step, hints, tags))

    # A rule may be written inside a class: about the class, or about each object of it the file keeps.
    for name, function, tags, sources in _class_rules(module, state_names):
        use(*sources)
        add_rule(name, function, tags)

    # A method is a step when it or its class is marked @action, and when the file has no other steps: then
    # the public methods of its objects are what the program can do.
    for name, step, tags, sources in _method_steps(module, state_names, only_marked=True):
        use(*sources)
        for hint in step.__annotations__.values():
            _symmetric(hint, model.symmetric)
        model.actions.append(_as_action(name, step, dict(step.__annotations__), tags))
    if not model.actions:
        for name, step, tags, sources in _method_steps(module, state_names, only_marked=False):
            use(*sources)
            for hint in step.__annotations__.values():
                _symmetric(hint, model.symmetric)
            model.actions.append(_as_action(name, step, dict(step.__annotations__), tags))
        if model.actions:
            model.notes.append(
                f"{path.name} has no function that is a step, so the public methods of its objects are "
                f"the steps: {', '.join(action.name for action in model.actions)}"
            )

    if exported is None:
        plain = {name: function for name, function in functions if inspect.isfunction(function) and not set(_RULE_TAGS) & set(_marks_of(function))}
        model.notes.extend(_helper_notes(model.actions, plain))
    _refuse_unused_marks(model, marked, used, exported, decorators)

    # What the file gives a public name and can be called, and yet is no step, is said: it may
    # have been meant as one.
    passed = []
    for name in dict.fromkeys([*_assigned_names(tree), *defined]):
        is_exported = name in exported if exported is not None else not name.startswith("_")
        if not is_exported or name in handled or name in decorators or name.isupper() or not hasattr(module, name):
            continue
        why = _why_not_a_step(module, name, getattr(module, name))
        if why is not None:
            passed.append(f"{name} ({why})")
    if passed:
        model.notes.append(f"Not taken as {'a step' if len(passed) == 1 else 'steps'}, though the file can call {'it' if len(passed) == 1 else 'them'}: {'; '.join(passed)}")
    model.notes.extend(text for text in _said if text not in model.notes)

    for value in [*vars(module).values(), *_hints(module).values()]:
        _symmetric(value, model.symmetric)
    if model.temporal and (model.view is not None or model.symmetric):
        # Merging states can hide or invent a loop, which is what rules about the future look for.
        model.notes.append(
            "@assume.view and assume.symmetric are not used here, because this file has rules about the future."
        )
        model.view, model.symmetric = None, []
    if not model.actions:
        hint = ""
        if imported:
            names = ", ".join(name for name, _ in imported)
            hint = (
                f". {names} {'is' if len(imported) == 1 else 'are'} imported from another file, and an "
                "imported function is a step only when the file lists it in __all__"
            )
        raise PyvPythonError(
            f"{path.name} has no actions: define a public function that changes a module-level variable, "
            f"or keep an object with public methods in one{hint}"
        )
    return model
