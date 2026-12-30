"""What a check must keep apart: one model from the next, a rule from the state it reads, and
the check from the program that makes it."""

import collections
import datetime
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import pyv
from pyv import PyvError, PyvPythonError, PyvUnsupportedError, check, load_model
from pyv.cli import main
from pyv.memory.values import duplicate


@pytest.fixture
def write(tmp_path):
    def make(name, source):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))
        return path

    return make


USES_HELPER = """
from pyv import invariant
import helper
x = 0
def add():
    global x
    x = min(x + 1, helper.LIMIT)
@invariant
def small(): return x < 5
"""


def test_each_model_gets_the_helper_beside_it(write, capsys):
    for folder, limit in (("a", 1), ("b", 9)):
        write(f"{folder}/helper.py", f"LIMIT = {limit}\n")
        write(f"{folder}/m.py", USES_HELPER)
    one, two = write("a/m.py", USES_HELPER), write("b/m.py", USES_HELPER)
    assert main([str(one), str(two), "--workers", "1"]) == 12
    first, second = load_model(one), load_model(two)
    # A model loaded before another still has its own, for a check.
    assert check(first).ok and not check(second).ok
    assert "helper" in first.imports and first.imports["helper"] is not second.imports["helper"]


def test_an_import_inside_a_call_finds_the_models_own_file(write):
    source = USES_HELPER.replace("import helper\n", "").replace("    global x\n", "    global x\n    import helper\n")
    models = []
    for folder, limit in (("a", 1), ("b", 9)):
        write(f"{folder}/helper.py", f"LIMIT = {limit}\n")
        models.append(load_model(write(f"{folder}/m.py", source)))
    assert [check(model).ok for model in models] == [True, False]


def test_a_helper_that_was_edited_is_read_again(write):
    helper, path = write("helper.py", "LIMIT = 1\n"), write("m.py", USES_HELPER)
    assert check(path).ok
    helper.write_text("LIMIT = 9  # changed\n")
    assert not check(path).ok


def test_a_module_the_program_imported_from_elsewhere_is_left_alone(write, monkeypatch):
    write("mine/helper_of_mine.py", "LIMIT = 1\n")
    monkeypatch.syspath_prepend(str(write("mine/helper_of_mine.py", "LIMIT = 1\n").parent))
    import helper_of_mine

    write("m/helper_of_mine.py", "LIMIT = 9\n")
    path = write("m/m.py", USES_HELPER.replace("import helper", "import helper_of_mine as helper"))
    assert not check(path).ok
    assert sys.modules["helper_of_mine"] is helper_of_mine


def test_a_finalizer_runs_for_an_object_held_right_in_a_variable(write):
    path = write(
        "m.py",
        """
        from pyv import invariant
        closed = 0
        class Handle:
            def __del__(self):
                global closed
                closed += 1
        handle = None
        def open_it():
            global handle
            if closed == 0: handle = Handle()
        def drop():
            global handle
            handle = None
        @invariant
        def never_closed(): return closed == 0
        """,
    )
    assert len(check(path).violation.trace) == 3


@pytest.mark.parametrize("mark", ["always", "assume.within", "assume.steps", "assume.view"])
def test_a_rule_about_a_step_that_changes_the_state_stops_the_run(write, mark):
    path = write(
        "m.py",
        f"""
        from pyv import always, assume
        log = []
        def add():
            if len(log) < 3: log.append(1)
        @{mark}
        def reads({'before' if mark in ('always', 'assume.steps') else ''}): return {'(log and log.pop(), len(log))' if mark == 'assume.view' else 'bool(log and log.pop()) or True'}
        @always
        def short(before): return len(log) < 9
        """,
    )
    with pytest.raises(PyvError, match="reads changed the state"):
        check(path)


def test_a_rule_of_an_async_model_that_changes_the_state_stops_the_run(write):
    path = write(
        "m.py",
        """
        import asyncio
        from pyv import always
        log = []
        async def add():
            if len(log) < 3: log.append(1)
            await asyncio.sleep(1)
        @always
        def newest(before): return log.pop() == 1 if log else True
        """,
    )
    with pytest.raises(PyvError, match="changed the state"):
        check(path)


REFINES = """
from pyv import refines
x = 0
def inc():
    global x
    x = (x + 1) % 4
@refines("design.py")
def as_design(): return {"y": x}
"""
DESIGN = """
from pyv import assume
y = 0
def bump():
    global y
    y = (y + 1) % 4
"""


