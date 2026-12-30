"""Async actions run as tasks, stand-ins that can fail, and the features around them."""

import asyncio
import json
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from pyv import PyvIncompleteError, check, load_model
from pyv.cli import main
from pyv.errors import PyvError

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture
def model(tmp_path):
    counter = iter(range(1000))

    def write(source: str) -> Path:
        path = tmp_path / f"tasks_{next(counter)}.py"
        path.write_text("from pyv import assume, invariant\n" + textwrap.dedent(source))
        return path

    return write


def labels(result):
    return [step.label for step in result.violation.trace]


LOST = """
    import asyncio

    count = 0
    started = 0
    finished = 0
    {lock}

    async def increment():
        global count, started, finished
        if started == 2:
            return
        started += 1
        {enter}
        seen = count
        await asyncio.sleep(0)
        count = seen + 1
        {leave}
        finished += 1

    @invariant
    def counts_every_increment():
        return count == finished
    """


def test_two_tasks_interleave_where_one_waits(model):
    result = check(model(LOST.format(lock="", enter="", leave="")))
    assert labels(result) == [
        "start",
        "increment() [task 1]",
        "increment() [task 2]",
        "increment() resumes [task 1]",
        "increment() resumes [task 2]",
    ]
    assert result.violation.trace[-1].state == {"count": 1, "started": 2, "finished": 2}
    assert result.schedule == "init 0; start increment 0; start increment 0; resume 1; resume 2"


def test_one_task_at_a_time_loses_nothing(model):
    assert check(model(LOST.format(lock="", enter="", leave="")), max_tasks=1).ok


def test_a_lock_held_across_the_wait_fixes_it(model):
    source = LOST.format(lock="lock = asyncio.Lock()", enter="await lock.acquire()", leave="lock.release()")
    assert check(model(source)).ok


def test_the_examples_fail_as_their_comments_say(capsys):
    assert main([str(EXAMPLES / "lost_update.py")]) == 12
    assert main([str(EXAMPLES / "timeout.py")]) == 12
    out = capsys.readouterr().out
    assert "3. time passes to +1s" in out
    assert "Replay it: pyv timeout.py --replay 'init 0; start slow 0; time; resume 1'" in out


def test_tasks_the_code_starts_are_scheduled_too():
    result = check(EXAMPLES / "fan_out.py")
    assert result.violation.name == "counts_both"
    assert result.schedule == "init 0; start fan_out 0; resume 4; resume 5; resume 4; resume 5; resume 1"


def test_a_stand_in_call_can_fail_after_it_ran(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(EXAMPLES / "dispatch"))
    path = EXAMPLES / "dispatch" / "model.py"
    result = check(path)
    assert result.violation.name == "claim_is_never_stranded"
    assert labels(result)[-2:] == [
        "I/O answers [task 1]: store.set_if_absent('dispatch:c1:t1', '1') raised TimeoutError (injected, after the call ran)",
        "deliver() resumes [task 1]: the task ended with the injected TimeoutError",
    ]
    assert result.schedule == "init 0; start deliver 0; settle 1 2; resume 1"
    # With no failures to inject, the claim is always followed by the work.
    assert check(path, max_faults=0).ok
    # The printed schedule runs the same steps again.
    again = check(path, replay=result.schedule)
    assert again.violation.name == "claim_is_never_stranded"
    assert len(again.violation.trace) == 4
    assert main([str(path), "--replay", "init 0; start deliver 0; settle 1 0; resume 1"]) == 0
    assert "No violations found on this schedule" in capsys.readouterr().out


def test_two_locks_taken_in_opposite_orders_deadlock(model):
    result = check(
        model(
            """
            import asyncio

            first = asyncio.Lock()
            second = asyncio.Lock()
            done = 0

            async def _both(one, other):
                global done
                async with one:
                    await asyncio.sleep(0)
                    async with other:
                        done += 1

            @assume.max_calls(1)
            async def forwards():
                await _both(first, second)

            @assume.max_calls(1)
            async def backwards():
                await _both(second, first)

            @invariant
            def fine():
                return done <= 2
            """
        )
    )
    assert result.violation.kind == "deadlock"
    assert "task 1, 2 waits for something that can never happen" in result.violation.message


def test_a_queue_passes_items_between_tasks(model):
    source = """
        import asyncio

        queue = asyncio.Queue()
        got = []

        @assume.max_calls(1)
        async def consume():
            got.append(await queue.get())
            got.append(await queue.get())

        @assume.max_calls(2)
        async def produce():
            queue.put_nowait(len(got) + queue.qsize())

        @invariant
        def in_order():
            return got in ([], [0], {full})
        """
    assert check(model(source.format(full="[0, 1]"))).ok
    result = check(model(source.format(full="[0, 2]")))
    assert result.violation.trace[-1].state["got"] == [0, 1]


def test_an_error_in_a_task_is_a_violation_but_its_own_raise_is_not(model):
    source = """
        import asyncio

        seen = {{}}

        @assume.max_calls(1)
        async def work():
            await asyncio.sleep(0)
            {line}

        @invariant
        def fine():
            return True
        """
    result = check(model(source.format(line="seen['missing'] += 1")))
    assert result.violation.message == "work() resumes [task 1] raised KeyError: 'missing'"
    own = model(source.format(line="raise ValueError('no')"))
    assert check(own).ok
    assert check(own, crashes=True).violation.kind == "exception"
    assert check(own, crashes=True, may_raise=[ValueError]).ok


def test_a_rule_about_the_future_holds_because_ready_tasks_carry_on(model):
    source = """
        import asyncio
        from pyv import eventually

        done = False

        {fair}
        @assume.max_calls(1)
        async def work():
            global done
            await asyncio.sleep(0)
            done = True

        @eventually
        def finishes():
            return done
        """
    assert check(model(source.format(fair="@assume.fair"))).ok
    # Without the promise that `work` is called at all, the run can sit at the start.
    assert check(model(source.format(fair=""))).violation.kind == "liveness"


