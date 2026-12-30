"""Loading a file, finding its actions, the values of a parameter's type, and what happens when a
call exits, hangs or reads input."""

import inspect
import contextlib
import datetime
import decimal
import fractions
import multiprocessing.process
import os
import signal
import subprocess
import sys
import textwrap
import time
import typing
from collections import abc
from pathlib import Path

import pytest

from pyv import PyvError, PyvPythonError, PyvUnsupportedError, check, load_model
from pyv.cli import main
from pyv.model import get_domain

needs_timer = pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs a timer signal")


@pytest.fixture
def model(tmp_path):
    counter = iter(range(1000))

    def write(source: str, name: str | None = None) -> Path:
        path = tmp_path / (name or f"model_{next(counter)}.py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from pyv import invariant\n" + textwrap.dedent(source))
        return path

    return write


def labels(steps):
    return [step.label for step in steps]


COUNT_TO_TWO = """
    n = 0
    def go():
        global n
        n += 1
        if n == 2:
            {then}
    @invariant
    def fine():
        return True
"""


# A call that ends the program, or never ends


def test_sys_exit_in_an_action_is_reported_with_its_trace(model, capsys):
    path = model("import sys\n" + textwrap.dedent(COUNT_TO_TWO.format(then="sys.exit(3)")))
    result = check(path)
    assert result.violation.kind == "exception"
    assert result.violation.message == "go() called sys.exit(3)"
    assert labels(result.violation.trace) == ["start", "go()", "go()"]
    assert main([str(path), "--workers", "1"]) == 12
    assert "go() called sys.exit(3)" in capsys.readouterr().out


def test_raise_systemexit_is_reported_and_never_turns_a_call_down(model):
    result = check(model(COUNT_TO_TWO.format(then="raise SystemExit")))
    assert result.violation.message == "go() called sys.exit()"


def test_os_exit_in_an_action_is_reported(model):
    result = check(model("import os\n" + textwrap.dedent(COUNT_TO_TWO.format(then="os._exit(5)"))))
    assert result.violation.message == "go() called os._exit(5)"
    assert os._exit.__module__ != "pyv.running.guard"  # put back when the check is over


def test_sys_exit_in_a_step_with_threads_is_reported(model):
    result = check(
        model(
            """
            import sys, threading
            n = 0
            def go():
                def work():
                    global n
                    n += 1
                thread = threading.Thread(target=work)
                thread.start()
                thread.join()
                sys.exit(1)
            """
        )
    )
    assert "called sys.exit(1)" in result.violation.message


def test_sys_exit_in_a_task_is_reported(model):
    path = model(
        """
        import asyncio, sys
        n = 0
        async def go():
            await asyncio.sleep(0)
            sys.exit(4)
        def stop():
            raise SystemExit(2)
        """
    )
    result = check(path)
    assert result.violation.message == "stop() called sys.exit(2)"
    result = check(path, replay="init 0; start go 0; resume 1")
    assert result.violation.message == "go() resumes [task 1] called sys.exit(4)"


@pytest.mark.parametrize(
    "then, said",
    [
        ("raise KeyboardInterrupt", "go() raised KeyboardInterrupt"),
        ("raise GeneratorExit", "go() raised GeneratorExit"),
        ("raise Fatal('no')", "go() raised Fatal: no"),
        ("raise SystemExit(3)", "go() called sys.exit(3)"),
    ],
)
def test_an_exception_that_stops_a_program_is_reported_and_not_a_way_to_turn_a_call_down(model, then, said):
    path = model("class Fatal(BaseException):\n    pass\n" + textwrap.dedent(COUNT_TO_TWO).format(then=then))
    result = check(path)
    assert result.violation.message == said
    assert labels(result.violation.trace) == ["start", "go()", "go()"]


def test_an_allowed_base_exception_still_turns_the_call_down(model):
    source = "from pyv import may_raise\n" + textwrap.dedent(COUNT_TO_TWO).format(then="raise KeyboardInterrupt")
    path = model(source.replace("def go():", "@may_raise(KeyboardInterrupt)\ndef go():"))
    result = check(path)
    assert result.ok and result.distinct_states == 2


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs process groups")
@pytest.mark.parametrize("workers", ["1", "2"])
def test_ctrl_c_stops_the_run_with_one_line(model, workers):
    path = model(
        """
        from typing import Annotated
        x = 0
        def step(k: Annotated[int, range(50)]):
            global x
            x += k + 1
        @invariant
        def fine():
            return x >= 0
        """
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "pyv.cli", str(path), "--workers", workers],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert process.stdout.readline().strip() == path.name
        time.sleep(1.0)
        os.killpg(process.pid, signal.SIGINT)
        _, said = process.communicate(timeout=30)
    finally:
        # The model never ends by itself: a run that Ctrl-C didn't stop must not outlive the test.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    assert process.returncode == 130
    assert said.strip() == "pyv: interrupted"


@needs_timer
def test_a_call_that_never_returns_is_reported(model, capsys):
    path = model(
        """
        n = 0
        def step():
            global n
            n = 1
        def spin():
            while n:
                pass
        """
    )
    result = check(path, call_timeout=0.2)
    assert result.violation.kind == "exception"
    assert result.violation.message == "spin() did not return within 0.2s"
    assert labels(result.violation.trace) == ["start", "step()", "spin()"]
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert main([str(path), "--workers", "1", "--call-timeout", "0.2"]) == 12
    assert "spin() did not return within 0.2s" in capsys.readouterr().out


@needs_timer
@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_call_that_never_returns_is_reported_by_a_shared_search(model):
    result = check(
        model(
            """
            from typing import Annotated
            x = 0
            def choose(k: Annotated[int, range(200)]):
                global x
                if x == 0:
                    x = k
            def spin():
                while x == 150:
                    pass
            """
        ),
        call_timeout=0.2,
        workers=2,
    )
    assert result.violation.message == "spin() did not return within 0.2s"
    assert labels(result.violation.trace) == ["start", "choose(150)", "spin()"]
    assert not any("one core" in note for note in result.notes)


@needs_timer
def test_a_rule_that_never_returns_is_reported(model):
    result = check(
        model(
            """
            n = 0
            def step():
                global n
                n = 1
            @invariant
            def stuck():
                while n:
                    pass
                return True
            """
        ),
        call_timeout=0.2,
    )
    assert result.violation.message == "stuck did not return within 0.2s"


