"""Reads a function's bytecode for the places where another thread can matter, and for what each
works on: a global, an attribute, an item, a call. `threads` says what the scheduler does with it."""

import concurrent.futures
import dis
import os
import queue
import threading
from collections.abc import Iterator
from types import CodeType
from typing import Any

from ..memory.state import is_project_file

# What an operation touches
#
# A footprint is a tuple of accesses, each (kind, key, writes):
#   "g" a global or a variable of an enclosing function, by name
#   "a" an attribute, by name, with a fourth part: what stands for the object it is on
#       (`_holder`), or None when that is not known or a class or module may be behind it
#   "o" one object, by id: a list, a dict, a lock
#   "h" some object or attribute pyv can't name
#   "e" anything at all
# A name is the same thing as a global and as an attribute (a module's attributes are its
# globals), so "g" and "a" conflict on the same name, unless the attribute is known to be on an
# object that is no module.
_EVERY = ("e", None, True)
_HEAP_WRITE = ("h", None, True)
_HEAP_READ = ("h", None, False)
# What a library's own code touches, which runs in one piece as part of the step: anything, as
# long as it has not run. Once it has, what it was seen to touch takes the place of this.
_LIBRARY = ("h", None, True, "library")
# How many of its operations are looked at in one step before it is taken to touch any object.
_LIBRARY_LIMIT = 3000


def _conflict(one: tuple[Any, ...], other: tuple[Any, ...]) -> bool:
    if not (one[2] or other[2]):
        return False
    first, second = one[0], other[0]
    if first == "e" or second == "e":
        return True
    if first == "h":
        return bool(second != "g")
    if second == "h":
        return bool(first != "g")
    if first == "o":
        # An object's attributes can be reached as the items of its `__dict__` too.
        return bool(one[1] == other[1] if second == "o" else second == "a" and other[3] == one[1])
    if second == "o":
        return bool(first == "a" and one[3] == other[1])
    if one[1] != other[1]:
        return False
    if first == "a" and second == "a":
        return one[3] is None or other[3] is None or one[3] == other[3]
    return (first == "g" or one[3] is None) and (second == "g" or other[3] is None)


def _independent(one: tuple[Any, ...], other: tuple[Any, ...]) -> bool:
    if len(one) * len(other) > 64:
        return _independent_by_kind(one, other)
    for access in one:
        for against in other:
            if _conflict(access, against):
                return False
    return True


def _sorted_out(footprint: tuple[Any, ...]) -> tuple[dict[Any, Any], dict[Any, Any], dict[Any, Any]]:
    """A footprint's accesses, to look up by kind: the strongest use of anything or any object
    under "e" and "h"; and under a name, an object and an attribute's holder those that say so."""
    names: dict[Any, list[Any]] = {}
    objects: dict[Any, bool] = {}
    kinds: dict[str, bool] = {}
    for access in footprint:
        kind = access[0]
        kinds[kind] = kinds.get(kind, False) or access[2]
        if kind == "o":
            objects[access[1]] = objects.get(access[1], False) or access[2]
        elif kind in ("a", "g"):
            names.setdefault(access[1], []).append(access)
            if kind == "a" and access[3] is not None:
                names.setdefault(("on", access[3]), []).append(access)
    return names, objects, kinds


def _independent_by_kind(one: tuple[Any, ...], other: tuple[Any, ...]) -> bool:
    """The same for long footprints, without comparing each access with each."""
    if len(one) > len(other):
        one, other = other, one
    names, objects, kinds = _sorted_out(other)
    unnamed = [access for access in other if access[0] in ("e", "h")]
    for access in one:
        kind = access[0]
        if kind in ("e", "h"):
            if any(_conflict(access, (against, None, writes, None)) for against, writes in kinds.items()):
                return False
            continue
        if any(_conflict(access, against) for against in unnamed):
            return False
        if kind == "o":
            if access[1] in objects and (access[2] or objects[access[1]]):
                return False
            if any(_conflict(access, against) for against in names.get(("on", access[1]), ())):
                return False
        else:
            if any(_conflict(access, against) for against in names.get(access[1], ())):
                return False
            if kind == "a" and access[3] in objects and (access[2] or objects[access[3]]):
                return False
    return True


