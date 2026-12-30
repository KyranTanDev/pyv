import asyncio
import collections
import concurrent.futures
import copy
import gc
import io
import queue
import signal
import sys
import textwrap
import threading
import time
import types
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from pyv import check, load_model
from pyv.errors import PyvIncompleteError, PyvPythonError, PyvUnsupportedError
from pyv.memory.state import is_project_file
from pyv.running.threads import Execution, Over, ThreadDeadlock, cover, describe, executions, install, replay
import pyv.running.threads as pyv_threads

install()


def run_all(call, box, **options):
    """Every execution of a call, with the state each one left."""
    first = dict(box)

    def reset():
        box.clear()
        box.update(first)

    found = []
    for execution in executions(call, reset, **options):
        found.append((execution, dict(box)))
    return found


def in_threads(*works):
    def call(number):
        threads = [threading.Thread(target=work) for work in works]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    return call


def test_this_file_counts_as_the_users_own():
    assert is_project_file(__file__)


def test_a_lost_update_is_found():
    box = {"count": 0}

    def add():
        seen = box["count"]
        box["count"] = seen + 1

    found = run_all(in_threads(add, add), box)
    assert {state["count"] for _, state in found} == {1, 2}
    assert found[0][1]["count"] == 2  # the first schedule never interrupts a thread
    assert all(execution.error is None and execution.threads == 2 for execution, _ in found)


def test_a_lock_keeps_the_update_whole():
    box = {"count": 0}
    lock = threading.Lock()

    def add():
        with lock:
            seen = box["count"]
            box["count"] = seen + 1

    found = run_all(in_threads(add, add), box)
    assert len(found) > 1
    assert {state["count"] for _, state in found} == {2}


def test_the_calling_thread_is_interleaved_too():
    box = {"count": 0}

    def add():
        seen = box["count"]
        box["count"] = seen + 1

    def call(number):
        thread = threading.Thread(target=add)
        thread.start()
        seen = box["count"]
        box["count"] = seen + 1
        thread.join()

    assert {state["count"] for _, state in run_all(call, box)} == {1, 2}


def test_a_thread_left_running_is_part_of_the_step():
    box = {"count": 0}

    def add():
        box["count"] += 1

    def call(number):
        threading.Thread(target=add).start()

    assert {state["count"] for _, state in run_all(call, box)} == {1}
    assert threading.active_count() == BASELINE


def test_a_call_that_starts_no_thread_runs_once():
    box = {"count": 0}
    numbers = []

    def call(number):
        numbers.append(number)
        box["count"] += 1

    found = run_all(call, box)
    assert [(execution, state) for execution, state in found] == [(Execution((), None, 0), {"count": 1})]
    assert numbers == [0]


def test_what_the_call_raises_is_its_error():
    def call(number):
        raise ValueError("no")

    (execution,) = executions(call, lambda: None)
    assert isinstance(execution.error, ValueError) and execution.threads == 0


BASELINE = threading.active_count()


def test_locks_taken_in_two_orders_deadlock():
    first, second = threading.Lock(), threading.Lock()
    box = {"done": 0}

    def one():
        with first:
            with second:
                box["done"] += 1

    def other():
        with second:
            with first:
                box["done"] += 1

    found = run_all(in_threads(one, other), box)
    stuck = [execution for execution, _ in found if isinstance(execution.error, ThreadDeadlock)]
    assert stuck and "waits for a lock" in str(stuck[0].error)
    assert any(execution.error is None and state["done"] == 2 for execution, state in found)
    assert threading.active_count() == BASELINE
    # What a thrown-away execution held is free again.
    assert not first.locked() and not second.locked()


def test_a_schedule_run_again_does_the_same():
    box = {"count": 0, "order": ""}

    def add(name):
        def work():
            seen = box["count"]
            box["order"] += name
            box["count"] = seen + 1

        return work

    call = in_threads(add("a"), add("b"), add("c"))
    found = run_all(call, box, budget=50)
    assert len({execution.schedule for execution, _ in found}) == len(found)
    for execution, state in found:
        box.update(count=0, order="")
        again = replay(call, execution.schedule)
        assert again.schedule == execution.schedule and dict(box) == state


def test_a_schedule_that_cannot_be_followed_is_an_error():
    box = {"count": 0}

    def add():
        box["count"] += 1

    with pytest.raises(PyvPythonError, match="ran differently"):
        replay(in_threads(add, add), (7,))
    assert threading.active_count() == BASELINE
    with pytest.raises(PyvPythonError, match="ended before its schedule"):
        replay(lambda number: None, (0, 1))


def test_an_exception_in_a_thread_is_the_error(capsys):
    box = {"count": 0}

    def breaks():
        raise KeyError("missing")

    def add():
        box["count"] += 1

    found = run_all(in_threads(breaks, add), box)
    assert all(isinstance(execution.error, KeyError) for execution, _ in found)
    assert {state["count"] for _, state in found} == {1}  # the other thread still ends
    assert capsys.readouterr().err == ""