@needs_timer
def test_a_call_with_threads_that_never_returns_is_reported(model):
    result = check(
        model(
            """
            import os, threading
            n = 0
            def go():
                def work():
                    global n
                    n += 1
                threading.Thread(target=work).start()
                reading, _ = os.pipe()
                os.read(reading, 1)  # nothing is ever written
            """
        ),
        call_timeout=0.2,
    )
    assert "did not return within 0.2s" in result.violation.message


@needs_timer
def test_a_task_that_never_returns_is_reported(model):
    result = check(
        model(
            """
            import asyncio
            n = 0
            async def go():
                await asyncio.sleep(0)
                while True:
                    pass
            """
        ),
        call_timeout=0.2,
    )
    assert result.violation.message == "go() resumes [task 1] did not return within 0.2s"


@needs_timer
def test_a_slow_call_that_ends_is_not_stopped_though_it_is_made_twice(model):
    # Each call takes a third of the limit, and the calls together take well over it.
    result = check(
        model(
            """
            import time
            n = 0
            def go():
                global n
                time.sleep(0.1)
                if n < 3:
                    n += 1
            """
        ),
        call_timeout=0.3,
    )
    assert result.ok and result.distinct_states == 4


@needs_timer
def test_no_time_limit_when_the_limit_is_zero(model):
    path = model(
        """
        import signal
        timer = 0.0
        def go():
            global timer
            timer = signal.getitimer(signal.ITIMER_REAL)[1]
        """
    )
    assert check(path, call_timeout=0, repeat=False).graph.states[-1]["timer"] == 0.0
    assert check(path, call_timeout=8, repeat=False).graph.states[-1]["timer"] == 2.0


