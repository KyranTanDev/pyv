import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from pyv import PyvError, PyvIncompleteError, PyvPythonError, PyvUnsupportedError, TraceStep, check, graph_data, load_model
from pyv.cli import main
from pyv.model import format_value

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture
def model(tmp_path):
    counter = iter(range(1000))

    def write(source: str) -> Path:
        path = tmp_path / f"model_{next(counter)}.py"
        path.write_text("from pyv import invariant\n" + textwrap.dedent(source))
        return path

    return write


def labels(steps):
    return [step.label for step in steps]


def test_counter_reports_the_shortest_trace():
    result = check(EXAMPLES / "counter.py")
    assert not result.ok
    assert result.violation.kind == "invariant"
    assert result.violation.name == "small"
    assert labels(result.violation.trace) == ["start", "increment()", "increment()", "increment()"]
    assert result.violation.trace[-1].state == {"count": 3}


def test_account_tries_each_literal():
    result = check(EXAMPLES / "account.py")
    assert labels(result.violation.trace) == ["start", "withdraw(20)"]
    assert result.violation.trace[-1].state == {"balance": -10, "locked": False}


def test_traffic_light_holds():
    result = check(EXAMPLES / "traffic_light.py")
    assert result.ok
    assert result.distinct_states == 4


def test_a_passing_model_visits_every_state(model):
    result = check(
        model(
            """
            from typing import Annotated
            x = 0
            def set_x(value: Annotated[int, range(5)]):
                global x
                x = value
            @invariant
            def in_range() -> bool:
                return 0 <= x < 5
            """
        )
    )
    assert result.ok
    assert result.distinct_states == 5


def test_states_with_the_same_data_are_one_state(model):
    result = check(
        model(
            """
            items = []
            def push():
                if len(items) < 2:
                    items.append(len(items))
            def pop():
                if items:
                    items.pop()
            @invariant
            def short() -> bool:
                return len(items) <= 2
            """
        )
    )
    assert result.ok
    assert result.distinct_states == 3


RAISING = """
    x = 0
    def step():
        global x
        x += 1
        if x == 2:
            raise ValueError("too big")
    """


def test_a_raise_of_the_models_own_turns_the_call_down(model):
    # The second call raises after adding one. It counts as never made, so x stays 1.
    result = check(model(RAISING))
    assert result.ok
    assert result.distinct_states == 2


def test_crashes_reports_a_raise_of_the_models_own(model):
    result = check(model(RAISING), crashes=True)
    assert result.violation.kind == "exception"
    assert "step() raised ValueError: too big" in result.violation.message
    assert labels(result.violation.trace) == ["start", "step()", "step()"]
    assert check(model(RAISING), crashes=True, may_raise=[ValueError]).ok
    marked = RAISING.replace("def step", "@may_raise(ValueError)\n    def step")
    assert check(model("from pyv import may_raise\n" + textwrap.dedent(marked)), crashes=True).ok


def test_the_command_takes_the_exceptions_any_action_may_raise(model, capsys):
    path = str(model(RAISING.replace("def step", "async def step")))
    assert main([path, "--crashes", "--may-raise", "ValueError"]) == 0
    assert main([path, "--crashes", "--may-raise", "KeyError"]) == 12
    assert "--crashes --may-raise KeyError" in capsys.readouterr().out
    assert main([path, "--may-raise", "Missing"]) == 1


def test_an_error_python_raises_is_a_violation(model):
    result = check(
        model(
            """
            x = 0
            seen = {}
            def step():
                global x
                x += 1
                if x == 2:
                    seen["missing"] += 1
            """
        )
    )
    assert result.violation.kind == "exception"
    assert "step() raised KeyError: 'missing'" in result.violation.message
    assert labels(result.violation.trace) == ["start", "step()", "step()"]


def test_a_failed_assert_is_a_violation(model):
    result = check(
        model(
            """
            x = 0
            def step():
                global x
                x += 1
                assert x < 2, "too big"
            """
        )
    )
    assert "step() raised AssertionError: too big" in result.violation.message


def test_deadlock_is_reported_only_when_asked(model):
    path = model(
        """
        x = 0
        def step():
            global x
            if x < 2:
                x += 1
        """
    )
    assert check(path).ok
    result = check(path, deadlock=True)
    assert result.violation.kind == "deadlock"
    assert result.violation.trace[-1].state == {"x": 2}


def test_a_constraint_bounds_the_search(model):
    result = check(
        model(
            """
            from pyv import assume
            x = 0
            def step():
                global x
                x += 1
            @assume.within
            def bounded() -> bool:
                return x <= 5
            @invariant
            def never_ten() -> bool:
                return x != 10
            """
        )
    )
    assert result.ok
    assert result.distinct_states == 6


def test_an_endless_model_stops_at_the_limit(model):
    path = model(
        """
        x = 0
        def step():
            global x
            x += 1
        """
    )
    with pytest.raises(PyvError, match="stopped after 50 distinct states"):
        check(path, max_states=50)


def test_a_step_rule_sees_the_state_before(model):
    result = check(
        model(
            """
            from pyv import always
            x = 0
            def up():
                global x
                if x < 3:
                    x += 1
            def reset():
                global x
                x = 0
            @always
            def never_decreases(before) -> bool:
                return x >= before.x
            """
        )
    )
    assert result.violation.kind == "step"
    assert labels(result.violation.trace) == ["start", "up()", "reset()"]


TOGGLE = """
from pyv import {imports}
done = False
{decorator}
def finish():
    global done
    done = True
@eventually
def finishes() -> bool:
    return done
"""


def test_eventually_fails_without_fairness(model):
    result = check(model(TOGGLE.format(imports="eventually", decorator="")))
    assert result.violation.kind == "liveness"
    assert labels(result.violation.trace) == ["start"]
    assert result.violation.loop == []


def test_eventually_holds_with_fairness(model):
    assert check(model(TOGGLE.format(imports="assume, eventually", decorator="@assume.fair"))).ok


FLICKER = """
from pyv import assume, eventually
on = False
done = False
@assume.fair
def flick():
    global on
    if not done:
        on = not on
@assume.{fairness}
def finish():
    global done
    if on:
        done = True
@eventually
def finishes() -> bool:
    return done
"""


def test_weak_fairness_allows_an_action_that_keeps_being_disabled(model):
    result = check(model(FLICKER.format(fairness="fair")))
    assert result.violation.kind == "liveness"
    assert labels(result.violation.loop) == ["flick()", "flick()"]


def test_strong_fairness_forces_an_action_that_keeps_being_enabled(model):
    assert check(model(FLICKER.format(fairness="strong_fair"))).ok


CYCLE = """
from pyv import assume, {tag}
x = 0
@assume.fair
def step():
    global x
    x = (x + 1) % 3
@{tag}
def at_zero() -> bool:
    return x == 0
"""


def test_always_eventually_holds_around_a_cycle(model):
    assert check(model(CYCLE.format(tag="always_eventually"))).ok


def test_eventually_always_fails_around_a_cycle(model):
    result = check(model(CYCLE.format(tag="eventually_always")))
    assert result.violation.kind == "liveness"
    assert labels(result.violation.loop) == ["step()", "step()", "step()"]


def test_leads_to_finds_a_request_that_is_never_served(model):
    source = """
        from pyv import assume, leads_to
        requested = False
        served = False
        def request():
            global requested
            requested = True
        {decorator}
        def serve():
            global served
            if requested:
                served = True
        def _served() -> bool:
            return served
        @leads_to(_served)
        def is_requested() -> bool:
            return requested
        """
    result = check(model(source.format(decorator="")))
    assert result.violation.kind == "liveness"
    assert labels(result.violation.trace) == ["start", "request()"]
    assert check(model(source.format(decorator="@assume.fair"))).ok


