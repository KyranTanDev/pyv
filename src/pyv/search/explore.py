"""Explores every reachable state of a model and checks its rules."""

import collections
import contextlib
import gc
import inspect
import io
import itertools
import math
import os
import pickle
import random
import select
import signal
import struct
import sys
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from ..errors import PyvError, PyvIncompleteError, PyvPythonError, PyvUnsupportedError
from ..memory import outside, values
from ..memory.state import (
    CLOCK,
    ConstantChanged,
    Mortal,
    Snapshot,
    State,
    arrange,
    carry,
    chance,
    duplicate,
    environments_of,
    freeze,
    freeze_live,
    freeze_state,
    held_by_a_function,
    let_go,
    moment,
    restore,
    snapshot,
    tracker_of,
)
from ..model import Mapping, Model, Predicate, format_state, load_model, resolve_hints
from ..running import guard
from .differences import _NO_ITEM, _differences, _hidden
from .liveness import _check_liveness, _Failed, _Graph
from .outcomes import _CHANGED, Throws, _is_sampled, truth
from .places import raised_at
from .progress import Progress
from .results import CheckResult, TraceStep, Violation
from .seeds import one_order
from .symmetry import Places, string_groups

# The most ways of swapping symmetric values around that are tried for each state.
_SWAP_LIMIT = 5040


_DICE = ("random", "getrandbits", "seed", "setstate")


class Steady:
    """Makes the clock and chance give the same answers while a check runs, so a step that reads
    either one does the same thing each time it is made from the same state.

    Chance is a row of fixed numbers. A call that draws any moves the run on to the next lot,
    and where the run is in them is part of the state (`state.chance`): two calls in a row are
    given different numbers, and a call made again from the same state is given the same ones."""

    # Kept by the clock of a run with tasks (`_Clock`), which this one is turned into for it.
    moment: float
    is_read: bool
    is_asked: bool
    # Whether a wait with a time limit that runs out moves this clock on (`threads._pass`).
    is_waited_on = True

    def __init__(self) -> None:
        # Whether anything read the clock since the call began, or since a wait last moved it.
        self.is_asked = False
        # Whether the call itself said that time passes (`advance`), so that the state goes on from then.
        self.is_advanced = False
        self.now = 0.0
        self.chance = random.Random(0)
        # Putting a kept state back is a third of the work of seeding again.
        self.starts = {0: (random.Random(0).getstate(), self.chance.getstate())}
        self.seated: int | None = None
        self.dice_seated: Any = None
        self.real: dict[str, Any] = {}
        self.hooked: list[str] = []

    def __enter__(self) -> "Steady":
        # The clocks read `self.now` for as long as this is the check that holds them still.
        outside.hold_clocks()
        self.outer, outside.steady = outside.steady, self
        self.saved = [(os, "urandom", os.urandom), (random, "_urandom", random._urandom)]  # type: ignore[attr-defined]
        self.dice = random.getstate()
        mark, deal = chance, self.chance.randbytes

        def urandom(size: int) -> bytes:
            mark.drawn = mark.dirty = True
            return deal(size)

        os.urandom = random._urandom = urandom  # type: ignore[attr-defined]
        # `random.random()` and the rest draw from one hidden generator. Each way in is stood in
        # for by one that notes the draw, on the module and on the generator, whose own methods
        # (`randint`, `choice`, `shuffle`) look these up each time they are called.
        dice = random._inst
        self.real = {name: getattr(dice, name) for name in (*_DICE, "getstate")}
        self.hooked = []
        for name in _DICE:

            def noted(*arguments: Any, _real: Any = self.real[name], **keywords: Any) -> Any:
                mark.drawn = mark.dirty = True
                return _real(*arguments, **keywords)

            if name not in vars(dice):
                setattr(dice, name, noted)
                self.hooked.append(name)
            held = getattr(random, name, None)
            if getattr(held, "__self__", None) is dice:
                self.saved.append((random, name, held))
                setattr(random, name, noted)
        self.before = (mark.base, mark.drawn, mark.dirty, mark.probe)
        self.begun, moment.base = moment.base, 0.0
        mark.base, mark.drawn, mark.dirty, mark.probe = 0, False, True, self.probe
        self.seated = None
        return self

    def probe(self) -> bool:
        """Whether any numbers were drawn since they were last set, found the slow way."""
        return bool(self.real["getstate"]() != self.dice_seated)

    def seat(self, position: int) -> None:
        found = self.starts.get(position)
        if found is None:
            if len(self.starts) > 256:
                self.starts = {0: self.starts[0]}
            start = random.Random(position).getstate()
            found = self.starts[position] = (start, start)
        (self.real.get("setstate") or random.setstate)(found[0])
        self.chance.setstate(found[1])
        self.seated, self.dice_seated = position, found[0]

    def reset(self) -> None:
        """Before a call: gives chance the numbers that belong to where the run is."""
        self.is_asked = self.is_advanced = False
        mark = chance
        if mark.drawn:
            mark.base += 1
            mark.drawn = False
        if mark.dirty or mark.slow or self.seated != mark.base:
            self.seat(mark.base)
            mark.dirty = False

    def __exit__(self, *error: Any) -> None:
        outside.steady = self.outer
        for owner, name, value in self.saved:
            setattr(owner, name, value)
        for name in self.hooked:
            vars(random._inst).pop(name, None)
        random.setstate(self.dice)
        chance.base, chance.drawn, chance.dirty, chance.probe = self.before
        moment.base = self.begun


def _is_close(one: Any, other: Any) -> bool:
    """Whether two frozen values are the same but for how sums of times were rounded."""
    if type(one) is tuple and type(other) is tuple:
        if len(one) == 2 and one[0] == "float" and other[0] == "float" and type(one[1]) is type(other[1]) is float:
            return bool(abs(one[1] - other[1]) < 1e-6)
        return len(one) == len(other) and all(map(_is_close, one, other))
    return bool(one == other)


class Loading(Steady):
    """The clock and chance while a model's file runs. The clock already gives the moment that
    the check will give, so a time kept at the top of the file is not later than the ones read
    in a call. The random numbers are the same ones on every load."""

    is_waited_on = False

    def __init__(self) -> None:
        self.reads = 0
        super().__init__()

    @property
    def now(self) -> float:
        self.reads += 1
        if self.reads > 1_000_000:
            raise PyvUnsupportedError(
                "pyv can't load this file: it waits for time to pass while it is being loaded, and the clock "
                "stands still. Do the waiting in a function"
            )
        return 0.0

    @now.setter
    def now(self, value: float) -> None:
        pass

    def __enter__(self) -> "Loading":
        super().__enter__()
        self.seat(1 << 62)  # none of the numbers a call will be dealt
        return self


def _swaps(groups: list[tuple[Any, ...]]) -> list[dict[Any, Any]]:
    """Every way of swapping the values inside each symmetric group, as frozen values."""
    if math.prod(math.factorial(len(group)) for group in groups) > _SWAP_LIMIT:
        raise PyvPythonError("The symmetric types have too many values to try every way of swapping them")
    swaps = []
    for orders in itertools.product(*(itertools.permutations(group) for group in groups)):
        swap = {}
        for group, order in zip(groups, orders):
            swap.update({freeze(old): freeze(new) for old, new in zip(group, order)})
        swaps.append(swap)
    return swaps


class _Changed(Exception):
    """A state wasn't the same once it was handed to another process, so nothing found from it
    counts."""


class _Unsymmetric(Exception):
    """A state holds a value of a symmetric type in a place whose type doesn't say so, so
    swapping the type's values round could merge states that differ. Carries the place."""


