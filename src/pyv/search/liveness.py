"""The states and steps a search found, and the rules about the future, which are checked on them:
a run that never does what it should ends in a loop, or in a state it may stay in."""

import heapq
import itertools
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from ..errors import PyvError, PyvPythonError
from ..memory.state import State, freeze_live, freeze_state, restore
from ..model import Model
from ..running import guard
from .outcomes import _CHANGED, _is_sampled, truth
from .results import TraceStep, Violation

Edge = tuple[int, str, int]


class _Failed(Exception):
    def __init__(self, violation: Violation) -> None:
        super().__init__(violation.message)
        self.violation = violation


def _strongly_connected(nodes: Iterable[int], successors: Callable[[int], list[int]]) -> Iterator[set[int]]:
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    stack: list[int] = []
    on_stack: set[int] = set()
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(successors(root)))]
        while work:
            node, rest = work[-1]
            descended = False
            for target in rest:
                if target not in index:
                    index[target] = low[target] = len(index)
                    stack.append(target)
                    on_stack.add(target)
                    work.append((target, iter(successors(target))))
                    descended = True
                    break
                if target in on_stack:
                    low[node] = min(low[node], index[target])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.add(member)
                    if member == node:
                        break
                yield component


class _Graph:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.states: list[State] = []
        self.parents: list[tuple[int, str] | None] = []
        self.depths: list[int] = []
        self.edges: list[list[Edge]] = []
        # The calls from each state that left it as it was: kept for drawing only.
        self.unchanged: list[list[tuple[int, str]]] = []
        # The states a run can start in.
        self.roots: list[int] = []
        # What an edge's first number names: an action, or a kind of step tasks take.
        self.action_names = [action.name for action in model.actions]
        # For states that can't be gone back to: whether each rule about the future held there.
        self.truths: dict[int, list[bool]] = {}
        self.weak = [i for i, action in enumerate(model.actions) if action.fairness == "weak"]
        self.strong = [i for i, action in enumerate(model.actions) if action.fairness == "strong"]

    def trace_to(self, node: int) -> list[TraceStep]:
        steps = []
        current: int | None = node
        while current is not None:
            parent = self.parents[current]
            steps.append(TraceStep(parent[1] if parent else "start", self.states[current], current))
            current = parent[0] if parent else None
        return steps[::-1]

    def enabled(self, node: int) -> set[int]:
        return {edge[0] for edge in self.edges[node]}

    def holds(self, function: Callable[[], Any], name: str) -> list[bool]:
        if id(function) in self.truths:
            return self.truths[id(function)]
        values = []
        names = self.model.state_names
        for node, state in enumerate(self.states):
            restore(self.model.module, state)
            try:
                values.append(truth(name, guard.call(function)))
            except PyvError:
                raise
            except Exception as error:
                raise _Failed(
                    Violation("exception", name, guard.describe(name, error), self.trace_to(node))
                ) from error
            if _is_sampled(node) and freeze_live(self.model.module, names) != freeze_state(state, names):
                raise PyvPythonError(_CHANGED.format(name=name))
        return values

    def path(
        self, starts: Iterable[int], allowed: set[int] | None, is_goal: Callable[[int], bool]
    ) -> tuple[int, list[tuple[str, int]]]:
        """The shortest walk from one of the starts to a goal, through allowed states."""
        previous: dict[int, tuple[int, str] | None] = {start: None for start in starts}
        # By how far each state is from the start of the run, and then as they were found.
        found = itertools.count()
        queue = [(self.depths[start], next(found), start) for start in previous]
        heapq.heapify(queue)
        while queue:
            far, _, node = heapq.heappop(queue)
            if is_goal(node):
                steps = []
                while (came := previous[node]) is not None:
                    source, label = came
                    steps.append((label, node))
                    node = source
                return node, steps[::-1]
            for _, label, target in self.edges[node]:
                if target not in previous and (allowed is None or target in allowed):
                    previous[target] = (node, label)
                    heapq.heappush(queue, (far + 1, next(found), target))
        raise PyvError("pyv lost a path it had found; this is a bug in pyv")

    def fair_components(self, nodes: set[int], needed: list[bool] | None = None) -> Iterable[set[int]]:
        """Each set of states a run can stay inside forever without breaking any fairness."""

        def successors(node: int) -> list[int]:
            return [target for _, _, target in self.edges[node] if target in nodes]

        for component in _strongly_connected(nodes, successors):
            if needed is not None and not any(needed[node] for node in component):
                continue
            inside = {a for node in component for a, _, t in self.edges[node] if t in component}
            enabled = {node: self.enabled(node) for node in component}
            if any(
                action not in inside and all(action in enabled[node] for node in component)
                for action in self.weak
            ):
                continue
            starved = next(
                (
                    action
                    for action in self.strong
                    if action not in inside and any(action in enabled[node] for node in component)
                ),
                None,
            )
            if starved is None:
                yield component
                continue
            rest = {node for node in component if starved not in enabled[node]}
            if rest:
                yield from self.fair_components(rest, needed)

    def loop(self, component: set[int], entry: int) -> list[tuple[str, int]]:
        """A walk around the component, from entry back to entry, that every fair action allows."""
        steps: list[tuple[str, int]] = []
        current = entry

        def go(is_goal: Callable[[int], bool]) -> None:
            nonlocal current
            _, walked = self.path([current], component, is_goal)
            steps.extend(walked)
            if walked:
                current = walked[-1][1]

        for action in [*self.weak, *self.strong]:
            taken = next(
                (
                    (node, label, target)
                    for node in component
                    for a, label, target in self.edges[node]
                    if a == action and target in component
                ),
                None,
            )
            if taken is not None:
                leaves = taken[0]
                go(lambda node: node == leaves)
                steps.append((taken[1], taken[2]))
                current = taken[2]
            elif action in self.weak:
                go(lambda node: action not in self.enabled(node))
        if steps:
            go(lambda node: node == entry)
        return steps