def test_a_parameter_without_a_type_is_an_error(model):
    with pytest.raises(PyvPythonError, match="Give parameter amount of withdraw a type"):
        check(model("x = 0\ndef withdraw(amount):\n    pass\n"))


def test_a_value_that_cannot_be_copied_is_left_out_of_the_state_with_a_note(model):
    loaded = load_model(model("import threading\nlock = threading.Lock()\nx = 0\ndef step():\n    global x\n    with lock:\n        x = 1\n"))
    assert loaded.state_names == ("x",)
    assert "lock is a lock" in loaded.notes[0] and "isn't part of the state" in loaded.notes[0]
    assert check(loaded).distinct_states == 2


def test_a_list_holding_what_cannot_be_copied_is_an_error(model):
    with pytest.raises(PyvUnsupportedError, match="can't keep x in a model's state"):
        check(model("x = [iter([1])]\ndef step():\n    pass\n"))


def test_all_limits_the_exports(model):
    result = check(
        model(
            """
            __all__ = ["step", "fine"]
            x = 0
            def step():
                global x
                x = 1
            @invariant
            def fine() -> bool:
                return True
            def ignored() -> bool:
                return False
            """
        )
    )
    assert result.ok
    assert [action.name for action in load_model(model("__all__ = ['a']\nx = 0\ndef a():\n    pass\ndef b():\n    pass\n")).actions] == ["a"]


def test_cli_exit_statuses(capsys):
    assert main([str(EXAMPLES / "counter.py")]) == 12
    assert "small is violated (after 3 steps)" in capsys.readouterr().out
    assert main([str(EXAMPLES / "traffic_light.py")]) == 0
    assert main(["missing.py"]) == 1


def test_state_can_be_a_class_instance(model, capsys):
    path = model(
        """
        from typing import Literal
        class Account:
            def __init__(self):
                self.balance = 2
            def withdraw(self, amount):
                self.balance -= amount
        account = Account()
        def withdraw(amount: Literal[1, 2]):
            account.withdraw(amount)
        @invariant
        def no_overdraft() -> bool:
            return account.balance >= 0
        """
    )
    result = check(path)
    assert labels(result.violation.trace) == ["start", "withdraw(1)", "withdraw(2)"]
    assert main([str(path)]) == 12
    assert "account = Account(balance=-1)" in capsys.readouterr().out


def test_action_marks_a_step_that_returns_a_bool(model):
    source = """
        from pyv import action
        count = 2
        {tag}
        def take() -> bool:
            global count
            if count == 0:
                return False
            count -= 1
            return True
        @invariant
        def never_negative() -> bool:
            return count >= 0
        """
    result = check(model(source.format(tag="@action")))
    assert result.ok
    assert result.distinct_states == 3


def test_invariant_marks_a_rule_without_a_return_type(model):
    result = check(
        model(
            """
            from pyv import invariant
            count = 0
            def increment():
                global count
                count += 1
            @invariant
            def small():
                return count < 2
            """
        )
    )
    assert result.violation.name == "small"


def test_a_bool_function_is_a_rule_only_when_marked(model, capsys):
    path = model(
        """
        count = 0
        def increment():
            global count
            count += 1
        def small() -> bool:
            return count < 2
        @assume.within
        def bounded():
            return count < 5
        """.replace("@assume.within", "from pyv import assume\n        @assume.within", 1)
    )
    loaded = load_model(path)
    assert [action.name for action in loaded.actions] == ["increment", "small"]
    assert loaded.invariants == []
    assert check(loaded).ok
    assert main([str(path)]) == 0
    assert "Note:" not in capsys.readouterr().out


def test_a_type_on_a_field_is_a_rule(model):
    result = check(
        model(
            """
            from typing import Annotated
            class Account:
                balance: Annotated[int, lambda n: n >= 0]
                def __init__(self):
                    self.balance = 1
            account = Account()
            def withdraw():
                account.balance -= 1
            """
        )
    )
    assert result.violation.name == "account.balance: Annotated[int, lambda n: n >= 0]"
    assert labels(result.violation.trace) == ["start", "withdraw()", "withdraw()"]


LEDGER_DESIGN = """
from typing import Literal
balances = {"a": 2, "b": 2}
def transfer(source: Literal["a", "b"], to: Literal["a", "b"], amount: Literal[1, 2]):
    if source != to and balances[source] >= amount:
        balances[source] -= amount
        balances[to] += amount
"""

LEDGER = """
from typing import Literal
from pyv import refines
balances = {{"a": {start}, "b": 2}}
pending = None
def begin(source: Literal["a", "b"], to: Literal["a", "b"], amount: Literal[1, 2]):
    global pending
    if pending is None and source != to and balances[source] >= amount:
        pending = (source, to, amount)
def commit():
    global pending
    if pending is None:
        return
    source, to, amount = pending
    balances[source] -= amount
    balances[to] += {credit}
    pending = None
@refines("design.py")
def as_design():
    return {mapping}
"""


def test_refines_checks_each_step_against_a_simpler_model(model, tmp_path, capsys):
    (tmp_path / "design.py").write_text(LEDGER_DESIGN)
    good = dict(start=2, credit="amount", mapping='{"balances": balances}')
    result = check(model(LEDGER.format(**good)))
    assert result.ok
    assert result.checked == ["as_design"]

    path = model(LEDGER.format(**{**good, "credit": "amount - 1"}))
    result = check(path)
    assert result.violation.kind == "refinement"
    assert labels(result.violation.trace) == ["start", "begin('a', 'b', 1)", "commit()"]
    assert "commit() is not a step of design.py" in result.violation.message
    assert main([str(path)]) == 12
    assert "which can't go from balances = {'a': 2, 'b': 2} to balances = {'a': 1, 'b': 2}" in capsys.readouterr().out

    result = check(model(LEDGER.format(**{**good, "start": 3})))
    assert "design.py doesn't start with balances = {'a': 3, 'b': 2}" in result.violation.message

    with pytest.raises(PyvPythonError, match="must return a dict with the variables of design.py: balances"):
        check(model(LEDGER.format(**{**good, "mapping": '{"money": balances}'})))


def test_a_view_leaves_out_what_does_not_matter(model):
    source = """
        from pyv import assume
        light = "red"
        changes = 0
        def change():
            global light, changes
            light = "green" if light == "red" else "red"
            changes += 1
        {tag}
        def what_matters():
            return light
        @invariant
        def known():
            return light in ("red", "green")
        """
    result = check(model(source.format(tag="@assume.view")))
    assert result.ok
    assert result.distinct_states == 2
    with pytest.raises(PyvError, match="stopped after 50 distinct states"):
        check(model(source.format(tag="")), max_states=50)


