# Finding bugs in a library

A procedure for finding bugs in an existing library or module with pyv. It comes from several rounds
that found more than 200 bugs in open-source libraries and CPython's standard library;
[173 of them are listed](https://github.com/KyranTanDev/pyv/blob/main/examples/bugs-found.md), each with a script. Counts and times below are from
those models, run with `--workers 1`.

Read first: [Getting started](getting-started.md), [Search size](search-size.md) and, for the area,
[Threads](threads.md) or [Async](async.md).

## Procedure

1. **Collect promises.** Read the docs, docstrings, type signatures, changelog and any standard the
   code names. Write each promise down with its source. A bug is a broken promise, not behaviour you
   dislike.
2. **Read the code for suspects.** Look for: two writes with something between them that can raise;
   an `await` or a lock release between a check and its use; an object published before it is
   finished; a lookup by `==`, `repr` or `id`; `>=` against a documented maximum; a cache or counter
   made once and shared; a method inherited from a base class that doesn't know a new field; an
   `except` narrower or wider than what can be raised.
   Or skip this step on purpose: see [Rules before code](#rules-before-code).
3. **Pick one promise and one model shape** from the table below.
4. **Run it small:** `pyv model.py --workers 1 --max-states 50000 --max-time 60`.
5. **Violation:** go to [Confirming](#confirming). `--keep-going` looks past it for others.
6. **Pass:** break a copy of the library, or patch it in memory, and run again. If it still passes,
   the model is too weak: fix the rule or the values, not the limits. If it fails, raise one limit
   once, then go to the next promise.
7. **Exit status 2, or no end:** nothing was established. Shrink the model ([order
   below](#when-a-search-is-too-large)).

## Rules before code

In one round the rules and values came from the documentation, and the source was opened only after a violation, with a
few exceptions. It gave 42 bugs in CPython, pip and the packaging tools. Use it when a library is large, well
tested, or tempts you to model what you have just read.

1. Write in a file, before the model: the rule, the sentence it comes from, the values, the time. Note there anything
   you already suspect or remember from the issue tracker.
2. Choose values by kind, not by what the code looks like:
   - size: 0, 1, 2, one past a limit
   - text: `""`, space, line break, quote, trailing backslash, `é`, other case, path with a space
   - encodings: UTF-8, and one with a codec of its own such as `shift_jis`
   - repeats: twice the same, equal but different, one inside another of its kind
   - use: the same object again, after an error, after close
3. Run. On a violation, suspect your reference first: most first violations were faults in the model.
4. Leave out what you understood by its exact values, and run again until the model passes or the time is up.
5. Break the library in a copy. The model must fail.

Rules that found most: read back what was saved; one tool accepts what the other wrote; two routes to one result agree;
a reused object behaves like a new one; sibling options treat the same case alike.

## Which model to write

| The code under test | Shape | Skeleton |
| --- | --- | --- |
| Object with plain data (cache, set, queue, pool) | The object and a reference as state, one action per method | [Reference](#reference) |
| Object pyv can't copy (holds a generator, file, socket, compressor or `itertools.count`) | A list of calls, replayed on a new object | [Replay](#replay) |
| Function, or parser fed in pieces | One action, `assert` inside, no state | [One-shot](#one-shot) |
| Objects made during the run that can't be state (a checked-out connection) | One action whose parameters are the whole history | [History](#history) |
| `async` code | Real tasks inside one action, a parameter for the moment of the cancel | [Cancel](#cancel) |
| Calls to a database or service | `pyv.environment` on a stand-in, `--max-faults 1` | [Async](async.md#stand-ins-for-the-outside-world) |
| Code that writes files, or a command-line tool | One action that sends its input to another process | [Files](#files) |
| Thread-safe class | Two threads started and joined in one action, run with `--step-into` the library. A copy only for Python's own modules | [Threads](#threads) |
| Expiry, rate limits, schedules | The time as a variable, moved on by an action | [Time](#time) |
| Client and server, sender and receiver | Both in one model, the bytes between them as state | [Two ends](#two-ends) |

## Limits to start from

| Limit | Start | Raise when |
| --- | --- | --- |
| Values per parameter | 2, plus 1 that fails or sits on a boundary | A branch in the code needs a third |
| Capacity | 1 or 2 | The code treats 1 specially |
| Items or calls | 3 | It ends in seconds. Go to 4, seldom further |
| Lists and dicts | 2 or 3 | `Literal` can't hold them: `@assume.values(items=[[], [1], {"a": 1}])` |
| Replayed calls | 3 | As above. Each list of calls is its own state |
| Tasks | 2 users, plus 1 that cancels | The promise is about who comes next: use 3 |
| Threads | 2, one call each | Seldom. Three on one lock may reach 10,000 orders and stop |
| `--max-switches` | 1 | It passes and a broken copy fails: use 2, then the default. 0 is no use: it misses every race that needs a thread to be stopped midway |
| Failures in one run | 1 | The promise is about recovery from a second one |
| Time | A few steps before the edge to a few after it | The code has a second edge |
| `--max-states` | 50000 | The search grows slowly near the end |

Always go past a constant in the code: with a maximum of 2, use 3 keys.

## When a search is too large

In this order:

1. Read `actions:`. A helper without a leading `_` is an action. In a model of `asyncio.TaskGroup`,
   two public helpers took the search from 32 states to 38,086.
2. Take results, logs and counters out of the state. Compare inside the action instead. An action
   with an `assert` and no state is called once for each input; with the result kept as state, every
   input is tried again from every result.
3. Split by concern: one model for each promise, one variant for each run. pyv has no option that
   passes a setting to a model, so read it from `os.environ` in the file.
4. Fewer values. Take the ones the code can tell apart, not neighbours of each other.
5. Start near the edge: nearly full, one step before expiry, a tree about to split.
6. `@assume.max_calls(1)` on an `async` action, or `if len(calls) < 3` in a replay.
7. `@assume.view` that gives every field the library keeps, in order, without identities. Leave out
   only what no rule or later call reads.
8. For threads, two of them, less work in each, and then `--max-switches 1`. Orders with one switch
   are tried early without it, so what it shortens most is a pass.
9. Put one-shot actions in a file without state variables. Beside one, they are tried again from every state.
10. Fewer starting values. 300 of them used up the time before the third call.
11. Give up on a copied `ThreadPoolExecutor` or `multiprocessing.pool`: one job didn't finish in 80 s. Model the code that uses
    it, with two threads of your own.

| Model | Limits | Size | Result |
| --- | --- | --- | --- |
| simpy `Container` | Amounts 1 and 2, capacity 3, 3 requests | 382 states, 1 s | Violation, 5 steps |
| redis-py asyncio pool | 1 connection, 3 users, 1 cancel, 1 token change | 351 states, 1 s | Deadlock, 9 steps |
| `asyncio.TaskGroup` | 1 worker, 1 cancel, 1 or 2 groups | 32 states, 1 s | Violation, 8 steps |
| kombu `Resource` | Limit 2, made 1 | 43 states, under 1 s | Violation, 5 steps |
| tarfile, replayed | Up to 4 members, 1 failing | 506 states, under 1 s | Violation, 2 steps |
| waitress parser, one-shot | 10 requests, two cuts each | 4,740 calls, 2 s | Pass |
| SQLAlchemy `QueuePool`, history | 4 operations, 7 kinds of failure, 4 moments | 2,268 calls, 5 s | Pass |
| `gzip` against `BytesIO`, replayed | 3 calls | 18,279 states, 52 s | Pass |
| apscheduler | 2 jobs, 3 minutes | 8,251 states, 51 s | Pass |
| limits, threads | 2 threads, 1 call each, `--max-switches 1` | 4 s | Violation |

## Skeletons

`lib` stands for the library. Use its real, unmodified code except where a skeleton says otherwise.

### Reference

One action changes both. A call that raises must change neither, so this shape also finds calls that
fail halfway:

```python
from typing import Literal

from lib import Thing
from pyv import invariant

thing = Thing()
expected = {}


def put(key: Literal["a", "b"], value: Literal[1, 2, "x"]):   # "x" makes the library raise
    try:
        thing[key] = value
    except TypeError:
        return                                               # refused: expected stays as it was
    expected[key] = value


@invariant
def same_items():
    return dict(thing.items()) == expected and len(thing) == len(expected)
```

- Catch the exact exception you expect. Any other that Python raises is a violation, which you want.
  One that the model's own files raise with `raise` counts as a refused call: run with `--crashes`
  when library code is copied beside the model.
- Read through every public way in: `len`, iteration, `in`, lookup, `copy`, the inverse or view. Two
  halves of an object that disagree are a common fault.
- Include equal values that differ (`1`, `True`, `1.0`; `0.0`, `-0.0`; two objects that compare
  equal) and compare with `is` or `repr`.
- If a rule changes the object by reading it (a lazy cache), do the comparison in an action.

### Replay

```python
calls = []
DEPTH = 3


def _call(target, name, args):
    try:
        return getattr(target, name)(*args)
    except Exception as error:
        return type(error).__name__


def _add(*call):
    if len(calls) < DEPTH:
        calls.append(call)


def read(count: Literal[0, 1, 5]): _add("read", count)
def readline(): _add("readline")


@invariant
def same_answers():
    real, want = _make(), io.BytesIO(DATA)                    # new objects each time
    return all(_call(real, n, a) == _call(want, n, a) for n, *a in calls)
```

It loses the merging of equal states, so `DEPTH` stays at 3 or 4. If the object's fields can be
read, an `@assume.view` that rebuilds it and returns them merges the states again (pygtrie, 4 calls:
1,047 states).

### One-shot

```python
def split(text: tuple[Piece, Piece, Piece], cut: Literal[1, 2]):
    data = "".join(text)
    parts = _feed(data[:cut], data[cut:])
    assert parts == _feed(data), (data, parts, _feed(data))
```

`Piece` lists what the parser tells apart (`"\r"`, `"\n"`, a boundary, a letter). The last line of a
trace is only `(raised here)`. The report shows the values a failed `assert` compared when they are plain
names (`assert parts == whole`), and not when it calls something, so put those in its message. The same shape
serves round trips (`loads(dumps(x)) == x`) and laws (`a & b == b & a`).

### History

```python
def history(a: Op, b: Op, c: Op, d: Op, fault: Fault, at: Literal[0, 1, 2, 3]):
    pool, held = _new_pool(), []
    for i, op in enumerate((a, b, c, d)):
        _fail_next(fault if i == at else None)
        _do(pool, held, op)
        assert pool.checkedout() == len(held), pool.status()
    # afterwards the pool must still give out all it has
```

One call is one run, and at most one operation fails in it. The last check, that the object still
works, finds what was lost.

### Cancel

```python
@assume.max_calls(1)
async def one_is_cancelled(victim: Literal[0, 1], pauses: Literal[0, 1, 2, 3]):
    lock = lib.Lock()
    tasks = [asyncio.create_task(_use(lock)) for _ in range(2)]
    for _ in range(pauses):
        await asyncio.sleep(0)
    tasks[victim].cancel()
    await asyncio.wait(tasks)
    assert not lock.locked()                                 # nobody holds it, so it is free
```

- `pauses` covers each `await`. Raise its largest value until the tasks are always done by then.
- `_use` must give back what it took in a `finally`. If it doesn't, the violation is in the model.
- Variants: `asyncio.timeout` in place of `cancel`, a child that fails, a second waiter that must be
  served next, and cleanup code that awaits.
- A waiter that stalls shows as a deadlock, with no rule. Limit the actions with `@assume.max_calls`
  to no more than `--max-tasks`, or it is not reported.
- When a library's own object can be state, `cancel()` as a separate action covers every moment
  without `pauses`.

### Threads

```python
import threading

import lib


def two_calls():
    thing, results = lib.Thing(limit=1), []
    threads = [threading.Thread(target=lambda: results.append(thing.acquire())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False, True], results
```

`pyv model.py --workers 1 --max-switches 1 --step-into lib`

- Without `--step-into`, code in `site-packages` runs in one piece, and a race inside it is not found. For one of
  Python's own modules, copy the file beside the model under another name and import that.
- Make the object inside the action, so that each order starts from the same place.
- Pairs worth trying: the same call twice; use against close or stop; iterate against add; create
  against list.
- `--crashes` matters for a copied file: its own `raise` is otherwise a refused call, and only a note
  says so. With `--step-into` a package's `raise` is reported anyway. A model of `broadcast` in pykka passes without it and fails with it.
- The clock stands still, except when a wait with a time limit runs out, or at a sleep before any thread is started: see
  [Limitations](limitations.md#outside-your-program).

### Files

pyv stops at a write. `subprocess` isn't stopped, so do the writing there, in a new folder for each call:

```python
import json
import subprocess
import sys
from pathlib import Path
from typing import Literal

SCRIPT = Path(__file__).with_name("run.py")  # reads the input as JSON, works in a TemporaryDirectory, prints JSON


def _run(given):
    command = [sys.executable, str(SCRIPT)]
    done = subprocess.run(command, input=json.dumps(given), capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def save_then_load(name: Literal["a", "é", "a b"], text: Literal["", "x", "x\ny"]):
    assert _run({name: text}) == {name: text}
```

- The other process must start from nothing and leave nothing: pyv makes a call again to see that it repeats, and undoes nothing
  outside itself.
- Catch the library's exceptions in `run.py` and send them back as text. An error of the script itself must stay an error:
  `check=True`.
- For several calls, keep the list of calls as state ([Replay](#replay)) and send the whole list.
- A new process costs about 0.05 s. Above some thousands of calls, keep one running, and remember its answers by input.
- A slow tool can pass the limit of 10 s for a call: `--call-timeout 60`.
- `notebook_model.py` in [the guide](../finding-bugs.md#code-that-writes-files) is a whole example.

### Time

```python
from lib import TTLCache
from pyv import assume

now = 0
cache = TTLCache(ttl=2, clock=lambda: now)


@assume.within
def a_short_time():
    return now <= 4


def wait():
    global now
    now += 1


def get():
    loaded_at = cache.get("a", load=lambda: now)
    assert now - loaded_at < 2
```

Pass the clock in if the library takes one. If it reads the clock itself, through `time` or `datetime.now()`, write
`pyv.advance(1)` in `wait` instead, and bound it by the time: `return time.time() <= start + 4`. Include the
exact moment of expiry, where `<` and `<=` differ. For calendars, start a few hours before a clock
change and use zones that differ in kind: a change of half an hour, and one at midnight.

### Two ends

```python
def send(size: Literal[0, 4, 8], last: bool):
    if len(sent) < 4:
        client.send(b"x" * size, last)
        sent.append((size, last))


def deliver():
    server.receive(client.data_to_send())


@invariant
def legal_input_is_accepted():
    return server.error is None
```

Every message one end may send must be accepted by the other. Add actions that lose, repeat and
reorder what is in flight if the protocol allows it. Try each option of the handshake at both ends,
and each pair of implementations if there are two. Use [Replay](#replay) if an end holds a generator
or a compressor.

## Rules that apply to most libraries

| Rule | Check |
| --- | --- |
| A call that raises changes nothing | Compare with the reference after the `except` |
| Nobody waits while it could be served | `not (queue and free >= queue[0].amount)`, once nothing more is due to run |
| What is taken is given back | When no task is running, everything is free |
| An object still works after an error | Use it once more at the end of the action |
| The parts agree | `len(x) == len(list(x))`, `x.get(k)` against `k in x` |
| Bulk and single calls agree | `get_many([k])` against `get(k)` |
| Separate objects are separate | Two made from one factory, used in turn |
| Arguments aren't changed | Compare the argument with a copy after the call |
| Pieces don't matter | One-shot, above |
| Order doesn't matter where the docs say so | `a & b == b & a` |

## Kinds of bugs found

| Kind | Shape | Limits | Found in |
| --- | --- | --- | --- |
| A failed call leaves a change behind | Reference, history, replay | 1 to 3 calls, 1 failure | sortedcollections `ValueSortedDict` (refused value); traitlets `hold_trait_notifications` (wrong value put back); CPython `FileCookieJar.revert` (jar emptied), `tarfile.addfile` (later member lost), `minidom.insertBefore` (node removed), `SpooledTemporaryFile` (data lost); wsproto (refused call changes the handshake); SQLAlchemy (detached connection not closed when its rollback fails); werkzeug `Headers.setlist`; python-statemachine (work of a state stops when leaving it fails) |
| Lost or repeated on cancellation | Cancel | 2 or 3 tasks, 1 cancel | redis-py asyncio pool; CPython `asyncio.TaskGroup` (cancels twice); aioitertools `as_generated` (cancel swallowed); tornado `Lock`; httpcore (slot lost); python-statemachine (no state left) |
| Waiting while something is free | Reference with a rule on the head of the queue; deadlock | 3 requests | simpy `Container`; aiocache `cached_stampede` with `maxsize`; h2 (window lowered after data was acknowledged); aiorwlock (readers behind a cancelled writer) |
| Thread race | Threads | 2 threads, 1 call each, 1 switch | limits; tenacity (concurrent calls share one statistics dict); urllib3 (pool closed while a connection is discarded); dogpile.cache; pykka `stop`, `broadcast` and `get(timeout=)`; pyrate-limiter `buckets` and `blocking=False`; prometheus-client `Enum`; kombu `ChannelPool`; redis-py's blocking pool (3 threads, get and release block each other) |
| Differs from what it imitates | Reference, one-shot | 2 or 3 values, up to 4 calls | boltons `OrderedMultiDict.popitem`; pyrsistent `pdeque` and `plist` slices; multidict `==`; aioitertools `sum`; blinker `has_receivers_for` |
| Equal taken for the same | Reference, one-shot | 2 items | simpy `FilterStore`; aioitertools `groupby`; CPython `plistlib` (`-0.0`); injector `threadlocal` (same `repr`) |
| Wrong at the limit | One-shot, reference | Limit of 4 or 8 bytes, or 1 or 2 resources | websockets `max_size` with compression; waitress maximum body size; kombu pool made smaller while in use |
| Two ends disagree | Two ends, replayed | 2 messages, up to 5 calls | wsproto (window used and not announced); websockets and wsproto (block with the BFINAL bit) |
| Wrong as time passes | Time | 3 hours, or 3 calls | cronsim (four faults around clock changes); aiocache `multi_cached` (expiry restarted); expiringdict (`repr` of an expired item raises) |
| Several things in one input | One-shot, reference with two inputs in one call | Pairs of 7 values | CPython `http.cookiejar` (set and deleted in one response); waitress (`Connection: close, TE`) |
| Shared or dropped by mistake | Two objects from one source; operators of a subclass | 2 objects | reactivex `replay` and `ref_count`; pygtrie `PrefixSet` operators; boltons `LRU` copies; kombu `requeue` (copies to other queues); transaction (savepoint outlives its commit) |

## Confirming

A violation is a lead. It is a bug in the library only after all of these:

1. **Read the trace as a program.** Would a real caller make these calls? An action called at a
   moment the program never calls it, a helper that forgets to give something back, or a wrong
   reference is a fault in the model.
2. **Repeat it in plain Python**, in a file that doesn't import pyv, with public calls, against the
   installed package and not the copy.
3. **Try to refute it.** Search the docs, comments, changelog and tests for a sign that it is
   intended or a documented limit.
4. **For a race, force it and then don't.** Hold the moment open with a `threading.Event`, a slow
   stand-in or a slow callback, and say that you did. Then count it unforced over many attempts at
   the default switch interval, and report both numbers, even when the second is 0.
5. **Correct the copy** and run the model again. A pass shows the cause was understood. Look for
   what the correction breaks: a simple one for `TaskGroup` loses a real cancel.

Report the promise and its source, the steps, the model, the plain script with its real output, how
rare it is, and whether reading or pyv came first.

## What not to claim

- **"No bugs" from a pass.** Say what was covered: "2 threads, one call each, at most 1 switch".
- **Anything from exit status 2**, or from a run you stopped. The rest was not searched. "1 state, 0 steps deep" there means that
  the first calls hadn't all been made.
- **The number of calls as coverage**, when the action returns early for some values. Those are counted too.
- **That only pyv could find it**, when one call shows it. A loop over the same values would too. Say so. pyv adds most
  where the order of calls, tasks or threads decides.
- **A pass of a model that has never failed.** Break the code first. The first models of
  `asyncio.Barrier`, `asyncio.Semaphore` and pyrate-limiter's bucket passed with the library broken
  on purpose.
- **Thread safety**, when the library ran from `site-packages`. Read "Assumed, not checked".
- **That pyv found it**, when you saw it in the code and wrote the model to match.
- **That it happens in practice**, when you only forced it.
- **A rule taken from the code.** It confirms that the code does what it does.

One limit or setting decided the result in each of these:

| Model | Passed with | Failed with |
| --- | --- | --- |
| `http.cookiejar` | One cookie in each response, 3,568 states | Two in one response, 1 step |
| cronsim, walking over a clock change | New York, 397 states | Lord Howe Island, 1 step |
| cronsim, a job at a fixed time | Clocks forward, 25 states | Clocks back, 13 steps |
| python-statemachine, cancel | `StateMachine`, 1,801 states generated | `StateChart`, 1 step |
| pykka `broadcast` | Default options | `--crashes` |
