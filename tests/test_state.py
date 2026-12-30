"""State a model keeps outside its file's variables, and calls that depend on more than state."""

import subprocess
import sys
import textwrap

import pytest

from pyv import PyvPythonError, check, load_model
from pyv.cli import main
from pyv.memory.state import freeze_live, freeze_state, restore


@pytest.fixture
def model(tmp_path):
    def write(source: str, name: str = "model.py") -> object:
        path = tmp_path / name
        path.write_text("from pyv import invariant\n" + textwrap.dedent(source))
        return path

    return write


def last(result):
    return result.violation.trace[-1].state


def test_variables_of_an_imported_file_are_state(model, capsys):
    model(
        """
        count = 0

        def add():
            global count
            count += 1
        """,
        "tracked_store.py",
    )
    path = model(
        """
        import tracked_store

        def bump():
            if tracked_store.count < 3:
                tracked_store.add()

        @invariant
        def small():
            return tracked_store.count < 3
        """
    )
    result = check(path)
    assert [step.label for step in result.violation.trace] == ["start", "bump()", "bump()", "bump()"]
    assert result.tracked == ["tracked_store.count"]
    assert main([str(path)]) == 12
    out = capsys.readouterr().out
    assert "4. bump()  tracked_store.count = 3" in out
    assert "Also kept as state, though not variables of this file: tracked_store.count" in out


def test_a_closure_variable_is_state(model):
    result = check(
        model(
            """
            def _counter():
                total = 0

                def step():
                    nonlocal total
                    if total < 3:
                        total += 1
                    return total

                return step

            _step = _counter()
            last = 0

            def bump():
                global last
                last = _step()

            @invariant
            def small():
                return last < 3
            """
        )
    )
    assert len(result.violation.trace) == 4
    assert result.tracked == ["total in _counter.step"]


def test_a_class_attribute_is_state(model):
    result = check(
        model(
            """
            class Ticket:
                issued = 0

                def __init__(self):
                    Ticket.issued += 1
                    self.number = Ticket.issued

            latest = None

            def issue():
                global latest
                if Ticket.issued < 3:
                    latest = Ticket()

            @invariant
            def few():
                return latest is None or latest.number < 3
            """
        )
    )
    assert len(result.violation.trace) == 4
    assert result.tracked == ["Ticket.issued"]


def test_an_attribute_set_on_a_function_is_state(model):
    result = check(
        model(
            """
            seen = False

            def bump():
                global seen
                bump.calls = getattr(bump, "calls", 0) + 1
                if bump.calls >= 2:
                    seen = True

            @invariant
            def never_seen():
                return not seen
            """
        )
    )
    # Two calls in a row, and no fewer: the count goes back when the search does.
    assert len(result.violation.trace) == 3
    assert result.tracked == ["bump.calls"]


def test_a_default_argument_that_is_changed_is_state(model):
    result = check(
        model(
            """
            size = 0

            def _keep(item, kept=[]):
                if len(kept) < 2:
                    kept.append(item)
                return len(kept)

            def push(item: bool):
                global size
                size = _keep(item)

            @invariant
            def small():
                return size < 2
            """
        )
    )
    assert len(result.violation.trace) == 3
    assert result.tracked == ["kept default of _keep"]


def test_a_variable_first_made_by_an_action_is_put_back(model):
    result = check(
        model(
            """
            count = 0

            def bump():
                global count, extra
                extra = True
                if count < 2:
                    count += 1

            def use():
                global count
                try:
                    extra
                except NameError:
                    return
                count = 9

            @invariant
            def fine():
                return count <= 9
            """
        )
    )
    # `use` from the start does nothing: `extra` isn't left over from another branch.
    assert result.ok
    assert result.distinct_states == 4
    assert result.tracked == ["extra"]


def test_one_object_under_two_names_stays_one_object(model):
    result = check(
        model(
            """
            class Box:
                def __init__(self):
                    self.items = 0

            box = Box()

            class Shelf:
                held = box

            def put():
                if Shelf.held.items < 2:
                    Shelf.held.items += 1

            @invariant
            def same():
                return Shelf.held is box and box.items <= 2
            """
        )
    )
    assert result.ok
    assert result.distinct_states == 3


def test_state_that_never_changes_is_not_shown(model, capsys):
    path = model(
        """
        settings = {"limit": 2}
        count = 0

        def bump():
            global count
            if count < settings["limit"]:
                count += 1

        @invariant
        def small():
            return count < 2
        """
    )
    assert check(path).tracked == []
    main([str(path)])
    assert "Also kept" not in capsys.readouterr().out


RANDOM = """
    import itertools

    value = -1

    def _tick(ticks=itertools.count()):
        return next(ticks)

    def roll():
        global value
        value = _tick()

    @invariant
    def fine():
        return True
    """


def test_a_call_that_depends_on_more_than_the_state_stops_the_run(model, capsys):
    path = model(RANDOM)
    with pytest.raises(PyvPythonError, match=r"roll\(\) gave two results from the same state: value = "):
        check(path)
    assert main([str(path)]) == 1
    assert "outside the state pyv keeps" in capsys.readouterr().err


def test_chance_and_the_clock_give_the_same_answers_on_every_call(model):
    result = check(
        model(
            """
            import os, random, time, uuid
            from pyv import assume

            seen = ()
            rolls = []

            @assume.max_calls(2)
            def roll():
                global seen
                seen = (random.randint(0, 10**9), time.time(), str(uuid.uuid4()), os.urandom(4))
                rolls.append(seen[0])

            @invariant
            def never_the_same_twice():
                return len(set(rolls)) == len(rolls)
            """
        )
    )
    # Made again from the same state a call draws the same numbers, or the run would have
    # stopped; the next call is dealt others.
    assert result.ok
    assert result.distinct_states == 3


def test_the_repeat_test_can_be_turned_off(model):
    path = model(RANDOM)
    with pytest.raises(Exception, match="stopped after 5 distinct states"):
        check(path, repeat=False, max_states=5)


def test_a_call_that_raises_only_the_second_time_stops_the_run(model):
    # Where a counter written in C has got to is kept by Python itself, where pyv can't see it.
    path = model(
        """
        import itertools

        done = False
        _TICKS = itertools.count()

        def write():
            global done
            if next(_TICKS):
                raise FileExistsError("made already")
            done = True

        @invariant
        def fine():
            return True
        """
    )
    with pytest.raises(PyvPythonError, match="ran once, then raised FileExistsError"):
        check(path)


def test_a_constant_that_changes_stops_the_run(model):
    path = model(
        """
        SEEN = []
        count = 0

        def bump():
            global count
            SEEN.append(count)
            if count < 2:
                count += 1

        @invariant
        def fine():
            return count <= 2
        """
    )
    with pytest.raises(PyvPythonError, match="SEEN changed during the run"):
        check(path)


def test_a_view_still_decides_what_counts_as_the_same_state(model):
    result = check(
        model(
            """
            from pyv import assume

            count = 0

            def bump():
                global count
                bump.calls = getattr(bump, "calls", 0) + 1
                if count < 2:
                    count += 1

            @assume.view
            def what_matters():
                return count

            @invariant
            def small():
                return count <= 2
            """
        )
    )
    assert result.ok
    assert result.distinct_states == 3


# State outside the model's own files, values that are equal and not the same, and copying.

from pyv import PyvUnsupportedError
from pyv.model import format_value
from pyv.memory.outside import MISSING


def labels(result):
    return [step.label for step in result.violation.trace]


@pytest.mark.parametrize("where", ["string", "builtins"])
def test_an_attribute_set_on_a_module_that_is_not_yours_is_state(model, capsys, where):
    path = model(
        f"""
        import {where}

        def go():
            {where}.pyv_probe = getattr({where}, "pyv_probe", 0) + 1

        @invariant
        def small():
            return getattr({where}, "pyv_probe", 0) < 3
        """
    )
    result = check(path)
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert result.tracked == [f"{where}.pyv_probe"]
    # It is taken away again when the check is over.
    assert not hasattr(__import__(where), "pyv_probe")
    assert main([str(path)]) == 12
    assert f"4. go()   {where}.pyv_probe = 3" in capsys.readouterr().out