def test_symmetric_values_are_explored_once(model):
    source = """
        from typing import Annotated, Literal
        from pyv import assume
        User = {user}
        active: set[User] = set()
        owner: User | None = None
        def join(user: User):
            global owner
            active.add(user)
            if owner is None:
                owner = user
        @invariant
        def owner_is_active():
            return owner is None or owner in active
        @invariant
        def not_everyone():
            return len(active) < {limit}
        """
    plain = 'Literal["u1", "u2", "u3"]'
    marked = f"Annotated[{plain}, assume.symmetric]"
    full = check(model(source.format(user=plain, limit=4)))
    reduced = check(model(source.format(user=marked, limit=4)))
    assert full.ok and reduced.ok
    # One empty state, then one for each size of group, where the full search has every subset
    # and owner, and more where two orders of joining leave a set that gives its items in two orders.
    assert full.distinct_states >= 13 and reduced.distinct_states == 4
    broken = check(model(source.format(user=marked, limit=3)))
    assert broken.violation.name == "not_everyone"
    assert len(broken.violation.trace) == 4


def test_an_action_constraint_leaves_out_steps(model):
    source = """
        from typing import Literal
        from pyv import assume
        count = 0
        def jump(delta: Literal[1, 2, 5]):
            global count
            if count + delta <= 5:
                count += delta
        {tag}
        def small_step(before):
            return count - before.count <= 1
        @invariant
        def never_two_in_one(  ):
            return True
        @assume.steps
        def always_allowed():
            return True
        """
    limited = check(model(source.format(tag="@assume.steps")))
    assert limited.ok and limited.distinct_states == 6
    assert limited.states_generated == 1 + 6 * 3
    # Without the mark it would be an action, so mark it a helper for the comparison.
    free = check(model(source.format(tag="").replace("def small_step", "def _small_step")))
    assert free.distinct_states == 6


def test_merging_states_is_switched_off_for_rules_about_the_future(model):
    loaded = load_model(
        model(
            """
            from pyv import assume, eventually
            done = False
            @assume.fair
            def finish():
                global done
                done = True
            @assume.view
            def what_matters():
                return done
            @eventually
            def finishes():
                return done
            """
        )
    )
    assert loaded.view is None
    assert "not used here" in loaded.notes[0]
    assert check(loaded).ok


def test_the_ledger_example_refines_its_design():
    result = check(EXAMPLES / "ledger.py")
    assert result.ok
    assert result.checked == ["no_overdraft", "as_design"]
    assert check(EXAMPLES / "ledger_design.py").ok