# The rest of what the model's file can say.


def test_a_variable_with_a_type_and_no_value_starts_as_each_value(model, capsys):
    path = model(
        """
        from typing import Literal

        holder: Literal["alice", "bob"] | None
        moves = 0

        def give(to: Literal["alice", "bob"]):
            global holder, moves
            if holder is None and moves == 0:
                holder, moves = to, 1

        @invariant
        def bob_never_holds():
            return holder != "bob"
        """
    )
    assert len(load_model(path).initials) == 3
    result = check(path)
    assert labels(result) == ["start"]
    assert result.violation.trace[0].state == {"holder": "bob", "moves": 0}
    assert main([str(path)]) == 12
    assert "starts: 3 states" in capsys.readouterr().out


def test_arguments_of_more_types_are_tried(model):
    path = model(
        """
        from dataclasses import dataclass
        from typing import TypedDict

        @dataclass
        class Order:
            paid: bool
            size: int

            def __post_init__(self):
                if self.size < 0:
                    raise ValueError("no negative sizes")

        class Move(TypedDict):
            up: bool
            far: bool

        seen = 0

        def many(items: list[bool], tags: set[bool], notes: dict[bool, bool]):
            pass

        def record(order: Order, move: Move):
            pass

        def spread(*flags: bool, **named: bool):
            global seen
            seen = max(seen, len(flags) + len(named))

        @invariant
        def small():
            return seen <= 5
        """
    )
    actions = {action.name: len(list(action.calls())) for action in load_model(path).actions}
    # Lists up to 3 long: 1 + 2 + 4 + 8. Sets of up to 2 values: 4. Dicts: 1 + 2 + 2 + 4.
    assert actions["many"] == 15 * 4 * 9
    # The class turns down sizes below zero, so 2 x 4 orders, and 4 moves.
    assert actions["record"] == 8 * 4
    assert actions["spread"] == 15 * 9
    assert check(path).ok


def test_max_calls_caps_how_often_an_action_runs(model, capsys):
    path = model(
        """
        count = 0

        @assume.max_calls(2)
        def bump():
            global count
            count += 1

        @invariant
        def small():
            return count <= 2
        """
    )
    result = check(path)
    assert result.ok and result.distinct_states == 3
    main([str(path)])
    assert "bump is called at most 2 times" in capsys.readouterr().out


def test_state_names_a_value_pyv_would_not_find(model):
    source = """
        import types
        import pyv

        side = types.ModuleType("side")
        side.items = []
        {declare}
        size = 0

        def push():
            global size
            if len(side.items) < 2:
                side.items.append(1)
            size = len(side.items)

        @invariant
        def small():
            return size <= 2
        """
    result = check(model(source.format(declare='pyv.state(side.items, name="items")')))
    assert result.ok and result.distinct_states == 3
    assert result.tracked == ["items"]
    # Left undeclared, the list isn't put back between calls, and the second call shows it.
    with pytest.raises(Exception, match="gave two results from the same state"):
        check(model(source.format(declare="")))


def test_the_command_line_takes_several_files_and_explains_one(model, capsys):
    good = model("x = 0\ndef step():\n    global x\n    x = 1\n@invariant\ndef fine():\n    return x <= 1\n")
    bad = model("x = 0\ndef step():\n    global x\n    x = 1\n@invariant\ndef fine():\n    return x < 1\n")
    assert main([str(good), str(bad)]) == 12
    assert main([str(good), str(good)]) == 0
    capsys.readouterr()
    assert main([str(good), "--explain"]) == 0
    explained = json.loads(capsys.readouterr().out)
    assert explained["state"] == ["x"]
    assert {"name": "step", "role": "action", "calls": 1, "async": False} in explained["functions"]
    assert {"name": "fine", "role": "invariant"} in explained["functions"]


def test_a_search_that_does_not_finish_has_its_own_exit_status(model, capsys):
    path = model("x = 0\ndef step():\n    global x\n    x += 1\n@invariant\ndef fine():\n    return True\n")
    with pytest.raises(PyvIncompleteError):
        check(path, max_states=10)
    assert main([str(path), "--max-states", "10"]) == 2
    assert main([str(path), "--max-states", "10", "--deadlock"]) == 2


THREAD = """
    import asyncio

    count = 0
    seen = []

    def _blocking(amount):
        global count
        count += amount
        return count

    @assume.max_calls(2)
    async def add():
        seen.append(await {call})

    @invariant
    def small():
        return count < 2
    """


def test_a_function_handed_to_a_thread_runs_as_a_step_of_its_own(model):
    result = check(model(THREAD.format(call="asyncio.to_thread(_blocking, 1)")))
    assert labels(result) == [
        "start",
        "add() [task 1]",
        "add() [task 2]",
        "thread runs [thread 1]: _blocking(1)",
        "thread runs [thread 2]: _blocking(1)",
    ]
    assert result.schedule == "init 0; start add 0; start add 0; thread 1; thread 2"
    assert any("runs in one piece" in line for line in result.assumed)
    again = check(model(THREAD.format(call="asyncio.to_thread(_blocking, 1)")), replay=result.schedule)
    assert again.violation.name == "small"


def test_run_in_executor_takes_its_function_by_name(model):
    source = """
        import asyncio
        got = 0
        @assume.max_calls(1)
        async def step():
            global got
            got = await asyncio.get_running_loop().run_in_executor(executor=None, func=lambda: 5)
        @invariant
        def fine():
            return got in (0, 5)
        """
    result = check(model(source))
    assert result.ok, str(result)


