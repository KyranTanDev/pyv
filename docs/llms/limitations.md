# Limitations

What a run can and can't tell you.

## What a pass covers

- A run tries small values. A bug that needs a larger one is not found.
- A rule is checked between steps, not in the middle of one.
- A rule about the future needs a model with a limited number of states.
- An action is called at most 1,000,000 ways from each state: past that the run stops, says
  how many values each parameter has, and asks for a narrower type.
- Every state is kept in memory.
- A run is shared between a process for each core once it has enough states at one
  depth to hand out, with the same result as one (`--workers 1` for one; `check()` uses one
  unless told). One process still keeps every state, so past four or so the gain is small. A model with `async` actions,
  one whose steps change something that can't be copied, and one whose state can't be handed to
  another process as it is (an object that holds a lock, a lambda, or an object of a class made
  inside a function), runs on one core and says so.

## Outside your program

- pyv runs on Python 3.13, 3.14 and 3.15. It reads Python's bytecode, which changes with every version, so an older or
  a newer one is refused when you install it. The free-threaded build (`python3.15t`) has not been tested.
- pyv is tested on macOS and Windows 11, and Linux should work as macOS does. On Windows the search
  runs on one core, there is no time limit on a call, and the order of sets of strings can differ
  from one run to the next.
- A model that writes a file stops with an error. Only Python's own ways of writing one are
  watched (`open`, `pathlib`, `os`, `shutil`, `tempfile`): a database driver or `sqlite3`
  writes without being seen.
- The network, a database, and what an installed package or a C extension keeps can't be
  rewound. A run that depends on one is caught by the two tests under [State](state.md),
  but not when every call that was made again happened to agree.
- Code that starts a process (`multiprocessing`, `os.fork`, `ProcessPoolExecutor`) stops the
  run. `subprocess` is not stopped: the command really runs, each time the call is made, and
  what it does is outside the state like any file.
- The clock stands still: `time.time()`, `monotonic()` and `perf_counter()` are the same moment
  while the file loads and in every call. Inside a call it moves in one case: a wait with a time
  limit (`event.wait(1)`, `queue.get(timeout=1)`) that runs out moves it to the moment the wait
  was to end, for every thread, so a loop that waits until a deadline gets there. `time.sleep` moves it too, and
  takes no real time, in a step that has started no thread. After that it doesn't: a loop in a thread that sleeps until
  a deadline is reported as one that never ends. The next call starts from the same moment again, and "Assumed, not checked" says so, unless the
  state kept a time read after the wait: then the clock goes on from there, and is listed with
  the state as `the clock`. An action that keeps the time after such a wait each time it is called
  has no end of states, so bound how often it is called. To let time pass between calls, write an action that
  calls `pyv.advance(seconds)`: the clock is later from there on, and is listed with the state as `the clock`. Bound it with
  `@assume.within`, such as `return time.time() < start + 60`, or the states have no end. It is refused in a model with `async`
  actions, where timers move the clock, and in a step that has started threads. A library that
  took the clock when it was imported (`from time import monotonic`, `timer=time.monotonic` as a
  default) gets the same fixed answer. `datetime.now()`, `utcnow()` and `today()`, `date.today()`, and `time.localtime()`,
  `gmtime()`, `ctime()`, `asctime()` and `strftime()` without a time follow the same clock. `time.process_time()`, `thread_time()`
  and `clock_gettime()` don't.
- Random numbers (`random`, `uuid4`, `secrets`, `os.urandom`) come from a fixed row. Each call
  that draws any moves on to the next numbers, so two calls in a row get different ones, and a
  call made again from the same state gets the same ones. Where the run is in the row is kept
  with the state but doesn't tell two states apart, so code that branches on a random number
  is checked for the numbers it was dealt, not for every number.
- On Windows, an event loop that a step runs is asyncio's selector loop while pyv checks, not the usual
  proactor loop. That one can't start subprocesses.
- The time limit on a call is kept with a timer signal, so there is none on Windows, when
  `check()` is called from a thread other than the main one, or when the program already uses
  `SIGALRM`. A call that catches every exception in a loop (`except BaseException`) can't be
  stopped: pyv exits with an error after three times the limit.
- One check runs at a time in a process: a `check()` made from a second thread waits for the first.
  While one runs, the program's other threads see the clock stand still, and one that writes a file
  stops the check.

## State