class _Refinement:
    """Checks each step against a simpler model: the step must be one that model can take."""

    def __init__(self, mapping: Mapping) -> None:
        self.mapping = mapping
        self.abstract = load_model(mapping.path)
        self.names = self.abstract.state_names
        design, about = self.abstract, f"pyv can't check a model against {mapping.path.name} yet: "
        if environments_of(design.module) or any(action.is_async for action in design.actions):
            raise PyvUnsupportedError(f"{about}it has async actions or stand-ins")
        if any(action.max_calls is not None for action in design.actions):
            raise PyvUnsupportedError(
                f"{about}it limits an action with @assume.max_calls, and how often an action has run is not "
                "in the variables that are compared. Count the calls in a variable of the design"
            )
        self.takes_before = {rule.name: bool(inspect.signature(rule.function).parameters) for rule in design.action_constraints}
        self.following: dict[tuple[Any, ...], set[tuple[Any, ...]]] = {}

    def limits(self) -> str:
        names = [rule.name for rule in (*self.abstract.constraints, *self.abstract.action_constraints)]
        return f" (what its {' and '.join(names)} leaves out, its own check never looks at)" if names else ""

    def read(self) -> State:
        """The simpler model's variables, worked out from the state the module is in."""
        value = guard.call(self.mapping.function)
        if not isinstance(value, dict) or set(value) != set(self.names):
            raise PyvPythonError(
                f"{self.mapping.name} must return a dict with the variables of "
                f"{self.mapping.path.name}: {', '.join(self.names)}"
            )
        copied: dict[str, Any] = duplicate({name: value[name] for name in self.names})
        return copied

    def starts(self, state: State) -> bool:
        key = freeze_state(state, self.names)
        return any(key == freeze_state(dict(start), self.names) for start in self.abstract.initials)

    def covers(self, before: State | None = None) -> bool:
        """Whether the design's own check looks at the state its module is in, and at the step to it
        from `before`: what its `assume.within` and `assume.steps` leave out, nobody has checked."""
        design = self.abstract
        return all(truth(rule.name, guard.call(rule.function)) for rule in design.constraints) and (
            before is None
            or all(
                truth(rule.name, guard.call(rule.function, [SimpleNamespace(**duplicate(dict(before)))] if self.takes_before[rule.name] else []))
                for rule in design.action_constraints
            )
        )

    def allows(self, before: State, after: State) -> bool:
        key = freeze_state(before, self.names)
        if key not in self.following:
            module, reached = self.abstract.module, set()
            for action in self.abstract.actions:
                for _, arguments in action.calls():
                    restore(module, before)
                    try:
                        action.run(arguments)
                    except Exception:
                        continue
                    led_to = snapshot(module, self.names)
                    if self.covers(before):
                        reached.add(freeze_state(dict(led_to), self.names))
            self.following[key] = reached
        return freeze_state(after, self.names) in self.following[key]


# How many of the states are gone through to say what made a search too long.
_LOOKED_AT = 10_000


def growth(states: list[State], other: str) -> str:
    """What makes a search that was stopped so long: for the variables that matter most, how
    many states there would be without each. `other` is what else tells two states apart."""
    looked = states[:_LOOKED_AT]
    columns: dict[str, list[int]] = {}
    labels = dict.fromkeys(name for state in looked for name in (*state, *getattr(state, "hidden", ())))
    for label in labels:
        known: dict[Any, int] = {}
        column = []
        for state in looked:
            value = state[label] if label in state else getattr(state, "hidden", {}).get(label, outside.MISSING)
            try:
                frozen = values.freeze(value)
            except PyvError:
                break  # it can't be compared once it is kept, so nothing is said of it
            column.append(known.setdefault(frozen, len(known)))
        else:
            if len(known) > 1:
                columns[label] = column
    if not columns:
        return ""
    whole = len(set(zip(*columns.values())))
    rows = []
    for label, column in columns.items():
        rest = [item for name, item in columns.items() if name != label]
        rows.append((len(set(zip(*rest))) if rest else 1, -len(set(column)), label))
    rows.sort()
    helps = [row for row in rows if row[0] < whole]
    lines = [f"\n\nWhat makes them, going by {'the first ' if len(states) > len(looked) else 'all '}{len(looked):,}:"]
    width = max(len(label) for _, _, label in (helps or rows)[:3])
    for left, count, label in (helps or rows)[:3]:
        text = f"{-count:,} values"
        if helps:
            text += f"; without it, {left:,} state{'' if left == 1 else 's'}"
        lines.append(f"  {label:<{width}}  {text}")
    if not helps:
        lines.append("  Leaving out any one of these would save nothing: what it holds follows from the others")
    if whole < len(looked):
        lines.append(f"  The variables alone make {whole:,}: the rest comes from {other}")
    return "\n".join(lines)


def _show_hidden(graph: "_Graph", violation: Violation | None) -> list[str]:
    """Marks, on every state, the values kept outside the file's variables that changed during
    the run, so a trace shows them. Returns their names."""
    steps = [*(violation.trace if violation else []), *((violation.loop or []) if violation else [])]
    states = [state for state in (*graph.states, *(step.state for step in steps)) if isinstance(state, Snapshot)]
    if len({state.hidden_key for state in states}) < 2:
        return []
    first = _hidden(states[0])
    names: list[str] = []
    same: set[tuple[Any, ...]] = set()
    for state in states:
        now = _hidden(state)
        for label in now.keys() | first.keys():
            if now.get(label) == first.get(label) or label in names or (label, now.get(label)) in same:
                continue
            if label in state.hidden and label in states[0].hidden and freeze(state.hidden[label]) == freeze(states[0].hidden[label]):
                # What differs is only how many things were met before it in the rest of the state.
                same.add((label, now.get(label)))
                continue
            names.append(label)
    tracker = tracker_of(graph.model.module)
    names = sorted(name for name in names if tracker is None or name not in tracker.aliases)
    for state in states:
        state.extra = {name: state.hidden[name] for name in names if name in state.hidden}
    return names


def _turned_down(model: Model, raised: Iterable[tuple[int, str, bool]], ended: set[int]) -> list[str]:
    """What to say of a `raise` that is less likely to be a guard: it came in some orders of a
    call's threads only, or in every call there was."""
    notes = []
    for index in sorted({index for index, _, is_ordered in raised if is_ordered or index not in ended}):
        name = model.actions[index].name
        kinds = " or ".join(sorted({kind for at, kind, _ in raised if at == index}))
        which = f"some orders of the threads of {name}" if index in ended else f"all calls of {name}"
        notes.append(
            f"{which} ended in a `raise` of the code's own ({kinds}). They were turned down, as if they "
            "had not been made: --crashes reports them"
        )
    return notes


def _only_fills(first: State, second: State) -> bool:
    """Whether the second state is the first with nothing changed but values filled in where
    there was None or nothing: a field set that held None, a key put in a dict."""
    from ..memory.values import _ATOMIC, PLAIN, fields_of

    seen: set[tuple[int, int]] = set()

    def fills(old: Any, new: Any) -> bool:
        if old is new:
            return True
        kind = type(old)
        if kind is not type(new):
            return old is None
        if kind in _ATOMIC or isinstance(old, PLAIN):
            return bool(old == new)
        if (id(old), id(new)) in seen:
            return True
        seen.add((id(old), id(new)))
        if isinstance(old, dict):
            # The keys there before, in the order they were in: only new ones may come between.
            pairs_of: Any = collections.OrderedDict.items if isinstance(old, collections.OrderedDict) else dict.items
            rest = iter(pairs_of(new))
            for key, item in pairs_of(old):
                found = next((other for name, other in rest if name is key or freeze(name) == freeze(key)), _NO_ITEM)
                if found is _NO_ITEM or not fills(item, found):
                    return False
        elif isinstance(old, (list, tuple, collections.deque)):
            if len(old) != len(new) or not all(map(fills, list(old), list(new))):
                return False
        elif isinstance(old, (set, frozenset)) or not (hasattr(old, "__dict__") or hasattr(kind, "__slots__")):
            return bool(freeze(old) == freeze(new))
        mine, theirs = fields_of(old), fields_of(new)
        return all(name in theirs and fills(item, theirs[name]) for name, item in mine.items())

    one, two = ({**state, **getattr(state, "hidden", {})} for state in (first, second))
    try:
        return all(name in two and fills(item, two[name]) for name, item in one.items())
    except RecursionError:
        raise
    except Exception:
        return False