def test_the_task_gets_what_the_thread_returned_or_raised(model):
    source = """
        import asyncio
        got = []
        def _answers():
            return 5
        def _breaks():
            raise KeyError("missing")
        @assume.max_calls(1)
        async def step():
            loop = asyncio.get_running_loop()
            got.append(await loop.run_in_executor(None, _answers))
            try:
                await asyncio.to_thread(_breaks)
            except KeyError:
                got.append("raised")
        @invariant
        def fine():
            return got in ([], [5], [5, "raised"])
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 6


def test_a_result_says_that_a_thread_ran_in_one_piece(tmp_path, capsys):
    path = tmp_path / "threads.py"
    path.write_text(
        "import asyncio\nfrom pyv import assume\nx = 0\n"
        "@assume.max_calls(1)\nasync def step():\n    global x\n    x = await asyncio.to_thread(int)\n"
    )
    assert main([str(path)]) == 0
    printed = capsys.readouterr().out
    assert "a function handed to a thread (to_thread, run_in_executor) runs in one piece" in printed
    assert "async actions run at once" not in printed


def test_work_handed_to_another_process_is_an_error_not_a_violation(tmp_path, capsys):
    path = tmp_path / "processes.py"
    path.write_text(
        "import asyncio\nfrom pyv import assume\nx = 0\n"
        "class ProcessPoolExecutor:\n    pass\n"
        "@assume.max_calls(1)\nasync def step():\n    global x\n"
        "    x = await asyncio.get_running_loop().run_in_executor(ProcessPoolExecutor(), int)\n"
    )
    assert main([str(path)]) == 1
    assert "another process" in capsys.readouterr().err


def test_a_run_with_tasks_says_how_many_it_allowed(tmp_path, capsys):
    from pyv.cli import main

    path = tmp_path / "tasks.py"
    source = (
        "import asyncio\nfrom pyv import assume\nx = 0\n"
        "@assume.max_calls({calls})\nasync def step():\n    global x\n    await asyncio.sleep(0)\n    x += 1\n"
    )
    path.write_text(source.format(calls=4))
    assert main([str(path)]) == 0
    assert "no more than 3 async actions run at once" in capsys.readouterr().out
    # With no more calls than tasks the limit keeps nothing from starting, and isn't listed.
    path.write_text(source.format(calls=3))
    assert main([str(path)]) == 0
    assert "async actions run at once" not in capsys.readouterr().out
    assert main([str(path), "--max-tasks", "2"]) == 0
    assert "no more than 2 async actions run at once" in capsys.readouterr().out


# What a state is, and what is no deadlock


def test_a_loop_that_waits_on_the_clock_gets_there(model):
    source = """
        import asyncio
        done = False
        @assume.max_calls(1)
        async def poll():
            global done
            loop = asyncio.get_running_loop()
            start = loop.time()
            while loop.time() - start < 3:
                await asyncio.sleep(1)
            done = True
        @invariant
        def never_done():
            return not done
        """
    assert check(model(source)).violation.name == "never_done"


def test_a_generator_that_waits_twice_before_it_gives_is_followed(model):
    source = """
        import asyncio
        got = 0
        async def _numbers():
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            yield 1
        @assume.max_calls(1)
        async def read():
            global got
            async for number in _numbers():
                got = number
        @invariant
        def never_got():
            return got == 0
        """
    assert check(model(source)).violation.name == "never_got"


def test_a_loop_whose_count_is_in_no_variable_is_followed(model):
    source = """
        import asyncio, itertools
        done = False
        @assume.max_calls(1)
        async def spin():
            global done
            for _ in itertools.repeat(None, 3):
                await asyncio.sleep(0)
            done = True
        @invariant
        def never_done():
            return not done
        """
    assert check(model(source)).violation.name == "never_done"


def test_progress_that_cannot_be_read_stops_the_run(model):
    source = """
        import asyncio
        done = False
        @assume.max_calls(1)
        async def spin():
            global done
            for _ in iter(lambda: None, 1):
                await asyncio.sleep(0)
            done = True
        """
    with pytest.raises(PyvError, match="can't tell whether"):
        check(model(source))


def test_a_callback_that_puts_itself_back_lets_the_task_go_on(model):
    source = """
        import asyncio
        ticks = 0
        moved_on = False
        @assume.max_calls(1)
        async def work():
            global moved_on
            loop = asyncio.get_running_loop()
            def tick():
                global ticks
                ticks += 1
                if not moved_on:
                    loop.call_soon(tick)
            loop.call_soon(tick)
            await asyncio.sleep(0)
            moved_on = True
        @invariant
        def few():
            return ticks <= 2
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 3