def test_a_design_allows_only_what_its_own_check_looks_at(write):
    path = write("m.py", REFINES)
    write("design.py", DESIGN)
    assert check(path).ok
    write("design.py", DESIGN + "@assume.within\ndef small(): return y < 2\n")
    violation = check(path).violation
    assert violation.kind == "refinement" and "small" in violation.message and len(violation.trace) == 3
    write("design.py", DESIGN + "@assume.steps\ndef grows(before): return y > before.y\n")
    assert len(check(path).violation.trace) == 5


@pytest.mark.parametrize("change", [("def bump", "async def bump"), ("def bump", "@assume.max_calls(2)\ndef bump")])
def test_a_design_that_cannot_be_compared_with_is_refused(write, change):
    write("design.py", DESIGN.replace(*change))
    with pytest.raises(PyvUnsupportedError, match="design.py yet"):
        check(write("m.py", REFINES))


def test_a_mapping_that_changes_the_state_or_raises_is_told(write):
    write("design.py", DESIGN)
    changing = REFINES.replace('return {"y": x}', '\n    global x\n    x = 0\n    return {"y": 0}')
    with pytest.raises(PyvError, match="as_design changed the state"):
        check(write("m.py", changing))
    violation = check(write("n.py", REFINES.replace('"y": x', '"y": 1 // x'))).violation
    assert violation.name == "as_design" and "ZeroDivisionError" in violation.message


CLOCK = """
import random, time
from pyv import invariant
from time import monotonic
started, begun, dealt = time.time(), monotonic(), random.random()
waited = 0
def look():
    global waited
    waited = (time.time() - started, monotonic() - begun)
@invariant
def no_time_passes(): return waited in (0, (0, 0))
"""


def test_the_clock_and_chance_are_the_same_while_a_file_loads(write):
    path = write("m.py", CLOCK)
    assert check(path).ok
    assert load_model(path).initial["dealt"] == load_model(path).initial["dealt"]


def test_a_file_that_waits_for_time_to_pass_as_it_loads_is_an_error_and_no_hang(write):
    path = write("m.py", "import time\nend = time.time() + 1\nwhile time.time() < end: pass\n")
    with pytest.raises(PyvUnsupportedError, match="waits for time to pass"):
        load_model(path)