# How much later a call is made again to see whether what it does depends on the time, in seconds.
_LATER = 1024.0

_OUTSIDE = (
    "Something it depends on is outside the state pyv keeps: a file it reads, the real clock "
    "(`datetime.now()`), where an object is in memory (`id()`, or `hash()` of an object without "
    "its own), which lines of code called it (`traceback.print_stack()`), or a value kept by a library or by code written in C that pyv can't copy. Keep it "
    "in a variable of the file, or pass --no-repeat to skip this test."
)


def check(
    model: Model | str | Path,
    *,
    deadlock: bool = False,
    max_states: int = 1_000_000,
    repeat: bool = True,
    crashes: bool = False,
    may_raise: Iterable[type] = (),
    max_tasks: int = 3,
    max_faults: int = 1,
    replay: str | None = None,
    workers: int = 1,
    max_switches: int | None = None,
    call_timeout: float | None = guard.DEFAULT_TIMEOUT,
    max_time: float | None = None,
    step_into: str | Iterable[str] | None = None,
    only: str | Iterable[str] | None = None,
) -> CheckResult:
    """Model checks a Python file, or a model already loaded from one.

    With `repeat`, every call is made twice from the same state. Two different results mean
    the call depends on something that isn't part of the state, and the run stops.

    An exception the model's own code raises turns the call down, as if it had not been made.
    `crashes` reports it as a failure, unless it is one the action is marked
    as `@may_raise` to end with or one of `may_raise`. An error Python raises is always a failure.

    A model with `async def` actions runs up to `max_tasks` of them at once, and lets up to
    `max_faults` calls on an `environment(...)` stand-in fail. `replay` runs one printed
    schedule and nothing else.

    `workers` is how many processes share the search; 0 is one for each core. The result is
    the same as with one. A step that starts threads is made once for each order its threads
    can run in. With `max_switches`, and for a step that has too many orders, that is every
    order with up to that many switches from a thread that could have gone on (two, when
    `max_switches` is None), and the result's notes say so.

    A call that is still going after `call_timeout` seconds is stopped and reported; 0 or None
    is no limit. A call that calls `sys.exit` is reported too. Starting a process is an error.

    A search that is not finished after `max_time` seconds raises PyvIncompleteError, as one with
    more than `max_states` states does.

    `step_into` names installed packages whose code is followed as the model's own is, so that
    a race between threads inside one is found. `only` names the actions to run: the rest are left
    out, and the result says so."""
    may_raise = (may_raise,) if isinstance(may_raise, type) else tuple(may_raise)
    for kind in may_raise:
        if not (isinstance(kind, type) and issubclass(kind, BaseException)):
            raise PyvPythonError(f"may_raise takes exception classes, such as ValueError, and not {kind!r}")
    for name, least, given in (("max_states", 1, max_states), ("max_tasks", 1, max_tasks), ("max_faults", 0, max_faults)):
        if not isinstance(given, int) or given < least:
            raise PyvPythonError(f"{name} takes a whole number, {least} or more, and not {given!r}")
    if max_time is not None and not (isinstance(max_time, (int, float)) and max_time >= 0):
        raise PyvPythonError(f"max_time takes a number of seconds, or 0 for no limit, and not {max_time!r}")
    with guard.one_at_a_time:
        if not isinstance(model, Model):
            model = load_model(model, step_into=step_into)
        elif step_into is not None and set([step_into] if isinstance(step_into, str) else step_into) != set(model.step_into):
            raise PyvPythonError("step_into is for a file that is still to be loaded: give it to load_model(...)")
        model, left_out = _only(model, only)
        with values.stepping(model.step_into):
            result = _check(
                model, deadlock, max_states, repeat, crashes, may_raise, max_tasks, max_faults, replay, workers,
                max_switches, call_timeout, max_time,
            )
        result.assumed = [*left_out, *model.assumptions(), *result.assumed]
        return result


def _only(model: Model, names: str | Iterable[str] | None) -> tuple[Model, list[str]]:
    """The model with only these of its actions, and what a result has to say about it."""
    if names is None:
        return model, []
    wanted = [names] if isinstance(names, str) else list(names)
    known = [action.name for action in model.actions]
    missing = [name for name in wanted if name not in known]
    if missing or not wanted:
        raise PyvPythonError(
            f"{'only' if not missing else ', '.join(map(str, missing))} {'takes the name of an action' if not missing else 'is no action of ' + model.path.name}"
            f". Its actions: {', '.join(known)}"
        )
    out = [name for name in known if name not in wanted]
    if not out:
        return model, []
    kept = replace(model, actions=[action for action in model.actions if action.name in wanted])
    return kept, [f"{', '.join(out)} {'is' if len(out) == 1 else 'are'} never called (--only): what goes wrong through {'it' if len(out) == 1 else 'them'} is not found"]


def _told(result: CheckResult, model: Model) -> CheckResult:
    """A pass says that sets were in one order only. A violation stands whatever another would do. Both
    say which variable a call may have changed without that being seen."""
    for name in model.unseen:
        result.assumed.append(
            f"no call changes {name}: pyv can't read what it holds, and a change would stay in every state. If one "
            "does, this result means nothing. Keep a list of the calls instead, and make them on a new object at each step"
        )
    order = one_order(model.module) if result.ok else None
    if order:
        result.assumed.append(order)
    return result


def _check(
    model: Model,
    deadlock: bool,
    max_states: int,
    repeat: bool,
    crashes: bool,
    may_raise: tuple[type, ...],
    max_tasks: int,
    max_faults: int,
    replay: str | None,
    workers: int,
    max_switches: int | None,
    call_timeout: float | None,
    max_time: float | None,
) -> CheckResult:
    throws, progress = Throws(crashes, may_raise), Progress(max_time)
    from ..memory import caches
    from ..running import threads

    def made(work: Callable[[], CheckResult]) -> CheckResult:
        """What a search finds, made again where only on the way it turned out that the model can
        tell when its things go: the states kept until then held them."""
        if values.mortal:
            let_go(model.module)
        try:
            return work()
        except Mortal:
            values.mortal = True  # another process may be where it turned out
        let_go(model.module)
        return work()

    with (
        contextlib.closing(progress), guard.session(call_timeout), model.importing(), threads.held(), caches.held(),
        Steady() as steady, outside.watching(),
    ):
        if replay is not None or any(action.is_async for action in model.actions) or environments_of(model.module):
            from ..running.tasks import explore

            result = made(lambda: explore(model, throws, steady, max_states, max_tasks, max_faults, replay, deadlock, progress))
            if workers != 1:
                result.notes.append("a model with async actions or stand-ins is checked on one core")
            return _told(result, model)

        def search() -> CheckResult:
            try:
                return _search(model, throws, steady, progress, deadlock, max_states, repeat, workers, max_switches)
            except _Changed:
                result = _search(model, throws, steady, progress, deadlock, max_states, repeat, 1, max_switches)
                result.notes.append(
                    "the search was made on one core: a state holds something that is not the same once it is "
                    "handed to another process"
                )
                return result

        try:
            return _told(made(search), model)
        except _Unsymmetric as found:
            # Sound before small: the search is made again with every state told apart.
            groups = string_groups(model.symmetric)
            model.symmetric = []
            result = made(search)
            kinds = " and ".join(repr(value) for value in sorted(groups[0])) if groups else "its values"
            result.notes.append(
                f"assume.symmetric was not used: {found} holds one of the type's values ({kinds}) and its "
                "type doesn't say it is of the symmetric type, so pyv can't tell which strings to swap. Give "
                "each variable that holds them the type, as in `owner: Owner | None = None`, or make the "
                "type an Enum"
            )
            return _told(result, model)