@needs_timer
def test_a_call_that_catches_every_attempt_to_stop_it_ends_the_run(model):
    path = model(
        """
        n = 0
        def go():
            while True:
                try:
                    while True:
                        pass
                except BaseException:
                    pass
        """
    )
    done = subprocess.run(
        [sys.executable, "-m", "pyv.cli", str(path), "--workers", "1", "--call-timeout", "0.1"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 1
    assert "caught every attempt to stop it" in done.stderr


def test_input_in_an_action_is_an_error_and_does_not_wait(model):
    result = check(
        model(
            """
            n = 0
            def go():
                global n
                n = int(input())
            """
        )
    )
    assert result.violation.message == "go() raised EOFError: EOF when reading a line"


@pytest.mark.parametrize(
    "start",
    [
        "multiprocessing.Process(target=_work).start()",
        pytest.param("os.fork()", marks=pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")),
        "ProcessPoolExecutor(1).submit(_work).result()",
        "multiprocessing.util.get_temp_dir()",  # on Linux, Python makes files before it starts one
    ],
)
def test_starting_a_process_is_refused(model, start, capsys, monkeypatch):
    monkeypatch.delitem(multiprocessing.process.current_process()._config, "tempdir", raising=False)
    path = model(
        f"""
        import multiprocessing.util, os
        from concurrent.futures import ProcessPoolExecutor
        n = 0
        def _work():
            pass
        def go():
            global n
            {start}
            n += 1
        """
    )
    with pytest.raises(PyvUnsupportedError, match="can't check code that starts a process"):
        check(path)
    assert main([str(path), "--workers", "1"]) == 1
    assert "can't check code that starts a process" in capsys.readouterr().err


# Loading


def test_a_file_in_a_package_can_use_relative_imports(tmp_path):
    for number, step in enumerate((1, 2)):
        # Two packages of one name, in two folders: the second is not taken for the first.
        root = tmp_path / f"project_{number}"
        (root / "shop" / "parts").mkdir(parents=True)
        (root / "shop" / "__init__.py").write_text("")
        (root / "shop" / "parts" / "__init__.py").write_text("")
        (root / "shop" / "parts" / "helper.py").write_text(f"def bump(n):\n    return n + {step}\n")
        (root / "shop" / "sibling.py").write_text("LIMIT = 4\n")
        (root / "shop" / "core.py").write_text(
            textwrap.dedent(
                """
                from pyv import invariant
                from .parts import helper
                from .sibling import LIMIT
                from . import parts
                n = 0
                def go():
                    global n
                    from .parts.helper import bump
                    n = bump(n)
                @invariant
                def small():
                    return n < LIMIT
                """
            )
        )
        loaded = load_model(root / "shop" / "core.py")
        assert loaded.module.__name__ == "shop.core" and loaded.module.__package__ == "shop"
        result = check(loaded)
        assert [step.state["n"] for step in result.violation.trace] == list(range(0, 4 + step, step))[: len(result.violation.trace)]
        assert result.violation.trace[-1].state["n"] >= 4
        assert str(root) not in sys.path


def test_a_file_in_a_package_named_like_one_of_pythons_still_loads(tmp_path):
    (tmp_path / "json").mkdir()
    (tmp_path / "json" / "__init__.py").write_text("")
    path = tmp_path / "json" / "model.py"
    path.write_text("import json\nn = 0\ndef go():\n    global n\n    n = len(json.dumps([n]))\n")
    assert check(path).ok


def test_an_import_inside_an_action_finds_a_file_beside_the_model(model, tmp_path):
    (tmp_path / "late_helper.py").write_text("def bump(n):\n    return n + 1\n")
    result = check(
        model(
            """
            n = 0
            def go():
                global n
                import late_helper
                n = late_helper.bump(n)
            @invariant
            def small():
                return n < 2
            """
        )
    )
    assert result.violation.name == "small"
    assert str(tmp_path) not in sys.path


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def go(:\n    pass\n", ["pyv can't read broken.py, line 1: invalid syntax", "def go(:", "^"]),
        ("import a_module_nobody_has\n", ["pyv can't load broken.py: it raised ModuleNotFoundError: No module named 'a_module_nobody_has'", "line 1, in <module>"]),
        ("x = 0\ndef _f():\n    return 1 / x\ny = _f()\n", ["it raised ZeroDivisionError: division by zero while it was being loaded", "line 4, in <module>", "line 3, in _f"]),
        ("import sys\nsys.exit(2)\n", ["it called sys.exit(2) while it was being loaded"]),
        ("from . import other\n", ["attempted relative import", "needs an __init__.py"]),
    ],
)
def test_a_file_that_cant_be_loaded_is_one_clean_error(tmp_path, capsys, source, expected):
    path = tmp_path / "broken.py"
    path.write_text(source)
    with pytest.raises(PyvPythonError):
        load_model(path)
    assert main([str(path)]) == 1
    said = capsys.readouterr().err
    for text in expected:
        assert text in said
    assert "Traceback" not in said
    assert "pyv/model.py" not in said and "importlib" not in said


def test_a_syntax_error_in_an_imported_file_names_that_file(tmp_path, capsys):
    (tmp_path / "half_written.py").write_text("x = (\n")
    path = tmp_path / "uses_it.py"
    path.write_text("import half_written\n")
    assert main([str(path)]) == 1
    said = capsys.readouterr().err
    assert "pyv can't read uses_it.py: it imports a file Python can't read: half_written.py, line 1" in said
    assert "Traceback" not in said


def test_a_file_that_reads_input_while_loading_does_not_wait(tmp_path):
    path = tmp_path / "asks.py"
    path.write_text("name = input()\n")
    with pytest.raises(PyvPythonError, match="raised EOFError"):
        load_model(path)


# The values of a type

UserId = typing.NewType("UserId", bool)
Either = typing.TypeVar("Either", bool, None)
Flag = typing.TypeVar("Flag", bound=bool)
Anything = typing.TypeVar("Anything")


@pytest.mark.parametrize(
    ("hint", "values"),
    [
        (UserId, (False, True)),
        (Either, (False, True, None)),
        (Flag, (False, True)),
        (typing.Final[bool], (False, True)),
        (bytes, (b"", b"a", b"b")),
        (complex, (0j, 1 + 0j, 1j, -1.5 + 2j)),
        (decimal.Decimal, tuple(map(decimal.Decimal, ("-1.5", "0", "0.1", "2")))),
        (fractions.Fraction, (fractions.Fraction(-3, 2), fractions.Fraction(0), fractions.Fraction(1, 2), fractions.Fraction(2))),
        (datetime.date, (datetime.date(2024, 1, 1), datetime.date(2024, 2, 29), datetime.date(2024, 12, 31))),
        (datetime.time, (datetime.time(0, 0), datetime.time(12, 30), datetime.time(23, 59, 59))),
        (frozenset[bool], (frozenset(), frozenset({False}), frozenset({True}), frozenset({False, True}))),
        (abc.Set[bool], (frozenset(), frozenset({False}), frozenset({True}), frozenset({False, True}))),
        (typing.Sequence[None], ([], [None], [None, None], [None, None, None])),
        (abc.Iterable[None], ([], [None], [None, None], [None, None, None])),
        (typing.Mapping[None, bool], ({}, {None: False}, {None: True})),
        (abc.MutableMapping[None, bool], ({}, {None: False}, {None: True})),
    ],
)
def test_values_of_a_type(hint, values):
    found = get_domain(hint, "a parameter")
    assert found == values
    assert [type(value) for value in found] == [type(value) for value in values]


def test_values_of_the_datetime_types():
    assert len(get_domain(datetime.datetime, "a parameter")) == 3
    assert all(type(value) is datetime.datetime for value in get_domain(datetime.datetime, "a parameter"))
    assert datetime.timedelta(0) in get_domain(datetime.timedelta, "a parameter")


def test_a_type_alias_and_a_newtype_as_parameter_types(model):
    result = check(
        model(
            """
            from typing import Literal, NewType
            UserId = NewType("UserId", bool)
            type Amount = Literal[1, 2]
            n = 0
            def go(user: UserId, amount: Amount):
                global n
                n += amount
            @invariant
            def small():
                return n < 3
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "go(False, 1)", "go(False, 2)"]


def test_the_new_types_can_be_kept_in_the_state(model):
    result = check(
        model(
            """
            import datetime, decimal, fractions
            seen = None
            def a(value: bytes | complex | decimal.Decimal | fractions.Fraction):
                global seen
                seen = value
            def b(value: datetime.date | datetime.datetime | datetime.time | datetime.timedelta):
                global seen
                seen = value
            """
        )
    )
    assert result.ok and result.distinct_states > 20


class _Shape(typing.Protocol):
    def area(self) -> int: ...


class _Abstract(abc.Sized):
    pass


@pytest.mark.parametrize(
    ("hint", "said"),
    [
        (typing.Any, "Any is every value there is. Give it the type of what is really passed"),
        (object, "object is every value there is"),
        (Anything, "the type variable Anything stands for any type at all"),
        (typing.Callable[[int], int], "pyv doesn't make up functions to pass. Take a name instead"),
        (abc.Callable, "pyv doesn't make up functions to pass"),
        (_Shape, "_Shape is a Protocol, which says what an object can do and not which objects there are. Name the classes"),
        (_Abstract, "_Abstract is an abstract class, so there are no objects of it to make"),
        (list, r"list doesn't say what it holds. Say what, as in list\[int\]"),
        (dict, r"dict doesn't say what it holds. Say what, as in dict\[str, int\]"),
        (typing.Sequence, r"Sequence doesn't say what it holds. Say what, as in Sequence\[int\]"),
    ],
)
def test_a_type_with_no_values_to_list_says_what_to_write_instead(hint, said):
    with pytest.raises(PyvUnsupportedError, match="pyv can't list the values of parameter k of go: " + said):
        get_domain(hint, "parameter k of go")


def test_a_parameter_whose_type_has_no_values_is_an_error_not_a_pass(model):
    path = model(
        """
        from typing import Annotated
        n = 0
        def go(k: Annotated[int, lambda value: value > 100]):
            global n
            n = k
        @invariant
        def small():
            return n < 50
        """
    )
    with pytest.raises(PyvPythonError, match="parameter k of go has no values among those pyv tries, so go would never be called"):
        load_model(path)


def test_too_many_calls_says_how_many_values_each_parameter_has(model):
    path = model(
        """
        n = 0
        def go(a: int, b: int, c: int, d: int, e: int, f: int, g: int, h: int):
            global n
            n += 1
        """
    )
    with pytest.raises(PyvUnsupportedError) as raised:
        load_model(path)
    said = str(raised.value)
    assert "that is 5,764,801 calls from each state (a has 7, b has 7," in said
    assert "it tries at most 1,000,000. List fewer values for a parameter with @assume.values" in said


# What is an action


def test_a_partial_of_a_function_is_an_action_with_the_parameters_left(model):
    path = model(
        """
        import functools
        from typing import Literal
        total = 0
        log = []
        def _add(first: int, second: Literal[1, 2], *, scale: Literal[1, 10] = 1, note: str = "x"):
            global total
            total += first * second * scale
            log.append(note)
        add_five = functools.partial(_add, 5, note="five")
        _hidden = functools.partial(_add, 100)
        LOOKUP = functools.partial(_add, 100)
        @invariant
        def small():
            return total < 100
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["add_five"]
    assert [name for name, _ in loaded.actions[0].parameters] == ["second", "scale"]
    result = check(loaded)
    assert labels(result.violation.trace) == ["start", "add_five(2, 10)"]
    assert result.violation.trace[-1].state == {"total": 100, "log": ["five"]}


def test_a_partial_of_something_that_is_no_function_of_the_users_is_not_an_action(model):
    path = model(
        """
        import functools
        n = 0
        to_int = functools.partial(int, base=2)
        def go():
            global n
            n = to_int("1")
        """
    )
    assert [action.name for action in load_model(path).actions] == ["go"]


def test_class_methods_and_static_methods_are_actions_as_other_methods_are(model):
    path = model(
        """
        class Counter:
            issued = 0
            def __init__(self):
                self.count = 0
            def one(self):
                self.count += 1
            @classmethod
            def issue(cls, amount: bool):
                cls.issued += int(amount)
            @staticmethod
            def reset():
                Counter.issued = 0
            @classmethod
            def _private(cls):
                cls.issued = 99
        counter = Counter()
        @invariant
        def small():
            return Counter.issued < 2
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["counter.one", "counter.issue", "counter.reset"]
    result = check(loaded)
    assert labels(result.violation.trace) == ["start", "counter.issue(True)", "counter.issue(True)"]


def test_a_class_method_marked_action_is_an_action_beside_functions(model):
    path = model(
        """
        from pyv import action
        class Counter:
            issued = 0
            @classmethod
            @action
            def issue(cls):
                cls.issued += 1
            def unmarked(self):
                pass
        counter = Counter()
        def step():
            pass
        """
    )
    assert [action.name for action in load_model(path).actions] == ["step", "counter.issue"]


def test_methods_of_objects_in_a_list_or_dict_are_actions(model):
    path = model(
        """
        class Counter:
            def __init__(self):
                self.count = 0
            def add(self, amount: bool):
                self.count += int(amount)
        counters = [Counter(), Counter()]
        named = {"a": Counter()}
        @invariant
        def small():
            return counters[1].count + named["a"].count < 2
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["counters[0].add", "counters[1].add", "named['a'].add"]
    assert "counters[0].add, counters[1].add, named['a'].add" in loaded.notes[-1]
    result = check(loaded)
    assert labels(result.violation.trace) == ["start", "counters[1].add(True)", "counters[1].add(True)"]


def test_an_object_that_left_its_list_has_no_step_to_take(model):
    result = check(
        model(
            """
            class Job:
                def __init__(self):
                    self.done = False
                def finish(self):
                    self.done = True
                    jobs.remove(self)
            jobs = [Job(), Job()]
            """
        )
    )
    assert result.ok and result.distinct_states == 3


def test_methods_of_objects_in_a_list_are_not_actions_beside_a_function(model):
    path = model(
        """
        class Counter:
            def __init__(self):
                self.count = 0
            def add(self):
                self.count += 1
        counters = [Counter()]
        def step():
            counters[0].add()
        """
    )
    assert [action.name for action in load_model(path).actions] == ["step"]


def test_an_object_that_can_be_called_is_an_action_and_its_fields_are_state(model):
    path = model(
        """
        class Bump:
            def __init__(self):
                self.count = 0
            def __call__(self, amount: bool):
                self.count += int(amount)
            def reset(self):
                self.count = 0
        bump = Bump()
        _hidden = Bump()
        @invariant
        def small():
            return bump.count < 2
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["bump"]
    assert "bump" in loaded.state_names
    result = check(loaded)
    assert labels(result.violation.trace) == ["start", "bump(True)", "bump(True)"]
    assert result.violation.trace[-1].state["bump"].count == 2


def test_what_a_function_does_to_an_object_that_can_be_called_is_seen(model):
    # Such an object was once left out of the state, so this passed.
    result = check(
        model(
            """
            class Bump:
                def __init__(self):
                    self.count = 0
                def __call__(self):
                    self.count += 1
            _bump = Bump()
            def go():
                _bump()
            @invariant
            def small():
                return _bump.count < 3
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "go()", "go()", "go()"]


def test_an_object_used_as_a_decorator_is_not_an_action(model):
    path = model(
        """
        class Registry:
            def __init__(self):
                self.names = []
            def __call__(self, function):
                self.names.append(function.__name__)
                return function
        register = Registry()
        n = 0
        @register
        def go():
            global n
            n = 1
        """
    )
    assert [action.name for action in load_model(path).actions] == ["go"]


def test_an_imported_function_is_an_action_only_when_all_lists_it(model, tmp_path):
    (tmp_path / "shared_steps.py").write_text("count = 0\ndef bump():\n    global count\n    count += 1\n")
    source = """
        from shared_steps import bump
        import shared_steps
        @invariant
        def small():
            return shared_steps.count < 2
    """
    with pytest.raises(PyvPythonError, match="has no actions.*bump is imported from another file.*__all__"):
        load_model(model(source))
    listed = model(source + "    __all__ = ['bump', 'small']\n")
    result = check(listed)
    assert labels(result.violation.trace) == ["start", "bump()", "bump()"]


@pytest.mark.parametrize("kind", ["def", "async def"])
def test_a_generator_is_still_refused(model, kind):
    path = model(
        f"""
        n = 0
        {kind} go():
            global n
            n += 1
            yield
        """
    )
    with pytest.raises(PyvError, match="go is a generator, so calling it runs none of its code"):
        load_model(path)


# The values of a type: equal values of different types are different values.


def test_equal_values_of_different_types_are_each_tried():
    assert get_domain(int | bool, "x") == (-3, -2, -1, 0, 1, 2, 3, False, True)
    assert [type(value) for value in get_domain(bool | int, "x")[:3]] == [bool, bool, int]
    both = get_domain(float | int, "x")
    assert [value for value in both if type(value) is int] == [-3, -2, -1, 0, 1, 2, 3]
    assert [type(value) for value in get_domain(typing.Literal[1, True], "x")] == [int, bool]
    assert get_domain(typing.Literal[0, False, None], "x") == (0, False, None)
    zeros = get_domain(typing.Annotated[float, [0.0, -0.0, 0.0]], "x")
    assert [str(value) for value in zeros] == ["0.0", "-0.0"]


def test_a_union_of_int_and_bool_reaches_the_call_that_breaks_the_rule(model):
    path = model(
        """
        seen = None
        def put(value: int | bool):
            global seen
            seen = value
        @invariant
        def never_true():
            return seen is not True
        """
    )
    assert labels(check(path).violation.trace) == ["start", "put(True)"]


def test_enums_that_are_numbers_and_flags():
    import enum

    class Level(enum.IntEnum):
        LOW = 1
        HIGH = 2

    class Access(enum.Flag):
        READ = 1
        WRITE = 2

    assert len(get_domain(Level | int, "x")) == 9
    assert get_domain(Access, "x") == (Access(0), Access.READ, Access.WRITE, Access.READ | Access.WRITE)


def test_sets_and_dicts_tell_one_from_true():
    sets = get_domain(set[typing.Literal[1, True]], "x")
    assert [(type(next(iter(item))) if item else None) for item in sets] == [None, int, bool]
    assert len(get_domain(dict[typing.Literal[1, True], bool], "x")) == 5


def test_a_default_that_differs_only_by_type_is_tried(model):
    path = model(
        """
        seen = 0
        def put(value: typing.Literal[0, 1] = False):
            global seen
            seen = value
        @invariant
        def never_false():
            return seen is not False
        """.replace("typing.", "__import__('typing').")
    )
    assert labels(check(path).violation.trace) == ["start", "put(False)"]


# Annotated metadata: only what was written as a condition limits the values.


def test_a_validator_in_annotated_is_not_a_condition(model):
    path = model(
        """
        from typing import Annotated
        def _clean(text: str) -> str:
            return text.strip()
        name: Annotated[str, _clean] = "x"
        def rename(new: Annotated[str, _clean]):
            global name
            name = new
        @invariant
        def never_empty():
            return name != ""
        """
    )
    loaded = load_model(path)
    assert [rule.name for rule in loaded.invariants] == ["never_empty"]
    assert any("_clean in the type of parameter new of rename is not taken as a condition" in note for note in loaded.notes)
    assert labels(check(loaded).violation.trace) == ["start", "rename('')"]


def test_a_lambda_and_a_function_that_returns_bool_are_conditions(model):
    path = model(
        """
        from typing import Annotated
        def _positive(n: int) -> bool:
            return n > 0
        x: Annotated[int, _positive] = 1
        def put(a: Annotated[int, _positive], b: Annotated[int, lambda n: n < 0]):
            pass
        """
    )
    loaded = load_model(path)
    assert loaded.actions[0].parameters == (("a", (1, 2, 3)), ("b", (-3, -2, -1)))
    assert [rule.name for rule in loaded.invariants] == ["x: Annotated[int, _positive]"]
    assert loaded.notes == []


def test_a_condition_that_does_not_answer_true_or_false_is_an_error(model):
    path = model("from typing import Annotated\ndef put(v: Annotated[str, lambda s: s.strip()]):\n    pass\n")
    with pytest.raises(PyvPythonError, match="must return True or False, and the lambda returned '' for ''"):
        load_model(path)
    raising = model("from typing import Annotated\ndef put(v: Annotated[int | None, lambda n: n > 0]):\n    pass\n")
    with pytest.raises(PyvPythonError, match="condition in the type of parameter v of put raised TypeError.*for the value None"):
        load_model(raising)


def test_the_limits_of_annotated_types_are_read(model, tmp_path):
    (tmp_path / "annotated_types.py").write_text(
        "class Gt:\n    def __init__(self, gt):\n        self.gt = gt\n"
        "class Doc:\n    def __init__(self, text):\n        self.text = text\n"
    )
    path = model(
        """
        from typing import Annotated
        from annotated_types import Doc, Gt
        def put(v: Annotated[int, Gt(1), Doc("how many")]):
            pass
        """
    )
    try:
        assert load_model(path).actions[0].parameters == (("v", (2, 3)),)
    finally:
        sys.modules.pop("annotated_types", None)


# Types that can't be read as written.


def test_a_type_only_a_type_checker_sees(model):
    source = """
        from typing import TYPE_CHECKING
        if TYPE_CHECKING:
            from decimal import Decimal
        n = 0
        def inc({taken}) -> "Decimal | None":
            global n
            n = 1
        @invariant
        def small():
            return n < 1
        """
    assert labels(check(model(source.format(taken=""))).violation.trace) == ["start", "inc()"]
    with pytest.raises(PyvPythonError, match="can't read the type of parameter by of inc: NameError.*Decimal.*TYPE_CHECKING"):
        load_model(model(source.format(taken="by: 'Decimal'")))


def test_one_unreadable_variable_type_stops_the_load_and_is_named(model):
    # Its type would have been a rule of its own: left out without a word, that rule is never checked.
    path = model(
        """
        from typing import Annotated
        handle: "Missing" = None
        x: Annotated[int, lambda n: n > 0] = 1
        def inc():
            global x
            x -= 1
        """
    )
    with pytest.raises(PyvPythonError, match="can't work out the type written on handle .*Missing"):
        check(path)


def test_a_variable_type_kept_for_the_type_checker_is_a_note_not_an_error(model):
    # Such a name is a class imported for the type checker's sake, which is common and no mistake.
    path = model(
        """
        from typing import TYPE_CHECKING, Annotated
        if TYPE_CHECKING:
            from decimal import Decimal
        price: "Decimal | None" = None
        x: Annotated[int, lambda n: n > 0] = 1
        def inc():
            global x
            x -= 1
        """
    )
    result = check(path)
    assert result.violation is not None and "x: Annotated[int, lambda n: n > 0]" in result.violation.message
    assert any("price" in note and "TYPE_CHECKING" in note for note in load_model(path).notes)


def test_a_decorator_without_wraps_names_the_action(model):
    path = model(
        """
        def _logged(function):
            def inner(*args, **kwargs):
                return function(*args, **kwargs)
            return inner
        @_logged
        def go(by: bool):
            pass
        """
    )
    with pytest.raises(PyvUnsupportedError, match="what parameters go takes: a decorator wraps it in inner.*functools.wraps"):
        load_model(path)
    with pytest.raises(PyvUnsupportedError, match=r"can't call go with \*args or \*\*kwargs: give \*args a type"):
        load_model(model("def go(*args):\n    pass\n"))


def test_a_type_that_names_itself_is_followed_two_levels(model):
    path = model(
        """
        type Tree = bool | list[Tree]
        class Node:
            def __init__(self, next: "Node | None"):
                self.next = next
        def put(tree: Tree):
            pass
        def link(node: Node):
            pass
        """
    )
    loaded = load_model(path)
    trees = loaded.actions[0].parameters[0][1]
    assert [] in trees and [[]] in trees and [True, []] in trees and [[True]] not in trees
    assert sorted(node.next is None for node in loaded.actions[1].parameters[0][1]) == [False, True]


def test_a_typed_dict_key_that_may_be_left_out_is_tried_both_ways():
    class Command(typing.TypedDict):
        name: typing.Literal["go"]
        level: typing.NotRequired[bool]

    class Loose(typing.TypedDict, total=False):
        level: bool
        name: typing.Required[typing.Literal["go"]]

    wanted = [{"name": "go"}, {"name": "go", "level": False}, {"name": "go", "level": True}]
    assert list(get_domain(Command, "x")) == wanted
    assert sorted(get_domain(Loose, "x"), key=repr) == sorted(wanted, key=repr)


def test_a_dataclass_is_made_the_way_its_init_takes():
    import dataclasses

    @dataclasses.dataclass(kw_only=True, slots=True)
    class Order:
        paid: bool
        tags: list[bool] = dataclasses.field(default_factory=list)
        rush: dataclasses.InitVar[bool] = False

        def __post_init__(self, rush):
            if rush and not self.paid:
                raise ValueError("pay first")

    made = get_domain(Order, "x")
    assert len(made) == 2 * 15 * 2 - 15

    class Pair(typing.NamedTuple):
        first: bool
        second: typing.Literal[1, 2] = 1

    assert len(get_domain(Pair, "x")) == 4
    assert get_domain(tuple[()], "x") == ((),)
    assert len(get_domain(tuple[bool, ...], "x")) == 15


def test_a_type_with_too_many_values_stops_before_they_are_made():
    with pytest.raises(PyvUnsupportedError, match="every list of up to 3 of its 400 items is 64,000,000 values"):
        get_domain(list[list[list[int]]], "parameter x of go")


# What is a step: wrappers round a function, and what is passed over.


def test_a_cached_function_and_a_staticmethod_are_actions(model):
    path = model(
        """
        import functools
        n = 0
        @functools.lru_cache(maxsize=None)
        def setup(big: bool):
            global n
            n = 7
        @staticmethod
        def inc():
            global n
            n += 1
        @invariant
        def small():
            return n < 3
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["setup", "inc"]
    assert labels(check(loaded, repeat=False).violation.trace) == ["start", "setup(False)"]
    # What the cache remembers is part of the state: made again from the same state, the call
    # does the same again.
    assert labels(check(load_model(path)).violation.trace) == ["start", "setup(False)"]


def test_a_cached_rule_is_a_rule(model):
    path = model(
        """
        import functools
        n = 0
        def inc():
            global n
            n += 1
        @invariant
        @functools.cache
        def small():
            return n < 1
        """
    )
    assert [rule.name for rule in load_model(path).invariants] == ["small"]


def test_what_can_be_called_and_is_no_step_is_noted(model):
    path = model(
        """
        import operator
        from typing import Literal
        items = []
        Side = Literal["left", "right"]
        push = items.append
        size = len
        first = operator.itemgetter(0)
        def inc():
            pass
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["inc"]
    (note,) = loaded.notes
    assert note.startswith("Not taken as steps, though the file can call them: push (it is a method of one list")
    assert "size (" in note and "first (" in note and "Side" not in note


def test_a_context_manager_is_refused_as_one(model):
    path = model("import contextlib\n@contextlib.contextmanager\ndef scope():\n    yield\n")
    with pytest.raises(PyvPythonError, match="scope is a context manager"):
        load_model(path)


# A mark is used or it is an error.

STEP = """
        n = 0
        def inc():
            global n
            if n < 3:
                n += 1
"""


@pytest.mark.parametrize(
    "rest, said",
    [
        ("@invariant\ndef _small():\n    return n < 2\n", r"_small \(line \d+\) is marked @invariant.*starts with an underscore"),
        ("__all__ = ['inc']\n@invariant\ndef small():\n    return n < 2\n", "small .* is marked @invariant.*__all__ doesn't list it"),
        ("def _make():\n    @invariant\n    def small():\n        return n < 2\n_make()\n", "_make.small .*inside the function _make"),
        ("@invariant\ndef small():\n    return n < 2\ndef small():\n    return True\n", r"line \d+ defines small again"),
        ("invariant(lambda: n < 2)\n", "the lambda is given no name"),
        ("@invariant\nclass Rules:\n    pass\n", "@invariant was put on the class Rules"),
        ("from pyv import action\n@action\nclass Door:\n    def push(self):\n        pass\n", "class Door is marked @action.*no variable of the file holds a Door"),
        (
            "from pyv import action\n@action\nclass Door:\n    def _push(self):\n        pass\ndoor = Door()\n",
            "class Door is marked @action.*no public method",
        ),
        ("from pyv import action\naction(list)\n", "@action can't be put on list"),
        ("class Counter:\n    @invariant\n    def small(self):\n        return n < 2\n", "Counter.small is marked @invariant, but no variable of the file holds a Counter"),
        (
            "from pyv import assume\nclass Counter:\n    @assume.fair\n    def bump(self):\n        pass\ncounter = Counter()\n",
            "Counter.bump .* is marked @assume.fair.*mark it, or its class, @action as well",
        ),
        ("from pyv import leads_to\n@leads_to\ndef later():\n    return True\n", "later: a mark that takes something in brackets was written without it"),
        ("from pyv import may_raise\n@may_raise\ndef go():\n    pass\n", "@may_raise takes the exceptions"),
        ("from pyv import assume\n@assume.max_calls\ndef go():\n    pass\n", "@assume.max_calls takes the most times"),
        ("from pyv import assume\n@invariant\n@assume.fair\ndef small():\n    return True\n", "small is marked @assume.fair and @invariant. A function is one thing"),
        ("from pyv import eventually\n@invariant\n@eventually\ndef small():\n    return True\n", "A function is one thing"),
        ("from pyv import assume\ndef fair(f):\n    return f\n@fair\n@assume.fair\ndef _go():\n    pass\n", "_go .* is marked @assume.fair"),
    ],
)
def test_a_mark_pyv_would_not_use_is_an_error(model, rest, said):
    with pytest.raises(PyvPythonError, match=said):
        load_model(model(textwrap.dedent(STEP) + rest))


def test_a_marked_function_from_another_file_needs_all(model, tmp_path):
    (tmp_path / "shared_rules.py").write_text("from pyv import invariant\n@invariant\ndef never():\n    return False\n")
    source = textwrap.dedent(STEP) + "from shared_rules import never\n"
    with pytest.raises(PyvPythonError, match="never .* is marked @invariant.*comes from shared_rules.py.*__all__"):
        load_model(model(source))
    assert check(model(source + "__all__ = ['inc', 'never']\n")).violation.name == "never"


def test_marks_that_are_used_in_less_usual_places(model):
    path = model(
        textwrap.dedent(STEP)
        + textwrap.dedent(
            """
            import functools
            from pyv import leads_to
            def _logged(function):
                @functools.wraps(function)
                def inner(*args, **kwargs):
                    return function(*args, **kwargs)
                return inner
            def _make():
                @invariant
                def made():
                    return n < 9
                return made
            from_factory = _make()
            by_call = invariant(lambda: n < 9)
            @_logged
            @invariant
            def wrapped():
                return n < 9
            @invariant
            def done():
                return n < 9
            @leads_to(done)
            def started():
                return n > 0
            """
        )
    )
    loaded = load_model(path)
    assert [rule.name for rule in loaded.invariants] == ["from_factory", "by_call", "wrapped", "done"]
    assert [action.name for action in loaded.actions] == ["inc"]


def test_a_rule_written_in_a_class(model):
    path = model(
        """
        from pyv import always
        class Counter:
            def __init__(self):
                self.n = 0
            def inc(self):
                if self.n < 3:
                    self.n += 1
            @invariant
            def small(self):
                return self.n < 2
            @always
            def grows(self, before):
                return self.n >= before.counter.n
        class Rules:
            @invariant
            def plain():
                return counter.n < 3
            @staticmethod
            @invariant
            def static():
                return counter.n < 3
            @classmethod
            @invariant
            def of_class(cls):
                return counter.n < 3
        counter = Counter()
        """
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["counter.inc"]
    assert [rule.name for rule in loaded.invariants] == ["counter.small", "Rules.plain", "Rules.static", "Rules.of_class"]
    assert [rule.name for rule in loaded.step_properties] == ["counter.grows"]
    result = check(loaded)
    assert result.violation.name == "counter.small"
    assert labels(result.violation.trace) == ["start", "counter.inc()", "counter.inc()"]


# A rule gives its answer when it is called.


@pytest.mark.parametrize(
    "rule, said",
    [
        ("async def small():\n    return n < 2\n", "small is marked @invariant and is an `async def`"),
        ("def small():\n    yield n < 2\n", "small is marked @invariant and has a `yield` in it"),
    ],
)
def test_a_rule_that_is_async_or_a_generator_is_refused(model, rule, said):
    with pytest.raises(PyvPythonError, match=said):
        load_model(model(textwrap.dedent(STEP) + "@invariant\n" + rule))


@pytest.mark.parametrize(
    "returned, said",
    [
        ("(x > 0 for x in [n])", "small returned a generator, which is always true"),
        ("map(bool, [n])", "small returned a map object, which is always true"),
        ("inc", "small returned <function inc>, which is always true"),
        ("_wait()", "small returned a coroutine, which is always true"),
    ],
)
def test_a_result_that_is_always_true_is_an_error(model, returned, said):
    path = model(textwrap.dedent(STEP) + f"async def _wait():\n    return False\n@invariant\ndef small():\n    return {returned}\n")
    with pytest.raises(PyvPythonError, match=said):
        check(path)


def test_other_results_count_as_python_counts_them(model):
    source = textwrap.dedent(STEP) + "@invariant\ndef small():\n    return {returned}\n"
    assert check(model(source.format(returned="[n] if n < 2 else []"))).violation.name == "small"
    assert check(model(source.format(returned="None if n == 2 else 1"))).violation.name == "small"
    assert check(model(source.format(returned="'yes'"))).ok


def test_a_file_whose_name_begins_with_pyv_is_the_users_own(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(tmp_path)
    (tmp_path / "pyv_box_of_mine.py").write_text("class Box:\n    count = 0\n\n\ndef bump():\n    Box.count += 1\n")
    (tmp_path / "model.py").write_text(
        "from pyv_box_of_mine import Box as _Box, bump as _bump\nfrom pyv import invariant\n\n"
        "def step():\n    _bump()\n\n@invariant\ndef small():\n    return _Box.count < 2\n"
    )
    assert check(tmp_path / "model.py", max_states=20).violation.name == "small"


def values_of(path):
    return {action.name: dict(action.parameters) for action in load_model(path).actions}


def test_within_lists_the_values_of_a_parameter(model):
    path = model(
        """
        import functools
        from typing import TYPE_CHECKING, Any, Literal
        from pyv import assume, action
        if TYPE_CHECKING:
            from somewhere import Unseen
        def _logged(function):
            @functools.wraps(function)
            def inner(*args, **kwargs):
                return function(*args, **kwargs)
            return inner
        x = 0
        @assume.values(name=["alice", "bob"])
        def typed(name: str, flag: bool): pass
        @assume.values(name=(n for n in "ab"), count=range(2))
        def untyped(name, count=9): pass
        @assume.values(name=[1, True, 1])
        def anything(name: Any): pass
        @assume.values(name=["a"])
        def unseen(name: "Unseen"): pass
        @assume.values(name=["a"])
        @_logged
        def outside(name: str) -> None: pass
        @_logged
        @assume.values(name=["a"])
        def inside(name: str) -> None: pass
        @assume.values(name=["a"])
        @assume.values(count=[5])
        def both(name: str, count: int): pass
        @assume.values(items=[1])
        def many(*items): pass
        @assume.values(name=["a"])
        async def later(name: str): pass
        @assume.values(name=["a"], count=[7])
        def _whole(name: str, count: int): pass
        part = functools.partial(_whole, "z")
        class Box:
            @action
            @assume.values(size=[4])
            def fill(self, size: int): pass
            @assume.values(size=[4])
            @action
            @staticmethod
            def fixed(size: int): pass
        box = Box()
        """
    )
    found = values_of(path)
    assert found["typed"] == {"name": ("alice", "bob"), "flag": (False, True)}
    assert found["untyped"] == {"name": ("a", "b"), "count": (0, 1)}
    assert found["anything"] == {"name": (1, True)}
    for name in ("unseen", "outside", "inside", "later"):
        assert found[name] == {"name": ("a",)}, name
    assert found["both"] == {"name": ("a",), "count": (5,)}
    assert found["many"] == {"items": ((), (1,), (1, 1), (1, 1, 1))}
    assert found["part"] == {"count": (7,)}
    assert found["box.fill"] == found["box.fixed"] == {"size": (4,)}


def test_listed_values_are_said_to_be_assumed(model):
    path = model(
        """
        from pyv import assume
        x = 0
        @assume.values(amount=[1, 5], other=range(100))
        def go(amount: int, other: int): pass
        """
    )
    assert load_model(path).assumptions() == [
        "go is called only with amount = 1 or 5",
        "go is called only with other = 0, 1, ... or 99 (100 values)",
    ]


def test_within_marks_a_condition(model):
    loaded = load_model(model("from pyv import assume\nx = 0\ndef go():\n    pass\n@assume.within\ndef small():\n    return x < 3\n"))
    assert [rule.name for rule in loaded.constraints] == ["small"]


@pytest.mark.parametrize(
    ("mark", "said"),
    [
        ("@assume.values()", "takes the values to try by parameter"),
        ("@assume.values(name='alice')", "takes a list of values for name"),
        ("@assume.values(name=3)", "takes a list of values for name"),
        ("@assume.values(name=[])", "no values for name"),
        ("@assume.values(nmae=['a'])", "lists values for nmae, and go takes name"),
        ("@invariant\n@assume.values(name=['a'])", "one thing to pyv"),
        ("@assume.within(name=['a'])", "unexpected keyword argument"),
    ],
)
def test_listed_values_that_make_no_sense_are_an_error(model, mark, said):
    with pytest.raises(PyvPythonError, match=said):
        load_model(model(f"from pyv import assume\nx = 0\n{mark}\ndef go(name: str):\n    pass\n"))


def test_a_mark_gives_back_the_function_it_is_put_on():
    from pyv import assume, eventually, invariant, leads_to, may_raise, refines

    def go(amount: int) -> str:
        return str(amount)

    before = (go.__annotations__, inspect.signature(go))
    marks = [assume.fair, assume.max_calls(1), assume.values(amount=[1]), eventually, may_raise(ValueError), invariant, leads_to(go), refines("x.py")]
    assert all(mark(go) is go for mark in marks)
    assert (go.__annotations__, inspect.signature(go)) == before and go(1) == "1"


def test_the_limits_annotated_types_writes_choose_the_values(model):
    # Made here, since pyv reads them by name and doesn't need the package.
    path = model(
        """
        from typing import Annotated
        def _kind(name):
            return type(name, (), {"__module__": "annotated_types", "__init__": lambda self, **limits: vars(self).update(limits)})
        _Gt, _Ge, _Lt, _Le, _Interval, _MultipleOf = map(_kind, ("Gt", "Ge", "Lt", "Le", "Interval", "MultipleOf"))
        x = 0
        def go(
            a: Annotated[int, _Gt(gt=1)], b: Annotated[int, _Ge(ge=2)], c: Annotated[int, _Lt(lt=-1)], d: Annotated[int, _Le(le=-2)],
            e: Annotated[int, _Interval(ge=0, lt=2)], f: Annotated[int, _MultipleOf(multiple_of=2)],
        ):
            pass
        """
    )
    [action] = load_model(path).actions
    assert dict(action.parameters) == {"a": (2, 3), "b": (2, 3), "c": (-3, -2), "d": (-3, -2), "e": (0, 1), "f": (-2, 0, 2)}


HELPERS = """
    import asyncio
    from pyv import action, assume
    n = 0
    {mark}
    async def worker():
        global n
        n = 1
    def _start():
        return asyncio.gather(worker())
    @assume.max_calls(1)
    async def main():
        await _start()
    """


def test_a_helper_that_is_an_action_too_is_pointed_out(model):
    note = load_model(model(HELPERS.format(mark=""))).notes[0]
    assert note.startswith("worker is an action, called at any moment, and _start uses it as well. If it is only a helper, name it _worker")
    for mark in ("@assume.uncalled", "@action", "@assume.max_calls(2)"):
        assert load_model(model(HELPERS.format(mark=mark))).notes == []


def test_no_example_has_a_helper_that_is_an_action_too():
    for path in sorted((Path(__file__).parent.parent / "examples").glob("*.py")):
        assert not any("only a helper" in note for note in load_model(path).notes), path.name


@pytest.mark.parametrize("source", ["def go():\n    assume(n == 1)\n", "async def go():\n    assume(n == 1)\n", "@assume\ndef go():\n    pass\n"])
def test_calling_assume_says_what_to_write_instead(model, source):
    with pytest.raises(PyvPythonError, match="assume is not called itself. .*if not condition: return.*@assume.within"):
        check(model(f"from pyv import assume\nn = 0\n{source}"))