def test_a_module_imported_inside_a_function_is_followed_too(model):
    result = check(
        model(
            """
            def go():
                import string
                string.pyv_probe = getattr(string, "pyv_probe", 0) + 1

            @invariant
            def small():
                import string
                return getattr(string, "pyv_probe", 0) < 3
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]


def test_a_name_written_into_the_builtins_dict_is_state(model):
    result = check(
        model(
            """
            def go():
                __builtins__["pyv_probe"] = __builtins__.get("pyv_probe", 0) + 1

            @invariant
            def small():
                return __builtins__.get("pyv_probe", 0) < 3
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]


def test_a_function_of_another_module_that_a_call_replaces_is_put_back(model):
    import os

    real = os.getpid
    result = check(
        model(
            """
            import os

            seen = 0

            def patch():
                os.getpid = lambda: 7

            def read():
                global seen
                seen = os.getpid()

            @invariant
            def never_seven():
                return seen != 7
            """
        )
    )
    assert labels(result) == ["start", "patch()", "read()"]
    assert os.getpid is real


def test_a_module_the_program_made_is_state(model, capsys):
    import sys

    path = model(
        """
        import sys, types

        sys.modules.setdefault("pyv_made_store", types.ModuleType("pyv_made_store")).n = 0

        def go():
            sys.modules["pyv_made_store"].n += 1

        @invariant
        def small():
            return sys.modules["pyv_made_store"].n < 3
        """
    )
    try:
        assert labels(check(path)) == ["start", "go()", "go()", "go()"]
        assert main([str(path)]) == 12
        assert "4. go()   pyv_made_store.n = 3" in capsys.readouterr().out
    finally:
        sys.modules.pop("pyv_made_store", None)


def test_a_module_made_by_a_call_is_state(model):
    import sys

    result = check(
        model(
            """
            import sys, types

            def make():
                if "pyv_made_later" not in sys.modules:
                    sys.modules["pyv_made_later"] = types.ModuleType("pyv_made_later")
                    sys.modules["pyv_made_later"].n = 0

            def bump():
                if "pyv_made_later" in sys.modules:
                    sys.modules["pyv_made_later"].n += 1

            @invariant
            def small():
                return "pyv_made_later" not in sys.modules or sys.modules["pyv_made_later"].n < 2
            """
        )
    )
    assert labels(result) == ["start", "make()", "bump()", "bump()"]
    assert "pyv_made_later" not in sys.modules


def test_the_working_directory_is_state(model, capsys, tmp_path, monkeypatch):
    import os

    monkeypatch.chdir(tmp_path)
    path = model(
        """
        import os

        moves = 0

        def leave():
            global moves
            if moves < 2:
                os.chdir("/")
                moves += 1

        def look():
            global moves
            if os.getcwd() == os.path.abspath("/"):  # on Windows, the top of a drive
                moves = 9

        @invariant
        def fine():
            return moves != 9
        """
    )
    result = check(path)
    assert labels(result) == ["start", "leave()", "look()"]
    assert result.tracked == ["os.getcwd()"]
    assert os.getcwd() == os.path.realpath(tmp_path)
    assert main([str(path)]) == 12
    assert f"os.getcwd() = {os.path.abspath('/')!r}" in capsys.readouterr().out
    assert os.getcwd() == os.path.realpath(tmp_path)


def test_a_file_that_is_only_read_is_fine(model, tmp_path):
    kept = tmp_path / "limit.txt"
    kept.write_text("3")
    result = check(
        model(
            f"""
            count = 0

            def bump():
                global count
                if count < int(open({str(kept)!r}).read()):
                    count += 1

            @invariant
            def small():
                return count < 3
            """
        )
    )
    assert labels(result) == ["start", "bump()", "bump()", "bump()"]


@pytest.mark.parametrize(
    "write",
    [
        "open(PLACE, 'a').write('x')",
        "pathlib.Path(PLACE).write_text('x')",
        "os.close(os.open(PLACE, os.O_WRONLY | os.O_CREAT))",
        "os.remove(PLACE)",
        "os.mkdir(PLACE + '.d')",
    ],
)
def test_a_call_that_changes_a_file_stops_the_run(model, tmp_path, write):
    kept = tmp_path / "kept.txt"
    kept.write_text("0")
    path = model(
        f"""
        import os, pathlib

        PLACE = {str(kept)!r}
        count = 0

        def bump():
            global count
            try:
                {write}
            except Exception:
                pass  # even a model that hides the error is stopped
            count = 1

        @invariant
        def fine():
            return True
        """
    )
    with pytest.raises(PyvUnsupportedError, match="pyv can't put a file back"):
        check(path)
    assert kept.read_text() == "0" and not (tmp_path / "kept.txt.d").exists()
    # Writing works again once the check is over.
    kept.write_text("1")


def test_writing_to_the_screen_or_a_log_is_not_writing_a_file(model, capsys):
    result = check(
        model(
            """
            import logging, os, sys

            count = 0

            def bump():
                global count
                print("to stdout")
                print("to stderr", file=sys.stderr)
                logging.getLogger("pyv-test").warning("logged")
                with open(os.devnull, "w") as nowhere:
                    nowhere.write("gone")
                if count < 2:
                    count += 1

            @invariant
            def small():
                return count < 3
            """
        )
    )
    assert result.ok and result.distinct_states == 3


ORDER = """
{setup}

def put_a():
    d.setdefault("a", 1)

def put_b():
    d.setdefault("b", 1)

@invariant
def a_first():
    return list(d)[:1] != ["b"] or len(d) < 2
"""


@pytest.mark.parametrize(
    "setup",
    ["d = {}", "import collections\nd = collections.OrderedDict()", "import collections\nd = collections.defaultdict(int)"],
)
def test_the_order_of_a_dict_is_part_of_the_state(model, setup):
    result = check(model(ORDER.format(setup=setup)))
    assert labels(result) == ["start", "put_b()", "put_a()"]
    assert result.distinct_states == 5


def test_a_set_has_no_order(model):
    result = check(
        model(
            """
            s = set()

            def put(item: bool):
                s.add(item)

            @invariant
            def fine():
                return True
            """
        )
    )
    assert result.distinct_states == 4


FLIP = """
{setup}
seen = ""

def one():
    global x
    x = {one}

def other():
    global x
    x = {other}

def read():
    global seen
    seen = {read}

@invariant
def never():
    return seen != {bad!r}
"""


@pytest.mark.parametrize(
    "setup, one, other, read, bad",
    [
        ("import math\nx = 1.0", "0.0", "-0.0", "str(math.copysign(1.0, x))", "-1.0"),
        ("x = 0", "1", "True", "repr(x)", "True"),
        ("x = 0", "2", "2.0", "repr(x)", "2.0"),
        ("import decimal\nx = 0", "decimal.Decimal('1')", "decimal.Decimal('1.0')", "str(x)", "1.0"),
        ("x = None", "[1]", "(1,)", "type(x).__name__", "tuple"),
        ("x = None", "{1}", "frozenset({1})", "type(x).__name__", "frozenset"),
        ("import collections\nx = None", "{}", "collections.defaultdict(int)", "type(x).__name__", "defaultdict"),
        ("import collections\nx = None", "[1]", "collections.deque([1])", "type(x).__name__", "deque"),
        ("import collections\nP = collections.namedtuple('P', 'a b')\nx = None", "(1, 2)", "P(1, 2)", "type(x).__name__", "P"),
        ("class Mine(str): pass\nx = None", "'k'", "Mine('k')", "type(x).__name__", "Mine"),
        ("x = range(5)", "range(0)", "range(1, 1)", "str(x.start)", "1"),
    ],
)
def test_values_that_are_equal_and_not_the_same_are_different_states(model, setup, one, other, read, bad):
    result = check(model(FLIP.format(setup=setup, one=one, other=other, read=read, bad=bad)))
    assert labels(result) == ["start", "other()", "read()"]


def test_a_state_that_holds_nan_is_the_same_state_each_time(model):
    result = check(
        model(
            """
            x = 0.0
            z = 0j

            def go():
                global x, z
                x = float("nan")
                z = complex("nan")

            @invariant
            def fine():
                return True
            """
        )
    )
    assert result.ok and result.distinct_states == 2


def test_a_class_that_copies_itself_wrongly_is_copied_field_by_field(model):
    result = check(
        model(
            """
            import copy

            class Box:
                def __init__(self):
                    self.n = 0
                    self.items = []

                def __deepcopy__(self, memo):
                    return Box()

                def __copy__(self):
                    return Box()

                def __reduce__(self):
                    return (Box, ())

                def __getstate__(self):
                    return {}

                def __eq__(self, other):
                    return True

                __hash__ = None

            box = Box()
            copies = 0

            def go():
                global copies
                box.n += 1
                box.items.append(box.n)
                # What the class says about copying still holds for the model's own code.
                copies = copy.deepcopy(box).n

            @invariant
            def small():
                return box.n < 3
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert last(result)["box"].items == [1, 2, 3]
    assert last(result)["copies"] == 0


def test_objects_that_add_to_built_in_types_keep_what_they_hold_and_their_fields(model):
    result = check(
        model(
            """
            class Bag(list):
                def __init__(self, *items):
                    raise RuntimeError("not called to make a copy")

            class Named(dict):
                __slots__ = ("__label",)

                def set(self, label):
                    self.__label = label

                def get_label(self):
                    return self.__label

            bag = list.__new__(Bag)
            bag.limit = 0
            named = Named()
            named.set("")

            def go():
                bag.append(len(bag))
                bag.limit += 1
                named[len(named)] = 1
                named.set(named.get_label() + "x")

            @invariant
            def small():
                return not (len(bag) == 3 and bag.limit == 3 and len(named) == 3 and named.get_label() == "xxx")
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]


def test_what_a_thread_local_holds_is_state(model, capsys):
    path = model(
        """
        import threading

        tl = threading.local()
        tl.n = 0

        def go():
            tl.n += 1

        @invariant
        def small():
            return tl.n < 3
        """
    )
    result = check(path)
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert not any("tl" in note for note in load_model(path).notes)
    assert main([str(path)]) == 12
    assert "4. go()   tl in this thread = {'n': 3}" in capsys.readouterr().out


def test_what_a_context_variable_holds_is_state(model, capsys):
    path = model(
        """
        import contextvars

        cv = contextvars.ContextVar("cv", default=0)

        class Request:
            user = contextvars.ContextVar("user", default="nobody")

        def go():
            cv.set(cv.get() + 1)
            Request.user.set("someone")

        @invariant
        def small():
            return cv.get() < 3
        """
    )
    result = check(path)
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert result.tracked == ["Request.user.get()", "cv.get()"]
    assert not any("ContextVar" in note for note in load_model(path).notes)
    assert main([str(path)]) == 12
    out = capsys.readouterr().out
    assert "cv.get() = 3" in out and "Request.user.get() = 'someone'" in out


def test_a_context_variable_that_cannot_be_put_back_stops_the_run(model):
    path = model(
        """
        import contextvars

        cv = contextvars.ContextVar("cv")

        def go():
            cv.set(cv.get(0) + 1)

        @invariant
        def small():
            return cv.get(0) < 3
        """
    )
    with pytest.raises(PyvUnsupportedError, match="can't put the ContextVar cv back to having no value"):
        check(path)


def test_a_variable_that_is_deleted_is_a_state(model, capsys):
    path = model(
        """
        x = 0
        y = 0

        def drop():
            global x
            del x

        def read():
            global y
            y = x + 1

        @invariant
        def fine():
            return True
        """
    )
    result = check(path)
    assert labels(result)[:2] == ["start", "drop()"]
    assert "NameError" in result.violation.message
    assert main([str(path)]) == 12
    assert "2. drop()  no x\n" in capsys.readouterr().out


def test_a_variable_that_is_deleted_and_made_again_is_followed(model):
    result = check(
        model(
            """
            x = 0
            y = 0

            def drop():
                global x
                if "x" in globals():
                    del x

            def make():
                global x
                x = 5

            def read():
                global y
                if "x" in globals():
                    y = x + 1

            @invariant
            def fine():
                return True
            """
        )
    )
    # x is 0, 5 or deleted, and y is 0, 1 or 6: eight of the nine can be reached.
    assert result.ok and result.distinct_states == 8


def test_a_thread_kept_in_a_list_is_an_error_that_names_it(model):
    # One that was started and has ended is a record of a thread, which is data. One that is
    # still to start is a thread, which can't be copied.
    path = model(
        """
        import threading

        waiting = []

        def plan():
            if len(waiting) < 2:
                waiting.append(threading.Thread(target=lambda: None))

        @invariant
        def fine():
            return True
        """
    )
    with pytest.raises(PyvUnsupportedError, match="can't keep waiting in a model's state: it holds a Thread"):
        check(path)


@pytest.mark.parametrize(
    "made, name",
    [("(n for n in range(9))", "generator"), ("iter([1, 2, 3])", "list_iterator"), ("__import__('itertools').count()", "count")],
)
def test_a_generator_or_iterator_is_one_clear_error(model, made, name):
    message = f"can't keep source .* holds an? {name}, and a generator or an iterator can't be rewound"
    start = model(
        f"""
        source = {made}
        last = 0

        def step():
            global last
            last = next(source)

        @invariant
        def small():
            return last < 3
        """
    )
    with pytest.raises(PyvUnsupportedError, match=message):
        check(start)
    later = model(
        f"""
        source = None
        last = 0

        def step():
            global last, source
            if source is None:
                source = {made}
            last = next(source)

        @invariant
        def small():
            return last < 3
        """,
        "later.py",
    )
    with pytest.raises(PyvUnsupportedError, match=message):
        check(later)


def test_more_kinds_of_value_are_state(model):
    import random

    result = check(
        model(
            """
            import array, collections, io, random, re

            raw = bytearray(b"a")
            numbers = array.array("i", [1])
            spin = 1j
            span = range(1)
            pattern = re.compile("a")
            text = io.StringIO()
            dice = random.Random(1)
            rolls = []
            queue = collections.deque(maxlen=2)

            def go():
                global spin, span, pattern
                raw.append(len(raw))
                numbers.append(len(numbers))
                spin = spin * 1j
                span = range(len(raw))
                pattern = re.compile("a" * len(raw))
                text.write("x")
                rolls.append(dice.randint(0, 9))
                queue.append(len(raw))

            @invariant
            def small():
                return len(raw) < 4
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]
    state = last(result)
    assert state["raw"] == bytearray(b"a\x01\x02\x03") and list(state["numbers"]) == [1, 1, 2, 3]
    assert state["text"].getvalue() == "xxx" and list(state["queue"]) == [3, 4]
    assert state["pattern"].pattern == "aaaa" and state["span"] == range(4)
    # The dice are rewound with the rest, so they give what a fresh one gives.
    dice = random.Random(1)
    assert state["rolls"] == [dice.randint(0, 9) for _ in range(3)]


def test_a_class_kept_in_a_variable_is_state(model):
    result = check(
        model(
            """
            class Small:
                limit = 1

            class Large:
                limit = 9

            chosen = None
            count = 0

            def choose(large: bool):
                global chosen
                chosen = Large if large else Small

            def bump():
                global count
                if chosen is not None and count < chosen.limit:
                    count += 1

            @invariant
            def small():
                return count < 2
            """
        )
    )
    assert labels(result) == ["start", "choose(True)", "bump()", "bump()"]


def test_a_class_made_by_a_call_is_the_same_class_each_time_it_is_made(model):
    result = check(
        model(
            """
            thing = None
            n = 0

            def go():
                global thing, n

                class Local:
                    v = n

                thing = Local
                n += 1

            @invariant
            def small():
                return n < 3
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert last(result)["thing"].v == 2


def test_which_function_a_name_holds_is_state(model):
    result = check(
        model(
            """
            def _one():
                return 1

            def _two():
                return 2

            _pick = _one
            out = 0

            def swap():
                global _pick
                _pick = _two

            def use():
                global out
                out = _pick()

            @invariant
            def never_two():
                return out != 2
            """
        )
    )
    assert labels(result) == ["start", "swap()", "use()"]
    assert result.tracked == ["_pick"]


def test_weak_references_lead_to_the_copies(model, capsys):
    path = model(
        """
        import weakref

        class Node:
            def __init__(self, parent=None):
                self.parent = weakref.ref(parent) if parent else None
                self.kids = []
                self.v = 0

        root = Node()
        root.kids.append(Node(root))
        known = weakref.WeakValueDictionary()
        seen = weakref.WeakSet()

        def go():
            root.kids[0].parent().v += 1
            known[root.v] = root
            seen.add(root.kids[0])

        @invariant
        def small():
            return root.v < 3

        @invariant
        def one_root():
            return all(node is root for node in known.values()) and all(node is root.kids[0] for node in seen)
        """
    )
    result = check(path)
    assert result.violation.name == "small" and labels(result) == ["start", "go()", "go()", "go()"]
    assert main([str(path)]) == 12
    out = capsys.readouterr().out
    assert "kids=[Node(parent=weakref(<Node ...>), kids=[], v=0)], v=3)" in out and " at 0x" not in out


def test_a_value_that_holds_itself_is_printed(model, capsys):
    path = model(
        """
        class Node:
            def __init__(self):
                self.next = self
                self.v = 0

        n = Node()
        ring = [0]
        ring.append(ring)
        table = {"n": n}
        table["me"] = table

        def go():
            n.v += 1
            ring[0] += 1

        @invariant
        def small():
            return n.v < 2
        """
    )
    assert main([str(path)]) == 12
    out = capsys.readouterr().out
    assert "3. go()   n = Node(next=<Node ...>, v=2), ring = [2, ...], table = {'n': Node(next=<Node ...>, v=2), 'me': ...}" in out


def test_objects_inside_lists_are_printed_by_their_fields():
    class Thing:
        def __init__(self, n):
            self.n = n

    assert format_value([Thing(1), (Thing(2),), {"k": Thing(3)}]) == "[Thing(n=1), (Thing(n=2),), {'k': Thing(n=3)}]"
    plain = [1, "a", (2,), {3: 4}, {5}, set(), frozenset({6}), (), []]
    assert format_value(plain) == repr(plain)
    assert format_value(MISSING) == "<deleted>"


def test_a_function_made_afresh_by_a_call_keeps_its_values_in_the_same_place(model):
    # Each call makes a new function with a new variable inside it. Made twice from the same
    # state, the two are the same state, and the variable is one place under one name.
    result = check(
        model(
            """
            _read = lambda: 0
            n = 0

            def go():
                global _read, n
                n += 1
                kept = n
                _read = lambda: kept

            @invariant
            def small():
                return _read() < 3
            """
        )
    )
    assert labels(result) == ["start", "go()", "go()", "go()"]
    assert result.tracked == ["_read", "kept in go.<lambda>"]


def test_a_class_made_afresh_by_a_call_keeps_its_attributes_in_the_same_place(model):
    result = check(
        model(
            """
            def _make(start):
                class Kind:
                    count = start

                return Kind

            _kind = _make(0)
            out = 0

            def bump():
                global out
                _kind.count += 1
                out = _kind.count

            def fresh():
                global _kind
                _kind = _make(5)

            @invariant
            def never_eight():
                return out != 8
            """
        )
    )
    assert labels(result) == ["start", "fresh()", "bump()", "bump()", "bump()"]


def test_a_function_in_a_trace_is_printed_without_its_address():
    def one():
        return 1

    assert format_value([one]) == "[<function test_a_function_in_a_trace_is_printed_without_its_address.<locals>.one>]"


# What is one thing under two names, and what a restore keeps the same


def test_two_names_for_one_object_are_not_two_equal_objects(model):
    source = """
        class Task:
            def __init__(self):
                self.done = False
        tasks = [Task(), Task()]
        current = tasks[0]
        def advance():
            global current
            current = tasks[1]
        def finish():
            current.done = True
        @invariant
        def in_order():
            return not (tasks[1].done and not tasks[0].done)
        """
    result = check(model(source))
    assert labels(result) == ["start", "advance()", "finish()"]


def test_a_list_shared_by_two_names_and_two_equal_lists_are_two_states(model):
    source = """
        a = [0]
        b = a
        def split():
            global b
            b = list(a)
        def bump():
            if a[0] < 1:
                a[0] += 1
        @invariant
        def together():
            return a[0] == b[0]
        """
    assert labels(check(model(source))) == ["start", "split()", "bump()"]


def test_an_object_is_the_same_object_in_every_state(model):
    # A dict keyed by `id()` only works when putting a state back keeps each object the one it was.
    source = """
        class Job:
            def __init__(self, name):
                self.name = name
        jobs = [Job("a"), Job("b")]
        owner = {id(job): None for job in jobs}
        def claim():
            owner[id(jobs[0])] = "me"
        def rename():
            jobs[1].name = "c"
        @invariant
        def every_job_listed():
            return all(id(job) in owner for job in jobs) and len(owner) == 2
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 4


def test_a_sentinel_in_capitals_is_the_same_object_after_a_restore(model):
    source = """
        class _Unset:
            pass
        UNSET = _Unset()
        value = UNSET
        slots = {"a": UNSET}
        def fill():
            global value
            if value is UNSET:
                value = 1
                slots["a"] = 1
        def clear():
            global value
            value = UNSET
            slots["a"] = UNSET
        @invariant
        def never_lost():
            return (value is UNSET or value == 1) and (slots["a"] is UNSET or slots["a"] == 1)
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 2


def test_a_plain_object_used_as_a_marker_is_state(model):
    source = """
        _missing = object()
        cache = {"a": _missing}
        hits = 0
        def load():
            global hits
            if cache["a"] is _missing:
                cache["a"] = 1
                hits += 1
        @invariant
        def once():
            return hits <= 1
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 2


def test_a_variable_that_comes_to_hold_a_module_is_state(model):
    source = """
        import json
        codec = None
        def choose():
            global codec
            codec = json
        @invariant
        def never_module():
            return codec is None
        """
    result = check(model(source))
    assert labels(result) == ["start", "choose()"]
    assert "_Watched" not in format_value(result.violation.trace[-1].state["codec"])


def test_a_module_looks_like_a_module_to_the_model(model):
    source = """
        import json, types
        seen = None
        def look():
            global seen
            seen = (type(json).__name__, isinstance(json, types.ModuleType), json.__class__ is types.ModuleType, repr(type(json)))
        @invariant
        def ordinary():
            return seen in (None, ("module", True, True, "<class 'module'>"))
        """
    assert check(model(source)).ok


# Names in capitals


def test_a_name_in_capitals_that_a_function_sets_is_state(model):
    source = """
        _CONN = None
        used = False
        def connect():
            global _CONN
            _CONN = "open"
        def use():
            global used
            if _CONN is not None:
                used = True
        @invariant
        def never_used():
            return not used
        """
    result = check(model(source))
    assert labels(result) == ["start", "connect()", "use()"]
    assert result.violation.trace[1].state["_CONN"] == "open"


def test_a_counter_in_capitals_is_state(model):
    source = """
        N = 0
        def bump():
            global N
            if N < 5:
                N += 1
        @invariant
        def small():
            return N < 3
        """
    assert labels(check(model(source))) == ["start", "bump()", "bump()", "bump()"]


def test_a_constant_changed_and_changed_back_stops_the_run_and_names_the_call(model):
    source = """
        LOCKED = set()
        log = 0
        def lock():
            global log
            LOCKED.add("a")
            log = len(LOCKED)
            LOCKED.discard("a")
        def flip():
            LOCKED.add("b")
        @invariant
        def fine():
            return True
        """
    with pytest.raises(PyvPythonError, match=r"LOCKED changed during the run: flip\(\) changed it"):
        check(model(source))


# State in places a scan used to miss


@pytest.mark.parametrize(
    "holder, read",
    [
        ("class Outer:\n    class Inner:\n        count = 0", "Outer.Inner.count"),
        ("def _make():\n    class Kind:\n        count = 0\n    return Kind\n_kind = _make()\nclass Holder:\n    kind = _kind", "Holder.kind.count"),
        ("import enum\nclass Colour(enum.Enum):\n    RED = [0]\nclass _View:\n    @property\n    def count(self):\n        return Colour.RED.value[0]\n    @count.setter\n    def count(self, value):\n        Colour.RED.value[0] = value\nview = _View()", "view.count"),
    ],
    ids=["nested class", "class made in a function", "enum member's value"],
)
def test_state_kept_out_of_the_way_is_found(model, holder, read):
    source = holder + f"""
def bump():
    if {read} < 5:
        {read} += 1
@invariant
def small():
    return {read} < 3
"""
    assert labels(check(model(source))) == ["start", "bump()", "bump()", "bump()"]


def test_a_variable_whose_name_starts_with_two_underscores_is_state(model):
    source = """
        __count = 0
        def bump():
            global __count
            if __count < 5:
                __count += 1
        @invariant
        def small():
            return __count < 3
        """
    assert labels(check(model(source))) == ["start", "bump()", "bump()", "bump()"]


def test_an_attribute_taken_off_a_class_as_another_is_put_on_is_seen(model):
    source = """
        class Box:
            a = 0
        def swap():
            if hasattr(Box, "a"):
                del Box.a
                Box.b = 1
        def bump():
            if hasattr(Box, "b") and Box.b < 5:
                Box.b += 1
        @invariant
        def small():
            return getattr(Box, "b", 0) < 3
        """
    assert labels(check(model(source))) == ["start", "swap()", "bump()", "bump()"]


def test_what_a_descriptor_on_a_class_keeps_is_state(model):
    source = """
        class Counted:
            def __init__(self):
                self.reads = 0
            def __get__(self, owner, kind=None):
                self.reads += 1
                return self.reads
        class Box:
            value = Counted()
        box = Box()
        last = 0
        def read():
            global last
            if last < 5:
                last = box.value
        @invariant
        def small():
            return last < 3
        """
    assert labels(check(model(source))) == ["start", "read()", "read()", "read()"]


@pytest.mark.parametrize(
    "setup, call",
    [
        ("def _next(*, seen=[]):\n    seen.append(1)\n    return len(seen)", "_next()"),
        ("import functools\ndef _add(seen):\n    seen.append(1)\n    return len(seen)\n_next = functools.partial(_add, [])", "_next()"),
        ("class _Bag:\n    def __init__(self):\n        self.seen = []\n    def add(self):\n        self.seen.append(1)\n        return len(self.seen)\n_next = _Bag().add", "_next()"),
        ("def _counter():\n    seen = []\n    def add():\n        seen.append(1)\n        return len(seen)\n    return add\n_all = [_counter()]", "_all[0]()"),
        ("import functools\ndef _add(seen):\n    seen.append(1)\n    return len(seen)\n_all = {'next': functools.partial(_add, [])}", "_all['next']()"),
        ("class _Bag:\n    def add(self, seen=[]):\n        seen.append(1)\n        return len(seen)\n_bag = _Bag()", "_bag.add()"),
    ],
    ids=["keyword default", "partial", "bound method", "closure in a list", "partial in a dict", "method default"],
)
def test_a_list_reached_only_through_a_function_is_state(model, setup, call):
    source = setup + f"""
size = 0
def push():
    global size
    if size < 5:
        size = {call}
@invariant
def small():
    return size < 3
"""
    result = check(model(source))
    assert labels(result) == ["start", "push()", "push()", "push()"]
    assert result.violation.trace[-1].state["size"] == 3


def test_a_file_of_the_project_first_imported_by_a_call_is_state(model):
    model("count = 0\n", "late_helper.py")
    source = """
        out = 0
        def bump():
            global out
            import late_helper
            if late_helper.count < 5:
                late_helper.count += 1
            out = late_helper.count
        @invariant
        def small():
            return out < 3
        """
    assert labels(check(model(source))) == ["start", "bump()", "bump()", "bump()"]


# Sets


def test_two_sets_with_the_same_items_in_another_order_are_two_states(model):
    source = """
        s = set()
        out = None
        def small_first():
            if not s:
                s.add(0)
                s.add(8)
        def big_first():
            if not s:
                s.add(8)
                s.add(0)
        def take():
            global out
            if len(s) == 2:
                out = next(iter(s))
        @invariant
        def never_eight():
            return out != 8
        """
    assert labels(check(model(source))) == ["start", "big_first()", "take()"]


def test_a_set_put_back_gives_its_items_in_the_order_it_did(model):
    source = """
        s = set()
        out = None
        def fill():
            if not s:
                s.update(range(100))
                for k in range(100):
                    if k not in (2, 33):
                        s.discard(k)
        def take():
            global out
            if s:
                out = next(iter(s))
        @invariant
        def takes_two():
            return out in (None, 2)
        """
    assert check(model(source)).ok


def test_a_run_that_goes_through_a_set_of_strings_says_which_order_it_checked(model):
    source = """
        names = {"alpha", "beta", "gamma"}
        first = ""
        def pick():
            global first
            first = next(iter(names))
        @invariant
        def fine():
            return True
        """
    assert any("PYTHONHASHSEED" in line for line in check(model(source)).assumed)
    assert check(model("n = 0\ndef go():\n    global n\n    n = 1\n")).notes == []


# Caches and registries that Python keeps out of sight


def test_what_lru_cache_remembers_is_state(model):
    source = """
        import functools
        level = 0
        stale = False
        @functools.lru_cache(maxsize=None)
        def _cost(key):
            return level
        def raise_level():
            global level
            if level < 2:
                level += 1
        def read():
            global stale
            stale = _cost("k") != level
        @invariant
        def fresh():
            return not stale
        """
    # Only reading before the level goes up leaves the old answer behind.
    assert labels(check(model(source))) == ["start", "read()", "raise_level()", "read()"]


def test_a_cache_stands_in_for_the_one_python_makes():
    from pyv.memory import caches

    with caches.held():
        import functools

        calls = []

        def square(n, *, plus=0):
            calls.append(n)
            return n * n + plus

        library = eval(compile("lambda n: n", functools.__file__, "eval"))
        plain = functools.lru_cache(maxsize=2)(library)
        assert type(plain).__name__ == "_lru_cache_wrapper"  # not the user's file: left alone
        assert type(functools.lru_cache(square)) is caches.Cached
    kept = caches.Cached(square, 2, False, True)
    assert [kept(1), kept(2), kept(1), kept(3), kept(2)] == [1, 4, 1, 9, 4]
    assert calls[-4:] == [1, 2, 3, 2]  # 2 was the one used longest ago when 3 came
    info = kept.cache_info()
    assert (info.hits, info.misses, info.maxsize, info.currsize) == (1, 4, 2, 2)
    assert kept.__wrapped__ is square and kept.__name__ == "square"
    assert kept(2, plus=1) == 5 and kept.cache_parameters() == {"maxsize": 2, "typed": False}
    kept.cache_clear()
    assert kept.cache_info().currsize == 0
    typed = caches.Cached(square, None, True, True)
    assert (typed(1), typed(1.0), typed.cache_info().misses) == (1, 1.0, 2)


def test_a_cache_on_a_method_is_handed_the_object(model):
    source = """
        import functools
        class Shop:
            def __init__(self):
                self.rate = 1
            @functools.cache
            def price(self, item):
                return self.rate * 10
        shop = Shop()
        seen = 0
        def look():
            global seen
            seen = shop.price("tea")
        def dearer():
            if shop.rate < 2:
                shop.rate += 1
        @invariant
        def never_twenty():
            return seen != 20
        """
    assert labels(check(model(source))) == ["start", "dearer()", "look()"]


def test_what_singledispatch_has_registered_is_state(model):
    source = """
        import functools
        @functools.singledispatch
        def _show(value):
            return "generic"
        out = "generic"
        def register():
            _show.register(int, lambda value: "int")
        def show():
            global out
            out = _show(1)
        @invariant
        def generic():
            return out == "generic"
        """
    # Showing without registering first finds nothing: what one call registers must not leak.
    assert labels(check(model(source))) == ["start", "register()", "show()"]


# Chance, and settings of the interpreter


def test_two_calls_in_a_row_are_dealt_different_numbers(model):
    source = """
        import random, uuid, secrets, os
        made = []
        def create():
            if len(made) < 2:
                made.append((str(uuid.uuid4()), random.random(), secrets.token_hex(4), os.urandom(2), random.choice(range(10**6))))
        @invariant
        def none_alike():
            return len(made) < 2 or all(one != other for one, other in zip(*made))
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 3


def test_the_precision_of_decimal_set_by_a_call_goes_with_the_state(model):
    source = """
        import decimal
        out = decimal.Decimal(1)
        def coarse():
            decimal.getcontext().prec = 3
        def divide():
            global out
            out = decimal.Decimal(1) / decimal.Decimal(3)
        @invariant
        def precise():
            return out == 1 or len(str(out)) > 10
        """
    result = check(model(source))
    assert labels(result) == ["start", "coarse()", "divide()"]
    import decimal

    assert decimal.getcontext().prec == 28


def test_numbers_of_different_kinds_are_different_states():
    import decimal, fractions

    from pyv.memory.values import freeze

    zeros = [0, 0.0, 0j, decimal.Decimal("0"), fractions.Fraction(0), False]
    assert len({freeze(zero) for zero in zeros}) == len(zeros)
    assert freeze(decimal.Decimal("2")) != freeze(fractions.Fraction(2))
    assert freeze(decimal.Decimal("1.0")) != freeze(decimal.Decimal("1.00"))


# Printing, arguments and finalizers


def test_a_repr_that_raises_does_not_lose_the_trace(model):
    source = """
        class Order:
            def __init__(self):
                self.n = 0
                self.customer = None
            def __repr__(self):
                return "Order for " + self.customer.name
        order = Order()
        def inc():
            order.n += 1
        @invariant
        def small():
            return order.n < 2
        """
    result = check(model(source))
    assert format_value(result.violation.trace[-1].state["order"]) == "Order(n=2, customer=None)"

    class Bad:
        __slots__ = ()

        def __repr__(self):
            raise ValueError("no")

    assert format_value([Bad()]) == "[<Bad>]"


@pytest.mark.parametrize(
    "hint, change",
    [("list[int]", "xs.append(1)"), ("list[int]", "xs.sort()"), ("list[int]", "xs.clear()")],
)
def test_a_call_that_changes_what_it_is_handed_is_handed_its_own_each_time(model, hint, change):
    source = f"""
        longest = 0
        def take(xs: {hint}):
            global longest
            {change}
            longest = max(longest, len(xs))
        @invariant
        def fine():
            return True
        """
    result = check(model(source))
    assert result.ok


def test_an_argument_is_printed_as_it_was_handed_over(model):
    source = """
        from dataclasses import dataclass
        from typing import Literal
        @dataclass
        class Req:
            tries: Literal[1, 2]
        worst = 0
        def handle(r: Req):
            global worst
            r.tries += 10
            worst = max(worst, r.tries)
        @invariant
        def low():
            return worst < 12
        """
    result = check(model(source))
    assert labels(result) == ["start", "handle(Req(tries=2))"]


def test_a_finalizer_runs_in_the_call_that_drops_the_object(model):
    source = """
        freed = 0
        class Res:
            def __del__(self):
                global freed
                freed += 1
        held = [Res()]
        def drop():
            held.clear()
        def make():
            if not held and freed < 2:
                held.append(Res())
        @invariant
        def few():
            return freed < 2
        """
    assert labels(check(model(source))) == ["start", "drop()", "make()", "drop()"]


def test_settings_of_the_interpreter_changed_by_a_call_go_with_the_state(model):
    source = """
        import logging, sys, warnings
        log = logging.getLogger("shop")
        seen = (0, "", False, 0)
        def louder():
            log.setLevel(logging.DEBUG)
        def deeper():
            sys.setrecursionlimit(5000)
        def named():
            if sys.argv[-1] != "--fast":
                sys.argv.append("--fast")
        def look():
            global seen
            seen = (log.level, sys.argv[-1], sys.getrecursionlimit() == 5000)
        @invariant
        def not_all_three():
            return seen != (10, "--fast", True)
        """
    import logging, sys

    limit, arguments = sys.getrecursionlimit(), list(sys.argv)
    result = check(model(source))
    # Each is found only after the call that sets it: none leaks into a state reached without it.
    assert sorted(labels(result)[1:4]) == ["deeper()", "louder()", "named()"] and labels(result)[4] == "look()"
    assert (sys.getrecursionlimit(), sys.argv, logging.getLogger("shop").level) == (limit, arguments, 0)


def test_a_class_attribute_set_with_setattr_is_state(model):
    source = """
        class Cfg:
            limit = 1
        x = 0
        def loosen():
            setattr(Cfg, "limit", 100)
        def put(n: int):
            global x
            if 0 <= n <= Cfg.limit:
                x = n
        @invariant
        def small():
            return x <= 1
        """
    assert labels(check(model(source))) == ["start", "loosen()", "put(2)"]


def test_a_type_on_a_variable_that_names_nothing_is_an_error(model):
    source = """
        from typing import Annotated
        x: "Undefined" = 0
        y: Annotated[int, lambda n: n >= 0] = 0
        def step(n: int):
            global y
            y = abs(n)
        """
    with pytest.raises(PyvPythonError, match="can't work out the type written on x .*Undefined"):
        check(model(source))


# Objects of classes that aren't the user's


def test_the_order_of_an_ordered_dict_is_kept_and_tells_states_apart(model):
    source = """
        from collections import OrderedDict
        d = OrderedDict(a=1, b=2)
        d.hits = 0
        def touch_a():
            d.move_to_end("a")
        def touch_b():
            d.move_to_end("b")
        def hit():
            if d.hits < 1:
                d.hits += 1
        @invariant
        def a_is_first_or_hit():
            return next(iter(d)) == "a" or d.hits == 0
        """
    result = check(model(source))
    assert sorted(labels(result)[1:]) == ["hit()", "touch_a()"]


def test_a_library_object_is_copied_field_by_field_and_not_as_it_pickles(model):
    # `Counted` stands for a library's class: one whose `__reduce__` leaves a field out.
    model(
        '''
        class Counted:
            def __init__(self):
                self.load, self.items = 1000, []
            def __reduce__(self):
                return (Counted, ())
            def __setstate__(self, state):
                raise RuntimeError("code of the class, run by a copy")
        ''',
        "site_lib.py",
    )
    source = """
        import site_lib
        site_lib.__file__ = site_lib.__file__.replace("site_lib", "site-packages/site_lib")
        box = site_lib.Counted()
        box.load = 2
        def add():
            if len(box.items) < 2:
                box.items.append(1)
        @invariant
        def load_is_kept():
            return box.load == 2
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 3


def test_a_library_object_that_can_be_called_is_state(model):
    source = """
        from unittest.mock import Mock
        mock = Mock()
        n = 0
        def hit():
            global n
            if n < 2:
                n += 1
                mock()
        @invariant
        def counted():
            return mock.call_count == n
        """
    loaded = load_model(model(source))
    assert loaded.state_names == ("mock", "n")
    assert check(loaded).ok


def test_a_library_object_in_a_list_is_printed_by_its_fields():
    from string import Template

    assert format_value([Template("a")]) == "[Template(template='a')]"


def test_a_lock_inside_an_object_is_state_while_nobody_holds_it(model):
    source = """
        import threading
        class Store:
            def __init__(self):
                self.lock = threading.RLock()
                self.items = []
                {extra}
            def add(self):
                with self.lock:
                    if len(self.items) < 2:
                        self.items.append(1)
            def grab(self):
                self.lock.acquire()
        store = Store()
        def add():
            store.add()
        {action}
        @invariant
        def few():
            return len(store.items) < 2
        """
    assert labels(check(model(source.format(extra="", action="")))) == ["start", "add()", "add()"]
    held = source.format(extra="", action="def grab():\n            store.grab()")
    with pytest.raises(Exception, match="holds a lock that is still held when a call is over"):
        check(model(held))


def test_a_function_with_some_arguments_filled_in_is_state_as_a_field(model):
    source = """
        import functools
        class Door:
            def __init__(self):
                self.state = "shut"
                self.open = functools.partial(self.to, "open")
            def to(self, state):
                self.state = state
        door = Door()
        def open():
            door.open()
        @invariant
        def shut():
            return door.state == "shut"
        """
    assert labels(check(model(source))) == ["start", "open()"]


def test_an_object_that_holds_random_choice_does_not_take_the_generator_into_the_state(model):
    source = """
        import random
        class Picker:
            def __init__(self):
                self.choice = random.choice
                self.last = None
        picker = Picker()
        def pick():
            picker.last = picker.choice(["a", "a"])
        @invariant
        def fine():
            return True
        """
    assert check(model(source)).distinct_states == 2


def test_a_ring_of_objects_is_state_like_any_other(model):
    source = """
        class Node:
            def __init__(self, value):
                self.value, self.next = value, None
        a, b = Node(0), Node(0)
        a.next, b.next = b, a
        def bump():
            if a.next.value < 3:
                a.next.value += 1
        @invariant
        def linked():
            return a.next.next is a and b.value < 3
        """
    assert labels(check(model(source))) == ["start", "bump()", "bump()", "bump()"]


def test_a_clock_taken_as_a_default_argument_is_held_still(model):
    model("import time\ndef stamp(clock=time.monotonic):\n    return clock()\nfrom time import perf_counter as tick\n", "clock_lib.py")
    source = """
        import clock_lib
        last = None
        def stamp():
            global last
            last = (clock_lib.stamp(), clock_lib.tick())
        """
    # The real clock would give another time on the call made again, and stop the run.
    result = check(model(source))
    assert result.ok and result.distinct_states == 2


def test_a_variable_left_out_of_the_state_that_a_call_changes_stops_the_run(model):
    source = """
        import sqlite3
        from types import SimpleNamespace
        feed = SimpleNamespace(connection=sqlite3.connect(":memory:"), sent=[])
        n = 0
        def send():
            global n
            feed.sent.append(1)
            n = 1
        """
    loaded = load_model(model(source))
    assert "feed" not in loaded.state_names and "feed is a SimpleNamespace" in loaded.notes[0]
    with pytest.raises(PyvPythonError, match=r"feed is not part of the state.*send\(\) changed it"):
        check(loaded)


def test_an_object_that_passes_itself_off_as_another_is_refused_by_name(model):
    source = """
        class Proxy:
            def __init__(self, inner):
                object.__setattr__(self, "_inner", inner)
            @property
            def __dict__(self):
                return self._inner.__dict__
            @property
            def __class__(self):
                return type(self._inner)
        proxy = Proxy([])
        def step():
            pass
        """
    with pytest.raises(PyvUnsupportedError, match="can't keep proxy in a model's state: it holds a Proxy"):
        check(model(source))


# How a state is written down for the processes that share a search. These tests do both ends
# in one process.

CARRIED = """
    import collections
    import functools
    import types
    from typing import Annotated
    class Lossy:
        def __init__(self):
            self.seen = []
            self.limit = 1000
        def __reduce__(self):
            return (Lossy, ())
    class Silent:
        def __init__(self):
            self.items = [1]
        def __getstate__(self):
            return {"items": "gone"}
        def __setstate__(self, state):
            self.items = "changed"
    class Stubborn(Silent):
        def __reduce_ex__(self, protocol):
            raise RuntimeError("not this one")
    class Slotted:
        __slots__ = ("a", "b")
        def __setattr__(self, name, value):
            raise AttributeError("fixed")
    class Base:
        __slots__ = ("__own",)
        def __init__(self, own):
            self.__own = own
        def own(self):
            return self.__own
    class Named(Base):
        __slots__ = ("name", "__dict__")
    class Items(list):
        def append(self, item):
            raise ValueError("no")
        extend = append
    class Table(dict):
        def __setitem__(self, key, value):
            raise ValueError("no")
    class Ordered(collections.OrderedDict):
        pass
    class Counted(collections.defaultdict):
        pass
    class Line(collections.deque):
        pass
    class Group(set):
        pass
    class Pair(tuple):
        pass
    class Number(int):
        pass
    class Problem(Exception):
        def __init__(self, code, why):
            super().__init__(code)
            self.why = why
    class Bag:
        def __init__(self):
            self.items = set()
            self.push = self.items.add
            self.me = self
            self.look = self.peek
        def peek(self):
            return sorted(self.items)
    NOTHING = object()
    DEFAULTS = {"a": [1]}
    lossy = Lossy()
    lossy.limit = 5
    shared = [lossy, lossy.seen]
    silent, stubborn = Silent(), Stubborn()
    slotted = Slotted()
    object.__setattr__(slotted, "b", lossy)
    named = Named([1])
    named.name = "n"
    named.other = named
    items = Items([1, lossy])
    items.owner = "me"
    table = Table({"a": lossy})
    ordered = Ordered(a=1, b=2)
    ordered.move_to_end("a")
    counted = Counted(list, {"k": [1]})
    line = Line([1, 2], 2)
    group = Group([3, 1])
    group.tag = [group]
    pair = Pair((1, [2]))
    pair.note = "p"
    number = Number(3)
    number.unit = "m"
    problem = Problem(3, "because")
    bag = Bag()
    empty = [NOTHING, DEFAULTS["a"]]
    partly = functools.partial(max, 3)
    plain = types.SimpleNamespace(a=[1])
    n = 0
    def step(k: Annotated[int, range(3)]):
        global n
        if n < 3:
            n += 1
            lossy.seen.append(k)
            bag.push(k)
            table["a"].limit += 1 if k == 2 else 0
    """


def carried(state):
    """A state after going to another process and back, as far as one process can tell."""
    checker = sys.modules["pyv.search.explore"]
    return checker._unpack(checker._pack(state))


def test_a_state_is_handed_to_another_process_as_it_is(model):
    loaded = load_model(model(CARRIED))
    result = check(loaded)
    assert result.ok and result.distinct_states > 30
    module, names, first = loaded.module, loaded.state_names, loaded.initial
    for state in result.graph.states:
        got = carried(state)
        assert got.arrived
        sys.modules["pyv.search.explore"]._adopt(got, first)
        assert freeze_state(got, names) == freeze_state(state, names)
        restore(module, got)
        assert freeze_live(module, names) == freeze_state(state, names)
        # What names one thing still does, and what a constant holds is the constant's own.
        assert module.shared[0] is module.lossy and module.shared[1] is module.lossy.seen
        assert module.slotted.b is module.items[1] is module.table["a"] is module.lossy
        assert module.empty[0] is module.NOTHING and module.empty[1] is module.DEFAULTS["a"]
        assert module.named.other is module.named and module.named.own() == [1]
        assert module.bag.push.__self__ is module.bag.items and module.bag.look.__self__ is module.bag.me is module.bag
        assert module.silent.items == [1] == module.stubborn.items and module.problem.why == "because"
        assert module.line.maxlen == 2 and module.counted.default_factory is list and list(module.ordered) == ["b", "a"]


def test_an_object_made_during_the_run_is_handed_over_whole(model):
    # Nothing in the other process stands for it: it is made there from what was sent.
    source = """
        class Bag:
            def __init__(self, items=()):
                self.items = set(items)
                self.push = self.items.add
                self.limit = 1000
            def __reduce__(self):
                return (Bag, (self.items,))
        bag = Bag()
        def renew(k: bool):
            global bag
            bag = Bag(bag.items)
            bag.limit = 5
            bag.push(k)
        """
    loaded = load_model(model(source))
    result = check(loaded)
    module, names = loaded.module, loaded.state_names
    for state in result.graph.states[1:]:
        restore(module, loaded.initial)
        got = carried(state)
        sys.modules["pyv.search.explore"]._adopt(got, loaded.initial)
        restore(module, got)
        assert freeze_live(module, names) == freeze_state(state, names)
        assert module.bag.limit == 5
        module.bag.push(7)
        assert 7 in module.bag.items


def test_steps_made_from_a_state_that_was_handed_over_are_the_same(model, monkeypatch):
    checker = sys.modules["pyv.search.explore"]
    loaded = load_model(model(CARRIED))
    states = check(loaded).graph.states
    with checker.Steady() as steady:
        expander = checker._Expander(loaded, checker.Throws(), steady, True, True)
        monkeypatch.setattr(checker, "_SHARED", expander)
        for state in states[:20]:
            key = freeze_state(state, loaded.state_names)
            there = carried(checker._expand_batch(carried([(state, (), key)])))[0]
            here = list(expander.expand(state, (), key))
            assert [record[:7] for record in there] == [record[:7] for record in here]


def test_a_state_that_does_not_arrive_as_it_was_is_not_gone_on_from(model, monkeypatch):
    checker = sys.modules["pyv.search.explore"]
    loaded = load_model(model(CARRIED))
    state = check(loaded).graph.states[1]
    got = carried(state)
    vars(got["lossy"])["limit"] = 6  # as if a field had been lost on the way
    with checker.Steady() as steady:
        expander = checker._Expander(loaded, checker.Throws(), steady, True, True)
        monkeypatch.setattr(checker, "_SHARED", expander)
        with pytest.raises(checker._Changed):
            checker._expand_batch([(got, (), freeze_state(state, loaded.state_names))])


def test_a_search_with_a_state_that_changed_on_the_way_is_made_again_on_one_core(model, monkeypatch):
    checker = sys.modules["pyv.search.explore"]
    real, asked = checker._search, []

    def search(*arguments):
        asked.append(arguments[6])
        if len(asked) == 1:
            raise checker._Changed
        return real(*arguments)

    monkeypatch.setattr(checker, "_search", search)
    result = check(model("n = 0\ndef step():\n    global n\n    n = 1\n"), workers=1)
    assert result.ok and result.distinct_states == 2 and asked == [1, 1]
    assert "made on one core" in result.notes[0]


def test_a_lock_is_not_handed_to_another_process(model):
    import pickle

    loaded = load_model(model("import threading\nclass Box:\n    def __init__(self):\n        self.lock = threading.RLock()\nbox = Box()\nn = 0\ndef step():\n    global n\n    n = 1\n"))
    with pytest.raises(pickle.PicklingError, match="the same one in every state"):
        carried(loaded.initial)


def test_workers_agree_on_a_class_that_leaves_a_field_out_when_pickled(model, monkeypatch):
    # Starts two worker processes.
    monkeypatch.setattr(sys.modules["pyv.search.explore"], "_HAND_OUT", 4)
    source = """
        from typing import Annotated
        class Counter:
            def __init__(self):
                self.seen, self.limit = [], 1000
            def __reduce__(self):
                return (_load, (list(self.seen),))
        def _load(seen):
            made = Counter()
            made.seen = seen
            return made
        c = Counter()
        c.limit = 5
        def add(n: Annotated[int, range(6)]):
            if n not in c.seen and len(c.seen) < 5:
                c.seen.append(n)
        @invariant
        def never_five():
            return not (len(c.seen) == 5 and c.limit == 5)
        """
    alone, shared = check(model(source)), check(model(source, "again.py"), workers=2)
    assert [step.label for step in shared.violation.trace] == [step.label for step in alone.violation.trace]
    assert len(alone.violation.trace) == 6


def test_a_method_written_in_c_goes_with_its_object(model):
    source = """
        import collections
        from pyv import always
        class Items(list):
            def count(self, item):
                return -1
        class Bag:
            def __init__(self):
                self.items = {kind}
                self.has = {method}
        bag = Bag()
        def add():
            if len(bag.items) < 2:
                bag.items.{put}(1)
        @always
        def never_gains_one(before):
            return {rule}
        """
    for kind, method, put, seen in (
        ("set()", "self.items.__contains__", "add", "(1)"),
        ("[]", "self.items.count", "append", "(1)"),
        ("collections.deque()", "self.items.count", "append", "(1)"),
        ("Items()", "super(Items, self.items).count", "append", "(1)"),
    ):
        path = model(source.format(kind=kind, method=method, put=put, rule=f"before.bag.has{seen} or not bag.has{seen}"))
        result = check(path)
        assert result.violation is not None, kind
        assert [step.label for step in result.violation.trace] == ["start", "add()"]
        fine = check(model(source.format(kind=kind, method=method, put=put, rule=f"before.bag.has{seen} <= bag.has{seen}"), "fine.py"))
        assert fine.ok, kind


def test_a_method_of_something_that_cannot_be_copied_is_kept_as_it_is(model):
    source = """
        import sys
        class Out:
            def __init__(self):
                self.write, self.size = sys.__stderr__.write, len
        out = Out()
        n = 0
        def step():
            global n
            n = out.size([1])
        """
    assert check(model(source)).distinct_states == 2


def test_printing_a_state_does_not_change_it(model):
    source = """
        class Box:
            def __init__(self):
                self.items = []
                self.total = None
            def size(self):
                if self.total is None:
                    self.total = len(self.items)
                return self.total
            def __repr__(self):
                self.items.clear()
                return "Box()"
        box = {box}
        def put():
            if len({it}.items) < 3:
                {it}.items.append(1)
                {it}.total = None
        @invariant
        def readable():
            return {it}.size() >= 0
        @invariant
        def few():
            return len({it}.items) < {most}
        """
    for box, it in (("Box()", "box"), ("[Box()]", "box[0]"), ("{'a': (Box(),)}", "box['a'][0]")):
        result = check(model(source.format(box=box, it=it, most=2)))
        assert [step.label for step in result.violation.trace] == ["start", "put()", "put()"]
        result = check(model(source.format(box=box, it=it, most=4), "fine.py"))
        assert result.ok and result.distinct_states == 4
        assert "(None, then 0)" in result.notes[0] and "()" not in result.notes[0]


def test_a_rule_about_a_step_does_not_change_the_state_before_it(model):
    source = """
        from pyv import always
        class Box:
            def __init__(self):
                self.items = []
            def __len__(self):
                found = len(self.items)
                self.items.clear()
                return found
        box = Box()
        def put():
            if len(box.items) < 3:
                box.items.append(1)
        @always
        def grows(before):
            return len(before.box) < len(box.items)
        @always
        def grows_by_one(before):
            return len(before.box.items) + 1 == len(box.items)
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 4


def test_an_action_is_handed_the_value_that_is_printed(model):
    source = """
        class Item:
            def __init__(self, n: bool):
                self.n, self.tag = n, "new"
            def __deepcopy__(self, memo):
                made = Item.__new__(Item)
                made.n, made.tag = self.n, "copied"
                return made
            def __repr__(self):
                self.tag = "printed"
                return "Item"
        last = ""
        def put(item: {hint}):
            global last
            {take}
        @invariant
        def is_new():
            return last in ("", "new")
        """
    for hint, take in (("Item", "last = item.tag; item.tag = 'used'"), ("tuple[Item, bool]", "last = item[0].tag; item[0].tag = 'used'")):
        result = check(model(source.format(hint=hint, take=take)))
        assert result.ok and result.distinct_states == 2


def test_a_default_that_never_changes_is_not_shown(model):
    source = """
        class _Sentinel:
            pass
        _MISSING = _Sentinel()
        items: list = []
        def _get(default=_MISSING):
            return default
        def _pop(default=_MISSING, kept=[]):
            {body}
            return default
        def grow():
            items.append([])
            _pop()
        @invariant
        def short():
            return len(items) < 2
        """
    assert check(model(source.format(body="pass"))).tracked == []
    assert check(model(source.format(body="kept.append(1)"), "kept.py")).tracked == ["kept default of _pop"]


def test_a_file_a_call_imports_keeps_its_classes(model):
    model(
        """
        class Ticket:
            issued = 0
            def next(self):
                Ticket.issued += 1
                return Ticket.issued

        def count():
            count.calls = getattr(count, "calls", 0) + 1
            return count.calls
        """,
        "late_tickets.py",
    )
    source = """
        import sys
        got = 0
        calls = 0
        def take():
            global got
            if got < 3:
                import late_tickets
                got = late_tickets.Ticket().next()
        def call():
            global calls
            if calls < 3:
                import late_tickets
                calls = late_tickets.count()
        @invariant
        def in_step():
            late = sys.modules.get("late_tickets")
            if late is None:
                return got == calls == 0
            return late.Ticket.issued == got and getattr(late.count, "calls", 0) == calls
        @invariant
        def few():
            return got + calls < {most}
        """
    result = check(model(source.format(most=7)))
    assert result.ok and result.distinct_states == 16
    result = check(model(source.format(most=6), "few.py"))
    assert result.violation.name == "few" and len(result.violation.trace) == 7


def test_a_check_leaves_the_program_that_calls_it_alone(model, tmp_path):
    model("count = 0\ndef step():\n    global count\n    count = 1 - count\n", "counted.py")
    model("class Tool:\n    size = 3\n    def use(self):\n        return self.size\n", "their_tool.py")
    program = tmp_path / "program.py"
    program.write_text(
        textwrap.dedent(
            """
            import sys
            import their_tool
            from pyv import check

            class Report:
                title = "t"
                def show(self):
                    return self.title

            Report.made = 1
            report, total = Report(), 5
            for name in ("", "again"):
                if name:
                    sys.modules[name] = sys.modules["__main__"]   # one more name for this file
                assert check("counted.py").ok
                assert "multiprocessing" not in sys.modules or sys.modules.get("__mp_main__", sys.modules["__main__"]) is sys.modules["__main__"]
                print(report.show(), Report.made, total, their_tool.Tool().use())
            """
        )
    )
    done = subprocess.run([sys.executable, program.name], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["t", "1", "5", "3"] * 2, done.stderr


def test_printing_a_state_does_not_hide_that_a_rule_changed_it(model):
    # To write the message, pyv prints the state: a `__repr__` that makes the same change as the
    # rule must not leave the two alike.
    source = """
        now = 0
        class Cache:
            def __init__(self):
                self.read_at = 0
            def size(self):
                self.read_at = now
                return 0
            def __repr__(self):
                return f"Cache({{self.size()}})"
        cache = Cache()
        def tick():
            global now
            now = 1
        @invariant
        def empty():
            return {rule} == 0
        """
    with pytest.raises(PyvPythonError, match=r"empty changed the state.*cache\.read_at \(0, then 1\)"):
        check(model(source.format(rule="cache.size()")))
    fine = "import copy\n" + textwrap.dedent(source.format(rule="copy.deepcopy(cache).size()"))
    assert check(model(fine, "fine.py")).ok


SAME_INSIDE = """
    from typing import Literal
    from pyv import invariant
    {setup}
    A, B = {make}, {make}
    now = A
    steps = 0
    def pick(which: Literal["a", "b"]):
        global now
        now = A if which == "a" else B
    def look():
        global steps
        if now is B: steps = 1
    @invariant
    def never_b():
        return steps == 0
"""


@pytest.mark.parametrize(
    ("setup", "make"),
    [
        ("class Mode: pass", "Mode()"),
        ("class Mode: __slots__ = ()", "Mode()"),
        ("class Mode: __slots__ = ('name',)", "Mode()"),
        ("class Mode: __slots__ = ('__weakref__',)", "Mode()"),
        ("", "[]"),
        ("", "{}"),
        ("", "object()"),
        ("from types import SimpleNamespace", "SimpleNamespace()"),
    ],
)
def test_two_constants_that_hold_the_same_are_two_states(model, setup, make):
    result = check(model(SAME_INSIDE.format(setup=setup, make=make)), workers=1)
    assert not result.ok
    assert len(result.violation.trace) == 3


@pytest.mark.parametrize("body", ["pass", "__slots__ = ()"])
def test_two_objects_a_library_names_are_two_states(model, tmp_path, monkeypatch, body):
    package = tmp_path / "site-packages" / f"modes_{len(body)}"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from ._modes import Mode, IDLE\n")
    (package / "_modes.py").write_text(f"class Mode:\n    {body}\nIDLE, BUSY = Mode(), Mode()\n")
    monkeypatch.syspath_prepend(str(package.parent))
    source = SAME_INSIDE.format(setup=f"from {package.name} import _modes as m", make="0").replace("A, B = 0, 0", "").replace("A", "m.IDLE").replace("B", "m.BUSY")
    result = check(model(source), workers=1)
    assert not result.ok


def test_an_object_with_no_fields_can_be_part_of_the_state(model):
    result = check(
        model("""
            from pyv import invariant
            class Node:
                __slots__ = ("rest",)
            class Empty:
                __slots__ = ()
            def _node(rest):
                made = Node()
                made.rest = rest
                return made
            _end = Empty()
            chain = _end
            def push():
                global chain
                if chain is _end or chain.rest is _end:
                    chain = _node(chain)
            @invariant
            def short():
                return chain is _end or chain.rest is _end
        """),
        workers=1,
    )
    assert not result.ok
    assert len(result.violation.trace) == 3


def test_a_namespace_kept_as_a_constant_that_changes_stops_the_run(model):
    path = model("""
        from types import SimpleNamespace
        CONFIG = SimpleNamespace(level=0)
        seen = 0
        def up():
            global seen
            CONFIG.level += 1
            seen = min(CONFIG.level, 3)
        @invariant
        def low():
            return seen < 3
    """)
    with pytest.raises(PyvPythonError, match="CONFIG"):
        check(path, workers=1)


SHUFFLED = """
    from typing import Literal
    P = Literal[(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]
    want: set = set()
    def add(p: P): want.add(p)
    def drop(p: P): want.difference_update([i for i in want if i[0] < p[1] and i[1] > p[0]])
    def swap(p: P): new = {i for i in want if i != p}; want.clear(); want.update(new)
    @invariant
    def few(): return len(want) <= 6
"""


def test_a_set_with_a_history_of_adds_and_removes_is_put_back(model):
    assert check(model(SHUFFLED), workers=1).ok
    result = check(model(SHUFFLED.replace("<= 6", "< 6")), workers=1)
    assert len(result.violation.trace) == 7


@pytest.mark.parametrize("size", [3, 6, 12, 30, 60])
def test_a_set_is_built_again_in_the_order_it_had(size):
    import random

    from pyv.memory import values

    dice = random.Random(size)
    pools = [[(a, b) for a in range(5) for b in range(5)], list(range(0, 2000, 7)), [8 * n for n in range(30)]]
    for _ in range(600):
        pool, group = dice.choice(pools), set()
        for _ in range(dice.randrange(1, 90)):
            item = dice.choice(pool)
            if dice.random() < 0.5 and len(group) < size:
                group.add(item)
            else:
                group.difference_update([item, dice.choice(pool)])
        order = list(group)
        copy, pairs = values.pair(group)
        group.clear()
        group.update(["something", "else"])
        assert values.put_back(copy, pairs) is group
        assert list(group) == order


LIBRARY = """
    import pyv
    class Lock:
        _EVENTS: dict = {}
    pyv.state(Lock._EVENTS, name="events")
    def acquire(): Lock._EVENTS["k"] = 1
    def release(): Lock._EVENTS.pop("k", None)
    @invariant
    def never(): return not Lock._EVENTS
"""


def test_a_constant_that_is_declared_as_state_is_state(model):
    result = check(model(LIBRARY), workers=1)
    assert result.violation.name == "never" and len(result.violation.trace) == 2
    fine = check(model(LIBRARY.replace("not Lock._EVENTS", "len(Lock._EVENTS) < 2")), workers=1)
    assert fine.ok and fine.distinct_states == 2
    with pytest.raises(PyvPythonError, match=r"pyv\.state"):
        check(model(LIBRARY.replace('pyv.state(Lock._EVENTS, name="events")', "")), workers=1)


def test_a_name_bound_in_an_installed_module_is_put_back(model, tmp_path, monkeypatch):
    installed = tmp_path / "site-packages"
    installed.mkdir()
    (installed / "pyv_bound_library.py").write_text(
        "client = None\ndef use():\n    global client\n    seen, client = client, 'used'\n    return seen\n"
    )
    monkeypatch.syspath_prepend(installed)
    source = """
        import pyv, pyv_bound_library as library
        pyv.bind(library, client="fake")
        n = 0
        def go():
            global n
            n = 1 if library.use() == "fake" else 2
        @invariant
        def fresh(): return n < 2
    """
    try:
        result = check(model(source), workers=1)
        assert result.violation.name == "fresh" and len(result.violation.trace) == 3
        assert result.tracked == ["pyv_bound_library.client"]
        # Set without `bind`, what the library puts there is carried from one call to the next.
        with pytest.raises(PyvPythonError, match="two results from the same state"):
            check(model(source.replace('pyv.bind(library, client="fake")', 'library.client = "fake"')), workers=1)
    finally:
        sys.modules.pop("pyv_bound_library", None)


def test_a_signature_kept_in_a_cache_is_state(model):
    path = model("""
        import inspect
        def _cached():
            cache = {}
            def of(f):
                if f not in cache: cache[f] = inspect.signature(f)
                return cache[f]
            return of
        _signature = _cached()
        n = 0
        def go(a: int = 1):
            global n
            n = len(_signature(go).parameters)
        @invariant
        def never(): return n == 0
    """)
    result = check(path, workers=1)
    assert result.violation.name == "never" and len(result.violation.trace) == 2


def test_what_a_mapping_proxy_shows_is_put_back(model):
    path = model("""
        import types
        inner = {"a": 0}
        shown = types.MappingProxyType(inner)
        def up():
            if shown["a"] < 3: inner["a"] += 1
        def down():
            if shown["a"] > 0: inner["a"] -= 1
        @invariant
        def same(): return shown["a"] == inner["a"] and shown["a"] <= 3
    """)
    result = check(path, workers=1)
    assert result.ok and result.distinct_states == 4


COUNTS = """
    import json
    from pyv import assume
    json.tally = getattr(json, "tally", [0])
    items: list = []
    stamp = 0
    def add():
        global stamp
        json.tally[0] += 1
        stamp = json.tally[0]
        if len(items) < 2: items.append(0)
"""


def test_the_repeat_test_passes_over_what_the_view_leaves_out(model):
    source = COUNTS + """
    @invariant
    def few(): return len(items) < 3
    """
    with pytest.raises(PyvPythonError, match="stamp"):
        check(model(source), workers=1)
    result = check(model(source + "@assume.view\n    def seen(): return items\n"), workers=1)
    assert result.ok and result.distinct_states == 3


def test_the_repeat_test_still_sees_what_the_view_shows(model):
    source = COUNTS + "    @assume.view\n    def seen(): return items, stamp\n"
    with pytest.raises(PyvPythonError, match="stamp"):
        check(model(source), workers=1)


# What a state keeps alive, and what a library holds.


@pytest.fixture
def library(tmp_path, monkeypatch):
    """Writes a module as an installed package has it. It is forgotten when the test is over."""
    names = []

    def write(name: str, source: str) -> None:
        installed = tmp_path / "site-packages"
        installed.mkdir(exist_ok=True)
        (installed / f"{name}.py").write_text(textwrap.dedent(source))
        monkeypatch.syspath_prepend(installed)
        names.append(name)

    yield write
    for name in names:
        sys.modules.pop(name, None)


def steps(result):
    return [step.label for step in result.violation.trace]


def test_an_object_of_a_librarys_that_was_dropped_is_not_seen_again(model, library):
    library(
        "pyv_points_library",
        """
        import weakref

        class Manager:
            def __init__(self):
                self.points = weakref.WeakKeyDictionary()
                self.count = 0

            def join(self):
                for point in list(self.points):
                    point.joined += 1

            def savepoint(self):
                self.count += 1
                point = Point()
                self.points[point] = self.count
                return point

        class Point:
            def __init__(self):
                self.joined = 0
        """,
    )
    source = """
        import pyv_points_library
        manager = pyv_points_library.Manager()
        point = None
        is_joined = False

        def join():
            global is_joined
            if not is_joined:
                manager.join()
                is_joined = True

        def savepoint():
            global point
            if manager.count < 2:
                point = manager.savepoint()

        @invariant
        def one_at_most():
            return len(manager.points) < 2
    """
    result = check(model(source), workers=1)
    assert result.ok, str(result)
    assert check(model(source), workers=1, repeat=False).distinct_states == result.distinct_states


FREED = """
    import functools
    freed = 0

    class Res:
        def __del__(self):
            global freed
            freed += 1

        def use(self): pass

    class Box:
        def __init__(self, value): self.value = value

    class Slot:
        __slots__ = ("value",)
        def __init__(self, value): self.value = value

    held = {held}

    def drop():
        global held
        {drop}

    @invariant
    def none_freed():
        return freed == 0
"""


@pytest.mark.parametrize(
    "held, drop",
    [
        ("[Res()]", "held = []"),
        ("{'a': {'b': [Res()]}}", "held = {}"),
        ("([Res()],)", "held = ()"),
        ("[[Res()], 3]", "del held[0]"),
        ("{Res()}", "held = set()"),
        ("Box(Res())", "held = None"),
        ("Slot(Res())", "held = None"),
        ("[Res().use]", "held = []"),
        ("functools.partial(print, Res())", "held = None"),
    ],
)
def test_a_finalizer_runs_when_what_holds_the_object_is_dropped(model, held, drop):
    result = check(model(FREED.replace("{held}", held).replace("{drop}", drop)), workers=1)
    assert steps(result) == ["start", "drop()"]


def test_a_finalizer_of_a_librarys_runs_when_the_object_is_dropped(model, library):
    library(
        "pyv_freed_library",
        """
        class Res:
            def __init__(self, log): self.log = log
            def __del__(self): self.log.append(1)
        """,
    )
    source = """
        import pyv_freed_library
        log = []
        held = None

        def make():
            global held
            if held is None and not log:
                held = [pyv_freed_library.Res(log)]

        def drop():
            global held
            held = None

        @invariant
        def none_freed():
            return not log
    """
    assert steps(check(model(source), workers=1)) == ["start", "make()", "drop()"]


def test_an_object_a_refused_call_raised_with_can_still_be_dropped(model):
    source = FREED.replace("{held}", "[Res()]").replace("{drop}", "held = []")
    source += "\n    def fail():\n        first = held[0]\n        raise ValueError(first)\n"
    assert steps(check(model(source), workers=1)) == ["start", "drop()"]


def test_a_weak_reference_first_met_late_in_a_run_sees_what_was_dropped(model, library):
    library(
        "pyv_watch_library",
        """
        import weakref

        class Thing: pass

        class Watch:
            def __init__(self, thing): self.seen = weakref.ref(thing)
            def is_gone(self): return self.seen() is None
        """,
    )
    source = """
        import pyv_watch_library as library
        held = [library.Thing()]
        watch = None
        is_gone = False

        def look_after():
            global watch
            watch = library.Watch(held[0]) if held else None

        def drop():
            global held
            held = []

        def ask():
            global is_gone
            is_gone = watch is not None and watch.is_gone()

        @invariant
        def there():
            return not is_gone
    """
    assert steps(check(model(source), workers=1)) == ["start", "look_after()", "drop()", "ask()"]


def test_a_list_a_library_holds_too_stays_the_one_it_holds(model, library):
    library(
        "pyv_held_library",
        """
        class Thing: pass
        KEPT = [Thing()]
        def size(): return len(KEPT)
        """,
    )
    source = """
        import weakref, pyv_held_library as library
        kept = library.KEPT
        known = weakref.WeakSet(kept)

        def add():
            if len(kept) < 3:
                kept.append(library.Thing())
                known.add(kept[-1])

        def take():
            if kept:
                kept.pop()

        @invariant
        def agree():
            return library.size() == len(kept) == len(known)
    """
    result = check(model(source), workers=1)
    assert result.ok, str(result)
    assert result.distinct_states == 4


def test_a_dropped_function_that_held_what_can_be_seen_to_go_is_refused(model):
    source = FREED.replace("held = {held}", "def _keep(value): return lambda: value\n    held = _keep(Res())").replace("{drop}", "held = None")
    with pytest.raises(PyvUnsupportedError, match="let go of a function made inside another"):
        check(model(source), workers=1)


def test_a_function_put_where_data_was_is_looked_into(model):
    source = """
        def _keep(value): return lambda: value
        class A: held = [1]

        def put():
            A.held = _keep([])

        def add():
            if callable(A.held) and len(A.held()) < 3:
                A.held().append(1)

        @invariant
        def short():
            return not callable(A.held) or len(A.held()) < 2
    """
    assert steps(check(model(source), workers=1)) == ["start", "put()", "add()", "add()"]


def test_two_results_that_differ_in_what_is_shared_say_so(model):
    source = """
        import json
        json.tally = [0]
        a = [[]]
        b = [[]]

        def go():
            json.tally[0] += 1
            b[0] = a[0] if json.tally[0] % 2 else []
    """
    with pytest.raises(PyvPythonError, match="gave two results") as caught:
        check(model(source), workers=1)
    assert "from the same state: b = [[]], then the same but for b" in str(caught.value)
    assert "the same one as elsewhere in the state" in str(caught.value)


ITERATOR = """
    class Tree:
        def __init__(self, items):
            self.items = items
            self.at = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self.at == len(self.items):
                raise StopIteration
            self.at += 1
            return self.items[self.at - 1]
"""


def test_an_iterator_written_in_python_is_put_back_wherever_its_class_is(model, library):
    library("pyv_tree_library", ITERATOR)
    source = """
        import pyv_tree_library
        tree = pyv_tree_library.Tree([1, 2, 3])
        seen = 0

        def step():
            global seen
            seen = next(tree, 0)

        def restart():
            global seen
            tree.at = seen = 0

        @invariant
        def in_step():
            return seen in (0, tree.at)

        @invariant
        def not_third():
            return seen != 3
    """
    result = check(model(source), workers=1)
    assert result.violation.name == "not_third"
    assert steps(result) == ["start", "step()", "step()", "step()"]


@pytest.mark.parametrize(
    "items, kind",
    [("Tree(item for item in [1, 2])", "generator"), ("iter([1, 2])", "list_iterator"), ("Counter(3)", "Counter"), ("Tree(iter([1, 2]))", "list_iterator")],
)
def test_what_python_alone_can_step_through_is_still_refused(model, library, items, kind):
    library("pyv_steps_library", textwrap.dedent(ITERATOR) + "import itertools\nclass Counter(itertools.count): pass\n")
    source = f"""
        from pyv_steps_library import Tree, Counter
        class Own:
            pass
        held = Own()
        held.steps = {items}
        def step():
            next(held.steps, None)
    """
    with pytest.raises(PyvUnsupportedError, match=f"{kind}.*can't be rewound"):
        check(model(source), workers=1)


@pytest.mark.parametrize(
    "written",
    [
        "class Dot[T]:\n        __slots__ = ()",
        "class Shape(Protocol):\n        __slots__ = ()\n    class Dot(Shape):\n        __slots__ = ()",
        "class Dot(Generic[T]):\n        __slots__ = ()",
    ],
)
def test_an_object_of_a_generic_class_with_no_fields_is_only_which_one_it_is(model, written):
    source = f"""
    from typing import Generic, Protocol, TypeVar
    T = TypeVar("T")
    {written}
    one, two = Dot(), Dot()
    held = one

    def swap():
        global held
        held = two if held is one else one

    @invariant
    def first():
        return held is one
    """
    result = check(model(source), workers=1)
    assert steps(result) == ["start", "swap()"]
    assert check(model(source.replace("return held is one", "return held in (one, two)")), workers=1).distinct_states == 2


HOLDERS = """
    import itertools, threading
    class Node:
        def __init__(self, item):
            self.kids = {{"a": [1, item]}}
    class Tree:
        def __init__(self, item):
            self.root, self.me = Node(item), self
    tree = {start}
    def grow():
        global tree
        tree = Tree({item})
    @invariant
    def fine():
        return True
    """


@pytest.mark.parametrize(
    "item, said",
    [
        ("(n for n in [1])", r"it holds a generator \(tree.root.kids\['a'\]\[1\]\), and a generator"),
        ("itertools.count()", r"it holds a count \(tree.root.kids\['a'\]\[1\]\), and a generator"),
        ("memoryview(b'x')", r"it holds a memoryview \(tree.root.kids\['a'\]\[1\]\), which can't be copied"),
    ],
)
def test_what_cannot_be_kept_is_named_with_the_way_to_it(model, item, said):
    for start in ("None", f"Tree({item})"):
        with pytest.raises(PyvUnsupportedError, match=f"can't keep tree in a model's state: {said}"):
            check(model(HOLDERS.format(start=start, item=item)))


def test_the_note_on_a_librarys_object_names_what_it_holds(model, library):
    library("pyv_session_library", "class Session:\n    def __init__(self):\n        self.view = memoryview(b'x')\n")
    source = "import pyv_session_library\nsession = pyv_session_library.Session()\nx = 0\ndef step():\n    global x\n    x = 1\n"
    assert load_model(model(source)).notes[0].startswith("session is a Session that holds a memoryview (session.view), which can't be copied")


def test_a_type_variable_is_a_constant_told_by_which_it_is(model):
    result = check(
        model(
            """
            from typing import ParamSpec, TypeVar, TypeVarTuple
            A, B, P, Ts = TypeVar("A"), TypeVar("A"), ParamSpec("P"), TypeVarTuple("Ts")
            kinds = {"t": A, "p": P, "ts": Ts}
            def change():
                kinds["t"] = B
            @invariant
            def first():
                assert kinds["p"] is P and kinds["ts"] is Ts
                return kinds["t"] is A
            """
        )
    )
    assert result.violation.name == "first" and result.distinct_states == 2


def test_a_constant_that_changed_says_what_in_it_did(model):
    source = """
        class Kind:
            size = 0
        KINDS = {"a": Kind()}
        n = 0
        def go():
            KINDS["a"].size = 1
        """
    with pytest.raises(PyvPythonError, match=r"KINDS changed during the run: go\(\) changed it \(KINDS.size changed from not set to 1\)"):
        check(model(source))


def test_a_module_first_imported_by_a_call_is_named(tmp_path, monkeypatch):
    package = tmp_path / "site-packages"
    package.mkdir()
    monkeypatch.syspath_prepend(str(package))
    (package / "comes_late.py").write_text("size = 0\n")
    path = tmp_path / "late.py"
    path.write_text("import sys\nn = 0\ndef go():\n    global n\n    if 'comes_late' in sys.modules:\n        sys.modules['comes_late'].size = 5\n    import comes_late\n    n = 1\n")
    with pytest.raises(PyvPythonError, match=r"go\(\) imported comes_late, which nothing had imported before.*Import it at the top"):
        check(path)


# Objects that can't be copied, and what a call does to them

SHUT = """
class Shut:
    __slots__ = ("_items",)
    def __init__(self, items=()):
        self._items = dict(items)
    @property
    def __dict__(self):
        return {}
    def __reduce__(self):
        return Shut, (tuple(self._items.items()),)
    def put(self, key):
        self._items[key] = 1
        if key == "bad":
            raise KeyError(key)
    def __len__(self):
        return len(self._items)
"""


@pytest.fixture
def shut(tmp_path, monkeypatch):
    package = tmp_path / "site-packages" / "shut_values"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(SHUT)
    monkeypatch.syspath_prepend(str(package.parent))
    yield
    sys.modules.pop("shut_values", None)


@pytest.mark.parametrize("kind", ["def", "async def"])
@pytest.mark.parametrize("key", ["a", "bad"])
@pytest.mark.parametrize("name", ["thing", "THING"])
def test_a_call_that_changes_what_cant_be_copied_stops_the_run(model, shut, kind, key, name):
    source = f"""
        from pyv import may_raise
        from shut_values import Shut
        {name} = Shut()
        count = 0
        @may_raise(KeyError)
        {kind} put():
            global count
            {name}.put("{key}")
            count += 1
        @invariant
        def same():
            return len({name}) == count
        """
    with pytest.raises(PyvPythonError, match=rf"(?s){name} is not part of the state.*put\(\).* changed it.*list of the calls"):
        check(model(source))


def test_what_cant_be_copied_can_be_read(model, shut):
    source = """
        from shut_values import Shut
        thing, count = Shut([("a", 1)]), 0
        def look():
            global count
            count = len(thing)
        """
    result = check(model(source))
    assert result.ok and result.assumed == [line for line in result.assumed if "thing" not in line]


def test_what_says_nothing_of_what_it_holds_is_named_with_the_result(model):
    source = """
        import hashlib
        digest, n = hashlib.md5(), 0
        def add():
            global n
            digest.update(b"a")
            n = 1
        """
    assert any(line.startswith("no call changes digest: pyv can't read what it holds") for line in check(model(source)).assumed)


def test_a_finalizer_that_runs_while_a_rule_is_asked_is_not_the_rules_doing(model):
    source = """
        import logging
        log = logging.getLogger("x")
        n = 0
        class Loop:
            def __init__(self): self.me = self
            def __del__(self): log.disabled = not log.disabled
        def step():
            global n
            if n < 3:
                n += 1
                Loop()
        @invariant
        def rule():
            return len([[i] for i in range(200_000)]) == 200_000
        """
    assert check(model(source)).ok


def test_what_cython_shares_between_modules_is_not_state(tmp_path, monkeypatch):
    package = tmp_path / "site-packages"
    package.mkdir()
    monkeypatch.syspath_prepend(str(package))
    (package / "compiled.py").write_text("import sys, types\ndef use():\n    sys.modules.setdefault('_cython_9_9', types.ModuleType('_cython_9_9')).kind = 1\n")
    path = tmp_path / "late.py"
    path.write_text("import compiled\nn = 0\ndef go():\n    global n\n    compiled.use()\n    n = 1\n")
    try:
        assert check(path).ok
    finally:
        sys.modules.pop("_cython_9_9", None)