def told_apart(model: Model) -> dict[str, Any]:
    """What can be told of each variable left out of the state, by its name."""
    return {name: values.fingerprint(getattr(model.module, name, None)) for name in getattr(model, "left_out", ())}


def unchanged(module: Any, left_out: dict[str, Any], label: str) -> None:
    """Stops the run when a call changed a variable left out of the state."""
    for name, was in left_out.items():
        if was is not None and values.fingerprint(getattr(module, name, None)) != was:
            raise PyvPythonError(
                f"{name} is not part of the state, since pyv can't copy and compare it, and "
                f"{label} changed it. That change stays in every state pyv looks at next, so "
                "nothing the run found after it could be relied on. Keep what changes in a "
                "list, dict or object of your own, or keep a list of the calls and make them again on a "
                "new object at each step"
            )


class _Stop(Exception):
    """A rule broke while a state's calls were being made. `steps` are the ones after that state."""

    def __init__(
        self, kind: str, name: str, message: str, steps: list[tuple[str, State | None]], where: Iterable[str] = ()
    ) -> None:
        super().__init__(message)
        self.kind, self.name, self.message, self.steps, self.where = kind, name, message, steps, list(where)


class _Expander:
    """Makes every call from one state and says what each led to. It keeps nothing about the
    states found so far, so several processes can each have one and share a search."""

    def __init__(
        self, model: Model, throws: Throws, steady: Steady, repeat: bool, checks_new: bool, switches: int | None = None, progress: Progress | None = None
    ) -> None:
        self.progress = progress or Progress()
        self.model, self.throws, self.steady, self.repeat = model, throws, steady, repeat
        self.switches = switches
        self.imported = set(sys.modules)
        # What can be told of each variable left out of the state, before any call is made.
        self.left_out = told_apart(model)
        # Rules found to keep a value they worked out, and what one kept the first time.
        self.fills: dict[str, str] = {}
        self.cut: PyvIncompleteError | None = None
        # Whether the rules about a state are checked here, on each state a call leads to. On
        # one core they are checked where a state turns out to be new, which is less work.
        self.checks_new = checks_new
        self.module, self.names = model.module, model.state_names
        self.swaps = _swaps(model.symmetric) if model.symmetric else []
        # Strings don't say which type they are of: each state is looked through for one that
        # sits where no type calls it symmetric.
        groups = string_groups(model.symmetric)
        kinds: dict[type, dict[str, Any]] = {}

        def class_hints(kind: type) -> dict[str, Any]:
            if kind not in kinds:
                kinds[kind] = resolve_hints(kind)[0]
            return kinds[kind]

        self.places = Places(groups, resolve_hints(model.module)[0], class_hints) if groups else None
        self.refinements = [_Refinement(mapping) for mapping in model.refinements]
        self.takes_before = {
            rule.name: bool(inspect.signature(rule.function).parameters) for rule in model.action_constraints
        }
        # The actions with a limit on how often they run. A state carries a count for each.
        self.capped = [index for index, action in enumerate(model.actions) if action.max_calls is not None]
        self.sampled = self.asked = 0
        self.is_asking = bool(
            model.view or model.constraints or model.action_constraints or model.refinements or model.step_properties
        )
        # Whether the last call made started threads, and so was made in more than one order.
        self.is_threaded = False
        # Whether a call since this was last asked moved the clock on, and what read it kept no time.
        self.is_moved = False

    def identify(self, state: State, steps: list[tuple[str, State | None]], whole: tuple[Any, ...] | None = None) -> tuple[Any, ...]:
        """What makes a state the same as one seen before. The module must be in that state."""
        model = self.model
        seen = None
        if model.view is None:
            key = whole if whole is not None else freeze_state(state, self.names)
        else:
            try:
                seen = guard.call(model.view)
            except PyvError:
                raise
            except Exception as error:
                message = guard.describe(model.view.__name__, error)
                raise _Stop("exception", model.view.__name__, message, steps, raised_at(error, True)) from error
            key = (freeze(seen),)
        if not self.swaps:
            return key
        if self.places is not None:
            gap = self.places.gap(state, seen, model.view is not None, self.module)
            if gap is not None:
                raise _Unsymmetric(gap)
        return min((tuple(arrange(item, swap) for item in key) for swap in self.swaps), key=repr)

    def is_alike(self, label: str, again: State, first: State) -> bool:
        """Whether two states a call led to differ only in what the view leaves out, such as a
        count that a library keeps for itself: they are one state to the search. The module is
        in the state `again`, and is left in `first`."""
        if self.model.view is None:
            return False
        seen = self.identify(again, [(label, again)])
        restore(self.module, first)
        return self.identify(first, [(label, first)]) == seen

    def mapped(self, refinement: _Refinement, steps: list[tuple[str, State | None]]) -> State:
        """The simpler model's variables, for the state the module is in."""
        try:
            return refinement.read()
        except PyvError:
            raise
        except Exception as error:
            name = refinement.mapping.name
            raise _Stop("exception", name, guard.describe(name, error), steps, raised_at(error, True)) from error

    def test(self, predicate: Predicate, steps: list[tuple[str, State | None]], *arguments: Any) -> bool:
        try:
            return truth(predicate.name, guard.call(predicate.function, arguments))
        except PyvError:
            raise
        except Exception as error:
            raise _Stop("exception", predicate.name, guard.describe(predicate.name, error), steps, raised_at(error, True)) from error

    def check_state(self, state: State, whole: tuple[Any, ...] | None, is_sampled: bool) -> None:
        """The rules about one state. The module must be in it."""
        model = self.model
        for invariant in model.invariants:
            if not self.test(invariant, []):
                raise _Stop("invariant", invariant.name, f"{invariant.name} is violated", [])
        if model.invariants and is_sampled:
            self.only_read(state, whole, [(rule.name, rule.function) for rule in model.invariants])

    def only_read(self, state: State, whole: tuple[Any, ...] | None, rules: list[tuple[str, Callable[[], Any]]]) -> None:
        """Stops the run when one of the rules just asked about a state changed it. The module must
        be as they left it, and is left in the state."""
        module, names = self.module, self.names
        whole = whole if whole is not None else freeze_state(state, names)
        if freeze_live(module, names) == whole:
            return
        # Rubbish of an earlier call may have gone while a rule was asked, and its finalizer did this.
        gc.collect()
        allowed = False
        for name, rule in rules:
            restore(module, state)
            result = rule()
            if freeze_live(module, names) == whole:
                continue
            after = snapshot(module, names)
            was, now = _differences(state, after)
            if _only_fills(state, after):
                # A value worked out on the first read and kept for the next, as a
                # library's lazy property does: read again it must say the same and
                # change nothing more. What it kept is thrown away with the check.
                filled = freeze_state(after, names)
                if bool(rule()) == bool(result) and freeze_live(module, names) == filled:
                    self.fills.setdefault(name, now or "a second name for something it holds")
                    allowed = True
                    continue
            raise PyvPythonError(f"{_CHANGED.format(name=name)}. It changed {was} to {now}")
        restore(module, state)
        if not allowed:
            if not all([rule() is not False for _, rule in rules]) or freeze_live(module, names) != whole:
                raise PyvPythonError(_CHANGED.format(name="A rule"))
            restore(module, state)

    def step_readers(self, state: State) -> list[tuple[str, Callable[[], Any]]]:
        """Everything of the model's that is asked about a step, by name."""
        model = self.model

        def ask(rule: Predicate, takes_before: bool) -> Callable[[], Any]:
            return lambda: rule.function(*([self.before(state)] if takes_before else []))

        found = [(model.view.__name__, model.view)] if model.view is not None else []
        found += [(rule.name, rule.function) for rule in model.constraints]
        found += [(rule.name, ask(rule, self.takes_before[rule.name])) for rule in model.action_constraints]
        found += [(item.mapping.name, item.mapping.function) for item in self.refinements]
        return found + [(rule.name, ask(rule, True)) for rule in model.step_properties]

    def reset(self, state: State) -> None:
        restore(self.module, state)
        self.steady.reset()

    def plain(self, action: Any, arguments: dict[str, Any]) -> BaseException | None:
        """Makes a call that starts no thread. Returns what it raised, if anything."""
        from ..running import threads

        try:
            threads.quick(lambda: action.run(arguments))
        except KeyboardInterrupt as error:
            if guard.interrupted():
                raise  # the user's Ctrl-C, not a `raise KeyboardInterrupt` of the model's
            return error
        except BaseException as error:
            return error
        return None

    def threaded(self, run: Callable[[int], Any], schedule: tuple[int, ...], learnt: tuple[bool, bool]) -> BaseException | None:
        """Makes a call that starts threads once more, in a given order. Returns what it raised."""
        from ..running import threads

        try:
            made: threads.Execution = guard.call(threads.replay, (run, schedule, learnt))
            return made.error
        except guard.Ended as error:
            return error
        except KeyboardInterrupt as error:
            if guard.interrupted():
                raise
            return error

    def outcomes(self, state: State, action: Any, arguments: dict[str, Any], run: Callable[[int], Any]) -> Iterable[Any]:
        """Each way a call from a state can go: one, unless the call starts threads, and then
        one for each order they can run in. The state is as the call left it after each."""
        from ..running import threads

        self.reset(state)
        self.progress.orders = 0
        self.progress.look()
        raised = self.plain(action, arguments)
        self.is_threaded = isinstance(raised, threads.NeedsScheduler)
        if self.is_threaded:
            threads.may_raise = (*action.may_raise, *self.throws.may_raise)
            found: Any = threads.executions(run, lambda: self.reset(state), preemptions=self.switches)
            while True:
                self.progress.look()
                self.progress.orders += 1
                try:
                    # The time limit covers the threads the call leaves running as well.
                    execution = guard.call(next, (found,))
                except StopIteration:
                    return
                except PyvIncompleteError as error:
                    # Too many orders. The ones that were run are still looked at first.
                    self.cut = error
                    return
                except guard.Ended as ended:
                    found.close()
                    yield threads.Execution((), ended, 0)
                    return
                except KeyboardInterrupt as stopped:
                    if guard.interrupted():
                        raise  # the user's Ctrl-C
                    # A `raise KeyboardInterrupt` of the model's, in the thread that made the call.
                    found.close()
                    yield threads.Execution((), stopped, 0)
                    return
                yield execution
                execution = None  # an exception holds what the call's functions had in their variables
        else:
            yield threads.Execution((), raised, 0)

    def expand(self, state: State, made: tuple[int, ...], key: tuple[Any, ...]) -> Iterable[tuple[Any, ...]]:
        """What each call from a state leads to, in the order the calls are made:

        ("same", action, label or None, counted): the call was turned down or changed nothing
        ("raised", action, exception, in threads): it was turned down by a `raise` nothing allows
        ("edge", action, ordinal, (schedule, learnt), label, key, made, state, whole, failure): a step
        ("stop", kind, name, message, steps, where): a rule broke, and nothing more was tried"""
        try:
            yield from self._expand(state, made, key)
        except _Stop as stop:
            yield ("stop", stop.kind, stop.name, stop.message, stop.steps, stop.where)

    def before(self, state: State) -> SimpleNamespace:
        """The state before a step, for a rule to read. It is a copy, since a method the rule
        calls may change the object, and the state is gone back to again."""
        return SimpleNamespace(**duplicate(dict(state)))

    def describe(self, label: str, error: BaseException) -> str:
        from ..running import threads

        said = guard.describe(label, error)
        return f"{said}. {threads.STILL}" if isinstance(error, guard.CallTimeout) and self.steady.is_asked else said

    def is_any_time(self, rerun: Callable[[float], BaseException | None], whole: tuple[Any, ...]) -> bool:
        """Whether a call comes to the same whatever the time is when it is made, so that nothing it
        leaves in the state is a moment. If it does leave one, the next call can't begin before it."""
        try:
            return rerun(_LATER) is None and _is_close(freeze_state(snapshot(self.module, self.names), self.names), whole)
        except PyvError:
            return False  # its threads ran in another way, say

    def vouch(self, state: Any) -> None:
        """Compares a state that came from another process with what tells it apart there. A
        difference would make every step from it a step from some other state."""
        if getattr(state, "arrived", False):
            first: Any = self.model.initial
            if set(state.refs) != set(first.refs):
                raise _Changed
            state.refs = first.refs
            restore(self.module, state)
            if freeze_live(self.module, self.names) != freeze_state(state, self.names):
                raise _Changed
            state.arrived = False

    def _expand(self, state: State, counts: tuple[int, ...], own_key: tuple[Any, ...]) -> Iterable[tuple[Any, ...]]:
        from ..running import threads

        model, module, names = self.model, self.module, self.names
        self.vouch(state)
        old: list[State] = []
        if self.refinements:
            restore(module, state)
            old = [self.mapped(refinement, []) for refinement in self.refinements]
        for index, action in enumerate(model.actions):
            made = counts
            if index in self.capped:
                place = self.capped.index(index)
                if action.max_calls is not None and made[place] >= action.max_calls:
                    continue
                made = (*made[:place], made[place] + 1, *made[place + 1 :])
            for ordinal, (plain, arguments) in enumerate(action.calls()):

                def run(number: int, action: Any = action, ordinal: int = ordinal) -> Any:
                    # A list handed to one run of the call must not be the list handed to the next.
                    return action.run(next(itertools.islice(action.calls(), ordinal, None))[1])

                found: list[tuple[Any, ...]] = []
                # A call may change what it is handed, so the call made again is handed its own.
                atomic = values._ATOMIC
                spare = None if all(type(value) in atomic for value in arguments.values()) else duplicate(arguments)
                for execution in self.outcomes(state, action, arguments, run):
                    schedule = execution.schedule
                    label = f"{plain} [{threads.describe(schedule)}]" if schedule else plain
                    error = execution.error
                    if error is not None:
                        if isinstance(error, PyvError):
                            raise error
                        if isinstance(error, threads.ThreadDeadlock):
                            # Threads that wait for each other: a deadlock, as tasks that do are.
                            raise _Stop("deadlock", "deadlock", f"Deadlock: {label}: {error}", [(label, None)], error.where)
                        if execution.in_thread:
                            said = f"{self.describe(label, error)}, in a thread it started"
                            raise _Stop("exception", action.name, said, [(label, None)], raised_at(error))
                        if self.throws.refuses(error, action.may_raise):
                            unchanged(module, self.left_out, label)
                            found.append(("same", index, label, False))
                            if not isinstance(error, (*action.may_raise, *self.throws.may_raise)):
                                found.append(("raised", index, type(error).__name__, bool(schedule)))
                            error = execution = None  # or what it holds would not go when a later call drops it
                            continue
                        raise _Stop("exception", action.name, self.describe(label, error), [(label, None)], raised_at(error, not self.is_threaded))
                    try:
                        following = snapshot(module, names)
                    except ConstantChanged as changed:
                        raise ConstantChanged(changed.label, label, changed.how) from None
                    held_by_a_function(module, state, following, label)
                    unchanged(module, self.left_out, label)
                    whole = freeze_state(following, names)

                    has_threads, learnt = bool(execution.threads), execution.learnt

                    def rerun(later: float = 0.0) -> BaseException | None:
                        self.reset(state)
                        self.steady.now += later
                        if has_threads:
                            return self.threaded(run, schedule, learnt)
                        second = self.plain(action, arguments if spare is None else duplicate(spare))
                        if isinstance(second, threads.NeedsScheduler):
                            return RuntimeError("it started a thread, which it had not done before")
                        return second

                    is_repeated = not self.repeat
                    is_timed = False
                    if (self.steady.is_asked or self.steady.is_advanced) and self.steady.now != moment.base:
                        # A wait ran out, and something asked the time after it, or the call moved the clock on.
                        now = self.steady.now
                        if not self.steady.is_advanced and self.is_any_time(rerun, whole):
                            self.is_moved = is_repeated = True
                            restore(module, following)
                        else:
                            is_timed = True
                            assert isinstance(following, Snapshot)
                            carry(following, now)
                            whole = freeze_state(following, names)
                            if is_repeated:
                                restore(module, following)
                    if not is_repeated:
                        second = rerun()
                        if second is not None:
                            if isinstance(second, PyvError):
                                raise second
                            if isinstance(second, guard.CallTimeout):
                                # A call that takes about as long as it is given: slow both times.
                                raise _Stop("exception", action.name, self.describe(label, second), [(label, None)], raised_at(second))
                            raise PyvPythonError(
                                f"{guard.describe(f'{label} ran once, then', second)} when run again from "
                                f"the same state. {_OUTSIDE}"
                            ) from second
                        if is_timed:
                            moment.put(self.steady.now)
                        again = snapshot(module, names)
                        if freeze_state(again, names) != whole and not self.is_alike(label, again, following):
                            first, other = _differences(following, again)
                            late = [name for name in sys.modules if name not in self.imported and name in f"{first} {other}"]
                            if late:
                                raise PyvPythonError(
                                    f"{label} imported {max(late, key=len)}, which nothing had imported before, and so did something "
                                    f"else than when run again from the same state: {first}, then {other}. Import it at "
                                    "the top of the model's file, or make there once the call to the library that does"
                                )
                            raise PyvPythonError(
                                f"{label} gave two results from the same state: {first}, then "
                                f"{other}. {_OUTSIDE}"
                            )
                    moment.put(moment.base)  # for the rules, which are asked once the step is over
                    steps: list[tuple[str, State | None]] = [(label, following)]
                    key = self.identify(following, steps, whole)
                    if key == own_key:
                        found.append(("same", index, label, True))
                        continue
                    is_kept = all(self.test(constraint, steps) for constraint in model.constraints) and all(
                        self.test(rule, steps, *([self.before(state)] if self.takes_before[rule.name] else []))
                        for rule in model.action_constraints
                    )
                    self.asked += 1
                    is_asked = self.is_asking and _is_sampled(self.asked)
                    if not is_kept:
                        if is_asked:
                            self.only_read(following, whole, self.step_readers(state))
                        found.append(("same", index, None, True))
                        continue
                    for refinement, was in zip(self.refinements, old):
                        new = self.mapped(refinement, steps)
                        is_same = freeze_state(was, refinement.names) == freeze_state(new, refinement.names)
                        if not is_same and not refinement.allows(was, new):
                            name = refinement.mapping.name
                            message = (
                                f"{name}: {label} is not a step of {refinement.mapping.path.name}, "
                                f"which can't go from {format_state(was)} to {format_state(new)}"
                                + refinement.limits()
                            )
                            raise _Stop("refinement", name, message, steps)
                    for rule in model.step_properties:
                        if not self.test(rule, steps, self.before(state)):
                            raise _Stop("step", rule.name, f"{rule.name} is violated by a step", steps)
                    if is_asked:
                        self.only_read(following, whole, self.step_readers(state))
                    failure = None
                    if self.checks_new:
                        self.sampled += 1
                        try:
                            self.check_state(following, whole, self.sampled <= 64 or self.sampled % 64 == 0)
                        except _Stop as stop:
                            failure = (stop.kind, stop.name, stop.message, stop.where)
                    found.append(("edge", index, ordinal, (schedule, execution.learnt), label, key, made, following, whole, failure))
                is_many = len(found) > 1
                if is_many:
                    # The orders the threads ran in that came to the same thing are one step, and
                    # a step that always comes to the same thing needs no order beside its name.
                    kept: dict[Any, tuple[Any, ...]] = {}
                    for record in found:
                        kept.setdefault((record[0], record[5]) if record[0] == "edge" else (record[0], record[2] is None, None), record)
                    found = list(kept.values())
                    if len(found) == 1:
                        record = found[0]
                        at = 4 if record[0] == "edge" else 2
                        if record[at] is not None:
                            found = [(*record[:at], plain, *record[at + 1 :])]
                for record in found:
                    if (is_many or self.is_threaded) and record[0] == "edge":
                        # Whoever takes the step finds the module in the state it led to. An order
                        # that came to nothing new may have been made since, or part of one.
                        restore(module, record[7])
                    yield record
                if self.is_moved:
                    self.is_moved = False
                    yield ("moved",)
                if self.cut is not None:
                    cut, self.cut = self.cut, None
                    yield ("cut", cut)
                covered = threads.cover()
                if covered is not None:
                    # How far the orders of the call's threads were run, for the result's notes.
                    yield ("threads", *covered)