def test_cleanup_that_waits_or_asks_for_the_loop_is_no_error(model):
    source = """
        import asyncio
        x = 0
        class _Guard:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *error):
                asyncio.get_running_loop()
        @assume.max_calls(1)
        async def step():
            global x
            try:
                async with _Guard():
                    await asyncio.sleep(0)
                    x = 1
                    await asyncio.sleep(0)
            finally:
                await asyncio.sleep(0)
                x = 2
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 5


def test_the_limit_on_tasks_makes_no_deadlock(model):
    source = """
        import asyncio
        queue = asyncio.Queue()
        put = got = 0
        @assume.max_calls(3)
        async def consume():
            global got
            await queue.get()
            got += 1
        @assume.max_calls(3)
        async def produce():
            global put
            put += 1
            await queue.put(put)
        @invariant
        def never_more_got_than_put():
            return got <= put
        """
    result = check(model(source))
    assert result.ok and any("--max-tasks" in line for line in result.assumed)
    # With one action only, the tasks that wait for ever are the model's own doing.
    alone = source[: source.index("        @assume.max_calls(3)\n        async def produce")] + "        x = 0\n"
    assert check(model(alone)).violation.kind == "deadlock"


def test_an_async_action_that_raises_keyboard_interrupt_is_a_violation(model):
    source = """
        import asyncio
        x = 0
        async def stop():
            global x
            x = 1
            await asyncio.sleep(0)
            raise KeyboardInterrupt
        """
    violation = check(model(source)).violation
    assert violation.kind == "exception" and "KeyboardInterrupt" in violation.message and len(violation.trace) == 3


def test_a_rule_that_returns_a_generator_is_an_error_with_async_actions_too(model):
    source = """
        import asyncio
        x = 0
        async def step():
            global x
            await asyncio.sleep(0)
            x = 1
        @invariant
        def small():
            return (item < 1 for item in [x])
        """
    with pytest.raises(PyvError, match="returned a generator"):
        check(model(source))


def test_an_async_action_that_starts_a_thread_is_refused(model):
    source = """
        import asyncio, threading
        x = 0
        @assume.max_calls(1)
        async def step():
            threading.Thread(target=print).start()
            await asyncio.sleep(0)
        """
    with pytest.raises(PyvError, match="async action that starts a thread"):
        check(model(source))


def found(path, **options):
    """What the check finds. Making the steps it gives again has to come to the same."""
    result = check(path, workers=1, **options)
    assert result.violation is not None and result.schedule
    again = check(path, workers=1, replay=result.schedule, **options)
    assert again.violation is not None
    assert (again.violation.kind, again.violation.message) == (result.violation.kind, result.violation.message)
    assert labels(again) == labels(result)
    return result.violation


# Each of these pairs two runs that differ only in what a task, a timer or a future holds.
# Taking them for one state leaves out the run that breaks the rule.
DIFFER = {
    "a cancel of a task that is ready": """
        import asyncio
        seen, asleep = "", None
        @assume.max_calls(1)
        async def work():
            global seen, asleep
            asleep = asyncio.current_task().cancel
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                seen = "cancelled"
        @assume.max_calls(1)
        def stop():
            if asleep:
                asleep()
        @invariant
        def rule():
            return seen != "cancelled"
        """,
    "what a timer calls": """
        import asyncio
        from typing import Literal
        fired = ""
        def _set(value):
            global fired
            fired = value
        @assume.max_calls(1)
        async def arm(value: Literal["a", "b", "c"]):
            asyncio.get_running_loop().call_later(1, _set, value)
        @invariant
        def rule():
            return fired != "c"
        """,
    "which of two timers is whose": """
        import asyncio
        order, fast = [], False
        def go_fast():
            global fast
            fast = True
        @assume.max_calls(1)
        async def one():
            global fast
            loop = asyncio.get_running_loop()
            first, second = asyncio.Event(), asyncio.Event()
            a, b = (second, first) if fast else (first, second)
            fast = False
            loop.call_later(1, a.set)
            loop.call_later(2, b.set)
            del a, b
            await first.wait()
            order.append(second.is_set())
        @invariant
        def rule():
            return order != [True]
        """,
    "what a future came to": """
        import asyncio
        from typing import Literal
        box, got = [], 0
        @assume.max_calls(1)
        async def receive():
            global got
            box.append(asyncio.get_running_loop().create_future())
            got = await box[0]
        @assume.max_calls(1)
        def send(value: Literal[1, 2]):
            if box:
                box.pop().set_result(value)
        @invariant
        def rule():
            return got != 2
        """,
    "what a thread returned": """
        import asyncio
        n, got = 1, 0
        def _read():
            return n
        @assume.max_calls(1)
        async def load():
            global got
            value = await asyncio.to_thread(_read)
            got = value * 10 + n
        def flip():
            global n
            n = 3 - n
        @invariant
        def rule():
            return got != 21
        """,
    "a list two places hold": """
        import asyncio
        items, sharing, out = [], False, 0
        def share():
            global sharing
            sharing = True
        @assume.max_calls(1)
        async def act():
            global sharing, out
            mine = items if sharing else list(items)
            sharing = False
            await asyncio.sleep(0)
            mine.append(1)
            out = len(items) + 1
        @invariant
        def rule():
            return out != 2
        """,
    "a sum halfway": """
        import asyncio
        x, total = 0, 0
        def bump():
            global x
            x = 1 - x
        async def _one():
            await asyncio.sleep(0)
            return 1
        @assume.max_calls(1)
        async def add():
            global total
            total = x * 10 + await _one() + x
        @invariant
        def rule():
            return total != 11
        """,
}


@pytest.mark.parametrize("name", DIFFER)
def test_states_that_go_on_differently_are_kept_apart(model, name):
    assert found(model(DIFFER[name])).kind == "invariant"


def test_the_order_of_a_locks_queue_is_part_of_the_state(model):
    source = """
        import asyncio
        from typing import Literal
        lock, gate = asyncio.Lock(), asyncio.Event()
        log, started = [], []
        @assume.max_calls(1)
        async def hold():
            async with lock:
                await gate.wait()
        @assume.max_calls(2)
        async def enter(who: Literal["b", "c"]):
            started.append(who)
            await asyncio.sleep(0)
            if lock.locked() and not gate.is_set():
                async with lock:
                    log.append(who)
        @assume.max_calls(1)
        def open_gate():
            gate.set()
        @invariant
        def rule():
            return not (started == ["b", "c"] and log == ["c", "b"])
        """
    assert found(model(source)).kind == "invariant"


ENDS = {
    "sys.exit(0)": ("import sys\n        def _leave(): sys.exit(0)", "called sys.exit"),
    "os._exit(0)": ("import os\n        def _leave(): os._exit(0)", "called os._exit"),
    "never returns": ("def _leave():\n            while True: pass", "did not return within"),
}


@pytest.mark.parametrize("name", [*list(ENDS)[:2], pytest.param("never returns", marks=pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs a timer signal"))])
@pytest.mark.parametrize("call", ["await asyncio.to_thread(_leave)", "asyncio.get_running_loop().call_soon(_leave)"])
def test_a_thread_or_a_callback_that_ends_the_program_is_a_violation(model, name, call):
    defined, message = ENDS[name]
    source = f"""
        import asyncio
        {defined}
        x = 0
        @assume.max_calls(1)
        async def act():
            {call}
        """
    violation = found(model(source), call_timeout=0.5)
    assert violation.kind == "exception" and message in violation.message


def test_a_thread_can_raise_what_is_no_exception_to_the_task_that_asked(model):
    source = """
        import asyncio
        seen = ""
        class _Stop(BaseException): pass
        def _work(): raise _Stop
        @assume.max_calls(1)
        async def act():
            global seen
            try:
                await asyncio.to_thread(_work)
            except _Stop:
                seen = "stopped"
        @invariant
        def rule():
            return seen == ""
        """
    assert found(model(source)).kind == "invariant"


CALLS_BACK = """
    import asyncio
    x = 0
    def _tick():
        {body}
    def _heard(loop, context):
        global x
        x = 1
    @assume.max_calls(1)
    async def act():
        loop = asyncio.get_running_loop()
        {before}
        loop.call_later(1, _tick)
    """


def test_an_exception_in_a_callback_is_a_violation(model):
    path = model(CALLS_BACK.format(body="{}['k']", before="pass"))
    violation = found(path)
    assert violation.kind == "exception" and "_tick()" in violation.message and "KeyError" in violation.message


def test_a_callback_that_raises_is_judged_as_an_action_is(model):
    path = model(CALLS_BACK.format(body="raise ValueError('no')", before="pass"))
    assert check(path, workers=1).ok
    assert "ValueError" in found(path, crashes=True).message


def test_a_models_own_exception_handler_deals_with_a_callback(model):
    assert check(model(CALLS_BACK.format(body="{}['k']", before="loop.set_exception_handler(_heard)")), workers=1).ok


ORDER = """
    import asyncio
    log = []
    async def _child():
        log.append("child")
    @assume.max_calls(1)
    async def act():
        loop = asyncio.get_running_loop()
        {first}
        {second}
        await asyncio.sleep(0)
    @invariant
    def rule():
        return log[:1] in ([], ["{expected}"])
    """
CHILD, CALLBACK = "loop.create_task(_child())", "loop.call_soon(log.append, 'callback')"


@pytest.mark.parametrize("first, second, expected", [(CHILD, CALLBACK, "child"), (CALLBACK, CHILD, "callback")])
def test_a_callback_keeps_its_place_in_the_loops_queue(model, first, second, expected):
    other = {"child": "callback", "callback": "child"}[expected]
    assert check(model(ORDER.format(first=first, second=second, expected=expected)), workers=1).ok
    assert found(model(ORDER.format(first=first, second=second, expected=other))).kind == "invariant"


def test_a_new_task_starts_before_its_maker_goes_on_and_before_its_younger_siblings(model):
    source = """
        import asyncio
        log = []
        async def _child(n):
            log.append(n)
        @assume.max_calls(1)
        async def act():
            tasks = [asyncio.create_task(_child(n)) for n in range(3)]
            await asyncio.sleep(0)
            assert log == [0, 1, 2]
            await asyncio.gather(*tasks)
        """
    assert check(model(source), workers=1).ok


def test_a_timer_that_cancels_a_task_is_no_step_of_that_task(model):
    source = """
        import asyncio
        seen = ""
        @assume.max_calls(1)
        async def act():
            global seen
            asyncio.get_running_loop().call_later({after}, asyncio.current_task().cancel)
            try:
                await asyncio.sleep(2)
                seen = "slept"
            except asyncio.CancelledError:
                seen = "cancelled"
        @invariant
        def rule():
            return seen in ("", "{expected}")
        """
    assert check(model(source.format(after=1, expected="cancelled")), workers=1).ok
    violation = found(model(source.format(after=1, expected="slept")))
    # The step in which time passes makes the cancel as well: the task has one step left.
    assert [step.label for step in violation.trace] == ["start", "act() [task 1]", "time passes to +1s", "act() resumes [task 1]"]
    assert check(model(source.format(after=3, expected="slept")), workers=1).ok


def test_a_cancel_queued_before_a_tasks_step_comes_first(model):
    source = """
        import asyncio
        @assume.max_calls(1)
        async def act():
            asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
            await asyncio.sleep(0)
            assert False, "asyncio cancels it first"
        """
    assert check(model(source), workers=1).ok


def test_time_goes_on_when_a_timer_is_due_at_once(model):
    source = """
        import asyncio
        done = False
        @assume.max_calls(1)
        async def drain():
            global done
            loop = asyncio.get_running_loop()
            await asyncio.sleep(1)
            level, last = 1.0, loop.time()
            while level > 0:
                gone = loop.create_future()
                loop.call_at(last + level / 3, gone.set_result, None)
                await gone
                now = loop.time()
                level, last = level - (now - last) * 3, now
            done = True
        @invariant
        def rule():
            return not done
        """
    assert found(model(source)).kind == "invariant"


POLLS = """
    import asyncio
    ready = done = False
    def _set():
        global ready
        ready = True
    @assume.max_calls(1)
    async def poll():
        global done
        {timer}
        while not ready:
            await asyncio.sleep(0)
        done = True
    @invariant
    def rule():
        return not done
    """


def test_time_passes_while_a_task_polls(model):
    assert found(model(POLLS.format(timer="asyncio.get_running_loop().call_later(1, _set)"))).kind == "invariant"
    assert check(model(POLLS.format(timer="pass")), workers=1).ok


STAND_IN = """
    import asyncio, pyv
    calls, seen = [], ""
    class Store:
        async def get(self, key):
            calls.append(key)
            return key
    store = pyv.environment(Store(), name="store")
    @assume.max_calls(1)
    async def read():
        global seen
        try:
            async with asyncio.timeout(1):
                seen = await store.get("a")
        except TimeoutError:
            {late}
    @invariant
    def rule():
        return {rule}
    """


def test_a_call_to_a_stand_in_can_be_cancelled(model):
    # The answer comes to nobody, and the call had not run.
    late = "seen = 'late' if not calls else 'late, and ran'"
    result = check(model(STAND_IN.format(late=late, rule="seen != 'late, and ran'")), workers=1, max_faults=0)
    assert result.ok
    assert found(model(STAND_IN.format(late=late, rule="seen != 'late'"))).kind == "invariant"
    assert found(model(STAND_IN.format(late="await store.get('b')", rule="calls != ['b']"))).kind == "invariant"


CHILD_FAILS = """
    import asyncio
    held, x = [], 0
    async def _child():
        await asyncio.sleep(0)
        {{}}["k"]
    @assume.max_calls(1)
    async def act():
        global x
        {body}
    """
HANDLED = [
    "x = len(await asyncio.gather(_child(), return_exceptions=True))",
    "try: await asyncio.create_task(_child())\n        except KeyError: x = 1",
    "try:\n            async with asyncio.TaskGroup() as group: group.create_task(_child())\n        except* KeyError: x = 1",
    "task = asyncio.create_task(_child()); await asyncio.wait([task]); x = task.exception() is not None",
]


@pytest.mark.parametrize("body", HANDLED)
def test_an_exception_a_task_deals_with_is_no_failure(model, body):
    assert check(model(CHILD_FAILS.format(body=body)), workers=1).ok


@pytest.mark.parametrize(
    "body",
    [
        "asyncio.create_task(_child())",
        "task = asyncio.create_task(_child()); await asyncio.wait([task])",
        "held.append(asyncio.create_task(_child()))",
    ],
)
def test_an_exception_nothing_looks_at_is_a_failure(model, body):
    violation = found(model(CHILD_FAILS.format(body=body)))
    assert violation.kind == "exception"
    assert "_child()" in violation.message and "KeyError" in violation.message and "nothing looked at it" in violation.message


def test_an_exception_a_child_passes_on_to_the_action_is_a_failure(model):
    violation = found(model(CHILD_FAILS.format(body="await asyncio.gather(_child())")))
    assert violation.message.startswith("act()")


def test_tasks_and_timers_can_be_kept_in_variables(model):
    source = """
        import asyncio
        jobs, current, timer, x = set(), None, None, 0
        def _tick():
            global x
            x += 1
        async def _job():
            assert isinstance(asyncio.current_task(), asyncio.Task)
            await asyncio.sleep(0)
        @assume.max_calls(2)
        async def spawn():
            global current, timer
            current = asyncio.create_task(_job())
            assert isinstance(current, asyncio.Task)
            jobs.add(current)
            current.add_done_callback(jobs.discard)
            if timer:
                timer.cancel()
            timer = asyncio.get_running_loop().call_later(1, _tick)
            await current
        @invariant
        def small():
            return len(jobs) <= 2 and x <= {limit}
        """
    assert check(model(source.format(limit=2)), workers=1).ok
    assert found(model(source.format(limit=0))).kind == "invariant"


def test_an_object_that_holds_a_task_for_a_while_stays_in_the_state(model):
    source = """
        import asyncio
        got = 0
        class _Box:
            task, n = None, 0
        async def _job():
            global got
            await asyncio.sleep(0)
            if _spawn.box.n == 1:
                got = 1
        def _spawn():
            _spawn.box.task = asyncio.create_task(_job())
        _spawn.box = _Box()
        @assume.max_calls(1)
        async def act():
            _spawn()
        def mark():
            if _spawn.box.task is not None:
                _spawn.box.n = 1
        @invariant
        def rule():
            return got == 0
        """
    assert found(model(source)).kind == "invariant"


def test_showing_a_state_that_holds_a_task_prints_no_errors(model, capfd):
    source = """
        import asyncio
        jobs = []
        async def _job():
            await asyncio.sleep(0)
        @assume.max_calls(2)
        async def spawn():
            jobs.append(asyncio.create_task(_job()))
            await jobs[-1]
        @invariant
        def small():
            return len(jobs) < 2
        """
    assert main([str(model(source)), "--workers", "1"]) == 12
    captured = capfd.readouterr()
    assert captured.err == "" and "Task pending" in captured.out


STEP_RULES = """
    import asyncio
    from pyv import always
    n, d = 2, {{"k": 1}}
    @assume.max_calls(1)
    async def act():
        global n
        await asyncio.sleep(0)
        {body}
    {rule}
    """
REPLAYED = {
    "step": ("n = 1", "@always\n    def rule(before): return n >= before.n", 12),
    "exception": ("d.clear()", "@invariant\n    def rule(): return d['k'] == 1", 12),
    "deadlock": ("await asyncio.Event().wait()", "", 11),
}


@pytest.mark.parametrize("kind", REPLAYED)
def test_a_replay_finds_every_kind_of_violation(model, kind, capsys):
    body, rule, status = REPLAYED[kind]
    path = model(STEP_RULES.format(body=body, rule=rule))
    violation = found(path)
    assert violation.kind == kind
    schedule = check(path, workers=1).schedule
    assert main([str(path), "--workers", "1"]) == status
    assert main([str(path), "--workers", "1", "--replay", schedule]) == status


def test_the_line_that_replays_a_schedule_has_the_options_it_needs(model, capsys):
    source = """
        import asyncio
        x = 0
        @assume.max_calls(1)
        async def act():
            await asyncio.create_task(_child())
        async def _child():
            global x
            await asyncio.sleep(0)
            x = 1
        @invariant
        def rule():
            return x == 0
        """
    assert main([str(model(source)), "--workers", "1", "--max-tasks", "1"]) == 12
    assert "--replay 'init 0; start act 0; resume 2; resume 2' --max-tasks 1" in capsys.readouterr().out


def test_timers_due_at_one_moment_go_in_the_order_they_were_set(model):
    source = """
        import asyncio
        log = []
        @assume.max_calls(1)
        async def act():
            loop = asyncio.get_running_loop()
            timers = [loop.call_at(when, log.append, "cancelled") for when in (0.5, 0.6, 0.7, 0.8)]
            for n in range(4):
                loop.call_at(1, log.append, n)
            for timer in timers:
                timer.cancel()
            await asyncio.sleep(2)
        @invariant
        def rule():
            return log in ([], [0, 1, 2, 3])
        """
    assert check(model(source), workers=1).ok


def test_a_task_factory_of_the_models_own_is_refused(model):
    source = """
        import asyncio
        x = 0
        async def act():
            asyncio.get_running_loop().set_task_factory(lambda loop, work, **options: asyncio.Task(work, loop=loop, **options))
        """
    with pytest.raises(PyvError, match="sets a task factory"):
        check(model(source), workers=1)


def test_an_async_action_is_handed_the_value_that_is_printed(model):
    # An argument is copied field by field for each run, not as its class says to copy it.
    source = """
        class Item:
            def __init__(self, n: bool):
                self.n, self.tag = n, "new"
            def __deepcopy__(self, memo):
                made = Item(self.n)
                made.tag = "copied"
                return made
        last = ""
        @assume.max_calls(1)
        async def put(item: Item):
            global last
            last = item.tag
            item.tag = "used"
        def put_now(item: Item):
            global last
            last = item.tag
            item.tag = "used"
        @invariant
        def is_new():
            return last in ("", "new")
        """
    assert check(model(source)).ok


def test_a_search_of_tasks_that_is_stopped_says_what_made_it_long(model):
    path = model("""
        import asyncio
        total = 0
        async def step():
            global total
            await asyncio.sleep(0)
            total += 1
    """)
    with pytest.raises(PyvIncompleteError, match="total  .* values; without it, 1 state") as caught:
        check(path, max_states=60, workers=1)
    assert "how far the running tasks have got" in str(caught.value)


THREADSAFE = """
import asyncio
from pyv import assume, invariant
said: list = []
def _work(loop, event):
    said.append("work")
    loop.call_soon_threadsafe(said.append, "first")
    loop.call_soon_threadsafe(event.set)