def _as_steps(graph: _Graph, walked: list[tuple[str, int]]) -> list[TraceStep]:
    return [TraceStep(label, graph.states[node], node) for label, node in walked]


def _check_liveness(graph: _Graph) -> Violation | None:
    everything = set(range(len(graph.states)))
    for item in graph.model.temporal:
        holds = graph.holds(item.function, item.name)
        bad = {node for node in everything if not holds[node]}
        needed = None
        allowed: set[int] | None = bad
        if item.kind == "eventually":
            starts = [root for root in graph.roots if root in bad]
            message = f"{item.name} never becomes true"
        elif item.kind == "always_eventually":
            starts = sorted(bad, key=graph.depths.__getitem__)
            message = f"{item.name} stops becoming true"
        elif item.kind == "eventually_always":
            starts, allowed, needed = list(graph.roots), None, [not value for value in holds]
            message = f"{item.name} keeps becoming false"
        else:
            target: Any = item.target  # there for every @leads_to
            reached = graph.holds(target, item.name)
            bad = allowed = {node for node in everything if not reached[node]}
            starts = sorted((n for n in bad if holds[n]), key=graph.depths.__getitem__)
            message = f"{item.name} is true but {target.__name__} never follows"
        if not starts:
            continue

        reachable = set(starts)
        queue = deque(starts)
        while queue:
            for _, _, target in graph.edges[queue.popleft()]:
                if target not in reachable and (allowed is None or target in allowed):
                    reachable.add(target)
                    queue.append(target)
        components = {node: component for component in graph.fair_components(reachable, needed) for node in component}
        if not components:
            continue

        # The one a run gets to first.
        start, walked = graph.path(starts, allowed, components.__contains__)
        entry = walked[-1][1] if walked else start
        component = components[entry]
        if needed is not None:
            _, extra = graph.path([entry], component, lambda node: needed[node])
            walked += extra
            entry = extra[-1][1] if extra else entry
        trace = graph.trace_to(start) + _as_steps(graph, walked)
        return Violation(
            "liveness", item.name, message, trace, _as_steps(graph, graph.loop(component, entry))
        )
    return None