def test_an_event_a_condition_and_a_queue_hand_over():
    box = {"got": None, "seen": None, "ready": False}

    def call(number):
        event, condition, items = threading.Event(), threading.Condition(), queue.Queue()

        def give():
            items.put(5)
            event.set()
            with condition:
                box["ready"] = True
                condition.notify_all()

        def take():
            event.wait()
            box["got"] = items.get()
            with condition:
                while not box["ready"]:
                    condition.wait()
                box["seen"] = True

        threads = [threading.Thread(target=take), threading.Thread(target=give)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    found = run_all(call, box)
    assert len(found) > 1
    assert all(execution.error is None for execution, _ in found)
    assert {(state["got"], state["seen"]) for _, state in found} == {(5, True)}


def test_a_semaphore_and_a_reentrant_lock():
    box = {"inside": 0, "most": 0}

    def call(number):
        gate, lock = threading.Semaphore(1), threading.RLock()

        def work():
            with gate:
                with lock:
                    with lock:
                        box["inside"] += 1
                        box["most"] = max(box["most"], box["inside"])
                        box["inside"] -= 1

        in_threads(work, work, work)(number)

    found = run_all(call, box, preemptions=1)
    assert all(execution.error is None for execution, _ in found)
    assert {state["most"] for _, state in found} == {1}


def test_a_wait_with_a_time_limit_ends_when_nothing_else_can():
    box = {"got": None}

    def call(number):
        event = threading.Event()

        def work():
            box["got"] = event.wait(timeout=30)

        in_threads(work)(number)

    began = time.monotonic()
    found = run_all(call, box)
    assert {state["got"] for _, state in found} == {False}
    assert time.monotonic() - began < 5


def test_threads_that_poll_with_sleep_take_turns():
    box = {"ready": False, "seen": False}

    def waits():
        while not box["ready"]:
            time.sleep(0.5)
        box["seen"] = True

    def sets():
        box["ready"] = True

    began = time.monotonic()
    found = run_all(in_threads(waits, sets), box, preemptions=1)
    assert all(state["seen"] for _, state in found)
    assert time.monotonic() - began < 5  # the sleep is a place to switch, not a wait


def test_a_thread_that_spins_stops_the_run():
    box = {"ready": False}

    def spins():
        while not box["ready"]:
            pass

    def sets():
        box["ready"] = True

    with pytest.raises(PyvIncompleteError, match="still running"):
        run_all(in_threads(spins, sets), box)
    assert threading.active_count() == BASELINE


def test_the_bound_on_preemptions_and_the_limit():
    box = {"count": 0}

    def add():
        seen = box["count"]
        box["count"] = seen + 1

    call = in_threads(add, add)
    none, two = run_all(call, box, preemptions=0), run_all(call, box, preemptions=2)
    assert 1 <= len(none) < len(two)
    assert {state["count"] for _, state in none} == {2}
    with pytest.raises(PyvIncompleteError, match="ways of interleaving"):
        run_all(call, box, limit=3)
    assert threading.active_count() == BASELINE


def test_a_pool_made_before_pyv_was_looking_is_refused():
    # ThreadPoolExecutor was imported at the top of this file, before install(): it is Python's.
    def call(number):
        with ThreadPoolExecutor(max_workers=2) as pool:
            pool.submit(int)

    (execution,) = executions(call, lambda: None)
    assert isinstance(execution.error, PyvUnsupportedError)
    assert threading.active_count() == BASELINE


# Switches inside a line


def test_a_read_and_a_write_on_one_line_are_two_steps():
    box = {"count": 0}

    def add():
        box["count"] += 1

    found = run_all(in_threads(add, add), box)
    assert {state["count"] for _, state in found} == {1, 2}
    assert cover()[:2] == (None, False)  # every order was run


def test_a_check_and_the_act_on_it_on_one_line_are_two_steps():
    box = {"made": 0}
    made = {}

    def work():
        if "k" not in made: made["k"] = 1; box["made"] += 1

    def call(number):
        made.clear()
        in_threads(work, work)(number)

    assert {state["made"] for _, state in run_all(call, box)} == {1, 2}


def test_a_thread_can_be_switched_between_the_arguments_of_a_call_and_the_call():
    box = {"size": 0}
    items = []

    def work():
        items.extend([1] if len(items) == 0 else [])
        box["size"] = len(items)

    def call(number):
        items.clear()
        in_threads(work, work)(number)

    assert {state["size"] for _, state in run_all(call, box)} == {1, 2}


def test_attributes_and_variables_of_an_enclosing_function_are_shared_too():
    class Counter:
        def __init__(self):
            self.value = 0

    box = {"object": 0, "variable": 0}

    def call(number):
        counter, total = Counter(), 0

        def work():
            nonlocal total
            counter.value += 1
            total += 1

        in_threads(work, work)(number)
        box["object"], box["variable"] = counter.value, total

    found = run_all(call, box)
    assert {state["object"] for _, state in found} == {1, 2}
    assert {state["variable"] for _, state in found} == {1, 2}


def test_whether_a_thread_is_over_can_be_asked_at_any_moment():
    box = {"seen": None, "set": False}

    def call(number):
        def sets():
            box["set"] = True

        setter = threading.Thread(target=sets)

        def asks():
            if box["set"]:
                box["seen"] = setter.is_alive()

        asker = threading.Thread(target=asks)
        setter.start()
        asker.start()
        setter.join()
        asker.join()

    # The asker can run after the last line of the setter and before the setter is over.
    assert {state["seen"] for _, state in run_all(call, box)} == {None, True, False}


# Every order, and when there are too many


def three_switches(box):
    def reads():
        if box["x"] == 1:
            if box["x"] == 2:
                if box["x"] == 3:
                    box["bad"] = True

    def writes():
        box["x"] = 1
        box["x"] = 2
        box["x"] = 3

    return in_threads(reads, writes)


def test_a_race_that_takes_four_switches_is_found_when_every_order_is_run():
    box = {"x": 0, "bad": False}
    found = run_all(three_switches(box), box)
    assert {state["bad"] for _, state in found} == {False, True}
    assert cover()[:2] == (None, False)
    assert len(found) < 20  # and not the hundreds of ways the lines can be shuffled


def test_a_bound_on_switches_misses_what_takes_more():
    def found(switches):
        box = {"x": 0, "bad": False}
        return {state["bad"] for _, state in run_all(three_switches(box), box, preemptions=switches)}

    assert found(2) == {False}
    assert cover()[:2] == (2, False)
    assert found(4) == {False, True}
    assert found(6) == {False, True}


def test_threads_under_one_lock_run_once_for_each_order_of_taking_it():
    box = {"count": 0, "order": ""}
    lock = threading.Lock()

    def add(name):
        def work():
            with lock:
                seen = box["count"]
                box["order"] += name
                box["count"] = seen + 1

        return work

    found = run_all(in_threads(add("a"), add("b"), add("c")), box)
    assert len(found) == 6
    assert {state["order"] for _, state in found} == {"abc", "acb", "bac", "bca", "cab", "cba"}
    assert {state["count"] for _, state in found} == {3}


def test_threads_that_share_nothing_run_once():
    box = {"total": 0}

    def call(number):
        sums = [0, 0]

        def work(at):
            mine = []
            for item in range(5):
                mine.append(item * 2)
            sums[at] = sum(mine)

        threads = [threading.Thread(target=work, args=(at,)) for at in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        box["total"] = sum(sums)

    found = run_all(call, box)
    assert {state["total"] for _, state in found} == {40}
    # The two writes to `sums` are to one list, which is all pyv can tell: two orders.
    assert len(found) <= 2


def test_too_many_orders_are_run_under_a_bound_and_the_run_says_so():
    box = {"count": 0}

    def add():
        for _ in range(3):
            box["count"] += 1

    found = run_all(in_threads(add, add), box, budget=20)
    assert cover()[:2] == (2, False)
    assert {state["count"] for _, state in found} >= {3, 4, 5, 6}
    assert len({execution.schedule for execution, _ in found}) == len(found)
    run_all(in_threads(add, add), box, budget=100_000)
    assert cover()[:2] == (None, False)


def test_leaving_out_switches_that_cannot_matter_loses_no_result():
    box = {"count": 1}
    lock = threading.Lock()

    def adds():
        box["count"] += 1

    def doubles():
        with lock:
            box["count"] *= 2

    def call(number):
        threading.Thread(target=adds).start()
        threading.Thread(target=doubles).start()

    def states(**options):
        box["count"] = 1
        return {state["count"] for _, state in run_all(call, box, **options)}

    # `brute` tries a switch before every operation, whether or not it can matter.
    everything = states(preemptions=99, brute=True, limit=100_000)
    assert everything == {2, 3, 4}
    assert states() == everything
    for bound in (0, 1, 2):
        assert states(preemptions=bound) == states(preemptions=bound, brute=True, limit=100_000)


def test_a_call_that_starts_no_thread_covers_nothing():
    list(executions(lambda number: None, lambda: None))
    assert cover() is None


# A pool of threads


def pool_class():
    return concurrent.futures.ThreadPoolExecutor  # pyv's own, since install()


def test_the_workers_of_a_pool_are_interleaved():
    box = {"count": 0}

    def add():
        seen = box["count"]
        box["count"] = seen + 1

    def call(number):
        with pool_class()(2) as pool:
            pool.submit(add)
            pool.submit(add)

    assert {state["count"] for _, state in run_all(call, box)} == {1, 2}
    assert threading.active_count() == BASELINE


def test_a_pool_with_one_worker_runs_one_job_at_a_time():
    box = {"count": 0}

    def add():
        seen = box["count"]
        box["count"] = seen + 1

    def call(number):
        with pool_class()(max_workers=1) as pool:
            for _ in range(3):
                pool.submit(add)

    assert {state["count"] for _, state in run_all(call, box)} == {3}


def pooled(work):
    """Every way a call can go that makes a pool of two threads and has `work` use it."""
    box = {}

    def call(number):
        pool = pool_class()(max_workers=2)
        work(pool, box)
        pool.shutdown()

    found = run_all(call, box)
    assert all(execution.error is None for execution, _ in found)
    assert cover() is not None and threading.active_count() == BASELINE
    return [state for _, state in found]


def test_a_pool_gives_results_and_exceptions():
    def breaks():
        raise KeyError("missing")

    def work(pool, box):
        first, second = pool.submit(pow, 2, 5), pool.submit(breaks)
        box["result"] = first.result()
        box["raised"] = type(second.exception()).__name__

    assert all(state == {"result": 32, "raised": "KeyError"} for state in pooled(work))


def test_a_pool_maps_with_more_work_than_threads():
    def work(pool, box):
        box["mapped"] = list(pool.map(abs, [-1, -2, -3]))

    assert all(state == {"mapped": [1, 2, 3]} for state in pooled(work))


def test_work_waits_for_a_free_thread_of_its_pool():
    def work(pool, box):
        box["most"] = box["now"] = 0
        lock = threading.Lock()

        def job():
            with lock:
                box["now"] += 1
                box["most"] = max(box["most"], box["now"])
            with lock:
                box["now"] -= 1

        for _ in range(3):
            pool.submit(job)

    # Three pieces of work and two threads: never three at once, and two in some orders.
    assert {state["most"] for state in pooled(work)} == {1, 2}


def test_a_future_calls_back_and_can_be_waited_for():
    def work(pool, box):
        def note(future):
            box["called"] = future.result()

        pool.submit(abs, -3).add_done_callback(note)

    # The pool is shut down before the state is read, so the call back has been made.
    assert all(state == {"called": 3} for state in pooled(work))

    def work(pool, box):
        futures = [pool.submit(abs, -item) for item in (4, 5)]
        done, pending = concurrent.futures.wait(futures)
        box["done"] = (len(done), len(pending))

    assert all(state == {"done": (2, 0)} for state in pooled(work))


def test_futures_come_as_they_are_completed_in_either_order():
    def work(pool, box):
        futures = [pool.submit(abs, -item) for item in (4, 5)]
        box["completed"] = [future.result() for future in concurrent.futures.as_completed(futures)]

    assert {tuple(state["completed"]) for state in pooled(work)} == {(4, 5), (5, 4)}


def test_a_pool_that_is_shut_down_takes_no_more_work():
    def call(number):
        pool = pool_class()(max_workers=2)
        pool.submit(abs, 1)
        pool.shutdown()
        pool.submit(abs, 1)

    found = list(executions(call, lambda: None))
    assert found and all(isinstance(execution.error, RuntimeError) for execution in found)


def test_a_pool_works_as_pythons_does_outside_a_run():
    with pool_class()(max_workers=2) as pool:
        assert pool.submit(sum, [1, 2]).result() == 3
        assert list(pool.map(abs, [-1, -2])) == [1, 2]
    assert threading.active_count() == BASELINE


# A thread object the program keeps


def test_the_object_of_a_thread_that_is_over_is_a_plain_record():
    class Worker(threading.Thread):
        def run(self):
            self.answer = 42

        def doubled(self):
            return self.answer * 2

    kept = []
    box = {"count": 0}

    def add():
        box["count"] += 1

    def call(number):
        kept[:] = [threading.Thread(target=add), Worker()]
        for thread in kept:
            thread.start()

    (found,) = run_all(call, box)
    assert found[0].detached and cover()[:2] == (None, True)
    plain, worker = kept
    assert isinstance(plain, Over) and not isinstance(plain, threading.Thread)
    assert not plain.is_alive() and plain.join() is None and plain.name == "Thread (add)"
    assert worker.answer == 42 and worker.doubled() == 84 and type(worker).__name__ == "Worker"
    with pytest.raises(RuntimeError, match="only be started once"):
        plain.start()
    again = copy.deepcopy(kept)
    assert vars(again[0]) == vars(plain) and vars(again[1]) == {"answer": 42, "_name": "Thread", "_daemonic": False}


# Through check()


@pytest.fixture
def model(tmp_path):
    counter = iter(range(1000))

    def write(source: str):
        path = tmp_path / f"threaded_{next(counter)}.py"
        path.write_text("from pyv import assume, invariant\n" + textwrap.dedent(source))
        return path

    return write


ONE_LINE = """
    import threading
    {extra}
    count = 0
    def run():
        global count
        count = 0
        def work():
            global count
            {enter}
            count += 1
            {leave}
        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    @invariant
    def both():
        return count in (0, 2)
    """


def test_check_finds_a_race_inside_one_line(model):
    result = check(model(ONE_LINE.format(extra="", enter="", leave="")))
    assert result.violation.name == "both"
    assert result.violation.trace[-1].label == "run() [threads 0 1 2 1 0]"
    assert result.violation.trace[-1].state == {"count": 1}


def test_check_says_that_every_order_was_run(model):
    source = ONE_LINE.format(extra="lock = threading.Lock()", enter="lock.acquire()", leave="lock.release()")
    result = check(model(source))
    assert result.ok
    assert any("every order" in note and "switch" not in note for note in result.notes)
    bounded = check(model(source), max_switches=1)
    assert bounded.ok
    assert any("up to 1 switch away" in note for note in bounded.notes)
    assert check(model(source), workers=2).ok


def test_check_says_when_a_step_had_too_many_orders(model, monkeypatch):
    monkeypatch.setattr(pyv_threads, "BUDGET", 50)
    source = """
        import threading
        count = 0
        done = False
        def run():
            global done
            if done:
                return
            def work():
                global count
                for _ in range(4):
                    count += 1
            threads = [threading.Thread(target=work) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            done = True
        """
    result = check(model(source))
    assert any("too many orders" in note and "up to 2 switches" in note for note in result.notes)


def test_check_runs_a_pool_the_model_makes(model):
    source = """
        from concurrent.futures import ThreadPoolExecutor
        count = 0
        def run():
            global count
            count = 0
            def work():
                global count
                seen = count
                count = seen + 1
            with ThreadPoolExecutor(2) as pool:
                pool.submit(work)
                pool.submit(work)
        @invariant
        def both():
            return count in (0, 2)
        """
    result = check(model(source))
    assert result.violation.name == "both" and result.violation.trace[-1].state == {"count": 1}


def test_check_keeps_a_thread_a_step_left_running_as_a_record(model):
    source = """
        import threading
        count = 0
        started = []
        def start():
            def work():
                global count
                seen = count
                count = seen + 1
            if len(started) < 2:
                thread = threading.Thread(target=work)
                started.append(thread)
                thread.start()
        @invariant
        def counted():
            return count == len(started)
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 3
    assert any("never run at the same time" in note for note in result.notes)


def test_describe_names_the_turns():
    assert describe(()) == ""
    assert describe((0, 0, 1, 1, 2, 1)) == "threads 0 1 2 1"


def test_python_is_as_it_was_outside_a_run():
    lock, reentrant, done = threading.Lock(), threading.RLock(), threading.Event()
    box = []

    def work():
        with lock, reentrant, reentrant:
            box.append(threading.current_thread().is_alive())
        done.set()

    thread = threading.Thread(target=work)
    with lock:
        thread.start()
        assert not lock.acquire(timeout=0.01)
        assert thread.is_alive()
    assert done.wait(5)
    thread.join()
    assert box == [True] and not thread.is_alive() and not lock.locked()
    began = time.monotonic()
    time.sleep(0.02)
    assert time.monotonic() - began >= 0.015
    asyncio.run(asyncio.sleep(0))
    assert asyncio.run(asyncio.to_thread(sum, [1, 2])) == 3
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert pool.submit(sum, [1, 2]).result() == 3


# Code that is not the user's, timeouts, and locks that are not pyv's


STEP = """
    import collections, functools, queue, threading, _thread
    {state}
    @assume.max_calls(1)
    def run():
        {setup}
        def one():
            global {names}
            {one}
        def other():
            global {names}
            {other}
        threads = [threading.Thread(target=one), threading.Thread(target=other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    @invariant
    def rule():
        return {rule}
    """


def step(model, state, rule, one, other=None, setup="pass", names="calls", **options):
    lines = lambda text: text.replace("\n", "\n            ")
    source = STEP.format(state=state, rule=rule, setup=setup.replace("\n", "\n        "), names=names, one=lines(one), other=lines(other or one))
    return check(model(source), **options)


def test_a_function_a_dict_calls_for_what_is_missing_can_run_twice(model):
    setup = "def make():\n    global calls\n    calls += 1\n    return 0\ntable = collections.defaultdict(make)"
    result = step(model, "calls = 0", "calls <= 1", "table[1]", setup=setup)
    assert result.violation.name == "rule" and result.violation.trace[-1].state == {"calls": 2}


def test_a_function_behind_a_cache_can_run_twice(model):
    setup = "@functools.lru_cache(maxsize=None)\ndef load(key):\n    global calls\n    calls += 1\n    return key"
    result = step(model, "calls = 0", "calls <= 1", "load(1)", setup=setup)
    assert result.violation.trace[-1].state == {"calls": 2}


def test_a_cached_property_can_be_worked_out_twice(model):
    state = """calls = 0
    class _Config:
        @functools.cached_property
        def value(self):
            global calls
            calls += 1
            return 42"""
    result = step(model, state, "calls <= 1", "config.value", setup="config = _Config()")
    assert result.violation.trace[-1].state == {"calls": 2}


def test_a_result_says_that_a_library_was_run_in_one_piece(model):
    one = "with lock:\n    calls += len(json.dumps([1]))"
    result = step(model, "calls = 0", "calls in (0, 6)", one, setup="import json\nlock = threading.Lock()")
    assert result.ok and any("was run in one piece" in line for line in result.assumed)
    plain = step(model, "calls = 0", "calls in (0, 2)", "with lock:\n    calls += 1", setup="lock = threading.Lock()")
    assert plain.ok and plain.assumed == ["run is called at most 1 time"]


def test_a_wait_can_run_out_of_time_before_what_it_waits_for(model):
    one = "if not event.wait(timeout=1):\n    gave_up = True"
    other = "event.set()\nif gave_up:\n    late = True"
    result = step(model, "gave_up = late = False", "not late", one, other, setup="event = threading.Event()", names="gave_up, late")
    assert result.violation.trace[-1].state == {"gave_up": True, "late": True}


def test_a_queue_can_be_given_up_on_before_something_is_put(model):
    one = "try:\n    jobs.get(timeout=1)\nexcept queue.Empty:\n    gave_up = True"
    result = step(model, "gave_up = False; left = 0", "not gave_up or left == 0", one, "jobs.put(1)\nleft = jobs.qsize()", setup="jobs = queue.Queue()", names="gave_up, left")
    assert result.violation.trace[-1].state == {"gave_up": True, "left": 1}


def test_a_timer_can_go_off_in_the_middle_of_another_thread(model):
    source = """
        import threading
        count = 0
        @assume.max_calls(1)
        def run():
            def add():
                global count
                seen = count
                count = seen + 1
            timer = threading.Timer(0.01, add)
            worker = threading.Thread(target=add)
            timer.start()
            worker.start()
            worker.join()
            timer.join()
        @invariant
        def both():
            return count in (0, 2)
        """
    assert check(model(source)).violation.trace[-1].state == {"count": 1}


def test_a_wait_that_nothing_ends_still_runs_out(model):
    one = "if not event.wait(timeout=1):\n    gave_up = True"
    result = step(model, "gave_up = False", "True", one, "pass", setup="event = threading.Event()", names="gave_up")
    assert result.ok and result.distinct_states == 2


def test_a_queue_written_in_c_and_a_lock_made_the_low_way_are_followed(model):
    one = "with lock:\n    seen = calls\n    calls = seen + 1\njobs.put(1)"
    setup = "lock = _thread.allocate_lock()\njobs = queue.SimpleQueue()"
    result = step(model, "calls = 0", "calls in (0, 2)", one, setup=setup)
    assert result.ok
    result = step(model, "calls = 0", "calls in (0, 2)", "jobs.get()\nseen = calls\ncalls = seen + 1", "jobs.put(1)\njobs.put(1)\nseen = calls\ncalls = seen + 1", setup=setup)
    assert result.violation.trace[-1].state == {"calls": 1}


def test_a_lock_made_before_pyv_was_looking_is_refused(model):
    import _thread

    real = pyv_threads._real_lock()
    assert type(real) is type(pyv_threads._real_lock()) and type(real).__module__ == _thread.__name__
    import builtins

    builtins._pyv_test_lock = real
    try:
        with pytest.raises(PyvUnsupportedError, match="made before pyv was looking"):
            step(model, "calls = 0", "True", "import builtins\nwith builtins._pyv_test_lock:\n    calls += 1")
    finally:
        del builtins._pyv_test_lock


def test_cleanup_around_starting_a_thread_gets_in_nobodys_way(model):
    source = """
        import threading
        done = 0
        @assume.max_calls(1)
        def run():
            def work():
                global done
                done += 1
            first, second = threading.Thread(target=work), threading.Thread(target=work)
            try:
                first.start()
            finally:
                first.join()
            try:
                second.start()
            except BaseException:
                pass
            second.join()
        @invariant
        def fine():
            return done in (0, 2)
        """
    result = check(model(source))
    assert result.ok and result.distinct_states == 2


def test_a_violation_seen_before_there_were_too_many_orders_is_reported(model, monkeypatch):
    source = """
        import threading
        count = 0
        @assume.max_calls(1)
        def run():
            def add():
                global count
                for _ in range(3):
                    seen = count
                    count = seen + 1
            threads = [threading.Thread(target=add) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        @invariant
        def {name}():
            return {rule}
        """
    limited = pyv_threads.executions

    def few(*arguments, **options):
        return limited(*arguments, **{**options, "limit": 200})

    monkeypatch.setattr(pyv_threads, "executions", few)
    result = check(model(source.format(name="all_counted", rule="count in (0, 9)")), max_switches=2)
    assert result.violation.name == "all_counted"
    with pytest.raises(PyvIncompleteError, match="ways of interleaving"):
        check(model(source.format(name="fine", rule="True")), max_switches=2)


def test_threads_that_wait_for_each_other_are_a_deadlock(model):
    source = """
        import threading
        first, second = threading.Lock(), threading.Lock()
        x = 0
        @assume.max_calls(1)
        def run():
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
        """
    violation = check(model(source)).violation
    assert violation.kind == "deadlock" and "waits for a lock" in violation.message


def test_three_and_four_threads_on_one_lock_are_run_in_every_order(model):
    source = """
        import threading
        count = 0
        lock = threading.Lock()
        @assume.max_calls(1)
        def run():
            def add():
                global count
                with lock:
                    seen = count
                    count = seen + 1
            threads = [threading.Thread(target=add) for _ in range({many})]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        @invariant
        def all_counted():
            return count in (0, {many})
        """
    for many in (3, 4):
        result = check(model(source.format(many=many)))
        assert result.ok and result.assumed == ["run is called at most 1 time"]


# The search that leaves out orders, against one that leaves out none


class _Meter:
    """A class of the user's own whose special methods read what another thread sets."""

    def __init__(self):
        self.level = 0

    @property
    def shown(self):
        return self.level

    def __len__(self):
        return self.level

    def __iter__(self):
        yield self.level
        yield self.level


class _Box:
    """One whose loops go straight through a list it keeps, which can be another list later."""

    colour = "none"

    def __init__(self, fields=None):
        if fields is not None:
            self.__dict__ = fields
        self.items = [1, 2]

    def __iter__(self):
        return iter(self.items)

    @property
    def shown(self):
        return self.items


class _Bare:
    __slots__ = ("level",)

    def __init__(self):
        self.level = 0


class _Turned:
    """An iterator that gives another one when it is asked for one again, as Python 3.13 does."""

    def __init__(self, box):
        self.box, self.at, self.is_asked = box, 0, False

    def __iter__(self):
        if self.is_asked:
            return iter(self.box.items)
        self.is_asked = True
        return self

    def __next__(self):
        self.at += 1
        if self.at > 2:
            raise StopIteration
        return self.box.items[self.at - 1]


def _taken(box):
    """Gives a number, after putting a new list in place of the one the box had."""
    box.items = [7]
    return 3


def _things():
    letters = {"a": 1, "b": 2}
    _Box.colour = "none"
    return {
        "x": 0, "got": None, "items": [1, 2], "letters": letters, "line": collections.deque([1, 2]),
        "data": bytearray(b"ab"), "chain": collections.ChainMap(letters), "proxy": types.MappingProxyType(letters),
        "lock": threading.Lock(), "again": threading.RLock(), "ready": threading.Condition(), "seats": threading.Semaphore(1),
        "event": threading.Event(), "jobs": queue.Queue(1), "meter": _Meter(), "request": urllib.request.Request("http://a/x"),
        "box": (box := _Box()), "twin": _Box(vars(box)), "Box": _Box, "bare": _Bare(), "taken": _taken, "Turned": _Turned,
        "shared": iter([1, 2, 3]), "text": io.StringIO(), "barrier": threading.Barrier(1), "missing": collections.defaultdict(list),
    }  # fmt: skip


# What two threads run, with the things above as its variables. One of them leaves in `got` what it saw.
PATTERNS = {
    "a try on a lock": ("with lock: pass", "got = lock.acquire(blocking=False)\nif got: lock.release()"),
    "two tries on a lock": ("with lock: pass", "got = [lock.acquire(False) and not lock.release() for _ in range(2)]"),
    "a lock with a time limit": ("with lock: pass", "got = lock.acquire(timeout=0.1)\nif got: lock.release()"),
    "whether a lock is held": ("with lock: pass", "got = lock.locked()"),
    "a try on a reentrant lock": ("with again: pass", "got = again.acquire(blocking=False)\nif got: again.release()"),
    "a try on a condition": ("with ready: pass", "got = ready.acquire(blocking=False)\nif got: ready.release()"),
    "a try on a semaphore": ("with seats: pass", "got = seats.acquire(blocking=False)\nif got: seats.release()"),
    "a semaphore with a time limit": ("with seats: pass", "got = seats.acquire(timeout=0.1)\nif got: seats.release()"),
    "an event with a time limit": ("event.set()", "got = event.wait(0.1)"),
    "whether an event is set": ("event.set()\nevent.clear()", "got = event.is_set()"),
    "a queue asked without waiting": ("jobs.put(1)\njobs.get()", "got = (jobs.empty(), jobs.full())"),
    "a full queue with a time limit": ("jobs.put(1)\njobs.get()", "try: jobs.put(2, timeout=0.1)\nexcept queue.Full: got = 'full'\nelse: jobs.get()"),
    "a condition waited for with a time limit": ("with ready: x = 1; ready.notify()", "with ready: got = (ready.wait(0.1), x)"),
    "a sleep before a read": ("x = 1", "time.sleep(0.01)\ngot = x"),
    "a sleep between two reads": ("x = 1\nx = 2", "one = x\ntime.sleep(0.01)\ngot = (one, x)"),
    "a sleep between two writes": ("x = 1\ntime.sleep(0.01)\nx = 2", "one = x\ngot = (one, x)"),
    "an iterator of a list": ("items[0] = 5\nitems[1] = 6", "over = iter(items)\none = next(over)\ngot = (one, next(over))"),
    "a loop over an iterator": ("items[0] = 5\nitems[1] = 6", "over = reversed(items)\ngot = [item for item in over]"),
    "an iterator of a deque": ("line[0] = 5\nline[1] = 6", "over = iter(line)\none = next(over)\ngot = (one, next(over))"),
    "an iterator two threads share": ("x = next(shared, None)", "got = [*shared]"),
    "a map kept in a variable": ("items[0] = 5\nitems[1] = 6", "over = map(str, items)\none = next(over)\ngot = (one, next(over))"),
    "a zip kept in a variable": ("items[0] = 5\nitems[1] = 6", "over = zip(items, items)\none = next(over)\ngot = (one, next(over))"),
    "a view of a dict": ("letters['a'] = 5\nletters['b'] = 6", "view = letters.values()\ngot = [item for item in view]"),
    "a dict shown read-only": ("letters['a'] = 5\nletters['b'] = 6", "got = (proxy['a'], proxy['b'])"),
    "a dict seen through another": ("letters['a'] = 5\nletters['b'] = 6", "got = (chain['a'], chain['b'])"),
    "bytes seen through a memoryview": ("data[0] = 5\ndata[1] = 6", "view = memoryview(data)\ngot = (view[0], view[1])\nview.release()"),
    "bytes changed through a memoryview": ("view = memoryview(data)\nview[0] = 5\nview[1] = 6\nview.release()", "got = (data[0], data[1])"),
    "a library's property": ("request.full_url = 'http://b/y'", "got = (request.host, request.selector)"),
    "a property of a barrier": ("barrier.abort()", "got = (barrier.broken, barrier.broken)"),
    "whether a text is closed": ("text.close()", "got = (text.closed, text.closed)"),
    "a dict that makes what is missing": ("missing['a'].append(1)", "got = (len(missing), len(missing['a']))"),
    "a property of the user's": ("meter.level = 1\nmeter.level = 2", "got = (meter.shown, meter.shown)"),
    "special methods of the user's": ("meter.level = 1\nmeter.level = 2", "got = (len(meter), list(meter))"),
    "a future with a time limit": ("x = 1", "with ThreadPool(1) as pool:\n    job = pool.submit(lambda: x)\n    try: got = job.result(timeout=0.1)\n    except TimeoutError: got = 'late'"),
    "a text read by line": ("x = text.write('c\\n')", "text.seek(0)\ngot = [*text]"),
    "a list replaced while something is worked out to add to it": (
        "box.items.append(len(items))", "old = box.items\nbox.items = []\nitems = old\ngot = len(old)",
    ),
    "a list replaced by what is worked out to add to it": ("box.items = items\nbox.items.append(taken(box))", "got = (len(items), len(items))"),
    "two objects made to share their fields": ("twin.items = 5\ntwin.items = 6", "got = (box.items, box.items)"),
    "the fields of an object, as a dict": ("fields = box.__dict__\nfields['items'] = 5\nfields['items'] = 6", "got = (box.items, box.items)"),
    "a field that hides the class's": ("box.colour = 'red'\nbox.colour = 'blue'", "got = (box.colour, twin.colour)"),
    "a field of the class, seen on an object": ("Box.colour = 'red'\nBox.colour = 'blue'", "got = (box.colour, twin.colour)"),
    "a slot": ("bare.level = 1\nbare.level = 2", "got = (bare.level, bare.level)"),
    "a loop over an object that gives a list's iterator": ("box.items[0] = 5\nbox.items[1] = 6", "got = [item for item in box]"),
    "a method of a list kept in a variable": ("add = box.items.append\nadd(3)\nadd(4)", "got = (len(box.items), len(box.items))"),
    "a list a property gives": ("box.shown.append(3)\nbox.shown.append(4)", "got = (len(box.shown), len(box.shown))"),
    "a list held by a list that is compared": ("items.append(box.items)\nbox.items.append(3)", "got = (items == [1, 2, [1, 2, 3]], items == [1, 2, [1, 2]])"),
    "methods that map calls": ("list(map(items.append, (3, 4)))", "got = (len(items), len(items))"),
    "a list copied and added to": ("items.append(3)\nitems += [4]", "got = ([*items], sum(items))"),
}


@pytest.mark.parametrize("name", PATTERNS)
def test_every_order_has_every_outcome_that_leaving_nothing_out_has(name):
    same_outcomes(PATTERNS[name], {"time": time, "queue": queue, "ThreadPool": pool_class()}, _things)


def test_an_iterator_that_gives_another_when_it_is_asked_again():
    """Going through it calls the user's code each time, so not every order fits in the limit."""
    texts = ("box.items[0] = 5\nbox.items[1] = 6", "turned = Turned(box)\ngot = [item for item in turned]")
    same_outcomes(texts, {}, _things, is_whole=False)


def same_outcomes(texts, scope, things, is_whole=True):
    for number, text in enumerate(texts):
        source = f"def work_{number}():\n    global got, x, items\n" + textwrap.indent(text, "    ")
        exec(compile(source, __file__, "exec"), scope)  # named so that it counts as the user's own code

    def outcomes(**options):
        found = set()
        for execution in executions(in_threads(scope["work_0"], scope["work_1"]), lambda: scope.update(things()), **options):
            assert execution.error is None, execution.error
            found.add(repr([scope[left] for left in ("got", "x", "items", "missing")]))
        return found

    # A switch is tried at every place there is, whatever is taken to matter there.
    everything = outcomes(preemptions=1, brute="blind", limit=100_000)
    assert len(everything) > 1
    assert outcomes(preemptions=1) >= everything
    assert outcomes() >= everything
    assert cover()[0] is None or not is_whole


# A library: its code is run in one piece from one lock it takes to the next, and what that
# touches is only known once it has run.
LIBRARY = """
import threading, time

class Meter:
    def __init__(self):
        self.level, self.log, self.lock = 0, [], threading.Lock()
    def twice(self):
        with self.lock:
            self.level += 1
        with self.lock:
            self.level += 1
    def rank(self, item):
        with self.lock:
            self.level += 1
        return -item
    def around(self, work):
        self.level += 1
        given = work()
        self.level += 1
        return given
    def order(self, items, key):
        items.sort(key=key)
        self.log.append(len(items))
    def nap(self):
        self.level += 1
        time.sleep(0.01)
        self.level += 1
    def apart(self, work):
        thread = threading.Thread(target=work)
        thread.start()
        self.level += 1
        thread.join()
        self.level += 1
    def give_up(self, event):
        self.log.append(event.wait(0.1))
        self.level += 1
    def read(self):
        return self.level, len(self.log)
    def __getitem__(self, key):
        return self.level + key
"""
IN_A_LIBRARY = {
    "a lock it takes twice": ("meter.twice()", "got = meter.level"),
    "what it reads without its lock": ("meter.twice()", "got = meter.read()"),
    "items it reads": ("meter.twice()", "got = meter[0]"),
    "a function of the user's that it calls": ("x = meter.around(lambda: 5)", "got = (meter.level, x)"),
    "a function of the user's that sees what it did": ("x = meter.around(lambda: meter.level)", "meter.level = 7\ngot = x"),
    "a sort with a key of its own": ("items.sort(key=meter.rank)", "got = (len(items), meter.level)"),
    "a sort it does with a key of the user's": ("try: meter.order(items, lambda item: x - item)\nexcept ValueError: x = 9", "got = (len(items), meter.read())"),
    "a sleep in it": ("meter.nap()", "got = meter.read()"),
    "a thread it starts": ("meter.apart(lambda: items.append(meter.level))", "got = meter.read()"),
    "a wait of its that runs out": ("meter.give_up(event)", "got = meter.read()\nevent.set()"),
}  # fmt: skip


@pytest.fixture
def library(monkeypatch):
    found = types.ModuleType("a_library")
    found.__file__ = "/tmp/site-packages/a_library.py"
    exec(compile(LIBRARY, found.__file__, "exec"), vars(found))
    assert not is_project_file(found.__file__)
    monkeypatch.setitem(sys.modules, found.__name__, found)
    return found


@pytest.mark.parametrize("name", IN_A_LIBRARY)
def test_every_order_has_every_outcome_of_what_a_library_does(name, library):
    things = lambda: {"x": 0, "got": None, "items": [1, 2], "missing": None, "meter": library.Meter(), "event": threading.Event()}
    same_outcomes(IN_A_LIBRARY[name], {}, things)


def test_a_copy_of_a_librarys_code_among_the_users_own_is_stopped_in():
    """Functions that read the same are equal, whichever files they are in."""
    text = "def work():\n    global x\n    seen = x\n    x = seen + 1\n"
    found = []
    for file in ("/tmp/site-packages/a_copy.py", __file__):
        scope = {"x": 0}
        exec(compile(text, file, "exec"), scope)
        work = scope["work"]
        found.append({scope["x"] for _ in executions(in_threads(work, work), lambda scope=scope: scope.update(x=0))})
    assert found == [{2}, {1, 2}]


def orders(*works, reset=lambda: None):
    found = list(executions(in_threads(*works), reset))
    assert cover()[0] is None and all(execution.error is None for execution in found)
    return len(found)


def test_what_a_library_does_to_objects_of_a_threads_own_is_run_in_one_order(library):
    def work():
        meter = library.Meter()
        meter.twice()
        meter.order([2, 1], lambda item: item)
        return meter.read()

    assert orders(work, work, work) == 1


def test_a_library_that_keeps_to_its_lock_is_run_once_for_each_order_of_taking_it(library):
    meters = []

    def work():
        with meters[0].lock:
            meters[0].level += 1

    assert orders(work, work, work, reset=lambda: meters.__setitem__(slice(None), [library.Meter()])) == 6


def test_fields_of_different_objects_are_different_things():
    boxes = []

    def work(number):
        def run():
            box = boxes[number]
            box.items = [number]
            box.items.append(box.colour)
            for item in box:
                box.last = item

        return run

    assert orders(work(0), work(1), work(2), reset=lambda: boxes.__setitem__(slice(None), [_Box(), _Box(), _Box()])) == 1


def test_a_thread_that_finds_a_lock_taken_and_waits_is_not_an_order_of_its_own():
    lock, seen = threading.Lock(), []

    def work():
        with lock:
            seen.append(len(seen))

    assert orders(work, work, reset=seen.clear) == 2
    assert orders(work, work, work, reset=seen.clear) == 6


def test_a_deadlock_behind_a_wait_that_never_ends_is_found():
    """The thread that is left waiting never takes the lock it waits for, so nothing that it
    does says that it could have come first."""
    first, second, found = threading.Lock(), threading.Lock(), []

    def one():
        first.acquire()
        second.acquire()

    def other():
        if second.acquire(False):
            found.append("other")
            first.acquire()
            first.release()
            second.release()

    seen = set()
    for execution in executions(in_threads(one, other), found.clear):
        seen.add((type(execution.error).__name__, *found))
    assert seen == {("NoneType",), ("NoneType", "other"), ("ThreadDeadlock", "other")}


def test_a_lock_that_is_never_freed_is_taken_first_by_either_thread():
    """Whoever comes second waits for ever, and only what it waits to do says that it could have come first."""
    lock, found = threading.Lock(), []

    def reset():
        nonlocal lock
        lock = threading.Lock()
        found.clear()

    def taking(name):
        def run():
            lock.acquire()
            found.append(name)

        return run

    seen = set()
    for execution in executions(in_threads(taking("one"), taking("other")), reset):
        seen.add((type(execution.error).__name__, *found))
    assert seen == {("ThreadDeadlock", "one"), ("ThreadDeadlock", "other")}


def test_a_ring_of_dropped_objects_is_not_cleared_away_in_the_middle_of_an_order():
    enabled = []

    def work():
        enabled.append(gc.isenabled())

    orders(work, work)
    assert enabled and not any(enabled) and gc.isenabled()


@pytest.mark.parametrize(
    "asked",
    ["first.is_alive()", "threading.active_count()", "first in threading.enumerate()", "'stopped' in repr(first)", "'stopped' in f'{first}'"],
)
def test_whatever_can_tell_that_a_thread_is_over_races_with_its_end(asked):
    scope = {"threading": threading}
    source = f"def work():\n    global x\n    x = 1\ndef ask():\n    global got\n    got = {asked}\n"
    exec(compile(source, __file__, "exec"), scope)

    def call(_):
        first, second = threading.Thread(target=scope["work"]), threading.Thread(target=scope["ask"])
        scope["first"] = first
        first.start()
        second.start()
        first.join()
        second.join()

    def outcomes(**options):
        return {scope["got"] for _ in executions(call, lambda: scope.update(x=0, got=None, first=None), **options)}

    assert len(outcomes()) == 2
    assert outcomes() == outcomes(preemptions=1, brute=True)


# What three threads run. The order that is easily left out is one where the third has to go
# before the first, and the first before the second, which was tried in the first's place.
THREE = {
    "one that only gets in the way of the first": (
        "over = iter(items)\ngot.append(next(over, None))\ngot.append(next(over, None))", "items.sort(reverse=True)", "got.append('a')",
    ),
    "a lock, a list and a number": ("items[0] = 10\nx += 1", "got.append(x)", "with other: got.append(y)\nwith lock: y = x"),
    "two tries on a lock": (
        "got.append(len(items))\ngot.append(items[0])", "if lock.acquire(False): x = 20; lock.release()", "y = x\nif lock.acquire(False): x = 31; lock.release()",
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", THREE)
def test_every_order_of_three_threads_has_every_outcome(name):
    scope = {}
    for number, text in enumerate(THREE[name]):
        source = f"def work_{number}():\n    global x, y\n" + textwrap.indent(text, "    ")
        exec(compile(source, __file__, "exec"), scope)

    def reset():
        scope.update(x=0, y=1, got=[], items=[5, 6, 7], lock=threading.Lock(), other=threading.Lock())

    def outcomes(**options):
        call = in_threads(*(scope[f"work_{number}"] for number in range(3)))
        return {repr([scope[left] for left in ("x", "y", "got", "items")]) for _ in executions(call, reset, **options)}

    everything = outcomes(preemptions=1, brute=True, limit=100_000)
    assert len(everything) > 1
    assert outcomes() >= everything
    assert cover()[0] is None


def test_a_lock_that_is_tried_and_never_missed_passes(model):
    one = "with lock:\n    calls += 1"
    other = "if lock.acquire(blocking=False):\n    calls += 1\n    lock.release()\nelse:\n    skipped += 1"
    result = step(model, "calls = skipped = 0", "calls + skipped in (0, 2)", one, other, setup="lock = threading.Lock()", names="calls, skipped")
    assert result.ok and result.distinct_states == 3 and result.assumed == ["run is called at most 1 time"]


def test_a_skipped_turn_is_found_and_so_is_a_held_lock(model):
    for asked in ("lock.acquire(blocking=False)", "lock.acquire(timeout=0.01)", "not lock.locked()"):
        other = f"if not {asked}:\n    skipped = True" + ("\nelse:\n    lock.release()" if "acquire" in asked else "")
        result = step(model, "skipped = False", "not skipped", "with lock:\n    pass", other, setup="lock = threading.Lock()", names="skipped")
        assert result.violation.trace[-1].state == {"skipped": True}


def test_a_sleep_can_be_shorter_than_what_another_thread_does(model):
    names = "x, seen"
    one, other = "x = 1\ntime.sleep(0.01)\nx = 2", "first = x\nseen = (first, x)"
    for switches in (None, 3):
        result = step(model, "import time\n    x = 0; seen = ()", "seen != (0, 2)", one, other, names=names, max_switches=switches)
        assert result.violation.trace[-1].state == {"x": 2, "seen": (0, 2)}


def test_a_thread_that_polls_between_sleeps_still_passes(model):
    one, other = "while not ready:\n    time.sleep(0.01)\nseen = x", "x = 1\nready = True"
    result = step(model, "import time\n    x = 0; ready = False; seen = 1", "seen == 1", one, other, names="x, ready, seen")
    assert result.ok and any("time limit" in line for line in result.assumed)


def test_a_join_can_run_out_of_time_before_the_thread_is_over(model):
    source = """
        import threading
        finished = gave_up = False
        @assume.max_calls(1)
        def run():
            global gave_up
            def work():
                global finished
                finished = True
            thread = threading.Thread(target=work)
            thread.start()
            thread.join({limit})
            gave_up = not finished
        @invariant
        def waited():
            return not gave_up
        """
    assert check(model(source.format(limit="timeout=0.01"))).violation.name == "waited"
    assert check(model(source.format(limit=""))).ok


def test_what_an_iterator_goes_through_can_change_under_it(model):
    one, other = "over = iter(items)\nfirst = next(over)\nseen = [first, next(over)]", "items[0] = 10\nitems[1] = 20"
    for switches in (None, 3):
        result = step(model, "items = [1, 2]; seen = []", "seen != [1, 20]", one, other, names="seen", max_switches=switches)
        assert result.violation.trace[-1].state["seen"] == [1, 20]
    locked = [f"with lock:\n    {text}".replace("\n", "\n    ").replace("\n        ", "\n    ") for text in (one, other)]
    result = step(model, "items = [1, 2]; seen = []", "seen in ([], [1, 2], [10, 20])", *locked, setup="lock = threading.Lock()", names="seen")
    assert result.ok


def test_a_property_of_a_library_is_code_that_touches_what_it_likes(model):
    state = "import urllib.request\n    request = urllib.request.Request('http://a/'); seen = ''"
    result = step(model, state, "seen != 'b'", "seen = request.host", "request.full_url = 'http://b/'", names="seen")
    assert result.violation.trace[-1].state["seen"] == "b"


# Threads that share a generator, that raise, or that never end.


@pytest.mark.parametrize("is_loop", [False, True])
def test_threads_that_share_a_generator_are_run_in_every_order(is_loop):
    """Python 3.13 crashes when another thread goes on with a generator that is in the
    middle of a `yield`. The switch made a moment later must find all that one there would."""
    box = {"at": 0, "got": ()}

    def work():
        def numbers():
            while box["at"] < 2:
                seen = box["at"]
                box["at"] = seen + 1
                yield seen

        shared = numbers()

        def take():
            try:
                if is_loop:
                    for item in shared:
                        box["got"] += (item,)
                else:
                    item = next(shared, None)
                    box["got"] += (item,)
            except ValueError:
                box["got"] += ("busy",)

        return in_threads(take, take)

    def outcomes(**options):
        box.update(at=0, got=())
        found = run_all(lambda number: work()(number), box, **options)
        return {tuple(sorted(state.items())) for _, state in found}

    usual = outcomes()
    assert any("busy" in dict(state)["got"] for state in usual)
    assert usual >= outcomes(preemptions=2 - is_loop, brute=True, limit=100_000)


@pytest.fixture
def threaded(tmp_path):
    def run(source, **options):
        path = tmp_path / f"threaded_{len(list(tmp_path.iterdir()))}.py"
        path.write_text("import queue, threading, time\nfrom pyv import invariant, may_raise\n" + textwrap.dedent(source))
        return check(path, workers=1, **options)

    return run


SALE = """
    stock, sold = 1, 0
    {mark}
    def rush():
        global stock, sold
        stock, sold, lock = 1, 0, threading.Lock()
        def buy():
            global stock, sold
            with lock:
                sold += 1
                if stock < 1:
                    raise LookupError("sold out")
                stock -= 1
        buyers = [threading.Thread(target=buy) for _ in range(2)]
        for t in buyers: t.start()
        for t in buyers: t.join()
    @invariant
    def never_oversold():
        return sold <= 1
    """


def test_a_raise_in_a_thread_does_not_turn_the_step_down(threaded):
    result = threaded(SALE.format(mark=""))
    assert not result.ok
    assert result.violation.kind == "exception"
    assert "in a thread it started" in result.violation.message


def test_an_allowed_raise_ends_its_thread_and_not_the_step(threaded):
    result = threaded(SALE.format(mark="@may_raise(LookupError)"))
    assert not result.ok
    assert result.violation.name == "never_oversold"


def test_a_raise_of_the_call_does_not_hide_one_in_a_thread(threaded):
    result = threaded(
        """
        x = 0
        def go():
            def work():
                raise KeyError("lost")
            t = threading.Thread(target=work)
            t.start(); t.join()
            raise ValueError("no")
        """
    )
    assert result.violation.kind == "exception"
    assert "KeyError" in result.violation.message


WORKER = """
    total = 0
    def go():
        global total
        jobs, got = queue.Queue(), []
        def work():
            {body}
        threading.Thread(target=work, daemon={daemon}).start()
        jobs.put(3); jobs.join()
        total = got[0]
    @invariant
    def fine():
        return total in (0, 3)
    """
PLAIN = "while True: got.append(jobs.get()); jobs.task_done()"


def test_a_daemon_that_waits_for_work_is_ended_with_its_step(threaded):
    result = threaded(WORKER.format(body=PLAIN, daemon=True))
    assert result.ok
    assert any("daemon thread" in line for line in result.notes)


def test_a_thread_that_is_no_daemon_is_still_a_deadlock(threaded):
    assert threaded(WORKER.format(body=PLAIN, daemon=False)).violation.kind == "deadlock"


@pytest.mark.parametrize(
    "body",
    [
        "\n".join(["while True:", "                try: got.append(jobs.get()); jobs.task_done()", "                finally: got.append(9)"]),
        "\n".join(["lock = threading.Lock(); lock.acquire()", "            while True: got.append(jobs.get()); jobs.task_done()"]),
    ],
)
def test_a_daemon_whose_end_would_run_code_or_free_a_lock_is_refused(threaded, body):
    with pytest.raises(PyvUnsupportedError, match="past the step that started it"):
        threaded(WORKER.format(body=body, daemon=True))


def test_a_pool_with_more_work_than_threads_says_what_it_assumes(threaded):
    source = """
        from concurrent.futures import ThreadPoolExecutor
        x = 0
        def go():
            global x
            with ThreadPoolExecutor({size}) as pool:
                x = sum(pool.map(abs, (1, 2)))
        """
    assert any("threading.local" in line for line in threaded(source.format(size=1)).notes)
    assert not any("threading.local" in line for line in threaded(source.format(size=2)).notes)


def test_the_bytecode_of_this_python_is_read():
    """Bytecode pyv doesn't know is taken to touch everything: right, and very slow. One that a
    new version of Python brings shows here first."""
    from pyv.running.bytecode import _analyse

    def common(box, items, lock, text, key, call):
        with lock, box.gate:
            box.total += items[0]
            items[1:2] = items[key]
        for at, (one, *more) in enumerate(items):
            del box.items[at]
            call(None, None, None)
            call(*more, **{"key": one})
        found = {name: value for name, value in items if name and not value}
        pair = [part for part in text.split() if part is not None], (part for part in more)
        box.shown = f"{box.total:>{key}} {box!r} {-key}" if key in found else {"one": one, "text": text}
        assert not any(item > 1 for item in items)
        try:
            return call(1, key=pair)[key]
        except (ValueError, KeyError) as error:
            raise RuntimeError from error

    def generated(box):
        while box.at < 2:
            box.at += 1
            yield box.at
        yield from box.items

    sites = [site for function in (common, generated) for site in _analyse(function.__code__).values()]
    # `yield from` may go on with anything.
    assert [site.kind for site in sites].count("every") <= 1
    kinds = [site.kind for site in _analyse(common.__code__).values()]
    # Each `with` is left in one place when nothing was raised, and in another when something was.
    assert (kinds.count("enter"), kinds.count("exit")) == (2, 4)


def test_a_call_with_three_nones_does_not_leave_a_with_block(tmp_path):
    source = """
        import threading
        from pyv import invariant
        lock = threading.Lock()
        n = 0
        done = 0
        def _nothing(a, b, c):
            pass
        def _add():
            global n, done
            with lock:
                _nothing(None, None, None)
                seen = n
                n = seen + 1
            _nothing(None, None, None)
            done += 0
        def both():
            if n:
                return
            threads = [threading.Thread(target=_add) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        @invariant
        def counted():
            return n in (0, 2)
        """
    path = tmp_path / "nones.py"
    path.write_text(textwrap.dedent(source))
    assert check(path).ok
    path.write_text(textwrap.dedent(source).replace("with lock:", "if lock:"))
    assert check(path).violation.name == "counted"


BUFFERED = """
    from concurrent.futures import ThreadPoolExecutor
    from pyv import invariant
    got = None
    def go():
        global got
        items = iter([-1, -2, -3])
        with ThreadPoolExecutor(1) as pool:
            results = pool.map(abs, items, buffersize=SIZE)
            left = items.__length_hint__()
            got = (left, list(results))
    @invariant
    def fine():
        return got in (None, (2, [1, 2, 3]))
    """


@pytest.mark.skipif(sys.version_info < (3, 14), reason="buffersize is new in Python 3.14")
def test_a_pool_maps_through_a_buffer(tmp_path):
    path = tmp_path / "buffered.py"
    path.write_text(textwrap.dedent(BUFFERED).replace("SIZE", "1"))
    result = check(path)
    assert result.ok, str(result)
    path.write_text(textwrap.dedent(BUFFERED).replace("SIZE", "0"))
    assert "buffersize must be None or > 0" in check(path).violation.message


@pytest.mark.skipif(sys.version_info >= (3, 14), reason="Python 3.13 has no buffersize")
def test_a_pool_refuses_a_buffer_where_python_does(tmp_path):
    path = tmp_path / "buffered.py"
    path.write_text(textwrap.dedent(BUFFERED).replace("SIZE", "1"))
    assert "unexpected keyword argument 'buffersize'" in check(path).violation.message


def test_a_pool_that_fills_up_while_its_work_is_handed_in_runs_the_same_again(tmp_path):
    source = """
        from concurrent.futures import ThreadPoolExecutor
        from pyv import invariant
        got = None
        def go():
            global got
            with ThreadPoolExecutor(1) as pool:
                got = list(pool.map(abs, (x for x in (-1, -2, -3))))
        @invariant
        def fine():
            return got in (None, [1, 2, 3])
        """
    path = tmp_path / "filling.py"
    path.write_text(textwrap.dedent(source))
    result = check(path)
    assert result.ok, str(result)


GENERATED = """
    import threading
    from pyv import invariant
    items = [1, 2]
    got = None
    def _each(items):
        for item in items:
            yield item
    def _named():
        for item in items:
            yield item
    def _swap():
        global items
        items = [7, 8]
    def _grow():
        items.append(3)
    def go():
        global got, items
        items = [1, 2]
        steps = MAKE
        first = next(steps)
        thread = threading.Thread(target=CHANGE)
        thread.start()
        got = [first, *steps] if DIRECT else [first]
        if not DIRECT:
            for item in steps:
                got.append(item)
        thread.join()
    @invariant
    def fine():
        return got in (None, [1, 2])
    """


@pytest.mark.parametrize("direct", ["True", "False"])
@pytest.mark.parametrize("make", ["(item for item in items)", "_each(items)", "_named()"])
def test_a_list_that_grows_under_a_generator_begun_before_the_threads_is_seen(tmp_path, make, direct):
    path = tmp_path / "generated.py"
    source = textwrap.dedent(GENERATED).replace("MAKE", make).replace("DIRECT", direct)
    path.write_text(source.replace("CHANGE", "_grow"))
    assert check(path).violation.name == "fine"
    # The loop goes on over the list it began with.
    path.write_text(source.replace("CHANGE", "_swap"))
    result = check(path)
    assert result.ok, str(result)


def test_a_generator_begun_before_the_threads_goes_on_over_the_list_it_had(tmp_path):
    source = textwrap.dedent(GENERATED).replace("MAKE", "_named()").replace("DIRECT", "False")
    # The variable names another list by the time a thread looks, and it is the first that grows.
    source = source.replace("    first = next(steps)\n", "    first = next(steps)\n    had = items\n    items = []\n")
    source = source.replace("target=CHANGE", "target=had.append, args=(3,)")
    path = tmp_path / "generated.py"
    path.write_text(source)
    assert check(path).violation.name == "fine"


# What the clock says once a wait has run out.


@pytest.fixture
def timed(tmp_path):
    def run(source, **options):
        path = tmp_path / f"timed_{len(list(tmp_path.iterdir()))}.py"
        path.write_text("import queue, threading, time\nfrom pyv import assume, invariant\n" + textwrap.dedent(source))
        return check(path, workers=1, **options)

    return run


@pytest.mark.parametrize("limit", [0.1, 1 / 3, 7.7, 12345.678])
@pytest.mark.parametrize("clock", ["time.time", "time.monotonic", "time.perf_counter"])
def test_a_loop_that_waits_until_a_moment_gets_there(timed, clock, limit):
    result = timed(f"""
        rounds = 0
        is_late = None

        def _wait():
            global rounds, is_late
            changed = threading.Condition()
            end = {clock}() + {limit}
            rounds = 0
            with changed:
                while (left := end - {clock}()) > 0:
                    changed.wait(left)
                    rounds += 1
            is_late = {clock}() >= end

        def go():
            waiting = threading.Thread(target=_wait)
            waiting.start()
            waiting.join()

        @invariant
        def soon():
            return is_late is not False and rounds < 4
        """)
    assert result.ok, str(result)
    assert result.distinct_states == 2
    assert any("moves the clock on" in line for line in result.assumed)


def test_a_loop_that_waits_until_a_moment_gets_there_with_no_threads(timed):
    result = timed("""
        def wait():
            changed = threading.Condition()
            end = time.monotonic() + 0.05
            with changed:
                while (left := end - time.monotonic()) > 0:
                    changed.wait(left)
        """)
    assert result.ok and result.distinct_states == 1


@pytest.mark.parametrize("repeat", [True, False])
def test_waits_that_run_out_together_take_as_long_as_the_longest(timed, repeat):
    result = timed(
        """
        took = None

        @assume.max_calls(1)
        def go():
            global took
            begun = time.monotonic()
            threads = [threading.Thread(target=threading.Event().wait, args=(limit,)) for limit in (5, 1)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
            took = time.monotonic() - begun
        """,
        repeat=repeat,
    )
    # One after the other only where the second began to wait once the first had run out.
    assert {state["took"] for state in result.graph.states} == {None, 5.0, 6.0}


@pytest.mark.parametrize("repeat", [True, False])
def test_a_time_kept_from_after_a_wait_is_not_later_than_the_next_call(timed, repeat):
    result = timed(
        """
        last = None
        count = 0
        went_back = False

        def stamp():
            global last, count
            if count < 3:
                count += 1
                threading.Event().wait(0.01)
                last = time.monotonic()

        def look():
            global went_back
            went_back = last is not None and time.monotonic() < last

        @invariant
        def forward():
            return not went_back and (last is None or time.monotonic() >= last)
        """,
        repeat=repeat,
    )
    assert result.ok, str(result)
    assert sorted(round(state["last"] or 0, 6) for state in result.graph.states) == [0, 0.01, 0.02, 0.03]
    assert result.tracked == ["the clock"]


def test_a_time_kept_from_after_a_wait_is_in_the_trace(timed):
    result = timed("""
        last = 0

        def stamp():
            global last
            threading.Event().wait(0.0625)
            last = time.monotonic()

        @invariant
        def early():
            return last < 0.1
        """)
    assert [step.label for step in result.violation.trace] == ["start", "stamp()", "stamp()"]
    assert "last = 0.125, the clock = 0.125" in str(result)


def test_a_thread_reads_the_clock_before_and_after_another_threads_wait_runs_out(timed):
    source = """
        seen = None

        @assume.max_calls(1)
        def go():
            def read():
                global seen
                seen = time.monotonic()

            threads = [threading.Thread(target=work, args=given) for work, given in ((threading.Event().wait, (1,)), (read, ()))]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
        """
    result = timed(source)
    assert {state["seen"] for state in result.graph.states} == {None, 0.0, 1.0}


def test_a_wait_that_begins_after_another_ran_out_ends_later():
    ended = {}

    def first():
        changed = threading.Condition()
        with changed:
            changed.wait(3)

    def second():
        try:
            queue.Queue().get(timeout=1)
        except queue.Empty:
            pass

    def call(number):
        in_threads(first, second)(number)
        ended["at"] = time.monotonic()

    from pyv.search.explore import Steady

    steady = Steady()

    def reset():
        steady.now = 0.0
        ended.clear()

    with steady:
        found = {ended["at"] for _ in executions(call, reset)}
    assert found == {3.0, 4.0}


@pytest.mark.parametrize("clock, one", [("time.monotonic()", "1"), ("datetime.datetime.now()", "datetime.timedelta(seconds=1)")])
def test_a_loop_that_sleeps_until_a_moment_gets_there(timed, clock, one):
    result = timed(f"""
        import datetime
        done = False

        def go():
            global done
            end = {clock} + {one}
            while {clock} < end:
                time.sleep(0.3)
            done = True
        """)
    assert result.ok, str(result)
    assert result.distinct_states == 2
    assert any("a sleep, or a wait" in line for line in result.assumed)


def test_a_loop_that_never_sees_the_clock_move_is_told_so(timed, monkeypatch):
    source = """
        def _wait():
            end = time.monotonic() + 1
            while time.monotonic() < end:
                {pause}

        def go():
            {how}
        """
    monkeypatch.setattr(pyv_threads, "_STEP_LIMIT", 3000)
    in_a_thread = "waiting = threading.Thread(target=_wait); waiting.start(); waiting.join()"
    for pause in ("pass", "time.sleep(0.01)"):
        with pytest.raises(PyvIncompleteError, match="3,000 steps.*sleeps in a thread until some moment"):
            timed(source.format(how=in_a_thread, pause=pause))
    if hasattr(signal, "setitimer"):  # without it nothing ends a call that goes on
        assert "only looks at the time" in timed(source.format(how="_wait()", pause="pass"), call_timeout=0.2).violation.message


def test_a_sleep_takes_no_real_time(timed):
    begun = time.perf_counter()
    assert timed("n = 0\ndef go():\n    global n\n    time.sleep(1000)\n    n = 1\n").ok
    assert time.perf_counter() - begun < 30
    with pytest.raises(ValueError):
        time.sleep(-1)


def test_a_race_inside_an_installed_package_is_found_by_stepping_into_it(tmp_path, monkeypatch):
    package = tmp_path / "site-packages" / "tallylib"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "class Refused(Exception): pass\n"
        "class Tally:\n    def __init__(self): self.count = 0\n    def add(self):\n        seen = self.count\n        self.count = seen + 1\n"
        "    def refuse(self): raise Refused\n"
    )
    monkeypatch.syspath_prepend(str(package.parent))
    path = tmp_path / "model.py"
    path.write_text(
        textwrap.dedent(
            """
            import threading
            import tallylib
            from pyv import invariant
            total = 2
            kept = tallylib.Tally()
            def go():
                global total
                tally = tallylib.Tally()
                threads = [threading.Thread(target=tally.add) for _ in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                total = tally.count
            @invariant
            def all_counted():
                return total == 2
            """
        )
    )
    apart = check(path)
    assert apart.ok
    assert any("--step-into" in line for line in apart.assumed)  # the thread runs nothing but the package's code
    model = load_model(path, step_into="tallylib")
    assert [action.name for action in model.actions] == ["go"]  # what the package's object does is no step
    for result in (check(model), check(path, step_into=["tallylib"])):
        assert result.violation.name == "all_counted"
    assert check(path).ok  # and it is over with the check
    with pytest.raises(PyvPythonError, match="load_model"):
        check(model, step_into="other")
    path.write_text("import tallylib\nn = 0\ndef go():\n    tallylib.Tally().refuse()\n")
    assert check(path, step_into="tallylib").violation.kind == "exception"  # a package's `raise` is still no way to turn a call down
    for name, said in (("json", "Copy its source"), ("no_such_thing", "is installed"), ("a-b", "imported by"), ("tallylib.none", "no Python source")):
        with pytest.raises((PyvPythonError, PyvUnsupportedError), match=said):
            load_model(path, step_into=name)


def test_a_deadlock_names_the_line_where_each_thread_waits(tmp_path):
    path = tmp_path / "model.py"
    path.write_text(
        textwrap.dedent(
            """
            import threading
            first, second, n = threading.Lock(), threading.Lock(), 0
            def go():
                def one():
                    with first:
                        with second:
                            pass
                def two():
                    with second:
                        first.acquire()
                threads = [threading.Thread(target=run) for run in (one, two)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            """
        )
    )
    violation = check(path).violation
    assert violation.kind == "deadlock"
    assert violation.where == [
        "the call: model.py:16 in go: thread.join()",
        "thread 1: model.py:7 in one: with second:",
        "thread 2: model.py:11 in two: first.acquire()",
    ]


def test_an_assert_in_a_call_with_threads_shows_no_values(tmp_path):
    # Another thread may have changed them since.
    path = tmp_path / "model.py"
    path.write_text(
        "import threading\nn = 0\ndef go():\n    def work():\n        global n\n        n += 1\n"
        "        assert n == 1\n        n += 1\n"
        "    threads = [threading.Thread(target=work) for _ in range(2)]\n"
        "    for thread in threads: thread.start()\n    for thread in threads: thread.join()\n"
    )
    assert check(path).violation.where == ["model.py:7 in work: assert n == 1"]


def test_a_race_that_takes_one_switch_is_found_early():
    shared = {"n": 0, "busy": 0}

    def work():
        seen = shared["n"]
        shared["n"] = seen + 1
        for _ in range(12):  # what the two do next can end in very many orders
            shared["busy"] += 1

    call = in_threads(work, work)
    made = 0
    for _ in executions(call, lambda: shared.update(n=0, busy=0)):
        made += 1
        if shared["n"] == 1:
            break
    assert shared["n"] == 1 and made < 300


HANDED_TO_A_LOOP = {
    "to_thread": "assert asyncio.run(asyncio.to_thread(sum, [1])) == 1",
    "a bare thread": """
                async def main():
                    loop = asyncio.get_running_loop()
                    done = loop.create_future()
                    threading.Thread(target=lambda: loop.call_soon_threadsafe(done.set_result, 1)).start()
                    return await done
                assert asyncio.run(main()) == 1
    """,
    "a daemon": """
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, daemon=True).start()
                assert asyncio.run_coroutine_threadsafe(asyncio.sleep(0, 1), loop).result() == 1
    """,
}


@pytest.mark.parametrize("name", HANDED_TO_A_LOOP)
def test_an_event_loop_that_a_step_runs_is_woken_by_its_threads(model, name):
    body = HANDED_TO_A_LOOP[name]
    source = f"""
            import asyncio, threading
            def go():
                {body.strip()}
            """
    assert check(model(source), max_switches=1).ok


def test_a_timer_of_an_event_loop_that_a_step_runs_moves_the_clock_on(model):
    source = """
        import asyncio
        def go():
            async def main():
                began = asyncio.get_running_loop().time()
                await asyncio.sleep(30)
                return asyncio.get_running_loop().time() - began
            assert asyncio.run(main()) == 30
        """
    assert check(model(source)).ok


def test_a_race_between_threads_of_asyncio_run_is_found(model):
    source = """
        import asyncio
        def go():
            n = 0
            def add():
                nonlocal n
                was = n
                n = was + 1
            async def main():
                await asyncio.gather(asyncio.to_thread(add), asyncio.to_thread(add))
            asyncio.run(main())
            assert n == 2
        """
    found = check(model(source), max_switches=1).violation
    assert found.where[0].endswith("in go: assert n == 2")


def test_an_event_loop_that_nothing_wakes_is_a_deadlock(model):
    source = """
        import asyncio, threading
        def go():
            async def main():
                await asyncio.Future()
            thread = threading.Thread(target=lambda: asyncio.run(main()))
            thread.start()
            thread.join()
        """
    found = check(model(source)).violation
    assert found.kind == "deadlock" and "its event loop to be given work" in str(found.message)


def test_a_loop_of_a_daemon_thread_can_not_be_used_by_a_later_step(model):
    source = """
        import asyncio, threading
        loop = None
        def start():
            global loop
            if loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, daemon=True).start()
        def use():
            if loop is not None:
                loop.call_soon_threadsafe(print)
        """
    with pytest.raises(PyvUnsupportedError, match="event loop that a daemon thread of an earlier step ran"):
        check(model(source))


@pytest.mark.parametrize("kind", ["def", "async def"])
def test_the_threads_of_a_subprocess_run_as_they_are(model, kind):
    # On Windows `subprocess.run` reads and writes the pipes in threads. Pipes stand in for the process here, on any system.
    source = f"""
        import os, threading
        def _reads(fd, found):
            with open(fd, "rb") as end: found.append(end.read())
        def _writes(fd):
            with open(fd, "wb") as end: end.write(b"hello")
        _reads.__module__ = _writes.__module__ = "subprocess"
        def _run():
            out, given = os.pipe()
            found = []
            reader = threading.Thread(target=_reads, args=(out, found), daemon=True)
            reader.start()
            writer = threading.Thread(target=_writes, args=(given,), daemon=True)
            writer.start()
            writer.join(5)
            assert not writer.is_alive()
            reader.join(5)
            assert not reader.is_alive()
            return found[0]
        {kind} go():
            assert _run() == b"hello"
        """
    assert check(model(source), call_timeout=20).ok
    if kind == "def":
        beside = """
        def two():
            seen = []
            threads = [threading.Thread(target=lambda: seen.append(_run())) for _ in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
            assert seen == [b"hello"] * 2
        """
        assert check(model(source + beside), max_switches=1, call_timeout=20).ok