# What the processes that share a search are given when they start: they are copies of this one.
_SHARED: _Expander | None = None
# The fewest states at one depth that are worth handing out.
_HAND_OUT = 64


class _Alone(Exception):
    """This search can't be shared between processes, for the reason given."""


def _same_refs(state: State, first: State) -> bool:
    """Whether a state keeps, as the same objects, exactly what the first state keeps that way.
    Those objects can't be sent to another process, which has its own copies of them."""
    mine, theirs = getattr(state, "refs", {}), getattr(first, "refs", {})
    return mine.keys() == theirs.keys() and all(mine[label] is theirs[label] for label in mine)


def _adopt(state: State, first: Any) -> State:
    """A state that came from another process, with this process's own objects put in."""
    if isinstance(state, Snapshot):
        if set(state.refs) != set(first.refs):
            raise _Alone("a step changes what the model keeps that can't be copied")
        state.refs = first.refs
    return state


def _expand_batch(batch: list[tuple[State, tuple[int, ...], tuple[Any, ...]]]) -> list[list[tuple[Any, ...]]] | str:
    """Run in a process that shares the search: the calls from each of a batch of states."""
    expander: Any = _SHARED
    first = expander.model.initial
    found = []
    try:
        for state, made, key in batch:
            records = list(expander.expand(_adopt(state, first), made, key))
            for record in records:
                if record[0] == "edge" and not _same_refs(record[7], first):
                    raise _Alone("a step changes a value that can't be copied, such as a function kept in a variable")
            if outside.touched or outside.moved:
                raise _Alone("a step changes a module that isn't the model's own, or the working directory")
            found.append(records)
    except _Alone as alone:
        return str(alone)
    return found


