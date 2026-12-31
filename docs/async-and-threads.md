# Concurrency

pyv decides which task or thread runs next, and tries every choice that can matter. Results don't
depend on timing.

## Async actions

An `async def` action runs as a task on an event loop that pyv controls. Wherever a task waits, any
other task or action can run first.

```python
# checkout.py
import asyncio
from pyv import invariant

stock = 1
sold = 0


async def buy():
    global stock, sold
    if stock > 0:
        await asyncio.sleep(0)  # other buyers can run here
        stock -= 1
        sold += 1


@invariant
def never_oversold():
    return sold <= 1
```

```text
$ pyv checkout.py
Violation: never_oversold is violated (after 4 steps)

  1. start                   stock = 1, sold = 0
  2. buy() [task 1]          (nothing changed)
  3. buy() [task 2]          (nothing changed)
  4. buy() resumes [task 1]  stock = 0, sold = 1
  5. buy() resumes [task 2]  stock = -1, sold = 2

Assumed, not checked:
  no more than 3 async actions run at once (--max-tasks)

Replay it: pyv checkout.py --replay 'init 0; start buy 0; start buy 0; resume 1; resume 2'
```

"Resumes" marks a task that continues after an `await`. An `await` that doesn't wait, such as one on a
coroutine that returns at once, is not a switching point.

### Supported

| Area | Names |
| --- | --- |
| Tasks | `gather`, `create_task`, `TaskGroup` |
| Synchronisation | `Lock`, `Event`, `Condition`, `Semaphore`, `Queue` |
| Time | `sleep`, `timeout`, `wait_for`, `call_later` |
| Threads | `to_thread`, `run_in_executor`. The function runs as one step |

Time advances only when every task is waiting, so timeouts take no real time to check.

Not supported: starting a `threading.Thread`, and task factories.

### Limits

| Limit | Default | Set with |
| --- | --- | --- |
| Tasks running at once | 3 | `--max-tasks` |
| Calls of one action in a run | None | [`@assume.max_calls`](decorators.md#assumemax_calls) |

A bug that needs more tasks than the limit is not found.

### Deadlock

Tasks that wait with nothing left to wake them are reported as a violation. They are **not** reported
while the task limit is reached, since a further task might wake them. The report names the line where
each task waits. To detect a deadlock, limit the
actions with `@assume.max_calls` so that together they start no more tasks than the limit.

## Threads

Threads are started and joined inside one action. The action is run once for each order its threads can
take. A thread can be interrupted between any two bytecode instructions that touch shared data.

```python
# hits.py
import threading

hits = 0


def _hit():
    global hits
    hits += 1


def two_visitors():
    global hits
    hits = 0
    threads = [threading.Thread(target=_hit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert hits == 2
```

```text
$ pyv hits.py
Violation: two_visitors() [threads 0 1 2 1 0] raised AssertionError (after 1 step)

  1. start                               hits = 0
  2. two_visitors() [threads 0 1 2 1 0]  (raised here)

Where it happened:
  hits.py:20 in two_visitors: assert hits == 2
```

The numbers after `threads` give the order in which threads ran. `0` is the thread that made the call.

### Supported

`Lock`, `RLock`, `Event`, `Condition`, `Semaphore`, `Barrier`, `Timer`, `queue.Queue`,
`queue.SimpleQueue` and `concurrent.futures.ThreadPoolExecutor`. Threads that wait for each other
forever are reported as a violation, with the line where each one waits.

### Behaviour

- **Lifetime:** a thread still running when the action returns is run to its end within that step.
  Threads of different steps never overlap.
- **Library code** runs in one piece, except where it takes a lock, waits, or calls the model's code.
  `--step-into` switches threads inside a package too: see
  [A race inside a library](finding-bugs.md#a-race-inside-a-library).
- **Number of orders:** when a step has more than 2,000 distinct orders, only those with up to two
  switches are run. `--max-switches` sets this limit for every step. More than 10,000 orders within the
  limit stop the run. Orders with one switch, which most races need, are tried early.
- **Rules** are checked after the step, not between the operations of its threads.
- **Exceptions** that end a thread are violations, including the model's own, unless allowed with
  [`@may_raise`](decorators.md#may_raise).

More detail: [async](llms/async.md), [threads](llms/threads.md).
