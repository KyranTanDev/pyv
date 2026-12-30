"""Model check plain Python files."""

from . import assume
from .errors import PyvError, PyvIncompleteError, PyvPythonError, PyvUnsupportedError
from .graph import graph_data, render_graph
from .memory.state import bind, state
from .model import Model, load_model
from .running.tasks import environment, peek
from .running.threads import advance
from .search.explore import check
from .search.results import CheckResult, TraceStep, Violation
from .tags import (
    action,
    always,
    always_eventually,
    eventually,
    eventually_always,
    invariant,
    leads_to,
    may_raise,
    refines,
)

__version__ = "0.1.0"

__all__ = [
    "CheckResult",
    "Model",
    "PyvError",
    "PyvIncompleteError",
    "PyvPythonError",
    "PyvUnsupportedError",
    "TraceStep",
    "Violation",
    "action",
    "advance",
    "always",
    "assume",
    "bind",
    "environment",
    "may_raise",
    "peek",
    "state",
    "always_eventually",
    "check",
    "eventually",
    "eventually_always",
    "graph_data",
    "invariant",
    "leads_to",
    "load_model",
    "refines",
    "render_graph",
]