@pytest.mark.parametrize("ending", ["sys.exit(0)", "os._exit(0)", pytest.param("[0 for _ in iter(int, 1)]", marks=pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs a timer signal"))])
@pytest.mark.parametrize("mark", ["assume.view", "eventually", "always_eventually", "refines('design.py')"])
def test_a_rule_that_ends_or_never_returns_is_reported(write, mark, ending):
    write("design.py", DESIGN)
    path = write(
        "m.py",
        f"""
        import os, sys
        from pyv import always_eventually, assume, eventually, refines
        x = 0
        def inc():
            global x
            x = (x + 1) % 3
        @{mark}
        def rule():
            {ending}
        """,
    )
    violation = check(path, call_timeout=0.3).violation
    assert violation is not None and violation.message.startswith("rule ")


def test_checks_from_several_threads_take_turns(write):
    path = write("m.py", USES_HELPER.replace("import helper", "class helper: LIMIT = 3"))
    kept = os.urandom, threading.Lock, open, os.chdir
    with ThreadPoolExecutor(4) as pool:
        assert all(result.ok for result in pool.map(check, [path] * 16))
    assert kept == (os.urandom, threading.Lock, open, os.chdir)


def test_a_name_of_the_functions_own_is_not_given_twice(write):
    path = write(
        "m.py",
        """
        from pyv import invariant
        seen = ()
        def go(a: bool, **extra: bool):
            global seen
            seen = tuple(extra)
        @invariant
        def two_at_most(): return "a" not in seen and len(seen) < 2
        """,
    )
    assert check(path).violation.name == "two_at_most"


@pytest.mark.parametrize("kind", ["def", "async def"])
def test_a_starting_state_outside_within_is_left_out(write, kind):
    source = """
        from typing import Literal
        from pyv import assume, invariant
        x: Literal[0, 1, 5]
        {kind} inc():
            global x
            if x < 2: x += 1
        @assume.within
        def small(): return x < {limit}
        @invariant
        def rule(): return x < 3
        """
    assert check(write("m.py", source.format(limit=3, kind=kind))).ok
    with pytest.raises(PyvError, match="No state the model can start in"):
        check(write("n.py", source.format(limit=0, kind=kind)))


def test_a_copy_of_a_defaultdict_still_makes_what_is_missing(write):
    class Named(collections.defaultdict):
        pass

    for kind in (collections.defaultdict, Named):
        assert duplicate(kind(int))["new"] == 0
    path = write(
        "m.py",
        """
        from collections import defaultdict
        from pyv import always
        seen = defaultdict(int)
        def add(key: bool): seen[key] = min(seen[key] + 1, 2)
        @always
        def grows(before): return all(before.seen[key] <= seen[key] for key in seen)
        """,
    )
    assert check(path).ok


def test_drawing_never_writes_over_a_model(write, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = write("m.py", USES_HELPER.replace("import helper", "class helper: LIMIT = 3"))
    source = path.read_text()
    other = write("n.py", source)
    assert main(["--workers", "1", "--graph", str(path), str(other)]) == 0
    assert path.read_text() == other.read_text() == source
    assert (tmp_path / "m.states.html").exists() and (tmp_path / "n.states.html").exists()
    assert main([str(path), "--workers", "1", "--graph", str(tmp_path / "gone" / "x.html")]) == 1
    assert "can't be written" in capsys.readouterr().err


@pytest.mark.parametrize("option", [["--max-states", "-5"], ["--max-tasks", "0"], ["--workers", "abc"], ["--max-switches", "-1"]])
def test_a_limit_that_makes_no_sense_is_refused(write, option, capsys):
    with pytest.raises(SystemExit) as raised:
        main([str(write("m.py", "x = 0\n")), *option])
    assert raised.value.code == 2 and "whole number" in capsys.readouterr().err


def test_the_api_says_what_its_options_take(write):
    path = write("m.py", USES_HELPER.replace("import helper", "class helper: LIMIT = 3"))
    assert check(path, may_raise=ValueError).ok
    for options in ({"may_raise": ["ValueError"]}, {"max_states": None}, {"max_tasks": 0}):
        with pytest.raises(PyvError, match="takes"):
            check(path, **options)


def test_the_command_can_be_run_as_a_module():
    said = subprocess.run([sys.executable, "-m", "pyv", "--version"], capture_output=True, text=True, check=True)
    assert said.stdout.startswith("pyv ")


def test_a_model_is_read_as_utf_8_whatever_the_locale(tmp_path):
    path = tmp_path / "accents.py"
    path.write_text("x = 0\ndef step():\n    global x\n    x = len('é→')\n    print('é→')\n", encoding="utf-8")
    environment = {**os.environ, "LC_ALL": "en_US.ISO8859-1", "PYTHONUTF8": "0", "PYTHONIOENCODING": ""}
    done = subprocess.run(
        [sys.executable, "-m", "pyv", str(path), "--workers", "1"], env=environment, capture_output=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert load_model(path).source.count("é") == 2


def test_a_package_that_apt_installed_is_not_the_users_own():
    from pyv.memory.values import is_project_file

    assert not is_project_file("/usr/lib/python3/dist-packages/requests/api.py")


def test_what_a_library_logs_is_not_printed_at_every_call(tmp_path):
    # In a process of its own: pytest sets up logging in this one.
    path = tmp_path / "model.py"
    source = "import logging\n{setup}\nn = 0\ndef go():\n    global n\n    n = 1\n    logging.getLogger('library').warning('hello')\n"
    for setup, is_printed in (("", False), ("logging.basicConfig()", True)):
        path.write_text(source.format(setup=setup))
        done = subprocess.run([sys.executable, "-m", "pyv", str(path), "--workers", "1"], capture_output=True, text=True)
        assert done.returncode == 0 and ("hello" in done.stderr) is is_printed


@pytest.fixture
def model(tmp_path):
    def write(source):
        path = tmp_path / "model.py"
        path.write_text(textwrap.dedent(source))
        return path

    return write


def test_every_way_of_asking_the_date_gives_the_moment_the_check_holds(model):
    result = check(
        model(
            """
            import datetime, logging, time
            from pyv import invariant
            seen = None
            class Formatter(logging.Formatter):
                converter = time.gmtime
            class Timed:
                timer = time.monotonic
                def read(self): return self.timer()
            class Later(datetime.datetime): pass
            def go():
                global seen
                utc = datetime.datetime.now(datetime.UTC)
                assert type(utc) is datetime.datetime and type(Later.now()) is Later
                assert Formatter().converter(0)[0] == 1970 and Timed().read() == 0
                assert datetime.datetime.now().date() == datetime.date.today() == datetime.datetime.today().date()
                assert time.gmtime()[:6] == time.gmtime(None)[:6] == utc.timetuple()[:6]
                assert time.strftime("%Y") == time.strftime("%Y", time.localtime()) == time.ctime()[-4:]
                seen = utc.timestamp() - time.time()
            @invariant
            def same():
                return seen in (None, 0)
            """
        )
    )
    assert result.ok, str(result)
    assert abs(datetime.datetime.now().timestamp() - time.time()) < 5  # and the real one is back
    with pytest.raises(TypeError):
        datetime.datetime.now(5)


ADVANCES = """
    import time, pyv
    from pyv import assume, invariant
    made, is_old = None, False
    def make():
        global made
        made = time.monotonic()
    def time_passes():
        pyv.advance(30)
    def look():
        global is_old
        is_old = made is not None and time.monotonic() - made > 60
    @assume.within
    def two_minutes():
        return time.monotonic() <= 120
    @invariant
    def fresh():
        return not is_old
    """


@pytest.mark.parametrize("workers", [1, 2])
def test_an_action_can_let_time_pass(model, workers):
    result = check(model(ADVANCES), workers=workers)
    assert [step.label for step in result.violation.trace] == ["start", "make()", *["time_passes()"] * 3, "look()"]
    assert "the clock" in result.tracked
    held = check(model(ADVANCES.replace("> 60", "> 120")), workers=workers)
    assert held.ok and held.distinct_states > 5


def test_advance_says_where_it_can_be_called(model):
    with pytest.raises(PyvPythonError, match="in an action"):
        pyv.advance(1)
    with pytest.raises(PyvPythonError, match="0 or more"):
        pyv.advance(-1)
    with pytest.raises(PyvError, match="asyncio.sleep"):
        check(model("import pyv\nn = 0\nasync def go():\n    pyv.advance(1)\n"))
    with pytest.raises(PyvError, match="started threads"):
        check(model("import pyv, threading\nn = 0\ndef go():\n    threading.Thread(target=int).start()\n    pyv.advance(1)\n"))


def test_only_the_actions_named_are_run(model):
    path = model("from pyv import invariant\nn = 0\ndef up():\n    global n\n    n = 1\ndef wrong():\n    global n\n    n = 9\n@invariant\ndef small():\n    return n < 5\n")
    assert not check(path).ok
    result = check(path, only="up")
    assert result.ok and any("wrong is never called (--only)" in line for line in result.assumed)
    assert check(path, only=["up", "wrong"]).violation is not None
    for names, said in ((["nope"], "nope is no action of model.py. Its actions: up, wrong"), ([], "takes the name of an action")):
        with pytest.raises(PyvPythonError, match=said):
            check(path, only=names)


SETS = "from pyv import invariant\nfirst = ''\ndef pick():\n    global first\n    first = next(iter({'a', 'b', 'c'}))\n@invariant\ndef right():\n    return first != %r\n"


@pytest.mark.skipif(os.name != "posix", reason="the seed is fixed where pyv can start itself again")
def test_a_pass_that_rests_on_the_order_of_a_set_is_tried_with_other_orders(model):
    def ask(*options, **variables):
        environment = {key: value for key, value in os.environ.items() if key != "PYTHONHASHSEED"} | variables
        return subprocess.run([sys.executable, "-m", "pyv", str(path), "--workers", "1", *options], capture_output=True, text=True, env=environment)

    def first(seed):
        said = "print(next(iter({'a', 'b', 'c'})))"
        return subprocess.run([sys.executable, "-c", said], capture_output=True, text=True, env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout.strip()

    other = next(seed for seed in range(1, 50) if first(seed) != first(0))
    path = model(SETS % first(other))
    found = ask("--hash-seeds", str(other + 1))
    assert found.returncode == 12, found.stdout + found.stderr
    assert f"With PYTHONHASHSEED={other}, which" in found.stdout and "right is violated" in found.stdout
    assert "either" not in ask("--hash-seeds", "1").stdout
    assert "either" not in ask(PYTHONHASHSEED="0").stdout  # the user's own choice
    path = model(SETS % "none of them")
    done = ask()
    assert done.returncode == 0 and "No violations found with PYTHONHASHSEED=1 or 2 either" in done.stdout