def _known(footprint: tuple[Any, ...]) -> tuple[Any, ...]:
    """What a step was found to be about to touch, without what a library's code may."""
    return tuple(access for access in footprint if access is not _LIBRARY)


class _Site:
    """One bytecode of the user's code that may touch what another thread touches."""

    __slots__ = ("kind", "fixed", "a", "b", "args", "flag", "offset", "gives", "frees")

    def __init__(self, kind: str, fixed: tuple[Any, ...] | None = None, a: Any = None, b: Any = None, args: Any = None, flag: bool = False) -> None:
        self.kind, self.fixed, self.a, self.b, self.args, self.flag = kind, fixed, a, b, args, flag
        # Where it is; what it puts on the stack, when a later site works on that; and the
        # places whose values no later site than this works on.
        self.offset = -1
        self.gives: tuple[Any, ...] | None = None
        self.frees: tuple[int, ...] = ()


# Where a thread ends, and where another asks whether it has.
_FINISH = _Site("finish")
_ALIVE = _Site("alive")
# Where code that pyv doesn't follow goes on after it called the user's.
_BACK = _Site("back")
# Where the user's code goes into such code without having called it by name.
_INTO = _Site("into")
# Where pyv's own pool and its futures are worked on.
_ASKED = _Site("asked")  # where the time is asked for
_HAND, _GATE, _BEGUN, _SET, _LOOK, _SHUT = (_Site(name) for name in ("hand", "gate", "begun", "set", "look", "shut"))
# How a value on the stack came to be there, as far as the bytecode before it says:
#   ("fast", name) ("const", value) ("build", parts) ("each", iterator) and those below;
#   ("global", name, at) ("name", name, at) ("cell", name, at) ("attr", of, name, at)
#   ("item", of, key, at) ("binary", one, other, is_in_place, at) ("call", site, at)
#   ("iter", of, at) ("exited", at) ("super", super, class, self, name, at)
# The latter say where the value was made. Another thread may change what the expression would
# give between then and the step that uses it, so what it gave is kept (see `_Record`).
_MADE = frozenset(("global", "name", "cell", "attr", "item", "binary", "call", "iter", "exited", "super"))
_NULL = ("null",)
_SELF = ("self",)
_IMMUTABLE = ("immutable",)
_FUNCTION = ("function",)
_GENERATING = ("generating",)  # a function whose call gives a new generator: `(x for x in y)`
_UNKNOWN_HOW = ("unknown",)
_CONSTANT = ("LOAD_CONST", "LOAD_SMALL_INT", "LOAD_COMMON_CONSTANT")
# How many values a loop keeps above its iterator: one since Python 3.15, none before.
_ABOVE = dis.stack_effect(dis.opmap["GET_ITER"], 0 if dis.opmap["GET_ITER"] in dis.hasarg else None)
_HAS_BEFORE_WITH = "BEFORE_WITH" in dis.opmap  # Python 3.13
# Bytecodes that touch nothing but the thread's own stack and local variables.
_LOCAL = frozenset(
    """
    NOP NOT_TAKEN RESUME CACHE EXTENDED_ARG POP_TOP PUSH_NULL COPY SWAP LOAD_CONST LOAD_SMALL_INT
    LOAD_COMMON_CONSTANT LOAD_ASSERTION_ERROR LOAD_FAST LOAD_FAST_BORROW LOAD_FAST_CHECK LOAD_FAST_AND_CLEAR LOAD_FAST_LOAD_FAST
    LOAD_FAST_BORROW_LOAD_FAST_BORROW STORE_FAST STORE_FAST_STORE_FAST STORE_FAST_LOAD_FAST
    STORE_FAST_MAYBE_NULL DELETE_FAST LOAD_SPECIAL MAKE_CELL COPY_FREE_VARS MAKE_FUNCTION
    SET_FUNCTION_ATTRIBUTE BUILD_TUPLE BUILD_LIST BUILD_SET BUILD_MAP BUILD_CONST_KEY_MAP BUILD_SLICE BUILD_STRING
    BUILD_INTERPOLATION BUILD_TEMPLATE LIST_APPEND SET_ADD MAP_ADD IS_OP END_FOR POP_ITER RETURN_VALUE RETURN_CONST
    RAISE_VARARGS RERAISE PUSH_EXC_INFO POP_EXCEPT CHECK_EXC_MATCH CLEANUP_THROW RETURN_GENERATOR
    YIELD_VALUE LOAD_BUILD_CLASS CALL_INTRINSIC_1 LOAD_LOCALS SETUP_ANNOTATIONS END_SEND INTERPRETER_EXIT
    """.split()
)
_READ_NAME = frozenset("LOAD_GLOBAL LOAD_NAME LOAD_DEREF LOAD_FROM_DICT_OR_GLOBALS LOAD_FROM_DICT_OR_DEREF".split())
_WRITE_NAME = frozenset("STORE_GLOBAL DELETE_GLOBAL STORE_NAME DELETE_NAME STORE_DEREF DELETE_DEREF".split())
_READ_TOP = frozenset("UNARY_NOT UNARY_NEGATIVE UNARY_INVERT DICT_UPDATE DICT_MERGE GET_LEN".split())
# Those that go through what they read, which moves it on when it is an iterator.
_READ_THROUGH = frozenset("UNPACK_SEQUENCE UNPACK_EX LIST_EXTEND SET_UPDATE".split())
# Kept by the id of the code, which `_CODES` keeps alive: code that is the same in two files, a
# library's and a copy of it among the user's own, is equal, and only one of them is stopped in.
_TABLES: dict[int, dict[int, _Site] | None] = {}
_LIBRARY_TABLES: dict[int, dict[int, _Site]] = {}
_CODES: dict[int, Any] = {}
# Code that says itself where it stops: pyv's own, and Python's locks, queues and futures.
_OWN_FILES = (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep,
    threading.__file__,
    queue.__file__,
    os.path.dirname(concurrent.futures.__file__) + os.sep,
    "<frozen",
)
_SYNC_FILES = (threading.__file__, queue.__file__, os.path.dirname(concurrent.futures.__file__) + os.sep)
_OWN_CODE: dict[int, bool] = {}
# Python's own modules whose code works on values that never change, or only hands a call on to
# the function it was given.
_HARMLESS = ("abc", "contextlib", "dataclasses", "datetime", "_pydatetime", "decimal", "_pydecimal", "enum", "fractions", "functools", "pathlib", "types", "typing", "uuid")


