# Threads

A step that starts threads is made once for each order they can run in. A thread can be
stopped wherever your code reads or writes something another thread could reach: in the
middle of a line (`count += 1` is a read and then a write), at a lock, or where it waits.

```python
def run_two():
    def work():
        global count
        seen = count
        count = seen + 1          # another thread can run between these two lines

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
```

```
Violation: counted_both is violated (after 1 step)

  1. start                          count = 0, done = 0
  2. run_two() [threads 0 1 2 1 0]  count = 1, done = 1
```

The numbers are the threads in the order they got to run: `0` is the one that made the call.
Here thread 1 ran, thread 2 ran, and thread 1 ran again: it was stopped between its two
lines. Orders that come to the same state are one step, so a step whose threads are safe
shows as plain `run_two()`.

- **Every order, when there are few enough.** Two operations that touch different things,
  or only read the same thing, come to the same whichever goes first, so only one order of
  them is run. The same field of two different objects is two things. Three or four
  threads that share a lock are run in every order this way, and the result says "every
  order that can end differently". After the first 50 orders, those with at most one switch
  take turns with the rest, since most races need no more. When a step has more than 2,000 such orders, pyv falls
  back to every order that takes at most two switches away from a thread that could have
  gone on, and lists that under "Assumed, not checked". `--max-switches N` asks for that
  bound from the start. More than 10,000 orders under the bound stops the run, after any
  violation the orders that were run showed has been reported.
- **What works:** `Lock`, `RLock`, `Event`, `Condition`, `Semaphore`, `Barrier`,
  `queue.Queue`, `queue.SimpleQueue`, `Timer` and `concurrent.futures.ThreadPoolExecutor`
  (`submit`, `map`, `shutdown`, `with`, and futures with `result`, `add_done_callback`,
  `wait` and `as_completed`). Threads that wait for each other forever are reported as a
  deadlock, with the line where each waits.
- **Waits with a time limit:** `event.wait(1)`, `queue.get(timeout=1)`, `lock.acquire(timeout=1)`,
  `thread.join(1)` or a `Timer` can run out while other threads are still going, up to twice in
  one step, and always when nothing else can run. In the same way a `time.sleep` can end before
  another thread has gone on, up to twice in one step. A step where it could have happened more
  often, such as one that goes round a loop with a sleep in it, says so under "Assumed, not
  checked". A wait that runs out moves the clock to the moment it was to end, for the rest of the
  step: [Limitations](limitations.md) says what that means for code that reads the time.
- **Libraries:** only your own files are stopped in the middle of. A library function, or
  one of Python's own modules, runs in one piece, except where it takes a lock, waits or
  calls back into your code. What it reads and writes while it runs is noted all the same,
  so two calls into a library that touch different things are run in one order. What it
  does in C, or through a call pyv can't follow, is taken to touch anything: a function
  behind `lru_cache` or `cached_property`, or the factory of a `defaultdict`, can run
  twice at once and pyv finds it. A library's property, or `a[b]` on an object of a
  library's, is a call into it like any other: another thread can get in before it. A
  result that rests on a library having run in one piece says so under "Assumed, not
  checked". `--step-into PACKAGE` has threads stopped inside an installed package as well.
- **Threads left running:** the threads still running when the call returns are run to
  their end as part of the step, so a thread never runs alongside a later step. The result
  says so under "Assumed, not checked". A `Thread` object the state keeps is, once the step
  is over, a plain record of a thread that has ended.
- **Daemon threads:** a daemon thread that waits for something when nothing else is left to
  run, such as a worker waiting for its next job, is ended there, and the result says so. If it
  waits inside a `try`, a `with` or a lock it holds, ending it would run your code or free the
  lock, so the file is refused: end the thread in the same step. A daemon that goes round a loop
  with a `sleep` never stops, so it has to be ended in its step too.
- **Event loops:** `asyncio.run(...)` in an action that is not `async` works, also with `asyncio.to_thread`,
  `call_soon_threadsafe` and a loop in a daemon thread. Its timers take no real time. Handing over one
  piece of work can already make thousands of orders: `--max-switches 1` makes it tens. In such a loop the
  order in which ready tasks run is asyncio's own. To try every order of tasks, make the action `async`.
- **An exception that ends a thread** is reported, even when it is a `raise` of your own, since
  nothing undoes what the step did. If the action is marked `@may_raise` with it, that thread ends
  and the rest of the step goes on, as in Python.
- While a file is loaded and checked, `threading.Lock`, `RLock`, `Thread.start` and `join`,
  `_thread.allocate_lock`, `queue.SimpleQueue`, `ThreadPoolExecutor`, `time.sleep`, the wait of
  an event loop and `asyncio.Future` are pyv's own. They are put back when the check is over. A lock made before that, by a module
  loaded before the model, is refused where your code takes it with threads running.
- A pool gives each piece of work a thread of its own and lets at most `max_workers` be at
  work at a time. What one piece of work leaves in a `threading.local` is therefore not there for
  the next, though in Python it can be: a leak of that kind is not found, and the result says so.
  A pool with an `initializer` that is handed more work than it has threads
  is refused.
- A rule is checked when the step is over, not between the threads' operations.
- A lock the file makes is not part of the state, and the run says so in a note.