@assume.max_calls(1)
async def run():
    event = asyncio.Event()
    job = asyncio.create_task(asyncio.to_thread(_work, asyncio.get_running_loop(), event))
    {before}
    await event.wait()
    said.append("woken")
    await job
@invariant
def in_order(): return said == ["work", "first", "woken"][:len(said)]
@invariant
def never_woken(): return "woken" not in said
"""


def test_a_thread_can_hand_a_callback_back_to_the_loop(model):
    result = check(model(THREADSAFE.format(before="pass")))
    assert result.violation is not None and result.violation.name == "never_woken"
    assert check(model(THREADSAFE.format(before="pass").replace('"woken" not in said', "True"))).ok


def test_a_callback_from_a_thread_can_come_after_a_task_has_gone_on(model):
    source = THREADSAFE.format(before='await asyncio.sleep(0); said.append("went on")').replace('"woken" not in said', "True")
    result = check(model(source))
    assert result.violation is not None and result.violation.name == "in_order"


def test_a_wake_up_from_a_thread_that_is_never_sent_is_a_deadlock(model):
    source = THREADSAFE.format(before="pass").replace("loop.call_soon_threadsafe(event.set)", "pass")
    assert not check(model(source.replace('"woken" not in said', "True"))).ok


def test_a_thread_can_be_handed_an_object_that_prints_its_address(model):
    result = check(model("""
        import asyncio
        done = False
        class _Box: pass
        def _fill(box): box.full = True
        @assume.max_calls(1)
        async def run():
            global done
            box = _Box()
            await asyncio.create_task(asyncio.to_thread(_fill, box))
            done = box.full
        @invariant
        def never(): return not done
        """))
    assert result.violation.name == "never"
    assert not any("0x" in label for label in labels(result))


BY_ID = """
    import asyncio
    done = 0
    class Thing: pass
    @assume.max_calls(1)
    async def run():
        global done
        one, two = Thing(), Thing()
        cache = {id(one): "one"}
        await asyncio.sleep(0)
        assert cache[id(one)] == "one" and id(two) not in cache
        cache = {id(two): "two"}
        await asyncio.sleep(0)
        done += id(one) not in cache
    @invariant
    def never(): return not done