def _pack(value: Any) -> bytes:
    """What one process sends another. The objects of a state are written down field by field."""
    into = io.BytesIO()
    values.Packer(into, pickle.HIGHEST_PROTOCOL).dump(value)
    return into.getvalue()


def _unpack(data: bytes) -> Any:
    return pickle.loads(data)


class _Crew:
    """Processes that share a search. Each is a copy of this one, made with `fork`, so it has
    the model already loaded and in the same state. Each is handed one batch of states at a
    time down a pipe and sends back what their calls led to."""

    def __init__(self, count: int) -> None:
        self.members: list[tuple[int, Any, Any]] = []
        for _ in range(count):
            down_read, down_write = os.pipe()
            up_read, up_write = os.pipe()
            fork: Any = guard.real_fork  # there wherever a search is shared
            child = fork()
            if child == 0:
                try:
                    guard.restart()
                    os.close(down_write)
                    os.close(up_read)
                    for _, sender, receiver in self.members:
                        os.close(sender.fileno())
                        os.close(receiver.fileno())
                    self.serve(os.fdopen(down_read, "rb"), os.fdopen(up_write, "wb"))
                except BaseException:
                    guard.real_exit(1)
                guard.real_exit(0)
            os.close(down_read)
            os.close(up_write)
            self.members.append((child, os.fdopen(down_write, "wb"), os.fdopen(up_read, "rb")))

    @staticmethod
    def send(pipe: Any, value: Any) -> None:
        data = _pack(value)
        pipe.write(struct.pack("<Q", len(data)))
        pipe.write(data)
        pipe.flush()

    @staticmethod
    def receive(pipe: Any) -> Any:
        head = pipe.read(8)
        if len(head) < 8:
            raise EOFError
        return _unpack(pipe.read(struct.unpack("<Q", head)[0]))

    def serve(self, tasks: Any, results: Any) -> None:
        """What a process that shares the search does until it is told to stop."""
        while True:
            try:
                batch = self.receive(tasks)
            except EOFError:
                return
            try:
                answer: Any = ("found", _expand_batch(batch))
            except Exception as error:
                answer = ("raised", error)
            try:
                self.send(results, answer)
            except Exception as error:
                # What was found, or what was raised, can't be sent as it is.
                self.send(results, ("alone", f"what a step led to can't be handed to another process ({error})"))

    def map(self, batches: list[Any], progress: Progress) -> Iterable[Any]:
        """What `_expand_batch` gives for each batch, in the batches' order."""
        waiting = deque(enumerate(batches))
        idle = list(range(len(self.members)))
        busy: dict[int, int] = {}  # the pipe a member answers on, and the batch it has
        by_pipe = {receiver.fileno(): index for index, (_, _, receiver) in enumerate(self.members)}
        done: dict[int, Any] = {}
        wanted = 0
        while wanted < len(batches):
            while waiting and idle:
                member = idle.pop()
                number, batch = waiting.popleft()
                try:
                    self.send(self.members[member][1], batch)
                except Exception as error:
                    raise _Alone(f"a state can't be handed to another process ({error})") from None
                busy[self.members[member][2].fileno()] = number
            progress.look()
            ready, _, _ = select.select(list(busy), [], [], 0.5)
            for pipe in ready:
                member = by_pipe[pipe]
                try:
                    kind, answer = self.receive(self.members[member][2])
                except Exception:
                    raise _Alone("a process that shared the search stopped") from None
                done[busy.pop(pipe)] = (kind, answer)
                idle.append(member)
            while wanted in done:
                kind, answer = done.pop(wanted)
                if kind == "raised":
                    raise answer
                if kind == "alone" or isinstance(answer, str):
                    raise _Alone(answer)
                yield answer
                wanted += 1

    def close(self) -> None:
        for child, sender, receiver in self.members:
            for pipe in (sender, receiver):
                try:
                    pipe.close()
                except OSError:
                    pass
            try:
                os.kill(child, signal.SIGKILL)
                os.waitpid(child, 0)
            except OSError:
                pass
        self.members = []