def _is_own(code: Any) -> bool:
    """Whether code is pyv's, or that of the modules it stands in for."""
    found = _OWN_CODE.get(id(code))
    if found is None:
        _CODES[id(code)] = code
        found = _OWN_CODE[id(code)] = code.co_filename.startswith(_OWN_FILES)
    return found


def _is_library(code: Any, module: str | None) -> bool:
    """Whether code is a library's that is looked at as it runs, though never stopped inside of."""
    return not _is_own(code) and module not in _HARMLESS and not is_project_file(code.co_filename)


def _library_table(code: Any) -> dict[int, _Site]:
    found = _LIBRARY_TABLES.get(id(code))
    if found is None:
        try:
            found = _analyse(code)
        except Exception:
            found = {item.offset: _Site("every", (_EVERY,)) for item in dis.get_instructions(code)}
        _CODES[id(code)] = code
        _LIBRARY_TABLES[id(code)] = found
    return found


def _table(code: Any) -> dict[int, _Site] | None:
    """The sites of a function, by where its bytecode has them. None for code not the user's."""
    _CODES[id(code)] = code
    if not is_project_file(code.co_filename):
        _TABLES[id(code)] = None
        return None
    try:
        table = _analyse(code)
    except Exception:
        # Bytecode this was not written for. Every operation is then taken to touch everything.
        table = {item.offset: _Site("every", (_EVERY,)) for item in dis.get_instructions(code)}
    _TABLES[id(code)] = table
    return table


