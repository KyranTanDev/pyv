"""Where in the source something happened, as a report shows it: `queue.py:40 in pop: return items[0]`."""

import ast
import collections
import dis
import inspect
import linecache
import os
import types
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..memory.values import fields_of, is_project_file
from ..model import format_value
from ..running import guard

_PYV = str(Path(__file__).resolve().parent.parent) + os.sep
_LONGEST = 100


def place(frame: Any, line: int | None = None) -> str:
    """The line a frame is at, or was at."""
    code = frame.f_code
    line = line or int(frame.f_lineno or code.co_firstlineno)
    path = Path(code.co_filename)
    name = f"{path.parent.name}/{path.name}" if path.stem == "__init__" else path.name
    linecache.checkcache(code.co_filename)
    check = _assertion(code.co_filename, line)
    is_long = check is not None and check.lineno != check.end_lineno
    text = " ".join((ast.unparse(check) if check and is_long else linecache.getline(code.co_filename, line)).split())
    return f"{name}:{line} in {code.co_name}: {text if len(text) <= _LONGEST else text[:_LONGEST - 3] + '...'}"


def raised_at(error: BaseException, is_still: bool = False) -> list[str]:
    """Where an exception was raised: the line of the user's own that led to it, then the line of a
    library's that raised it, if that is another. `is_still` says that the program is in the state
    the exception left it in: a failed `assert` is then shown with the values it compared."""
    if isinstance(error, guard.Ended):
        error = error.__cause__ or error.__context__ or error
    steps = []
    trace = error.__traceback__
    while trace is not None:
        if not trace.tb_frame.f_code.co_filename.startswith(_PYV):
            steps.append(trace)
        trace = trace.tb_next
    own = [at for at, step in enumerate(steps) if is_project_file(step.tb_frame.f_code.co_filename)]
    if not own:
        return []
    shown = [steps[own[-1]]]
    beyond = [step for step in steps[own[-1] + 1 :] if linecache.getline(step.tb_frame.f_code.co_filename, step.tb_lineno)]
    lines = [place(step.tb_frame, step.tb_lineno) for step in [*shown, *beyond[-1:]]]
    if is_still and isinstance(error, AssertionError) and not beyond and not any(map(_is_handled, steps[own[0] :])):
        found = _compared(shown[0].tb_frame, shown[0].tb_lineno)
        if found:
            lines.append(f"where {', '.join(f'{text} = {format_value(value)}' for text, value in found.items())}")
    return lines


def waits_at(frames: Iterable[Any]) -> str | None:
    """The line where something waits, given its frames from the innermost out: the user's own."""
    return next((place(frame) for frame in frames if is_project_file(frame.f_code.co_filename)), None)


def _is_handled(trace: types.TracebackType) -> bool:
    """Whether an exception went through a `with` or a `try` of a frame's on its way out, which may
    have changed what the frame can see."""
    code = trace.tb_frame.f_code
    for span in dis._parse_exception_table(code):  # type: ignore[attr-defined]
        # Python puts one of its own round the whole of a generator or a coroutine.
        is_pythons = dis.opname[code.co_code[span.target]] == "CALL_INTRINSIC_1"
        if span.start <= trace.tb_lasti < span.end and not is_pythons:
            return True
    return False


def _assertion(file: str, line: int) -> ast.Assert | None:
    """The `assert` a line is part of."""
    try:
        tree = ast.parse("".join(linecache.getlines(file)))
    except (SyntaxError, ValueError, RecursionError):
        return None
    found = [node for node in ast.walk(tree) if isinstance(node, ast.Assert) and node.lineno <= line <= (node.end_lineno or node.lineno)]
    return max(found, key=lambda node: node.lineno, default=None)


class _Unread(Exception):
    """Part of an `assert` can't be worked out again without running the code under check."""


def _compared(frame: Any, line: int) -> dict[str, Any]:
    """The values a failed `assert` tested, by how it names them. They are read again, so nothing is
    said of one with a part that would run code of the program's: a call, a property."""
    check = _assertion(frame.f_code.co_filename, line)
    found: dict[str, Any] = {}
    try:
        if check is not None:
            _read_all(check.test, frame, found)
    except _Unread:
        return {}
    return found


def _read_all(node: ast.expr, frame: Any, found: dict[str, Any]) -> None:
    if isinstance(node, ast.Constant):
        return
    if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)):
        found[ast.unparse(node)] = _read(node, frame)
    elif isinstance(node, (ast.Compare, ast.BoolOp, ast.UnaryOp, ast.BinOp, ast.Tuple, ast.List, ast.Set, ast.Dict)):
        for part in ast.iter_child_nodes(node):
            if isinstance(part, ast.expr):
                _read_all(part, frame, found)
    else:
        raise _Unread


_SIZED = (str, bytes, list, tuple, dict, set, frozenset, collections.deque)


def _read(node: ast.expr, frame: Any) -> Any:
    """What a name, `a.b`, `a[0]`, `a[i:i + 2]` or `len(a)` is, read without running any code of the program's."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        for names in (frame.f_locals, frame.f_globals, frame.f_builtins):
            if node.id in names:
                return names[node.id]
    elif isinstance(node, ast.Attribute):
        owner = _read(node.value, frame)
        plain: tuple[Any, ...] = (object.__getattribute__, types.ModuleType.__getattribute__, type.__getattribute__)
        if type(owner).__getattribute__ in plain:
            held = inspect.getattr_static(owner, node.attr, _Unread)
            if isinstance(held, types.MemberDescriptorType):
                held = fields_of(owner).get(node.attr, _Unread)
            if held is not _Unread and not hasattr(type(held), "__get__"):
                return held
    elif isinstance(node, ast.Slice):
        ends = [None if end is None else _read(end, frame) for end in (node.lower, node.upper, node.step)]
        if all(end is None or type(end) is int for end in ends):
            return slice(*ends)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        one, two = _read(node.left, frame), _read(node.right, frame)
        if type(one) is int and type(two) is int:
            return one + two if isinstance(node.op, ast.Add) else one - two
    elif isinstance(node, ast.Subscript):
        owner, key = _read(node.value, frame), _read(node.slice, frame)
        if type(owner) in (list, tuple, dict, str) and type(key) in (int, str, slice):
            try:
                return owner[key]
            except (LookupError, TypeError, ValueError):
                raise _Unread from None
    elif isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords and _read(node.func, frame) is len:
        held = _read(node.args[0], frame)
        if type(held) in _SIZED:
            return len(held)
    raise _Unread