- State may hold numbers, strings, bytes, booleans, `None`, enums, decimals, fractions, dates
  and times, ranges, compiled patterns, lists, tuples, sets, dicts, the `collections` kinds
  (`deque`, `defaultdict`, `OrderedDict`, `Counter`, named tuples), `bytearray`, `array`,
  `io.StringIO` and `BytesIO`, `random.Random`, exceptions, classes, functions, weak
  references and the `weakref` collections, dataclasses and objects, with `__slots__` or
  without, and classes of yours that add to a built-in type. A value may hold itself. One
  nested thousands deep is an error. A thread, a `memoryview`, an open file or socket, and
  an object of a class written in C that pyv doesn't know can't be copied, and a generator
  or one of Python's own iterators can't be rewound: [State](state.md) says what happens to each.
- A function or class kept in a variable is the same object in every state. What a function
  made inside another carries with it is compared, and not put back.
- The order a set gives its items in is part of the state. For a set of strings it follows
  Python's hash seed: the `pyv` command runs with `PYTHONHASHSEED=0` unless you set one, so a
  result can be had again, and tries a pass that may rest on the order with seeds 1 and 2 as well (`--hash-seeds`). A pass says which seed it was found with, under "Assumed, not checked",
  when the state has such a set, a function of yours makes one, or the model imports an installed
  library, whose own sets pyv can't see into. Another order can break a rule, so three are not all of them. `check()` called from your own program uses the seed that program runs with. For a
  set of objects without a `__hash__` of their own the order follows where they are in memory,
  which stays the same during a run. A set is put back in the order it had, whatever was added
  to it and taken out before. In the rare case that pyv finds no way to build that order, the
  set is fine until a call changes it; then the run stops and says so.
- A library object that counts as it goes (hits and misses of a cache, a version number
  bumped by every change) makes every state a new one, as a counter of your own would: bound
  the model, or leave the counter out with `@assume.view`.
- `functools.lru_cache` on a function of yours counts hits and misses only when the file that
  makes the cache reads `cache_info`; without that, `cache_info()` is an error rather than a
  count that makes every state new. A cache made by code that isn't yours keeps Python's own.
- On a module that isn't yours, an attribute that a call sets is state, and a list or dict
  that it changes in place is not. A model that replaces a built-in pyv itself uses, such as
  `len`, breaks the run.
- A `ContextVar` with no default can't be put back to having no value: a model that sets one
  stops with an error. In a model with `async` actions each task has its own copy of the
  context variables, as it does in asyncio. A `threading.local` is followed as the main
  thread sees it.
- `sys.path` is not followed as state. A logger kept in a variable is the same logger in every
  state; its level, handlers and flags are put back, and what a handler has written is not.
- `type(module) is types.ModuleType` is false while a check runs, for modules pyv watches for
  writes; `isinstance`, `module.__class__` and how the type prints are as usual.
- With more than one process, an object a call makes is not the same object (by `id()`) in
  another process; objects that were there before the run are.

## Finalizers

- An object that refers to itself goes when Python next collects garbage, which can be in a later call. When its
  `__del__` changes the state, the run can stop with two results for one call.

## Imports

- A module that a call imports for the first time, and that changes what the call does, stops the run. Import it
  at the top of the model's file.

## Assumptions

- `assume(condition)` inside an action is an error, not a way to skip a call as in property-based testing: write
  `if not condition: return`.

## Logging

- What is logged while a check runs, where the model sets up no logging, isn't printed: the search makes
  each call many times. `logging.basicConfig()` at the top of the file prints it all.

## Threads

- The threads a step starts are run in every order when there are at most 2,000 that can
  end differently. Past that they are run with up to two switches away from a thread that
  could have gone on (`--max-switches`), which finds most races but not one that needs
  three, and the result says so.
- Threads are stopped only in your own files. A race that needs a switch in the middle of a
  library function is not found, and the result says that library code ran in one piece. `--step-into PACKAGE` stops
  threads inside an installed package too. Parts of one that are written in C still run in one piece.
- A thread never outlives its step: one that is still running when the call returns is run
  to its end before the next step, so a race between threads of two steps is not found. A daemon
  thread that still waits then is ended, and a later step can't wake it. Handing work to an event loop
  that such a thread ran is refused.
- An event loop that a step runs with `asyncio.run` waits for its own threads and timers. One that also
  waits for a socket or a process waits for real, and other threads of the step stand still meanwhile.
- A pool gives each piece of work a new thread, so data one leaves in a `threading.local` for the
  next is not found.
- An object reached two ways, as `obj.field` and through `vars(obj)` or `globals()` kept in
  a variable, is not seen as one thing by the search for orders that can end differently.

## Async

- Threads in a model with `async` actions are refused. A function handed over with
  `to_thread` or `run_in_executor` runs in one piece. When a library starts the thread, as `anyio`
  does, call it with `asyncio.run` in an action that is not `async`.
- Code that sets a task factory or starts a task with `eager_start` is refused.
