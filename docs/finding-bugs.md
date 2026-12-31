# Finding bugs in libraries

pyv has been used in several rounds to look for bugs in open-source libraries and in CPython's standard
library. More than 200 were found, and [173 of them are listed](https://github.com/KyranTanDev/pyv/blob/main/examples/bugs-found.md), each with a
script that shows it. This page describes the methods that found them, and how each search was kept small
enough to finish.

[Modelling existing code](checking-real-code.md) covers the structure of a model and the choice of its
limits, and comes first.

## Procedure

1. **Read the documentation.** List what it promises, in its own words.
2. **Read the code** for places where a promise could fail.
3. **Write one small model for each promise.** Start with a few values, two threads or tasks, and three
   calls.
4. **Run it.** If it takes more than about a minute, [make it smaller](#keeping-the-search-small).
5. **On a pass, break a copy of the library on purpose.** The model must then fail.
6. **On a violation, repeat the steps in plain Python**, without pyv, on the unmodified library.

## Where rules come from

| Source | Rule |
| --- | --- |
| Documentation or a docstring | The sentence itself, such as "blocks until a connection becomes available" |
| A standard the code follows | The section of the RFC |
| A simpler equivalent | The same answers as `list`, `dict`, `BytesIO` or a function of `itertools` |
| The same library | `get_many` agrees with `get`. Reading back what was written gives the same value |
| General rules | See below |

These general rules apply to most libraries, and found many of the bugs:

- A call that raises leaves everything as it was.
- Nobody waits while what they wait for is free.
- What is taken is given back, whoever is cancelled.
- Splitting the input into pieces doesn't change the result.
- Two objects made separately don't affect each other.
- What is saved can be read back, and what one command writes, the next one accepts.
- Two ways to ask for the same thing give the same answer: an option and a setting, `get` and `get_many`.
- An object that is used again behaves as it did the first time.

These rules need no knowledge of the code. In one round the rules were written from the documentation,
**before reading the code**. That round found 42 more bugs, in CPython, pip and the tools around it.

## Which values to try

Ordinary values were enough for most of those bugs:

| Kind | Values |
| --- | --- |
| Size | Nothing, one, two, and one more than a limit |
| Text | `""`, a space, a line break, a quote, a backslash at the end, `é`, a name that differs only in case |
| Encoding | UTF-8 and one that Python handles in separate code, such as `shift_jis` |
| Numbers | `0`, `-0.0`, a negative one, one just past a limit |
| Repeats | The same value twice, and two equal values such as `1` and `True` |
| Structure | One thing inside another of the same kind |
| Use | The same object again, after an error and after it is closed |

## Keeping the search small

| Method | Example | Size of the search |
| --- | --- | --- |
| Small numbers | `simpy.Container`: amounts of 1 and 2, a capacity of 3, three requests | 382 states, 1 s |
| Compare inside the action, and store nothing | waitress: 10 requests, each cut in three at every place | 4,740 calls, 1 state, 2 s |
| A whole history as one action, with one failure | SQLAlchemy's pool: four operations, seven kinds of failure, four moments | 2,268 calls, 5 s |
| One setting for each run | cronsim: one time zone and one clock change | 397 states, 28 s |
| Three calls, replayed on a new object | `gzip` against `BytesIO` | 18,279 states, 52 s |
| Two threads, one call each | pykka: two calls of `stop()` | Deadlock after 12 s |
| Names of helpers start with `_` | `asyncio.TaskGroup` in cleanup code | 32 states. 38,086 when the helpers were public |

The times are for one core.

**Raise one limit at a time**, and only after a pass. A larger model is slower to run and harder to read,
and most of the bugs needed very little: two or three calls, or two threads.

## Patterns

### A call that fails halfway

A method that changes two things can fail between them. Pass it a value that makes it fail, catch the
exception, and compare with a reference that didn't change.

```python
# ranking.py
import bisect


class Ranking:
    """Names with a score each, kept in order of score."""

    def __init__(self):
        self.scores = {}
        self.order = []

    def set(self, name, score):
        if name in self.scores:
            self.order.remove((self.scores[name], name))
        self.scores[name] = score
        bisect.insort(self.order, (score, name))
```

```python
# ranking_model.py
from typing import Literal

from pyv import invariant

from ranking import Ranking

ranking = Ranking()
expected = {}


def set_score(name: Literal["ann", "bob"], score: Literal[1, 2, "x"]):
    try:
        ranking.set(name, score)
    except TypeError:
        return  # refused, so nothing may have changed
    expected[name] = score


@invariant
def holds_what_was_accepted():
    return ranking.scores == expected


@invariant
def lists_every_name_once():
    return sorted(name for _, name in ranking.order) == sorted(ranking.scores)
```

```text
$ pyv ranking_model.py
Violation: holds_what_was_accepted is violated (after 2 steps)

  1. start                  ranking = Ranking(scores={}, order=[]), expected = {}
  2. set_score('ann', 1)    ranking = Ranking(scores={'ann': 1}, order=[(1, 'ann')]), expected = {'ann': 1}
  3. set_score('bob', 'x')  ranking = Ranking(scores={'ann': 1, 'bob': 'x'}, order=[(1, 'ann')])
```

`"x"` can't be ordered among numbers. The call raises after the score is stored, and `bob` is in one half
of the object only. With the scores `1` and `2` alone, the model passes.

`ValueSortedDict` of sortedcollections has this fault. The same method applies to a rejected header, a
callback that raises, a `close()` that fails and a file that is shorter than expected.

### A task cancelled at any moment

Start the tasks inside one action, let them run for `pauses` turns, and cancel one. The parameter covers
each moment in turn.

```python
# slots.py
import asyncio


class Slots:
    """At most `free` holders at once. The others wait their turn."""

    def __init__(self, free):
        self.free = free
        self.waiting = []

    async def take(self):
        if self.free:
            self.free -= 1
            return
        turn = asyncio.get_running_loop().create_future()
        self.waiting.append(turn)
        await turn

    def give_back(self):
        while self.waiting:
            turn = self.waiting.pop(0)
            if not turn.cancelled():
                turn.set_result(None)  # hands the slot over
                return
        self.free += 1
```

```python
# slots_model.py
import asyncio
from typing import Literal

from pyv import assume

from slots import Slots


async def _use(slots):
    await slots.take()
    try:
        await asyncio.sleep(0)  # the work
    finally:
        slots.give_back()


@assume.max_calls(1)
async def cancel_the_second(pauses: Literal[0, 1, 2, 3]):
    slots = Slots(1)
    users = [asyncio.create_task(_use(slots)) for _ in range(2)]
    for _ in range(pauses):
        await asyncio.sleep(0)
    users[1].cancel()
    await asyncio.wait(users)
    assert slots.free == 1
```

```text
$ pyv slots_model.py
Violation: cancel_the_second(1) resumes [task 1] raised AssertionError (after 7 steps)
```

The first user hands its slot to the second, which is cancelled before it wakes. Nobody has the slot, and
nobody gives it back. `take` has to catch the cancellation and pass the slot on.

The asyncio connection pool of redis-py loses a wake-up in this way, and the next task waits beside a
free connection. A failed call to an outside service is tested with
[`pyv.environment`](outside-services.md#pyvenvironment).

### Input in pieces

`Literal` can't hold a list or a dict. [`@assume.values(rows=[[], [1, 2]])`](decorators.md#assumevalues) lists
such values for a parameter.

A parser that is fed from a network must give the same result wherever the data is cut. One action
compares the whole with the parts, and there is no state.

```python
# lines.py
import re


class LineReader:
    """Splits text into lines, which end in \\r\\n, \\r or \\n."""

    def __init__(self):
        self.rest = ""

    def feed(self, text):
        *lines, self.rest = re.split("\r\n|\r|\n", self.rest + text)
        return lines
```

```python
# lines_model.py
from typing import Literal

from lines import LineReader

Piece = Literal["a", "\r", "\n"]


def cut_in_two(pieces: tuple[Piece, Piece, Piece], cut: Literal[1, 2]):
    text = "".join(pieces)
    whole, parts = LineReader(), LineReader()
    assert parts.feed(text[:cut]) + parts.feed(text[cut:]) == whole.feed(text)
```

```text
$ pyv lines_model.py
Violation: cut_in_two(('a', '\r', '\n'), 2) raised AssertionError (after 1 step)
```

A cut between `\r` and `\n` gives an extra empty line. The values are the pieces that matter to the
parser, and not single letters of the alphabet.

The related method for protocols joins both ends in one model. One end's output is the other end's input,
and the rule is that what was sent is what arrives.

### An object that can't be state

Generators, open files and compressors can't be copied, and neither can an object that holds one. Keep a
list of the calls instead, and make them all again on a new object at every step.

```python
# peeking.py
from itertools import islice


class Peeking:
    """Reads items from any iterable, and can look at the next one first."""

    def __init__(self, items):
        self.items = iter(items)
        self.seen = []

    def peek(self):
        if not self.seen:
            self.seen = list(islice(self.items, 1))
        return self.seen[:]

    def read(self, count):
        seen, self.seen = self.seen, []
        return seen + list(islice(self.items, count))
```

```python
# peeking_model.py
from typing import Literal

from peeking import Peeking

ITEMS = [1, 2, 3, 4]
LIMIT = 3

calls = []


def _call(name, *args):
    if len(calls) == LIMIT:
        return
    calls.append((name, *args))
    real, position = Peeking(ITEMS), 0
    for name, *args in calls:
        got = getattr(real, name)(*args)
        count = args[0] if name == "read" else 1
        assert got == ITEMS[position:position + count]
        if name == "read":
            position += count


def peek():
    _call("peek")


def read(count: Literal[1, 2]):
    _call("read", count)
```

```text
$ pyv peeking_model.py
Violation: read(1) raised AssertionError (after 2 steps)

  1. start    calls = []
  2. peek()   calls = [('peek',)]
  3. read(1)  (raised here)

Where it happened:
  peeking_model.py:20 in _call: assert got == ITEMS[position:position + count]
  where got = [1, 2], ITEMS[position:position + count] = [1]
```

After `peek`, `read(1)` returns two items. Every list of calls is a separate state, so `LIMIT` has to
stay at about 3 or 4.

### Code that writes files

pyv stops at a call that writes a file, since it can't undo one. Let another process do the writing, in a new
folder each time, and check what it gives back:

```python
# notebook.py
def save(path, notes):
    path.write_text("".join(f"{name}={text}\n" for name, text in notes.items()))


def load(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines())
```

```python
# notebook_run.py
import json
import sys
import tempfile
from pathlib import Path

import notebook

notes = json.load(sys.stdin)
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "notes"
    try:
        notebook.save(path, notes)
        result = notebook.load(path)
    except Exception as error:
        result = repr(error)
print(json.dumps(result))
```

```python
# notebook_model.py
import json
import subprocess
import sys
from pathlib import Path
from typing import Literal

SCRIPT = Path(__file__).with_name("notebook_run.py")


def _saved_and_loaded(notes):
    command = [sys.executable, str(SCRIPT)]
    done = subprocess.run(command, input=json.dumps(notes), capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def save_then_load(name: Literal["a", "é", "a b"], text: Literal["", "x", "x y", "x\ny"]):
    notes = {name: text, "last": "z"}
    got = _saved_and_loaded(notes)
    assert got == notes
```

```text
$ pyv notebook_model.py
Violation: save_then_load('a', 'x\ny') raised AssertionError (after 1 step)
```

A note that holds a line break is written as two lines. pyv doesn't undo what the other process does, so it must leave
nothing behind. To check several calls in a row, keep the list of calls as state, as in the example before this one, and
send the whole list.

Each call starts a Python process, which takes about 0.05 seconds. For thousands of calls, keep one process running and
send it one line at a time.

### A race inside a library

pyv switches threads only in the project's own files. To look inside an installed package, name it:

```shell
pyv model.py --step-into prometheus_client --max-switches 1
```

One of Python's own modules can't be named. Copy it into the folder of the model under another name, and import the copy.

This class has the fault that prometheus-client's `Enum` has:

```python
# gauges.py
registry = []


class Gauge:
    def __init__(self, start):
        registry.append(self)
        self.value = start


def report():
    return [gauge.value for gauge in registry]
```

```python
# gauges_model.py
import threading

import gauges


def report_during_creation():
    gauges.registry.clear()
    threads = [
        threading.Thread(target=gauges.Gauge, args=(0,)),
        threading.Thread(target=gauges.report),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
```

```text
$ pyv gauges_model.py --max-switches 1
Violation: report_during_creation() [threads 0 1 2 1 0] raised AttributeError: 'Gauge' object has no attribute 'value', in a thread it started (after 1 step)
```

The gauge is listed before it has a value. Start with `--max-switches 1`, which needs far fewer orders.
It is enough for all seven thread races found in pykka, dogpile.cache, pyrate-limiter and
prometheus-client. With `0`, the model above passes.

An exception that a package raises is reported, also with `--step-into`. In a copied file it counts as the model's own,
and is taken for a refused call: run a copy with `--crashes`.

## Kinds of bugs found

| Kind | Method | Limits | Examples |
| --- | --- | --- | --- |
| A failed call leaves a change behind | A value or callback that fails, then a comparison with the state before | 1 to 3 calls, one failure | **traitlets:** a failed `hold_trait_notifications` restores a value the object never had<br>**CPython `tarfile`:** after a failed `addfile()`, a later member is lost<br>**werkzeug:** a rejected `Headers.setlist` has already removed the old values |
| Lost or repeated on cancellation | Cancel at each `await` | 2 or 3 tasks, one cancelled | **redis-py:** a task waits beside a free connection<br>**CPython `asyncio.TaskGroup`:** a failure in cleanup code cancels the task a second time<br>**aioitertools:** `as_generated` ends normally when cancelled |
| Waiting while something is free | A rule on the head of the queue, or the deadlock check | 3 requests, or 3 tasks | **simpy:** after the first `Container` request is cancelled, the next one stays<br>**aiorwlock:** readers behind a cancelled writer stay blocked<br>**aiocache:** `maxsize` removes a lock, and its waiters wait for the whole lease |
| Races between threads | Two threads, one call each, with `--step-into` the library. For one of Python's own modules, a copy of it | `--max-switches 1` | **limits:** two threads both pass a limit of 1<br>**dogpile.cache:** `get_or_create_multi` repeats the work in each waiting thread<br>**pykka:** `stop()` waits for ever when the actor stops at that moment |
| Differs from what it imitates | The same calls on a `list`, a `dict` or a set | 2 or 3 values, up to 4 calls | **boltons:** `OrderedMultiDict.popitem()` leaves the key half removed<br>**pyrsistent:** slices of `pdeque` differ from slices of a list<br>**aioitertools:** `sum` changes its start value |
| Equal values taken for the same | Values that are equal but differ, such as `1` and `True` | 2 items | **simpy:** `FilterStore.get` returns one item and removes another<br>**CPython `plistlib`:** `-0.0` becomes `0.0` |
| Wrong at the limit | Sizes just below, at and above the limit | A limit of 4 or 8 bytes, or 1 or 2 resources | **websockets:** with compression, a message within `max_size` is refused<br>**waitress:** a body of exactly the maximum size is refused<br>**kombu:** a pool made smaller while in use stays above its limit |
| The two ends disagree | Both ends in one model | 2 messages, up to 5 calls | **wsproto:** the server uses a smaller window and never announces it<br>**websockets, wsproto:** a compressed block marked as final breaks the next message |
| Wrong as time passes | The time as a variable that an action moves on, started near the edge | 3 hours around a clock change, or 3 calls | **cronsim:** `next()` returns a time before the start when clocks go back<br>**aiocache:** `multi_cached` restarts the expiry of values it only read |
| Two things in one step | Two inputs in one call, not in two | 2 of 7 values | **CPython `http.cookiejar`:** a cookie set and deleted in one response survives |
| State shared by mistake | Two objects from the same source, used in turn | 2 objects | **reactivex:** one `replay()` operator mixes two sources<br>**injector:** `threadlocal` confuses classes with the same `repr` |

## When it passes, or doesn't finish

- **Break a copy of the library on purpose, within the limits of the model.** One model of a list didn't notice a broken
  `insert`, since it never tried it on a list of two or more. The limit was raised, and it did.
- **A search that ran out of time says nothing**, also when it shows no violation. "1 state, 0 steps deep" means that it was
  still in the first calls.
- **Leave out a known failure narrowly**, by its exact values, and run again. `--keep-going` leaves out the whole action, and
  with it the other failures of that action.
- **Many starting values cost depth.** With 300 of them, the search ran out of time before the third call. Split the model.

## What the limits hid

A pass covers only what was searched. In these cases one limit or setting decided the result:

| Model | Passed with | Failed with |
| --- | --- | --- |
| `http.cookiejar` | One cookie in each response: 3,568 states | Two cookies in one response, after 1 step |
| cronsim, walking over a clock change | The clock change in New York: 397 states | The half-hour change on Lord Howe Island, after 1 step |
| python-statemachine, a cancelled call | `StateMachine`: 1,801 states generated | `StateChart`, after 1 step |
| pykka, `broadcast` while an actor stops | The default options, with a note about a `raise` | `--crashes` |

A rule can be too weak as well. The first models of `asyncio.Barrier`, `asyncio.Semaphore` and
pyrate-limiter's bucket all passed with the library broken on purpose, and had to be changed.

## Confirming a violation

A violation can also come from the model, and the first one often does: a wrong reference, or a rule that promises more than
the documentation. Before calling it a bug in the library:

1. **Repeat it in a plain Python script**, with public calls only and the installed package.
2. **Look for the reason it is allowed.** It may be documented, intended, or misuse.
3. **For a race, say whether it was forced.** A script can hold the moment open with a `threading.Event`.
   Then count how often it happens without that: one hang in pykka occurred 0 times in 48,504 attempts at
   Python's normal settings, and the repeated work in dogpile.cache occurred in every waiting thread.
4. **Correct a copy and run the model again.** It should pass.

More detail, with templates for each method: [finding bugs in a library](llms/finding-bugs.md).