def is_subscript(step: Any) -> bool:
    return bool(step.opname == "BINARY_SUBSCR" or (step.opname == "BINARY_OP" and step.argrepr == "[]"))


def has_mapping(step: Any) -> int:
    """Whether the stack has a place for `**values` at a call with `*values`. Since Python 3.14
    it always does."""
    return (step.arg or 0) & 1 if step.opcode in dis.hasarg else 1


def _analyse(code: Any) -> dict[int, _Site]:
    steps = list(dis.get_instructions(code))
    index = {item.offset: at for at, item in enumerate(steps)}
    known: dict[tuple[int, int], tuple[Any, ...]] = {}
    effects: dict[int, tuple[int, list[tuple[Any, ...]]] | None] = {}
    sites: dict[int, _Site | None] = {}

    def how(at: int, depth: int, is_loop: bool = False) -> tuple[Any, ...]:
        """How the value `depth` below the top of the stack, before step `at`, got there."""
        key = (at, depth)
        if key not in known:
            known[key] = _UNKNOWN_HOW
            known[key] = walk(at, depth, is_loop)
        return known[key]

    def walk(at: int, depth: int, is_loop: bool) -> tuple[Any, ...]:
        place = at
        while place > 0:
            if steps[place].is_jump_target and not (is_loop and place == at):
                return _UNKNOWN_HOW
            place -= 1
            if place not in effects:
                effects[place] = effect(place)
            found = effects[place]
            if found is None:
                return _UNKNOWN_HOW
            takes, gives = found
            if depth < len(gives):
                made = gives[len(gives) - 1 - depth]
                if made[0] in ("fast", "build") and any(_stores(step, name) for name in names_in(made) for step in steps[place + 1 : at]):
                    return _UNKNOWN_HOW  # `f(x, (x := 3))`: the variable has moved on
                return made
            depth += takes - len(gives)
        return _UNKNOWN_HOW

    def effect(at: int) -> tuple[int, list[tuple[Any, ...]]] | None:
        """How many values a step takes off the stack and what it puts on, bottom first."""
        item = steps[at]
        name, number, value = item.opname, item.arg or 0, item.argval
        if name in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK"):
            return 0, [("fast", value)]
        if name == "LOAD_FAST_AND_CLEAR":
            return 0, [_UNKNOWN_HOW]
        if name == "LOAD_DEREF":
            return 0, [("cell", value, item.offset)]
        if name in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            return 0, [("fast", value[0]), ("fast", value[1])]
        if name in _CONSTANT:
            return 0, [("const", value)]
        if name == "LOAD_GLOBAL":
            # With the low bit a null goes on as well.
            return 0, [("global", value, item.offset), _NULL] if number & 1 else [("global", value, item.offset)]
        if name == "LOAD_NAME":
            return 0, [("name", value, item.offset)]
        if name == "PUSH_NULL":
            return 0, [_NULL]
        if name == "LOAD_ATTR":
            found = ("attr", how(at, 0), value, item.offset)
            return 1, [found, _SELF] if number & 1 else [found]
        if name == "LOAD_SUPER_ATTR":
            parent = ("super", how(at, 2), how(at, 1), how(at, 0), value, item.offset)
            return 3, [parent, _SELF] if number & 1 else [parent]
        if name == "LOAD_SPECIAL":
            return 1, [_UNKNOWN_HOW, _SELF]
        if name in ("STORE_FAST", "POP_TOP", "STORE_GLOBAL", "STORE_NAME", "STORE_DEREF", "DELETE_ATTR"):
            return 1, []
        if name.startswith("POP_JUMP"):
            return 1, []  # when it doesn't jump
        if name == "STORE_FAST_STORE_FAST":
            return 2, []
        if name == "STORE_FAST_LOAD_FAST":
            return 1, [("fast", value[1])]
        if name in ("STORE_ATTR", "DELETE_SUBSCR", "MAP_ADD"):
            return 2, []
        if name == "STORE_SUBSCR":
            return 3, []
        if name == "COPY":
            return 0, [how(at, number - 1)]
        if name == "SWAP":
            under = [how(at, depth) for depth in range(number)]
            return number, [under[0], *(under[depth] for depth in range(number - 2, 0, -1)), under[number - 1]]
        if is_subscript(item):
            return 2, [("item", how(at, 1), how(at, 0), item.offset)]
        if name == "BINARY_OP":
            if is_plain(how(at, 1)) and is_plain(how(at, 0)):
                return 2, [_IMMUTABLE]
            return 2, [("binary", how(at, 1), how(at, 0), (item.argrepr or "").endswith("="), item.offset)]
        if name == "BINARY_SLICE":
            return 3, [_UNKNOWN_HOW]
        if name in ("COMPARE_OP", "CONTAINS_OP", "IS_OP"):
            return 2, [_IMMUTABLE]
        if name in ("UNARY_NOT", "TO_BOOL", "FORMAT_SIMPLE", "CONVERT_VALUE"):
            return 1, [_IMMUTABLE]
        if name in ("UNARY_NEGATIVE", "UNARY_INVERT"):
            return 1, [_UNKNOWN_HOW]
        if name in ("BUILD_TUPLE", "BUILD_LIST", "BUILD_SET"):
            return number, [("build", tuple(how(at, depth) for depth in range(number)))]
        if name == "BUILD_MAP":
            return 2 * number, [("build", tuple(how(at, depth) for depth in range(2 * number)))]
        if name in ("BUILD_STRING", "BUILD_SLICE"):
            return number, [_IMMUTABLE]
        if name == "FORMAT_WITH_SPEC":
            return 2, [_IMMUTABLE]
        if name == "BUILD_CONST_KEY_MAP":
            return number + 1, [("build", tuple(how(at, depth) for depth in range(1, number + 1)))]
        if name == "CALL" and is_enter(at):
            return 2, [_UNKNOWN_HOW]
        if name == "CALL":
            lower, upper = how(at, number + 1), how(at, number)
            if (upper if lower is _NULL else lower) is _GENERATING:
                return number + 2, [_IMMUTABLE]
            return number + 2, [("call", site(at), item.offset)]
        if name == "CALL_KW":
            return number + 3, [("call", site(at), item.offset)]
        if name == "CALL_FUNCTION_EX":
            return 3 + has_mapping(item), [("call", site(at), item.offset)]
        if name == "CALL_INTRINSIC_1":
            return 1, [_UNKNOWN_HOW]
        if name in ("NOP", "NOT_TAKEN", "RESUME", "MAKE_CELL", "COPY_FREE_VARS"):
            return 0, []
        if name == "GET_ITER" or name == "GET_YIELD_FROM_ITER":
            return 1, [("iter", how(at, 0), item.offset), *[_NULL] * (_ABOVE if name == "GET_ITER" else 0)]
        if name == "WITH_EXCEPT_START":
            return 0, [("exited", item.offset)]
        if name == "FOR_ITER":
            return 0, [("each", how(at, _ABOVE, True))]
        if name == "IMPORT_NAME":
            return 2, [_UNKNOWN_HOW]
        if name == "IMPORT_FROM":
            return 0, [_UNKNOWN_HOW]
        if name in ("LIST_APPEND", "SET_ADD", "LIST_EXTEND", "SET_UPDATE", "DICT_UPDATE", "DICT_MERGE"):
            return 1, []
        if name == "RESUME":
            return 0, []
        if name == "RETURN_GENERATOR":
            return 0, [_UNKNOWN_HOW]
        if name == "MAKE_FUNCTION":
            code = steps[at - 1].argval
            is_generating = isinstance(code, CodeType) and code.co_flags & 0x20
            return 1, [_GENERATING if is_generating else _FUNCTION]
        if name == "SET_FUNCTION_ATTRIBUTE":
            return 2, [how(at, 0)]
        return None

    def is_enter(at: int) -> bool:
        """Whether a step is the call of `__enter__` that a `with` block starts with."""
        if steps[at].opname == "BEFORE_WITH":
            return True
        before = steps[at - 1]
        return steps[at].opname == "CALL" and before.opname == "LOAD_SPECIAL" and before.arg == 0

    def is_exit(at: int) -> bool:
        """Whether a step is the call `__exit__(None, None, None)` of a `with` block that nothing
        was raised in. A call that the code itself makes puts the function there just before."""
        if steps[at].opname != "CALL" or at < 4:
            return False
        if any(step.opname not in _CONSTANT or step.argval is not None for step in steps[at - 3 : at]):
            return False
        if _HAS_BEFORE_WITH:
            return steps[at].arg == 2  # the first None is where a call has its `self`
        if steps[at].arg != 3:
            return False
        before = steps[at - 4]
        is_function = before.opname in ("LOAD_GLOBAL", "LOAD_ATTR", "LOAD_SUPER_ATTR") and (before.arg or 0) & 1
        return before.opname != "PUSH_NULL" and not is_function

    def names_in(found: tuple[Any, ...]) -> set[str]:
        if found[0] in ("fast", "global", "name", "cell"):
            return {found[1]}
        if found[0] in ("attr", "iter", "each"):
            return names_in(found[1])
        if found[0] in ("item", "binary"):
            return names_in(found[1]) | names_in(found[2])
        if found[0] == "build":
            return set().union(*(names_in(part) for part in found[1])) if found[1] else set()
        if found[0] == "call":
            made = found[1]
            parts = [made.a] if made.a else []
            parts += made.args or []
            return set().union(*(names_in(part) for part in parts)) if parts else set()
        return set()

    def is_plain(found: tuple[Any, ...]) -> bool:
        """Whether a value is known, from the bytecode alone, to be nothing a thread shares."""
        if found is _IMMUTABLE or found is _NULL or found is _FUNCTION or found is _GENERATING:
            return True
        return found[0] == "const" and not isinstance(found[1], (tuple, frozenset))

    def reads(found: tuple[Any, ...], kind: str = "read") -> _Site | None:
        return None if is_plain(found) else _Site(kind, a=found)

    def site(at: int) -> _Site | None:
        if at not in sites:
            sites[at] = None
            sites[at] = made = make(at)
            if made is not None:
                made.offset = steps[at].offset
        return sites[at]

    def make(at: int) -> _Site | None:
        item = steps[at]
        name, number, value = item.opname, item.arg or 0, item.argval
        if name in _LOCAL:
            return None
        if "JUMP" in name:
            return None
        if name in _READ_NAME:
            return _Site("name", ((("g", value, False)),))
        if name in _WRITE_NAME:
            return _Site("name", (("g", value, True),))
        if name == "LOAD_ATTR":
            return _Site("attr", a=how(at, 0), b=value)
        if name == "LOAD_SUPER_ATTR":
            return _Site("super", (("a", value, False, None),), a=("build", (how(at, 2), how(at, 1), how(at, 0))))
        if name in ("STORE_ATTR", "DELETE_ATTR"):
            return _Site("set", a=how(at, 0), b=value)
        if is_subscript(item):
            return reads(how(at, 1), "item")
        if name == "TO_BOOL":
            return reads(how(at, 0), "truth")
        if name == "IMPORT_NAME":
            return _Site("import", b=value, args=[how(at, 1)])
        if name == "IMPORT_FROM":
            return _Site("name", (("a", value, False, None),))
        if name in _READ_THROUGH:
            return reads(how(at, 0), "through")
        if name in ("STORE_SUBSCR", "DELETE_SUBSCR"):
            return _Site("write", a=how(at, 1), flag=name == "STORE_SUBSCR")
        if name == "BINARY_SLICE":
            return reads(how(at, 2))
        if name == "STORE_SLICE":
            return _Site("write", a=how(at, 2), flag=True)
        if name == "BINARY_OP":
            one, other = how(at, 1), how(at, 0)
            if is_plain(one) and is_plain(other):
                return None
            return _Site("binary", a=one, b=other, flag=(item.argrepr or "").endswith("="))
        if name in ("COMPARE_OP", "CONTAINS_OP"):
            one, other = how(at, 1), how(at, 0)
            if is_plain(one) and is_plain(other):
                return None
            return _Site("compare", a=one, b=other)
        if name in ("GET_ITER", "GET_YIELD_FROM_ITER"):
            return _Site("iterate", a=how(at, 0))
        if name == "SEND":
            found = how(at, 1 + _ABOVE, True)
            return _Site("send", a=found) if found[0] == "iter" else _Site("every", (_EVERY,))
        if name in _READ_TOP:
            return reads(how(at, 0))
        if name in ("FORMAT_SIMPLE", "CONVERT_VALUE"):
            return reads(how(at, 0), "deep")
        if name == "FORMAT_WITH_SPEC":
            return reads(how(at, 1), "deep")
        if name == "FOR_ITER":
            found = how(at, _ABOVE, True)
            end = index.get(value, len(steps))
            changed: set[str] = set()
            for inside in steps[at + 1 : end]:
                if inside.opname.startswith(("STORE_", "DELETE_")):
                    changed.update(inside.argval if isinstance(inside.argval, tuple) else (inside.argval,))
            # `b` is where the loop ends, for one that was under way before anyone looked, and
            # the flag says that what it goes through can no longer be told from its expression.
            return _Site("for", a=found, b=value, flag=bool(names_in(found) & changed))
        if is_enter(at):
            # Python 3.13 has one bytecode for this, and later ones look `__enter__` up first.
            return _Site("enter", a=how(at if name == "BEFORE_WITH" else at - 1, 0))
        if is_exit(at):
            return _Site("exit")
        if name in ("CALL", "CALL_KW"):
            extra = 1 if name == "CALL_KW" else 0
            lower, upper = how(at, number + 1 + extra), how(at, number + extra)
            callee: Any = upper if lower is _NULL else lower
            if callee is _FUNCTION or callee is _GENERATING:
                return None  # a function made on the spot, in the user's own code
            if callee in (_NULL, _SELF, _UNKNOWN_HOW):
                callee = None
            return _Site("call", a=callee, args=[how(at, depth + extra) for depth in range(number - 1, -1, -1)])
        if name == "CALL_FUNCTION_EX":
            extra = has_mapping(item)
            lower, upper = how(at, 2 + extra), how(at, 1 + extra)
            callee = upper if lower is _NULL else lower
            if callee in (_NULL, _SELF, _UNKNOWN_HOW):
                callee = None
            return _Site("call", a=callee, args=None)
        if name == "WITH_EXCEPT_START":
            return _Site("exit")
        return _Site("every", (_EVERY,))

    table: dict[int, _Site] = {}
    for at, item in enumerate(steps):
        found = site(at)
        if found is not None:
            table[item.offset] = found
    _link(table)
    return table


def _stores(step: Any, name: str) -> bool:
    return step.opname.startswith(("STORE_FAST", "DELETE_FAST")) and (step.argval == name or isinstance(step.argval, tuple) and name in step.argval)


def _sources(how: Any) -> Iterator[tuple[Any, ...]]:
    """The values made at a place of their own that a value is made of."""
    if how is None:
        return
    if how[0] in _MADE:
        yield how
    elif how[0] == "build":
        for part in how[1]:
            yield from _sources(part)
    elif how[0] == "each":
        yield from _sources(how[1])


def _link(table: dict[int, _Site]) -> None:
    """Marks the sites whose values later ones work on, and the last site that does."""
    last: dict[int, _Site] = {}
    for site in table.values():
        for how in (site.a, site.b if isinstance(site.b, tuple) else None, *(site.args or ())):
            for source in _sources(how):
                maker = table.get(source[-1])
                if maker is None:
                    continue
                maker.gives = source
                if source[0] != "iter":  # a loop reads that again and again
                    last[source[-1]] = site
    for offset, site in last.items():
        site.frees = (*site.frees, offset)