def test_the_drawing_has_every_state_step_and_the_failing_run(capsys, tmp_path):
    loaded = load_model(EXAMPLES / "counter.py")
    data = graph_data(loaded, check(loaded))
    assert [node["state"] for node in data["nodes"]] == [{"count": str(n)} for n in range(4)]
    assert [(edge["from"], edge["to"], edge["action"]) for edge in data["edges"]] == [
        (0, 1, "increment"),
        (1, 2, "increment"),
        (2, 3, "increment"),
    ]
    assert [node["y"] for node in data["nodes"]] == [0, 120, 240, 360]
    assert [step["node"] for step in data["violation"]["trace"]] == [0, 1, 2, 3]

    lights = load_model(EXAMPLES / "traffic_light.py")
    same = [edge for edge in graph_data(lights, check(lights))["edges"] if edge.get("same")]
    assert [(edge["from"], edge["label"]) for edge in same] == [(1, "arrive()"), (2, "arrive()"), (3, "arrive()")]

    page = tmp_path / "counter.html"
    # Python is made to say so when a file is read in whatever encoding the system has, which is
    # not UTF-8 on Windows.
    strict = [sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-m", "pyv"]
    ran = subprocess.run([*strict, str(EXAMPLES / "counter.py"), "--graph", str(page)], capture_output=True, text=True, encoding="utf-8")
    assert ran.returncode == 12, ran.stderr
    assert main([str(EXAMPLES / "counter.py"), "--graph", str(page)]) == 12
    assert f"Drawing written to {page}" in capsys.readouterr().out
    text = page.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>") and "__DATA__" not in text and "…" in text
    assert '"message": "small is violated"' in text


def test_the_drawing_shows_a_call_that_raised_and_a_loop(model):
    path = model("count = 0\ndef step():\n    global count\n    count += 1\n    assert count < 2\n")
    loaded = load_model(path)
    trace = graph_data(loaded, check(loaded))["violation"]["trace"]
    assert [(step["node"], step["state"]) for step in trace][-1] == (None, None)

    loaded = load_model(model(FLICKER.format(fairness="fair")))
    violation = graph_data(loaded, check(loaded))["violation"]
    assert violation["kind"] == "liveness"
    assert all(step["node"] is not None for step in violation["loop"])


def test_ignore_keeps_a_public_function_out(model):
    source = """
        from pyv import assume
        count = 0
        {tag}
        def reset():
            global count
            count = 5
        def bump():
            global count
            if count < 2:
                count += 1
            if count == 2:
                reset()
        @invariant
        def small():
            return count <= 5
        """
    ignored = load_model(model(source.format(tag="@assume.uncalled")))
    assert [action.name for action in ignored.actions] == ["bump"]
    assert check(model(source.format(tag="@assume.uncalled"))).distinct_states == 3
    assert [action.name for action in load_model(model(source.format(tag=""))).actions] == ["reset", "bump"]


def test_ignore_cannot_carry_another_mark(model):
    with pytest.raises(PyvPythonError, match="can't carry another mark"):
        check(
            model(
                """
                from pyv import assume
                x = 0
                def step():
                    pass
                @assume.uncalled
                @invariant
                def fine():
                    return True
                """
            )
        )


ASSUMING = """
from typing import Annotated, Literal
from pyv import assume, eventually
Owner = Annotated[Literal["ann", "bob"], assume.symmetric]
count = 0
holder = None
@assume.fair
def bump(who: Owner):
    global count, holder
    count += 1
    holder = who
@assume.within
def few():
    return count <= 2
@assume.steps
def one_at_a_time(before):
    return count - before.count <= 1
@assume.uncalled
def is_empty():
    return count == 0
{extra}
@invariant
def fine():
    return count >= 0
"""


def test_a_result_lists_what_it_took_on_trust(model, capsys):
    view = "@assume.view\ndef what_matters():\n    return count"
    loaded = load_model(model(ASSUMING.format(extra=view)))
    assert loaded.assumptions() == [
        "few is true: states where it isn't are left out",
        "one_at_a_time is true of every step: steps where it isn't are left out",
        "is_empty is never called from outside this file",
        "states with the same what_matters behave the same",
        "'ann' and 'bob' are interchangeable",
    ]

    future = "@eventually\ndef moves():\n    return count > 0"
    path = model(ASSUMING.format(extra=future))
    # Fairness only counts when a rule about the future uses it.
    assert load_model(path).assumptions()[3:] == ["bump runs eventually, as long as it stays possible"]
    assert main([str(path)]) == 0
    printed = capsys.readouterr().out
    assert "Assumed, not checked:\n  few is true" in printed
    assert "  bump runs eventually, as long as it stays possible\n" in printed


def test_nothing_is_listed_when_nothing_is_assumed(capsys):
    assert main([str(EXAMPLES / "counter.py")]) == 12
    assert "Assumed" not in capsys.readouterr().out


def test_a_function_used_as_a_decorator_is_not_a_step(model):
    path = model(
            """
            import functools
            from pyv import invariant

            count = 0

            def logged(function):
                @functools.wraps(function)
                def wrapper(*args, **kwargs):
                    return function(*args, **kwargs)
                return wrapper

            @logged
            def bump():
                global count
                if count < 2:
                    count += 1

            @invariant
            def small():
                return count <= 2
            """
    )
    assert check(path).violation is None
    assert [action.name for action in load_model(path).actions] == ["bump"]


def test_nan_in_the_state_is_one_state(model):
    result = check(model('x = 0.0\ndef step():\n    global x\n    x = float("nan")\n'))
    assert result.ok and result.distinct_states == 2


def test_state_that_holds_itself_is_followed_round(model):
    result = check(
        model(
            """
            a = []
            a.append(a)
            x = 0
            def step():
                global x
                if x < 3:
                    x += 1
            @invariant
            def small():
                return x < 3
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "step()", "step()", "step()"]


def test_state_nested_too_deeply_is_an_error(model):
    source = "deep = []\ncur = deep\nfor _ in range(3000):\n    nxt = []\n    cur.append(nxt)\n    cur = nxt\ndef step():\n    pass\n"
    with pytest.raises(PyvUnsupportedError, match="nested"):
        check(model(source))


def test_decimals_dates_and_slots_are_state(model):
    result = check(
        model(
            """
            import datetime
            from decimal import Decimal
            class Slot:
                __slots__ = ("n",)
                def __init__(self):
                    self.n = 0
            price = Decimal("0.1")
            day = datetime.date(2026, 1, 1)
            slot = Slot()
            def step():
                global price, day
                if slot.n < 2:
                    price += Decimal("0.1")
                    day += datetime.timedelta(days=1)
                    slot.n += 1
            @invariant
            def cheap():
                return price != Decimal("0.3")
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "step()", "step()"]
    assert format_value(result.violation.trace[-1].state["slot"]) == "Slot(n=2)"


def test_a_generator_is_not_taken_for_an_action(model):
    with pytest.raises(PyvPythonError, match="step is a generator"):
        check(model("x = 0\ndef step():\n    global x\n    x += 1\n    yield\n"))


def test_a_rule_that_changes_the_state_is_an_error(model):
    source = """
        x = 0
        def step():
            global x
            if x < 3:
                x += 1
        @invariant
        def counts():
            global x
            x += 1
            return True
        """
    with pytest.raises(PyvPythonError, match="counts changed the state"):
        check(model(source))


def test_a_rule_about_the_future_that_changes_the_state_is_an_error(model):
    source = """
        from pyv import eventually
        x = 0
        def step():
            global x
            if x < 3:
                x += 1
        @eventually
        def done():
            global x
            x += 1
            return x > 3
        """
    with pytest.raises(PyvPythonError, match="done changed the state"):
        check(model(source))


def test_a_default_is_a_value_to_try(model):
    result = check(
        model(
            """
            x = 0
            def step(n: int = 50):
                global x
                x = n
            @invariant
            def never_fifty():
                return x != 50
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "step(50)"]


def test_floats_and_plain_classes_have_values_to_try(model):
    result = check(
        model(
            """
            class Order:
                def __init__(self, size: bool, note: str = "x"):
                    self.size = size
            seen = 0.0
            big = False
            def weigh(amount: float):
                global seen
                seen = amount
            def take(order: Order):
                global big
                big = order.size
            @invariant
            def light():
                return seen < 2.0
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "weigh(2.0)"]


def test_too_many_calls_of_one_action_is_an_error(model):
    source = "x = 0\ndef step(a: list[int], b: list[int], c: list[int]):\n    global x\n    x = len(a)\n"
    with pytest.raises(PyvUnsupportedError, match="64,000,000 calls"):
        check(model(source))


def test_environment_variables_are_state(model, monkeypatch):
    monkeypatch.delenv("PYV_TEST_FLAG", raising=False)
    result = check(
        model(
            """
            import os
            x = 0
            def flag():
                os.environ["PYV_TEST_FLAG"] = "1"
            def read():
                global x
                x = 1 if os.environ.get("PYV_TEST_FLAG") else 0
            @invariant
            def unset():
                return x == 0
            """
        )
    )
    assert labels(result.violation.trace) == ["start", "flag()", "read()"]
    assert result.tracked == ["os.environ"]
    import os

    assert "PYV_TEST_FLAG" not in os.environ


def test_a_model_that_writes_a_file_is_refused(model, tmp_path):
    kept = tmp_path / "kept.txt"
    kept.write_text("0")
    source = f"""
        import pathlib
        PLACE = pathlib.Path({str(kept)!r})
        x = 0
        def bump():
            PLACE.write_text(str(int(PLACE.read_text()) + 1))
        def read():
            global x
            x = int(PLACE.read_text())
        @invariant
        def small():
            return x < 4
        """
    with pytest.raises(PyvUnsupportedError, match="opened a file for writing.*kept.txt.*stand-in"):
        check(model(source))
    # The write was stopped before it was made, and writing works again once the check is over.
    assert kept.read_text() == "0"
    kept.write_text("1")


def test_a_result_that_rests_on_something_pyv_cannot_see_is_refused(model):
    # A list that belongs to Python's own code is changed in place, which pyv doesn't follow:
    # each call alone does the same thing twice, and the trace as a whole can't be made again.
    import keyword

    source = """
        import keyword
        START = len(keyword.kwlist)
        x = 0
        def bump():
            keyword.kwlist.append("more")
        def read():
            global x
            x = len(keyword.kwlist) - START
        @invariant
        def small():
            return x < 4
        """
    size = len(keyword.kwlist)
    try:
        with pytest.raises(PyvPythonError, match="once the search was over"):
            check(model(source))
    finally:
        del keyword.kwlist[size:]


RACE = """
    import threading
    count = 0
    done = 0
    {lock}
    def run_two():
        global done
        if done:
            return
        def work():
            global count
            {enter}
            seen = count
            count = seen + 1
            {leave}
        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        done = 1
    @invariant
    def counted_both():
        return done == 0 or count == 2
    """


def test_the_threads_a_step_starts_are_run_in_every_order(model):
    result = check(model(RACE.format(lock="", enter="", leave="")))
    assert result.violation.name == "counted_both"
    assert result.violation.trace[-1].label.startswith("run_two() [threads ")
    assert result.violation.trace[-1].state["count"] == 1


def test_a_lock_makes_the_threads_of_a_step_safe(model):
    source = RACE.format(lock="lock = threading.Lock()", enter="lock.acquire()", leave="lock.release()")
    result = check(model(source))
    assert result.ok and labels(result.graph.trace_to(1)) == ["start", "run_two()"]


def test_threads_that_wait_for_each_other_are_reported(model):
    source = """
        import threading
        first = threading.Lock()
        second = threading.Lock()
        x = 0
        def step():
            global x
            def one():
                with first:
                    with second:
                        pass
            def other():
                with second:
                    with first:
                        pass
            threads = [threading.Thread(target=one), threading.Thread(target=other)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            x = 1
        """
    result = check(model(source))
    assert result.violation.kind == "deadlock" and "nothing can run" in result.violation.message


GRID = """
    x = 0
    y = 0
    def step(right: bool):
        global x, y
        if right:
            x = (x + 1) % 40
        else:
            y = (y + 1) % 40
    @invariant
    def far():
        return {rule}
    """


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_search_shared_between_processes_finds_the_same(model, monkeypatch):
    monkeypatch.setattr(sys.modules["pyv.search.explore"], "_HAND_OUT", 4)
    alone = check(model(GRID.format(rule="True")))
    shared = check(model(GRID.format(rule="True")), workers=3)
    assert (shared.states_generated, shared.distinct_states, shared.depth) == (alone.states_generated, 1600, alone.depth)
    assert shared.notes == []
    alone = check(model(GRID.format(rule="x + y < 60")))
    shared = check(model(GRID.format(rule="x + y < 60")), workers=3)
    assert labels(shared.violation.trace) == labels(alone.violation.trace) and len(alone.violation.trace) == 61


def test_a_search_that_cannot_be_shared_goes_on_alone(model, monkeypatch):
    monkeypatch.setattr(sys.modules["pyv.search.explore"], "_HAND_OUT", 4)
    source = """
        def _up(n):
            return n + 1
        def _down(n):
            return n - 1
        _move = _up
        x = 0
        y = 0
        def step(right: bool):
            global x, y, _move
            if right:
                x = (x + 1) % 40
            else:
                y = (y + 1) % 40
            if x == 30 and y == 30:
                _move = _down
        """
    result = check(model(source), workers=2, repeat=False)
    # Which function `_move` holds is part of the state: every place is reached with each.
    assert result.ok and result.distinct_states == 3199
    assert "one core" in result.notes[0]


def test_methods_are_the_steps_of_a_file_with_no_other(model):
    source = """
        class Counter:
            def __init__(self):
                self.n = 0
            def increment(self, by: bool):
                self.n += 1 + by
            def _reset(self):
                self.n = 0
        counter = Counter()
        @invariant
        def small():
            return counter.n < 3
        """
    loaded = load_model(model(source))
    assert [action.name for action in loaded.actions] == ["counter.increment"]
    assert "public methods" in loaded.notes[0]
    assert labels(check(loaded).violation.trace) == ["start", "counter.increment(False)", "counter.increment(True)"]


def test_a_marked_method_is_a_step_beside_the_functions(model):
    source = """
        from pyv import action
        class Counter:
            def __init__(self):
                self.n = 0
            @action
            def increment(self):
                self.n += 1
            def helper(self):
                self.n = 99
        counter = Counter()
        x = 0
        def poke():
            global x
            x = 1
        @invariant
        def small():
            return counter.n < 99
        """
    loaded = load_model(model(source))
    assert [action.name for action in loaded.actions] == ["poke", "counter.increment"]


def test_a_marked_class_has_every_public_method_as_a_step(model):
    path = model("""
        import collections
        import dataclasses
        from pyv import action, assume
        @action
        @dataclasses.dataclass
        class Door:
            opened: int = 0
            @assume.fair
            def push(self):
                self.opened = min(self.opened + 1, 2)
            def pull(self):
                self.opened = 0
            @assume.uncalled
            def jam(self):
                self.opened = 99
            @invariant
            def not_wide(self):
                return self.opened < 2
            def _oil(self):
                self.opened = 99
        class Gate(Door):
            def lift(self):
                pass
        @action
        @dataclasses.dataclass(slots=True)
        class Lamp:
            lit: bool = False
            def press(self):
                self.lit = not self.lit
        @action
        class Log(collections.OrderedDict):
            def wipe(self):
                self.clear()
        class Unmarked:
            def shout(self):
                pass
        door, gate, lamp, log, unmarked = Door(), Gate(), Lamp(), Log(), Unmarked()
        def poke():
            pass
        """)
    loaded = load_model(path)
    names = ["poke", "door.push", "door.pull", "gate.lift", "gate.push", "gate.pull", "lamp.press", "log.wipe"]
    assert [action.name for action in loaded.actions] == names
    assert check(path).violation.name == "door.not_wide"


def test_the_locks_are_pythons_own_again_after_a_check(model):
    import threading
    import time

    before = (threading.Lock, threading.RLock, threading.Thread.start, time.sleep)
    check(model(RACE.format(lock="", enter="", leave="")))
    assert before == (threading.Lock, threading.RLock, threading.Thread.start, time.sleep)


def test_a_race_that_needs_a_switch_is_missed_with_none(model):
    result = check(model(RACE.format(lock="", enter="", leave="")), max_switches=0)
    assert result.ok and "up to 0 switches" in result.notes[0]


def test_symmetric_strings_are_swapped_only_where_the_type_says(model):
    source = """
        from typing import Annotated, Literal
        from pyv import assume
        Side = Annotated[Literal["left", "right"], assume.symmetric]
        holder{typed} = None
        steer = "left"
        def take(side: Side):
            global holder
            if holder is None:
                holder = side
        def turn():
            global steer
            steer = "right"
        @invariant
        def never_turns_right():
            return steer == "left"
        """
    # `steer` holds the same words and is no Side: swapping them there would hide the step.
    for typed in ("", ": Side | None"):
        loaded = load_model(model(source.format(typed=typed)))
        result = check(loaded)
        assert labels(result.violation.trace) == ["start", "turn()"]
        assert any("assume.symmetric was not used: steer holds" in note for note in result.notes)
        assert loaded.assumptions() == []


def test_symmetric_strings_without_a_type_on_the_state_are_not_swapped(model):
    source = """
        from typing import Annotated, Literal
        from pyv import assume
        User = Annotated[Literal["u1", "u2", "u3"], assume.symmetric]
        active{typed} = set()
        def join(user: User):
            active.add(user)
        @invariant
        def fine():
            return True
        """
    bare = check(model(source.format(typed="")))
    typed = check(model(source.format(typed=": set[User]")))
    # Eight subsets, and more where a set gives its items in an order that follows how it was filled.
    assert bare.distinct_states >= 8 and typed.distinct_states == 4
    assert any("assume.symmetric was not used: active holds" in note for note in bare.notes)
    assert typed.notes == []


def test_symmetric_strings_in_objects_dicts_and_a_view(model):
    source = """
        from dataclasses import dataclass, field
        from typing import Annotated, Literal
        from pyv import assume
        User = {user}
        @dataclass
        class Room:
            owner: User | None = None
            seen: list[User] = field(default_factory=list)
        room = Room()
        last: tuple[User, int] | None = None
        log = []
        def join(user: User):
            global last
            if room.owner is None:
                room.owner = user
            if len(room.seen) < 2:
                room.seen.append(user)
            last = (user, len(room.seen))
            log.append("joined")
        @assume.view
        def what_matters():
            return room, last
        @invariant
        def fine():
            return True
        """
    plain = 'Literal["u1", "u2"]'
    full = check(model(source.format(user=plain)))
    result = check(model(source.format(user=f"Annotated[{plain}, assume.symmetric]")))
    assert result.ok and result.notes == []
    assert (full.distinct_states, result.distinct_states) == (11, 6)


def test_a_rule_that_changes_the_state_is_told_what_it_changed(model):
    source = """
        seen = 0
        def step():
            pass
        @invariant
        def counts():
            global seen
            seen += 1
            return True
        """
    with pytest.raises(PyvPythonError, match="counts changed the state.*It changed seen = 0 to seen = 1"):
        check(model(source))


def test_a_rule_may_read_a_value_that_is_worked_out_once_and_kept(model):
    source = """
        class Pair:
            def __init__(self):
                self.items = {}
                self._inverse = None
            @property
            def inverse(self):
                if self._inverse is None:
                    self._inverse = {value: key for key, value in self.items.items()}
                return self._inverse
            def put(self, key, value):
                self.items[key] = value
                self._inverse = None
        pair = Pair()
        def put(key: bool):
            pair.put(key, not key)
        @invariant
        def both_ways():
            return all(pair.items[key] == value for value, key in pair.inverse.items())
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 5  # a dict filled in two orders is two states
    assert any("both_ways reads something that works a value out the first time" in note for note in result.notes)


def test_two_results_that_print_alike_say_where_they_differ(model):
    source = """
        import itertools
        _TICKS = itertools.count()
        class Box:
            def __init__(self):
                self.stamp = 0
            def __repr__(self):
                return "Box()"
        box = Box()
        def mark():
            box.stamp = next(_TICKS)
        """
    with pytest.raises(PyvPythonError, match=r"box = Box\(\), then the same but for box.stamp \(0, then 1\)"):
        check(model(source))


HELD = """
    import enum
    import functools
    from typing import Annotated
    from pyv import assume
    class Owner(enum.Enum):
        A = "a"
        B = "b"
    Sym = Annotated[Owner, assume.symmetric]
    class Box(list):
        owner = None
    class Shelf(dict):
        owner = None
    def _hold(who):
        return who
    holder: Sym | None = None
    box = {box}
    def put(who: Sym):
        global box
        if {owner} is None:
            {put}
    def take_same():
        global holder
        if holder is None:
            holder = {owner}
    def take_other():
        global holder
        if holder is None and {owner} is not None:
            holder = Owner.B if {owner} is Owner.A else Owner.A
    @invariant
    def rule():
        return {rule}
    """


@pytest.mark.parametrize(
    "box, owner, put",
    [
        ("[None]", "box[0]", "box[0] = who"),
        ("Box()", "box.owner", "box.owner = who"),
        ("Shelf(a=1)", "box.owner", "box.owner = who"),
        ("functools.partial(_hold, None)", "box.args[0]", "box = functools.partial(_hold, who)"),
        ("ValueError(None)", "box.args[0]", "box = ValueError(who)"),
    ],
)
def test_symmetric_members_are_swapped_wherever_they_are(model, box, owner, put):
    held = {"box": box, "owner": owner, "put": put}
    for rule in ("holder is None or {owner} is holder", "holder is None or {owner} is None or {owner} is not holder"):
        assert not check(model(HELD.format(**held, rule=rule.format(owner=owner)))).ok
    result = check(model(HELD.format(**held, rule="True")))
    # Nothing held, one put, and then the same one or the other taken.
    assert result.ok and result.distinct_states == 4


def test_a_set_of_objects_is_not_put_in_another_order_to_swap_values():
    from pyv.memory.state import arrange

    first = ("object", "Job", (("n", ("int", 1)),))
    second = ("object", "Job", (("n", ("int", 0)),))
    one = ("tuple", (("set", (first, second)), ("same", 1)))
    other = ("tuple", (("set", (second, first)), ("same", 1)))
    assert arrange(one, {}) != arrange(other, {})  # each "the same as the first one met", which is another job
    assert arrange(("set", (("str", "b"), ("str", "a"))), {}) == arrange(("set", (("str", "a"), ("str", "b"))), {})


def test_a_rule_about_the_future_is_broken_by_the_shortest_run(model):
    source = """
        from pyv import eventually, always_eventually, assume
        n = 0
        def go():
            global n
            if n < 3:
                n += 1
        @{mark}
        def rule():
            return {rule}
        """
    result = check(model(source.format(mark="eventually", rule="n == 3")))
    assert labels(result.violation.trace) == ["start"] and result.violation.loop == []
    result = check(model(source.format(mark="always_eventually", rule="n != 2")))
    assert labels(result.violation.trace) == ["start", "go()", "go()"]
    fair = source.replace("def go", "@assume.fair\n        def go")
    assert check(model(fair.format(mark="eventually", rule="n == 3"))).ok


def test_rules_are_checked_where_a_step_with_threads_ended(model):
    source = """
        import threading
        import time
        started = finished = seen = False
        def step():
            def starter():
                global started, finished
                started = True
                finished = {last}
            def user():
                global seen
                time.sleep(0.01)
                seen = finished
            threads = [threading.Thread(target=starter), threading.Thread(target=user)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        @invariant
        def ends_finished():
            return started == finished
        """
    assert check(model(source.format(last="True"))).ok
    assert check(model(source.format(last="False"))).violation.name == "ends_finished"


def test_an_exception_that_cannot_be_made_is_a_bug(model):
    source = """
        class Bad(Exception):
            def __init__(self, a, b):
                self.a = a
        class Refused(TypeError):
            pass
        class Errors:
            Bad = Bad
            Refused = Refused
        def go():
            {body}
        """
    for body in ("raise Bad", "raise Bad from None", "raise Errors.Bad", "raise 5", "raise", "raise Bad(1)"):
        result = check(model(source.format(body=body)))
        assert result.violation is not None and result.violation.kind == "exception", body
    for body in (
        "raise Refused",
        "raise Errors.Refused from None",
        "raise TypeError",
        "raise TypeError('no')",
        "raise Bad(1, 2)",
        "raise RuntimeError('no')",
        "error = Refused(); raise error",
    ):
        assert check(model(source.format(body=body))).ok, body


def test_a_search_that_is_stopped_says_which_variable_made_it_long(model):
    path = model(
        """
        from typing import Literal
        level = 0
        double = 0
        history = ()
        def step(by: Literal[1, 2]):
            global level, double, history
            level = (level + by) % 5
            double = level * 2
            history = (*history, by)
        """
    )
    with pytest.raises(PyvError, match="stopped after 200 distinct states") as caught:
        check(path, max_states=200, workers=1)
    text = str(caught.value)
    assert "history  201 values; without it, 5 states" in text
    assert "double" not in text


def test_variables_that_follow_from_each_other_are_said_to_save_nothing(model):
    path = model(
        """
        one = 0
        two = 0
        def step():
            global one, two
            one += 1
            two = one * 2
        """
    )
    with pytest.raises(PyvError, match="Leaving out any one of these would save nothing"):
        check(path, max_states=50, workers=1)


LIMITED = """
import asyncio
from pyv import assume
count = 0
async def go():
    global count
    await asyncio.sleep(0)
    count = min(count + 1, 1)
@invariant
def fine():
    return {rule}
"""


def test_a_result_says_what_a_limit_left_out(model):
    result = check(model(LIMITED.format(rule="True")), max_tasks=1)
    assert result.ok
    assert result.assumed == ["no more than 1 async action run at once (--max-tasks)"]
    assert "Assumed, not checked:\n  no more than 1 async action" in str(result)


def test_a_result_prints_as_the_command_does(model, capsys):
    for path, code in ((model(LIMITED.format(rule="count == 0")), 12), (EXAMPLES / "traffic_light.py", 0), (EXAMPLES / "counter.py", 12)):
        assert main([str(path), "--workers", "1"]) == code
        printed = capsys.readouterr().out
        report = str(check(path))
        assert report.partition("\n\nReplay it")[0] in printed
        assert report.splitlines()[-1] in printed


def test_a_failed_result_prints_its_steps():
    report = str(check(EXAMPLES / "counter.py"))
    assert "small is violated (after 3 steps)" in report and "4. increment()  count = 3" in report


def test_a_replayed_result_keeps_its_steps(model):
    path = model(LIMITED.format(rule="count == 0"))
    found = check(path)
    again = check(path, replay=found.schedule)
    assert labels(again.replayed) == labels(found.violation.trace)
    assert f"Replay it: check(..., replay={found.schedule!r})" in str(found)


def test_a_trace_leaves_out_where_an_object_is_in_memory(model):
    result = check(
        model(
            """
            class Box:
                def __init__(self, name): self.name, self.n = name, 0
                def __repr__(self): return f"<Box {self.name} at {id(self):#x}>"

            one, two = Box("one"), Box("two")
            said = "is at 0x10"

            def step():
                one.n += 1

            @invariant
            def small():
                return one.n < 2
            """
        )
    )
    assert "one = <Box one>, two = <Box two>, said = 'is at 0x10'" in str(result)


def test_a_call_that_keeps_who_called_it_is_told_why_it_is_refused(model):
    source = """
        import traceback
        log = ""

        def fail():
            global log
            log = "".join(traceback.format_stack())
    """
    with pytest.raises(PyvPythonError, match="which lines of code called it"):
        check(model(source), workers=1)


def test_a_pass_says_which_actions_were_always_turned_down(model):
    source = """
        n = 0

        def broken():
            raise RuntimeError("not yet")

        def guarded():
            global n
            if n == 2:
                raise ValueError("full")
            n += 1
    """
    result = check(model(source), workers=1)
    assert result.ok
    (note,) = result.notes
    assert "all calls of broken ended in a `raise` of the code's own (RuntimeError)" in note
    assert check(model(source), workers=1, may_raise=(RuntimeError,)).notes == []


def test_a_pass_says_that_some_orders_of_the_threads_were_turned_down(model):
    source = """
        import threading
        closed = False

        def _close():
            global closed
            closed = True

        def close_and_send():
            global closed
            closed = False
            thread = threading.Thread(target=_close)
            thread.start()
            if closed:
                raise RuntimeError("already closed")
            thread.join()
            closed = False
    """
    result = check(model(source), workers=1)
    assert result.ok
    assert any("some orders of the threads of close_and_send ended in a `raise`" in note for note in result.notes)
    assert not check(model(source), workers=1, crashes=True).ok


def steps_of(text):
    return [line.strip() for line in text.splitlines() if line.startswith("  ") and line.strip()[0].isdigit()]


UNSEEN = """
    class Box:
        def __init__(self):
            self.hits = 0
        def __repr__(self):
            return "Box()"
    box, x, first, second, order = Box(), 1, [], [], {8, 0}
    def go():
        global x, second, order
        if box.hits == 0:
            box.hits = 1
        elif "x" in globals():
            del x
        elif second is not first:
            second = first
        elif list(order) == [8, 0]:
            order = {0, 8}
        else:
            first.append(1)
    @invariant
    def fine():
        return not first
    """


def test_a_trace_shows_what_each_step_changed(model, capsys):
    path = model(UNSEEN)
    assert main([str(path)]) == 12
    assert steps_of(capsys.readouterr().out) == [
        "1. start  box = Box(), x = 1, first = [], second = [], order = {0, 8}",
        "2. go()   box = Box() (hits changed from 0 to 1)",
        "3. go()   no x",
        "4. go()   second = [] (second changed from a list of 0 items to the same one as elsewhere in the state)",
        "5. go()   order = {0, 8} (the order of its items changed)",
        "6. go()   first = [1], second = [1]",
    ]
    result = check(path)
    assert set(result.violation.trace[1].state) == {"box", "x", "first", "second", "order"}


def test_the_whole_state_is_printed_at_each_step_when_asked(model, capsys):
    assert main([str(model(UNSEEN)), "--full-trace"]) == 12
    printed = steps_of(capsys.readouterr().out)
    assert printed[1] == "2. go()   box = Box(), x = 1, first = [], second = [], order = {0, 8}"
    assert printed[-1] == "6. go()   box = Box(), x = <deleted>, first = [1], second = [1], order = {0, 8}"


def test_a_long_trace_ends_with_the_whole_state(model):
    source = """
        n, kept = 0, "a"
        def up():
            global n
            n += 1
        @invariant
        def small():
            return n < {most}
        """
    assert "The last state in full: n = 10, kept = 'a'" in str(check(model(source.format(most=10))))
    assert "in full" not in str(check(model(source.format(most=9))))


def test_a_loop_shows_what_each_step_changed(model):
    text = str(check(model("""
        from pyv import always_eventually, assume
        n, kept = 0, "a"
        @assume.fair
        def step():
            global n
            n = n % 2 + 1
        @always_eventually
        def back() -> bool:
            return n == 0
        """)))
    trace, _, loop = text.partition("then these steps repeat forever:")
    assert "n = 0, kept = 'a'" in trace and text.count("kept") == 1
    assert [line.split("  ")[-1] for line in steps_of(loop)] == ["n = 2", "n = 1"]


def test_a_step_that_changes_no_variable_says_so():
    assert "2. increment() [task 1]          started = 1\n" in str(check(EXAMPLES / "lost_update.py"))
    assert "2. slow() [task 1]          (nothing changed)\n" in str(check(EXAMPLES / "timeout.py"))


def where(result):
    return [line.partition(":")[2].partition(" ")[2] for line in result.violation.where]


def test_a_failed_assert_shows_its_line_and_what_it_compared(model):
    path = model(
        """
        class Queue:
            size = 0
        queue, items = Queue(), []
        def put():
            items.append(1)
            queue.size += 1 + len(items) // 2
            assert (len(items) ==
                    queue.size)
        """
    )
    result = check(path)
    assert result.violation.where == [
        f"{path.name}:9 in put: assert len(items) == queue.size",
        "where len(items) = 2, queue.size = 3",
    ]
    assert "Where it happened:\n  " + "\n  ".join(result.violation.where) in str(result)


@pytest.mark.parametrize(
    "test",
    [
        "x == twice(x)",  # a call
        "box.value == x",  # a property
        "[n for n in [x]] == [2]",
    ],
)
def test_an_assert_that_would_run_code_again_shows_only_its_line(model, test):
    result = check(
        model(
            f"""
            from pyv import assume
            x = 0
            @assume.uncalled
            def twice(n: int):
                return 2 * n
            class Box:
                @property
                def value(self):
                    return x + 1
            box = Box()
            def go():
                global x
                x += 1
                assert {test}
            """
        )
    )
    assert where(result) == [f"in go: assert {test}"]


def test_an_assert_left_through_a_finally_shows_only_its_line(model):
    # By the time the exception is out, `x` is not what the assert compared.
    source = """
        x = 0
        def go():
            global x
            x = 1
            {opening}
                assert x == 2
            {closing}
        """
    result = check(model(source.format(opening="try:", closing="finally: x = 5")))
    assert where(result) == ["in go: assert x == 2"]
    result = check(model(source.format(opening="if True:", closing="")))
    assert where(result)[0] == "in go: assert x == 2"
    assert result.violation.where[1] == "where x = 1"


def test_an_exception_names_the_users_line_and_the_librarys(model):
    result = check(model("import json\nx = 0\ndef go():\n    json.loads('{')\n"))
    first, second = result.violation.where
    assert first.endswith(":5 in go: json.loads('{')")
    assert second.startswith("decoder.py:")


def test_a_rule_that_raises_and_a_call_that_never_ends_name_their_line(model):
    result = check(model("x = 0\ndef go():\n    global x\n    x = 1\n@invariant\ndef fine():\n    return 1 // (1 - x) > 0\n"))
    assert where(result) == ["in fine: return 1 // (1 - x) > 0"]
    if hasattr(signal, "setitimer"):  # without it nothing ends a call that goes on
        result = check(model("x = 0\ndef go():\n    while True: x\n"), call_timeout=0.2)
        assert where(result) == ["in go: while True: x"]


ENDLESS = """
    x = 0
    {kind} step():
        global x
        x += 1
    """


@pytest.mark.parametrize("kind", ["def", "async def"])
def test_a_search_stops_at_its_time_limit(model, capsys, kind):
    path = model(ENDLESS.format(kind=kind))
    said = r"stopped after 0.3s, before the search was finished: [\d,]+ states, up to [\d,]+ steps deep, and no violation"
    with pytest.raises(PyvIncompleteError, match=said):
        check(path, max_time=0.3)
    assert main([str(path), "--workers", "1", "--max-time", "0.3"]) == 2
    assert "What makes them" in capsys.readouterr().err
    assert not check(EXAMPLES / "counter.py", max_time=60).ok
    with pytest.raises(PyvPythonError, match="max_time takes"):
        check(path, max_time=-1)


def test_a_search_that_is_shared_stops_at_its_time_limit(model):
    path = model(
        """
        from pyv import assume
        at = (0,) * 6
        @assume.values(place=range(6))
        def step(place):
            global at
            at = (*at[:place], at[place] + 1, *at[place + 1:])
        """
    )
    with pytest.raises(PyvIncompleteError, match="stopped after 0.5s"):
        check(path, max_time=0.5, workers=2)


def test_the_orders_of_one_steps_threads_stop_at_the_time_limit(model):
    path = model(
        """
        import threading
        n = 0
        def _work():
            global n
            for _ in range(9):
                n += 1
        def go():
            threads = [threading.Thread(target=_work) for _ in range(3)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
        """
    )
    with pytest.raises(PyvIncompleteError, match="stopped after 0.3s.*--max-switches 1"):
        check(path, max_time=0.3)


def test_a_long_search_says_on_a_terminal_how_far_it_is(model, capsys, monkeypatch):
    from pyv.search import progress

    path = model(ENDLESS.format(kind="def"))
    monkeypatch.setattr(progress, "_QUIET", 0.1)
    monkeypatch.setattr(progress, "_EVERY", 0.1)
    assert main([str(path), "--workers", "1", "--max-time", "0.5"]) == 2
    assert "\r" not in capsys.readouterr().err
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    assert main([str(path), "--workers", "1", "--max-time", "0.5"]) == 2
    line, *_, blank, report = capsys.readouterr().err.lstrip("\r").split("\r")
    assert " steps deep, 0s" in line
    assert not blank.strip() and report.startswith("pyv: stopped after 0.5s")


BROKEN = """
    n = 0
    {kind} up():
        global n
        n = n + 1 if n < 5 else 0
        {pause}
        assert n != 4
    {kind} down():
        assert n != 3, "three"
    @invariant
    def below_three():
        return n < 3
    @invariant
    def below_two():
        return n < 2
    @invariant
    def fine():
        return n >= 0
    """


@pytest.mark.parametrize("kind", ["def", "async def"])
def test_a_check_keeps_going_past_a_violation_when_asked(model, capsys, kind):
    pause = "await __import__('asyncio').sleep(0)" if kind == "async def" else "pass"
    path = model(BROKEN.format(kind=kind, pause=pause))
    flags = ["--workers", "1", "--max-tasks", "1"]
    assert main([str(path), *flags]) == 12
    assert capsys.readouterr().out.count("Violation: ") == 1
    assert main([str(path), *flags, "--keep-going"]) == 12
    out = capsys.readouterr().out
    found = [line.split()[1].partition("(")[0] for line in out.splitlines() if line.startswith("Violation: ")]
    assert found[:2] == ["below_two", "below_three"] and sorted(found[2:]) == ["down", "up"]
    assert out.endswith(f"Without {', '.join(found)}:\n\nNo other violation found\n")
    assert "No violations found" not in out


def test_keeping_going_ends_at_what_cannot_be_left_out(model, capsys):
    path = model("n = 0\ndef go():\n    global n\n    n = 1\n@invariant\ndef fine():\n    return n == 0\n")
    assert main([str(path), "--workers", "1", "--keep-going", "--deadlock"]) == 12
    out = capsys.readouterr().out
    assert "Violation: Deadlock" in out and out.endswith("it is no rule or action that can be left out\n")


def test_a_dict_whose_repr_raises_is_shown_by_what_it_holds(model):
    text = str(
        check(
            model(
                """
                class Config(dict):
                    def __init__(self):
                        self.many, self.fields = 1, 2
                    def __repr__(self):
                        return "".join(self.values())
                config = Config()
                def put():
                    config["a"] = 1
                @invariant
                def empty():
                    return not config
                """
            )
        )
    )
    assert "2. put()  config = Config({'a': 1})\n" in text


def test_a_long_value_is_shown_by_the_parts_that_changed(model, capsys):
    path = model(
        """
        class Node:
            def __init__(self, parent):
                self.parent, self.items, self.rest = parent, {}, "." * 150
        class Tree:
            def __init__(self):
                self.left, self.right = Node(self), Node(self)
                self.hits = 0
        tree = Tree()
        def put():
            tree.right.items["a"] = 1
            tree.hits += 1
        def drop():
            if tree.right.items:
                del tree.right.items, tree.hits
        @invariant
        def fine():
            return hasattr(tree, "hits")
        """
    )
    assert main([str(path)]) == 12
    steps = steps_of(capsys.readouterr().out)
    assert steps[1] == "2. put()   tree.hits = 1, tree.right.items = {'a': 1}"
    assert steps[2] == "3. drop()  no tree.hits, no tree.right.items"
    assert main([str(path), "--full-trace"]) == 12
    assert len(steps_of(capsys.readouterr().out)[1]) > 300


def test_a_step_that_comes_again_and_changes_nothing_is_written_once():
    from pyv.search.results import _format_steps

    steps = [TraceStep(label, {"n": n}) for label, n in (("start", 0), ("a", 0), ("a", 0), ("a", 0), ("b", 0), ("a", 1), ("a", 1))]
    assert _format_steps(steps, False) == [
        "  1. start  n = 0",
        "  2. a      3 times (nothing changed)",
        "  5. b      (nothing changed)",
        "  6. a      n = 1",
        "  7. a      (nothing changed)",
    ]
    assert len(_format_steps(steps, True)) == 7


def test_an_event_loop_of_a_step_goes_through_a_set_of_tasks_the_same_way_each_time(tmp_path):
    path = tmp_path / "waits.py"
    path.write_text(
        "import asyncio\nlog = []\ndef go():\n    async def one(n):\n        log.append(n)\n        await asyncio.sleep(0)\n        return n\n"
        "    async def main():\n        done, _ = await asyncio.wait([asyncio.create_task(one(n)) for n in range(6)])\n"
        "        return [task.result() for task in done]\n    log[:] = asyncio.run(main())\n"
    )
    for _ in range(5):
        assert check(path, max_states=50).ok


def test_a_pass_that_may_rest_on_the_order_of_a_set_says_so(tmp_path):
    def told(source):
        path = tmp_path / "sets.py"
        path.write_text(source)
        result = check(path)
        assert result.ok
        return any("PYTHONHASHSEED" in line for line in result.assumed)

    package = tmp_path / "site-packages" / "borrowed_sets"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("def first(items):\n    return min(set(items))\n")
    (tmp_path / "beside.py").write_text("def _first(items):\n    return min({*items, 'x', 'y'})\n")
    sys.path[:0] = [str(package.parent), str(tmp_path)]
    try:
        assert told("def go():\n    assert next(iter(frozenset('a')))\n")
        assert told("import borrowed_sets\ndef go():\n    assert borrowed_sets.first('ab') == 'a'\n")
        assert told("import beside\ndef go():\n    assert beside._first('ab') == 'a'\n")
        assert not told("import json\nn = 0\ndef go(to: int):\n    global n\n    if to in {1, 2} or str(to) in {'a', 'b'}:\n        n = to\n")
    finally:
        del sys.path[:2]
        for name in ("borrowed_sets", "beside"):
            sys.modules.pop(name, None)