"""


def test_a_waiting_task_can_keep_a_dict_by_id(model):
    result = check(model(BY_ID))
    assert result.violation.name == "never" and result.violation.trace[-1].state["done"] == 1


def test_states_that_differ_in_whose_id_is_kept_are_two_states(model):
    result = check(model("""
        import asyncio
        said: list = []
        class Thing: pass
        @assume.max_calls(1)
        async def run(first: bool):
            one, two = Thing(), Thing()
            kept = id(one) if first else id(two)
            first = None
            await asyncio.sleep(0)
            said.append(kept == id(one))
        @invariant
        def not_the_second(): return said != [False]
        """))
    assert result.violation.name == "not_the_second"


def test_showing_a_state_runs_none_of_the_models_copying_code(model):
    result = check(model("""
        import asyncio
        made: list = []
        class Machine:
            def __init__(self): made.append(self)
            def __deepcopy__(self, memo):
                return Machine()
        Machine()
        @assume.max_calls(1)
        async def run():
            await asyncio.sleep(0)
            Machine()
        @invariant
        def few(): return len(made) < 2
        """))
    assert result.violation.name == "few" and len(result.violation.trace[-1].state["made"]) == 2


def test_an_address_in_a_name_or_a_new_counter_does_not_tell_states_apart(model):
    source = """
        import asyncio, itertools
        class Keep: serial = itertools.count()
        said: list = []
        class Thing: pass
        @assume.max_calls(1)
        async def run():
            Keep.serial = itertools.count()
            thing = Thing()
            names = [f"call@{{id(thing)}}"]
            await asyncio.sleep(0)
            assert names == [f"call@{{id(thing)}}"]
            next(Keep.serial)
            await asyncio.sleep(0)
            said.append(next(Keep.serial))
        @invariant
        def rule(): return {rule}
        """
    assert check(model(source.format(rule="said in ([], [1])"))).ok
    assert check(model(source.format(rule="not said"))).violation.name == "rule"


def test_two_counters_that_got_to_different_numbers_are_two_states(model):
    result = check(model("""
        import asyncio, itertools
        class Keep: serial = itertools.count()
        said: list = []
        @assume.max_calls(1)
        async def run(start: bool):
            Keep.serial = itertools.count(5 if start else 0)
            start = None
            await asyncio.sleep(0)
            said.append(next(Keep.serial))
        @invariant
        def low(): return said != [5]
        """))
    assert result.violation.name == "low"


def test_a_lock_in_the_state_leaves_no_broken_loop_behind(model):
    path = model("""
        import asyncio
        lock = asyncio.Lock()
        count = 0
        async def step():
            global count
            async with lock:
                await asyncio.sleep(0)
                count = min(count + 1, 2)
        """)
    code = f"from pyv.cli import main; main([{str(path)!r}, '--workers', '1'])"
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert "No violations found" in ran.stdout and "Exception ignored" not in ran.stderr


def test_a_task_begun_while_a_run_is_closed_is_closed_too(model):
    result = check(model("""
        import asyncio

        async def _give_back():
            await asyncio.sleep(0)

        @assume.max_calls(1)
        async def work():
            try:
                await asyncio.sleep(0)
            except BaseException:
                await asyncio.create_task(_give_back())
                raise
        """), workers=1)
    assert result.ok, str(result)


def test_what_a_closed_task_sets_in_its_context_reaches_no_other(model):
    result = check(model("""
        import asyncio
        from contextvars import ContextVar
        user = ContextVar("user", default="clean")

        @assume.max_calls(2)
        async def go():
            assert user.get() == "clean", user.get()
            try:
                await asyncio.sleep(0)
            finally:
                user.set("dirty")
        """), workers=1)
    assert result.ok, str(result)


def test_a_context_variable_set_to_its_default_is_the_same_as_unset(model):
    result = check(model("""
        import asyncio
        from contextvars import ContextVar
        user = ContextVar("user", default="clean")
        seen = None

        async def go():
            global seen
            await asyncio.sleep(0)
            seen = user.get()

        def login(name: bool):
            user.set(name)
        """), workers=1, max_tasks=1)
    assert result.ok, str(result)


def test_steps_that_come_out_differently_name_what_differs(model):
    source = """
        import asyncio, json
        from contextvars import ContextVar
        json.tally = [0]
        user = ContextVar("user", default=0)
        count = 0

        async def go():
            json.tally[0] += 1
            {change}
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        """
    for change, said in (("user.set(json.tally[0])", "its ContextVars: user"), ("globals().update(count=json.tally[0])", "count = ")):
        with pytest.raises(PyvError, match="different state") as caught:
            check(model(source.format(change=change)), workers=1, max_tasks=1)
        assert said in str(caught.value)


def test_a_deadlock_names_the_line_where_each_task_waits(model):
    path = model(
        """
        import asyncio
        from pyv import assume
        first, second = asyncio.Lock(), asyncio.Lock()
        @assume.max_calls(1)
        async def one():
            async with first:
                await asyncio.sleep(0)
                async with second:
                    pass
        async def _take(lock):
            await lock.acquire()
        @assume.max_calls(1)
        async def two():
            async with second:
                await asyncio.sleep(0)
                await _take(first)
                first.release()
        """
    )
    result = check(path)
    assert result.violation.kind == "deadlock"
    found = {line.partition(":")[2].partition(" ")[2] for line in result.violation.where[:2] for line in [line.partition(": ")[2]]}
    assert found == {"in one: async with second:", "in _take: await lock.acquire()"}
    assert check(path, replay=result.schedule).violation.where == result.violation.where


def test_a_failed_assert_in_a_task_shows_what_it_compared(model):
    result = check(
        model(
            """
            import asyncio
            n = 0
            async def go():
                global n
                seen = n
                await asyncio.sleep(0)
                assert n == seen
                n += 1
            """
        )
    )
    assert result.violation.where[0].endswith("in go: assert n == seen")
    assert result.violation.where[1] == "where n = 1, seen = 0"


@pytest.mark.parametrize("other", ["asyncio.Future()", "asyncio.gather(asyncio.Future())", "Mine()"])
def test_a_set_of_tasks_and_futures_goes_in_one_order(model, other):
    # `asyncio.wait` makes a set of what it is given, which went by where a future is in memory.
    before = asyncio.Future
    result = check(
        model(
            f"""
            import asyncio
            from pyv import assume
            class Mine(asyncio.Future):
                pass
            @assume.max_calls(1)
            async def read_one():
                queue, stop = asyncio.Queue(), {other}
                assert isinstance(stop, asyncio.Future) and issubclass(asyncio.Task, asyncio.Future)
                async def read():
                    getter = asyncio.create_task(queue.get())
                    assert isinstance(getter, asyncio.Future) and not isinstance(getter, Mine)
                    await asyncio.wait([getter, stop], return_when=asyncio.FIRST_COMPLETED)
                    return getter.result()
                task = asyncio.create_task(read())
                await asyncio.sleep(0)
                queue.put_nowait(1)
                assert await task == 1
            """
        ),
        deadlock=False,
    )
    assert result.ok
    assert asyncio.Future is before  # put back
