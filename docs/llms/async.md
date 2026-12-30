# Async actions

An `async def` action runs as a task. Up to three run at once (`--max-tasks`), and wherever one
waits, the others get to go first. `examples/lost_update.py`:

```python
async def increment() -> None:
    global count, started, finished
    if started == 2:
        return
    started += 1
    seen = count
    await asyncio.sleep(0)   # another request can run here
    count = seen + 1
    finished += 1

@invariant
def counts_every_increment() -> bool:
    return count == finished
```

```
Violation: counts_every_increment is violated (after 4 steps)

  1. start                         count = 0, started = 0, finished = 0
  2. increment() [task 1]          started = 1
  3. increment() [task 2]          started = 2
  4. increment() resumes [task 1]  count = 1, finished = 1
  5. increment() resumes [task 2]  finished = 2

Replay it: pyv lost_update.py --replay 'init 0; start increment 0; start increment 0; resume 1; resume 2'
```

The tasks run on real asyncio, on an event loop that never chooses for itself. So the rest of
asyncio works as it does in a program:

- **Waiting:** `asyncio.Lock`, `Event`, `Queue`, `Semaphore` and `Condition`. A lock held
  across the wait fixes the model above.
- **Tasks the code starts:** `gather`, `create_task` and `TaskGroup`. They are numbered after
  the actions' own tasks (`examples/fan_out.py`). A task that has only been made starts after
  those made before it, and before the task that made it goes on.
- **Callbacks:** `call_soon`, `call_later` and `add_done_callback` keep their place in the
  loop's queue: a callback runs once everything put there before it has run.
- **Time:** `sleep`, `wait_for` and `timeout` run on a clock that moves only when every task is
  waiting, as the step "time passes to +1s" (`examples/timeout.py`), or when the tasks that are
  ready only go round, as in `while not done: await asyncio.sleep(0)`. Once your code reads the
  time (`loop.time()`, `time.monotonic()`), it is part of the state.
- **Exceptions:** one that ends an action, or that a callback raises, is judged as [When an
  action raises](models.md#when-an-action-raises) says. One that ends a task your code started goes to whoever waits for that
  task. It is a failure if the task is dropped before anything looks at it, where asyncio logs
  "Task exception was never retrieved", or is still kept when nothing more can happen. A model
  that calls `loop.set_exception_handler` deals with callbacks and dropped tasks itself.
- **Work handed to a thread:** `asyncio.to_thread` and `loop.run_in_executor` run the
  function as a step of its own, `thread runs [thread 1]: load(3)`, that can come at any
  later moment. The function runs in one piece, which the result lists under "Assumed, not
  checked". What it hands back with `loop.call_soon_threadsafe` takes its place in the loop's
  queue then.
- **Deadlock:** a state where tasks are waiting and nothing can ever wake them is reported, with the line
  where each waits.
  A worker that waits on a queue for ever is one of these, once nothing more can be put in the
  queue. Give the model an action that stops the worker, or one that can always add work.
  A state where more could happen if more tasks were allowed is not.

A bug that needs four tasks at once isn't found with three. When the limit on tasks kept a
call from starting, the result lists it under "Assumed, not checked". Code that starts a
thread itself (`threading.Thread`) or a process, or opens a connection, stops the run: hand
it a stand-in, as described below.

Where a task has got to is part of the state: the line, its variables, and how far its
loops are. So is what each task waits for and in what order, what a timer or a callback will
call, and what a thread was given and returned. A task that waits inside something pyv can't
read, and changes nothing else, stops the run with an error. An `id()` that a task keeps is known
by what it is the id of, since that lies elsewhere in memory each time. When a task holds something that
can't be read, the result says so under "Assumed, not checked": states that differ in that
alone are taken for one.

A task that is ready does carry on: rules about the future take that as given, so only your
actions need `@assume.fair`.

Which of several tasks that are ready goes next is left open, though asyncio takes them in the
order they were woken. So a run can fail on an order that asyncio gives only when something
else, such as an answer from outside, comes at another moment.

One difference from a program: a task gives way only where it really waits. `await helper()`
on a function that never waits runs straight through, as it does in asyncio.

## Stand-ins for the outside world

To check code that talks to a database or another service, hand it a stand-in and tell pyv
about it (`examples/dispatch/`):

```python
import pyv
import app                                   # the real code, unchanged

store = pyv.environment(Store(), name="store")   # every async call on it can wait, and can fail
pyv.bind(app, store=store)                       # app.store is now the stand-in

@assume.max_calls(2)
async def deliver() -> None: ...

@invariant
def claim_is_never_stranded() -> bool:
    claimed = pyv.peek(store.exists("dispatch:c1:t1"))   # read the stand-in inside a rule
    ...
```

| You write | It means |
| --- | --- |
| `environment(obj)` | Each `async` call on the object is a place other tasks can run, and a place the call can fail |
| `bind(module, name=obj)` | The code in `module` uses the stand-in |
| `state(obj, name=...)` | This list, dict, set or object is state, though pyv wouldn't find it |
| `peek(call)` | Run an `async` call on a stand-in to its end, inside a rule |
| `@assume.max_calls(n)` | The action runs at most `n` times |
| `--max-faults N` | How many calls may fail in one run (default 1; 0 turns failures off) |
| `--max-tasks N` | How many `async` actions run at once (default 3) |
| `--replay 'SCHEDULE'` | Run one printed schedule again, to confirm a fix |

A call fails in one of two ways: before it happens (`ConnectionError`), or after it happened
(`TimeoutError`: the write landed, and the code never heard back). The second finds a claim
that is made and never given back:

```
  3. I/O answers [task 1]: store.set_if_absent('dispatch:c1:t1', '1') raised TimeoutError (injected, after the call ran)  (nothing changed)
  4. deliver() resumes [task 1]: the task ended with the injected TimeoutError                                            store = Store(keys={'dispatch:c1:t1': '1'}), in_flight = 0
```

A call whose task is cancelled or timed out before the answer came has not run, and its answer
goes to nobody. A call that ran although the caller gave up on it is the `TimeoutError` above.

Inside a step, `random`, `time.time`, `time.monotonic`, `uuid4`, `os.urandom` and `secrets`
give the same answers every time, so code that uses them can be run again. A model with tasks
is checked by running its steps again from the start for each state, which costs more as runs
get longer; `assume.symmetric` and `@refines` don't work with one.