def _count_workers(workers: int) -> int:
    return (os.cpu_count() or 1) if workers <= 0 else workers


def _search(
    model: Model,
    throws: Throws,
    steady: Steady,
    progress: Progress,
    deadlock: bool,
    max_states: int,
    repeat: bool,
    workers: int = 1,
    switches: int | None = None,
) -> CheckResult:
    global _SHARED

    module, names = model.module, model.state_names
    expander = _Expander(model, throws, steady, repeat, False, switches, progress)
    is_threaded = is_moved = False
    # The actions that raised something of the code's own, with what and whether that was in some
    # order of their threads; and the actions a call of which ended any other way.
    raised: dict[tuple[int, str, bool], None] = {}
    ended: set[int] = set()
    # For the steps that started threads: the bound on switches their orders were run under
    # (None for every order), and whether the call returned with threads still running.
    covers: set[tuple[Any, ...]] = set()
    graph = _Graph(model)

    def why() -> str:
        return growth(graph.states, "how many calls were made (max_calls)")

    progress.follow(graph.depths, why)
    ids: dict[tuple[Any, ...], int] = {}
    keys: list[tuple[Any, ...]] = []
    generated = 0
    notes: list[str] = []
    counts: list[tuple[int, ...]] = []
    # The call that first reached each state: its action, its place among that action's calls,
    # and the order its threads ran in.
    origins: list[tuple[int, int, tuple[tuple[int, ...], tuple[bool, bool]]] | None] = []

    def remake(node: int) -> None:
        """Makes the call that first reached a state once more, now that the run is over. If it
        doesn't reach that state again, something the model depends on changed during the run
        and isn't part of the state, and what the run found can't be relied on."""
        parent, origin = graph.parents[node], origins[node]
        if parent is None or origin is None:
            return
        action = model.actions[origin[0]]
        label, arguments = next(itertools.islice(action.calls(), origin[1], None))
        expander.reset(graph.states[parent[0]])
        if origin[2][0]:
            error = expander.threaded(lambda number: action.run(arguments), *origin[2])
        else:
            error = expander.plain(action, arguments)
        if error is not None:
            if isinstance(error, PyvError):
                raise error
            raise PyvPythonError(
                f"{guard.describe(f'{label} ran during the search, then', error)} when made again from "
                f"the same state once the search was over. {_OUTSIDE}"
            ) from error
        was = graph.states[node]
        if getattr(was, "hidden", {}).get(CLOCK) != getattr(graph.states[parent[0]], "hidden", {}).get(CLOCK):
            moment.put(steady.now)
        again = snapshot(module, names)
        if freeze_state(again, names) != freeze_state(was, names) and not expander.is_alike(label, again, was):
            first, second = _differences(graph.states[node], again)
            raise PyvPythonError(
                f"{label} gave {first or 'one state'} during the search, then {second or 'another'} when made "
                f"again from the same state once the search was over. {_OUTSIDE}"
            )

    def confirm(violation: Violation | None) -> None:
        if violation is None:
            # One call of each action stands for the rest.
            first: dict[int, int] = {}
            for node, origin in enumerate(origins):
                if origin:
                    first.setdefault(origin[0], node)
            nodes = list(first.values())
        else:
            steps = [*violation.trace, *(violation.loop or [])]
            nodes = list(dict.fromkeys(step.node for step in steps if step.node is not None))
        for node in nodes:
            remake(node)

    def finish(violation: Violation | None = None) -> CheckResult:
        for step in [*violation.trace, *(violation.loop or [])] if violation else []:
            expander.vouch(step.state)
        if repeat:
            confirm(violation)
        restore(module, model.initial)
        tracker = tracker_of(module)
        changed = tracker.changed_constants() if tracker else []
        if changed:
            raise PyvPythonError(
                f"{', '.join(changed)} changed during the run. A name in capitals is a constant, "
                "which pyv doesn't copy or put back: give it a lowercase name to make it state, or for "
                "one of a library's, say so at the top of the model's file with pyv.state(...)"
            )
        missed = outside.unseen()
        if missed:
            raise PyvPythonError(missed)
        tracked = _show_hidden(graph, violation)
        for name, kept in expander.fills.items():
            notes.append(
                f"{name} reads something that works a value out the first time and keeps it ({kept}). "
                "pyv throws away what a rule keeps, so the state a call starts from is the one the last call left. "
                "Nothing has to be done about it"
            )
        # What the steps that started threads were run with. The first of these is a note,
        # and the rest are what the result takes on trust.
        taken: list[str] = []
        bounds = sorted({cover[0] for cover in covers if cover[0] is not None})
        if bounds:
            bounded = (
                f"every order that takes up to {bounds[-1]} switch{'' if bounds[-1] == 1 else 'es'} away from a "
                "thread that could have gone on (--max-switches)"
            )
            if switches is None:
                some = "a step's threads" if all(cover[0] is not None for cover in covers) else "the threads of some steps"
                taken.append(f"{some} can run in too many orders to try them all: they were run in {bounded}")
            else:
                taken.append(f"a step's threads were run in {bounded}")
        elif covers:
            notes.append("a step's threads were run in every order that can end differently")
        if any(cover[1] for cover in covers):
            taken.append(
                "a step returned with threads still running: they were run to their end as part of "
                "the step, so threads that different steps start never run at the same time"
            )
        if any("library" in cover[2] for cover in covers):
            taken.append(
                "code outside the model's own files (a library, Python's own modules) that a thread "
                "called was run in one piece: another thread gets in only where it waits, or calls "
                "back into the model's code. To look inside an installed package: --step-into NAME"
            )
        if any("ended" in cover[2] for cover in covers):
            taken.append(
                "a daemon thread that still waited when its step was over does nothing more: it was ended "
                "there, and a later step doesn't wake it"
            )
        if any("pool" in cover[2] for cover in covers):
            taken.append(
                "each piece of work handed to a pool ran in a thread of its own, so what one leaves in a "
                "threading.local is not there for the next"
            )
        if any("early" in cover[2] for cover in covers):
            taken.append(
                "a wait with a time limit ran out, or a sleep ended, while something else could "
                "still run at most twice in one step"
            )
        if is_moved:
            taken.append(
                "a sleep, or a wait with a time limit that runs out, moves the clock on for the rest of its step only: "
                "between two steps no time passes, but for an action that calls pyv.advance(seconds)"
            )
        notes.extend(taken)
        if violation is None:
            notes.extend(_turned_down(model, raised, ended))
        rules: list[Any] = [*model.invariants, *model.step_properties, *model.temporal, *model.refinements]
        checked = [rule.name for rule in rules]
        result = CheckResult(
            violation is None,
            generated,
            len(graph.states),
            max(graph.depths, default=0),
            violation,
            checked,
            None,
            tracked,
            graph,
            notes,
        )
        # The notes that say what was not tried: a report lists them as taken on trust.
        result.assumed = taken
        return result

    def add(
        state: State,
        key: tuple[Any, ...],
        parent: tuple[int, str] | None,
        made: tuple[int, ...],
        origin: tuple[int, int, tuple[tuple[int, ...], tuple[bool, bool]]] | None = None,
        whole: tuple[Any, ...] | None = None,
        failure: tuple[str, str, str, list[str]] | None | Literal[False] = False,
    ) -> int:
        """A new state. `failure` is what the rules about it came to where another process has
        checked them, and False where they are still to check, with the module in that state."""
        node = len(graph.states)
        ids[(key, made)] = node
        keys.append(key)
        counts.append(made)
        origins.append(origin)
        if parent is None:
            graph.roots.append(node)
        graph.states.append(state)
        graph.parents.append(parent)
        graph.depths.append(graph.depths[parent[0]] + 1 if parent else 0)
        graph.edges.append([])
        graph.unchanged.append([])
        if node >= max_states:
            raise PyvIncompleteError(
                f"pyv stopped after {max_states:,} distinct states: bound the model with a "
                "@assume.within, or raise --max-states" + why()
            )
        if failure is False:
            try:
                expander.check_state(state, whole, _is_sampled(node))
            except _Stop as stop:
                failure = (stop.kind, stop.name, stop.message, stop.where)
            else:
                failure = None
        if failure is not None:
            kind, name, message, where = failure
            raise _Failed(Violation(kind, name, message, graph.trace_to(node), where=where))
        return node

    following: list[int] = []

    def take(node: int, records: Iterable[tuple[Any, ...]], is_checked: bool) -> None:
        nonlocal generated, is_threaded, is_moved
        first = model.initial
        for record in records:
            if record[0] == "same":
                _, index, label, is_counted = record
                generated += is_counted
                if is_counted:
                    ended.add(index)
                if label is not None:
                    graph.unchanged[node].append((index, label))
            elif record[0] == "stop":
                _, kind, name, message, steps, where = record
                trace = [*graph.trace_to(node), *(TraceStep(label, state) for label, state in steps)]
                raise _Failed(Violation(kind, name, message, trace, where=where))
            elif record[0] == "threads":
                covers.add(record[1:])
            elif record[0] == "raised":
                raised.setdefault(record[1:], None)
            elif record[0] == "moved":
                is_moved = True
            elif record[0] == "cut":
                # The orders of a step's threads were too many: what the ones that were run
                # showed has been looked at by now, and a violation among them was reported.
                raise record[1]
            else:
                _, index, ordinal, order, label, key, made, state, whole, failure = record
                generated += 1
                ended.add(index)
                is_threaded = is_threaded or bool(order[0])
                target = ids.get((key, made))
                if target is None:
                    if is_checked:
                        state = _adopt(state, first)
                    target = add(state, key, (node, label), made, (index, ordinal, order), whole, failure if is_checked else False)
                    following.append(target)
                graph.edges[node].append((index, label, target))
        if deadlock and not graph.edges[node]:
            message = "Deadlock: no action changes this state"
            raise _Failed(Violation("deadlock", "deadlock", message, graph.trace_to(node)))

    wanted = _count_workers(workers)
    if wanted > 1 and not hasattr(os, "fork"):
        notes.append("the search ran on one core: sharing it needs a system that can fork a process")
        wanted = 1
    pool = None
    try:
        try:
            level: list[int] = []
            for first in model.initials:
                restore(module, first)
                generated += 1
                if model.constraints and not all(expander.test(rule, []) for rule in model.constraints):
                    continue  # left out, as a step to it would be
                start = expander.identify(first, [])
                if (start, (0,) * len(expander.capped)) in ids:
                    continue
                root = add(first, start, None, (0,) * len(expander.capped))
                level.append(root)
                for refinement in expander.refinements:
                    restore(module, first)
                    state = expander.mapped(refinement, [])
                    expander.only_read(first, None, [(refinement.mapping.name, refinement.mapping.function)])
                    if not refinement.starts(state):
                        name = refinement.mapping.name
                        message = f"{name}: {refinement.mapping.path.name} doesn't start with {format_state(state)}"
                        raise _Failed(Violation("refinement", name, message, graph.trace_to(root)))
            if not level:
                said = " and ".join(rule.name for rule in model.constraints)
                raise PyvPythonError(f"No state the model can start in is one that {said} allows, so there is nothing to check")
            while level:
                following.clear()
                rest = level
                if wanted > 1 and len(level) >= _HAND_OUT:
                    if pool is None:
                        _SHARED = _Expander(model, throws, steady, repeat, True, switches)
                        pool = _Crew(wanted)
                    size = max(8, min(512, len(level) // (wanted * 4)))
                    batches = [level[at : at + size] for at in range(0, len(level), size)]
                    done = 0
                    try:
                        handed = [[(graph.states[node], counts[node], keys[node]) for node in batch] for batch in batches]
                        for batch, found in zip(batches, pool.map(handed, progress)):
                            for node, records in zip(batch, found):
                                take(node, records, True)
                            done += len(batch)
                    except _Alone as alone:
                        notes.append(f"the search went on with one core: {alone}")
                    else:
                        rest = []
                    if rest:
                        pool.close()
                        pool, wanted, rest = None, 1, level[done:]
                for node in rest:
                    take(node, expander.expand(graph.states[node], counts[node], keys[node]), False)
                level = list(following)
            return finish(_check_liveness(graph))
        except _Stop as stop:
            # A rule about a starting state.
            raise _Failed(Violation(stop.kind, stop.name, stop.message, [TraceStep("start", model.initial)], where=stop.where)) from None
    except _Failed as failed:
        if pool is not None:
            pool.close()
            pool = None
        return finish(failed.violation)
    finally:
        if pool is not None:
            pool.close()
        _SHARED = None
