"""Draws the states and steps a run explored as a page to open in a browser."""

import json
from pathlib import Path
from typing import Any

from .memory.state import shown
from .model import Model, format_value
from .search.results import CheckResult, TraceStep

# The most states that are drawn. A page with more is slow to move around.
DRAWN_LIMIT = 1500
_TEMPLATE = Path(__file__).with_name("graph.html")


def _show(state: dict[str, Any] | None) -> dict[str, str] | None:
    return None if state is None else {name: format_value(value) for name, value in shown(state).items()}


def _steps(steps: list[TraceStep] | None, drawn: int) -> list[dict[str, Any]] | None:
    if steps is None:
        return None
    return [
        {
            "label": step.label,
            "node": step.node if step.node is not None and step.node < drawn else None,
            "state": _show(step.state),
        }
        for step in steps
    ]


def _place(depths: list[int], edges: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """A position for each state: one row for each number of steps from the start, with a
    state placed near the states that lead to it."""
    rows: dict[int, list[int]] = {}
    for node, depth in enumerate(depths):
        rows.setdefault(depth, []).append(node)
    before: dict[int, list[int]] = {}
    for edge in edges:
        if depths[edge["to"]] == depths[edge["from"]] + 1:
            before.setdefault(edge["to"], []).append(edge["from"])
    widest = max(len(row) for row in rows.values())
    gap = max(34.0, min(150.0, 1400.0 / widest))
    column: dict[int, float] = {}
    places: list[tuple[float, float]] = [(0.0, 0.0)] * len(depths)
    for depth in sorted(rows):
        row = rows[depth]

        def pull(node: int) -> float:
            sources = before.get(node, [])
            return sum(column[source] for source in sources) / len(sources) if sources else 0.0

        row.sort(key=lambda node: (pull(node), node))
        for index, node in enumerate(row):
            column[node] = (index - (len(row) - 1) / 2) * gap
            places[node] = (column[node], depth * 120.0)
    return places


def graph_data(model: Model, result: CheckResult) -> dict[str, Any]:
    """What the page draws: the states, the steps between them, and any failing run."""
    graph = result.graph
    drawn = min(len(graph.states), DRAWN_LIMIT)
    names = graph.action_names
    edges, seen = [], set()
    for source in range(drawn):
        for action, label, target in graph.edges[source]:
            if target < drawn and (source, label, target) not in seen:
                seen.add((source, label, target))
                edges.append({"from": source, "to": target, "label": label, "action": names[action]})
    # The step into a state that broke a rule was never recorded as a step, so take it from
    # the record of how each state was first reached.
    for target in range(drawn):
        parent = graph.parents[target]
        if parent is not None and (parent[0], parent[1], target) not in seen:
            action = parent[1].split("(", 1)[0]
            edges.append({"from": parent[0], "to": target, "label": parent[1], "action": action})
    places = _place(graph.depths[:drawn], edges)
    for source in range(drawn):
        for action, label in graph.unchanged[source]:
            edges.append({"from": source, "to": source, "label": label, "action": names[action], "same": True})
    nodes = []
    for node in range(drawn):
        parent = graph.parents[node]
        nodes.append(
            {
                "x": round(places[node][0], 1),
                "y": places[node][1],
                "depth": graph.depths[node],
                "state": _show(graph.states[node]),
                "parent": parent[0] if parent else None,
                "via": parent[1] if parent else None,
            }
        )
    violation = result.violation
    return {
        "name": model.path.name,
        "variables": list(model.state_names),
        "actions": names,
        "checked": result.checked,
        "nodes": nodes,
        "edges": edges,
        "states": len(graph.states),
        "generated": result.states_generated,
        "violation": violation
        and {
            "kind": violation.kind,
            "message": violation.message,
            "trace": _steps(violation.trace, drawn),
            "loop": _steps(violation.loop, drawn),
        },
    }


def render_graph(model: Model, result: CheckResult) -> str:
    """A page, complete in one file, that draws the states and steps a run explored."""
    data = json.dumps(graph_data(model, result), ensure_ascii=False).replace("</", "<\\/")
    title = f"{model.path.name} · states"
    return _TEMPLATE.read_text(encoding="utf-8").replace("__TITLE__", title).replace("__DATA__", data)
