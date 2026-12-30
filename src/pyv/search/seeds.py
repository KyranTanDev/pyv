"""Whether a result may rest on the order in which sets give their items.

A set of strings follows Python's hash seed, and a run has one. Whether an order is ever read can't be
told from outside a library, so a pass says so wherever a set is made that could matter."""

import ast
import importlib.util
import os
import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Any

from ..memory import values


def one_order(module: ModuleType) -> str | None:
    """What a pass takes on trust about sets, or None when no set can make a difference."""
    if not values.order_matters and not _makes_sets(module):
        return None
    seed = os.environ.get("PYTHONHASHSEED", "random")
    return (
        f"sets of strings gave their items in one order, that of PYTHONHASHSEED={seed}. "
        f"To try another: PYTHONHASHSEED={int(seed) + 1 if seed.isdecimal() else 1} pyv ..."
    )


def _makes_sets(module: ModuleType) -> bool:
    """Whether the model or a file of the user's it imports uses an installed library, or has a
    function that makes a set of something other than numbers."""
    seen, waiting = {id(module)}, [module]
    while waiting:
        item = waiting.pop()
        try:
            with open(item.__file__ or "", "rb") as file:
                tree = ast.parse(file.read())
        except (OSError, SyntaxError, ValueError, AttributeError):
            continue
        if any(_is_set(node) for function in ast.walk(tree) if isinstance(function, _FUNCTIONS) for node in _inside(function)):
            return True
        for name in _imported(tree, item.__package__ or ""):
            found = sys.modules.get(name)
            if found is None or id(found) in seen or name.partition(".")[0] in (*sys.stdlib_module_names, "pyv"):
                continue
            seen.add(id(found))
            if not values.is_users_file(getattr(found, "__file__", None)):
                return True
            waiting.append(found)
    return False


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _inside(node: ast.AST) -> Iterator[ast.AST]:
    """What a function's lines are made of, but for a set that is only looked in: `x in {"a", "b"}`."""
    for child in ast.iter_child_nodes(node):
        if isinstance(node, ast.Compare) and isinstance(child, ast.Set):
            continue
        yield child
        yield from _inside(child)


def _is_set(node: ast.AST) -> bool:
    if isinstance(node, ast.Set):
        return len(node.elts) > 1 and not all(isinstance(item, ast.Constant) and type(item.value) in (int, bool, float) for item in node.elts)
    return isinstance(node, ast.SetComp) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("set", "frozenset")
    )


def _imported(tree: Any, package: str) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = importlib.util.resolve_name("." * node.level + (node.module or ""), package) if package or not node.level else node.module or ""
            yield name
            yield from (f"{name}.{alias.name}" for alias in node.names)
