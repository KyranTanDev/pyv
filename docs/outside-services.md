# Stand-ins

A database, network or other service can't be saved and restored, so a model replaces it with a
stand-in: an object with the same methods that keeps its data in memory.

A stand-in is an ordinary class. An `await` that waits lets other tasks run during the call:

```python
class FakeDB:
    def __init__(self):
        self.data = {"stock": 1}

    async def get(self, key):
        await asyncio.sleep(0)
        return self.data[key]

app.db = FakeDB()
```

The functions below cover what an ordinary class doesn't. They are called at the top of the model's file.

| Function | Purpose |
| --- | --- |
| [`pyv.environment`](#pyvenvironment) | Makes the calls of a stand-in wait and fail |
| [`pyv.state`](#pyvstate) | Tracks an object kept by an installed package |
| [`pyv.bind`](#pyvbind) | Sets, tracks and restores a variable of another module |
| [`pyv.peek`](#pyvpeek) | Reads the result of an `async` call inside a rule |

[Time](#time) needs no stand-in.

## `pyv.environment`

```python
environment(stand_in, name=None)
```

Marks an object as an outside service and returns it. For each `async` call on the object, pyv tries
three outcomes:

| Outcome | Raises | Effect of the call |
| --- | --- | --- |
| Success | | Takes place |
| Failure before the call | `ConnectionError` | Doesn't take place |
| Failure after the call | `TimeoutError` | Takes place, though the caller sees an error |

Other tasks can run while the call is waiting. The methods themselves don't need to wait.

`name` is how the object appears in traces. `--max-faults` sets how many calls fail in one run: 1 by
default, and `0` for none.

```python
# orders_app.py
db = None


async def place_order(item):
    if await db.reserve(item):
        await db.save_order(item)
```

```python
# orders.py
import pyv
from pyv import assume, invariant

import orders_app


class FakeDB:
    def __init__(self):
        self.reserved = set()
        self.orders = set()

    async def reserve(self, item):
        if item in self.reserved:
            return False
        self.reserved.add(item)
        return True

    async def save_order(self, item):
        self.orders.add(item)


db = pyv.environment(FakeDB(), name="db")
orders_app.db = db
running = 0


@assume.max_calls(2)
async def customer_orders():
    global running
    running += 1
    try:
        await orders_app.place_order("seat")
    finally:
        running -= 1


@invariant
def nothing_is_reserved_for_nobody():
    return running > 0 or db.reserved == db.orders
```

```text
$ pyv orders.py
Violation: nothing_is_reserved_for_nobody is violated (after 3 steps)

  1. start                                                                                        db = FakeDB(reserved=set(), orders=set()), running = 0
  2. customer_orders() [task 1]                                                                   running = 1
  3. I/O answers [task 1]: db.reserve('seat') raised TimeoutError (injected, after the call ran)  (nothing changed)
  4. customer_orders() resumes [task 1]: the task ended with the injected TimeoutError            db = FakeDB(reserved={'seat'}, orders=set()), running = 0

Assumed, not checked:
  customer_orders is called at most 2 times
  no more than 1 call on a stand-in fails in one run (--max-faults)

Replay it: pyv orders.py --replay 'init 0; start customer_orders 0; settle 1 2; resume 1'
```

The reservation is saved, the caller receives a timeout, and the item stays reserved without an order.

## `pyv.state`

```python
state(value, name=None)
```

Adds a list, dict, set or object to the state, and returns it. Needed for data that an installed package
keeps for itself:

```python
pyv.state(queuelib.jobs, name="jobs")
```

Not needed for the model's own files, or for a library's object held in a variable of the model.

Without it, a change to such data may go unseen, and the check can pass wrongly. An unexpected
`1 distinct` in the last line of the output is a sign of this.

Numbers and strings can't be passed, because they are replaced and not changed in place. Use
[`pyv.bind`](#pyvbind) for those.

## `pyv.bind`

```python
bind(module, **names)
```

Sets each name in `module` to the given value, makes it part of the state, and restores it before every
call.

```python
pyv.bind(app, db=db)             # use a stand-in
pyv.bind(queuelib, count=0)      # track a number, starting from 0
```

For a stand-in in a project file, the assignment `app.db = db` is equivalent.

## `pyv.peek`

```python
peek(awaitable)
```

Runs an `async` call to its end and returns the result. Rules are ordinary functions and can't use
`await`:

```python
@invariant
def not_oversold():
    return pyv.peek(db.get("stock")) >= 0
```

No other task runs during the call, and it doesn't fail. A call that has to wait is an error. The
attributes of a stand-in can also be read directly, as in `db.data["stock"]`.

## Time

```python
advance(seconds)
```

While a check runs, `time.time()`, `time.monotonic()`, `datetime.now()` and the like all follow one clock, which stands
still between steps. An action that calls `pyv.advance` lets time pass:

```python
# sessions.py
import time

import pyv
from pyv import assume, invariant

LIFETIME = 60
START = time.time()
created = None
shown_at_age = 0


def log_in():
    global created
    created = time.time()


def show_page():
    global shown_at_age
    if created is not None and time.time() - created <= LIFETIME:
        shown_at_age = time.time() - created


def time_passes():
    pyv.advance(30)


@assume.within
def two_minutes():
    return time.time() <= START + 120


@invariant
def expires_after_a_minute():
    return shown_at_age < LIFETIME
```

```text
$ pyv sessions.py
Violation: expires_after_a_minute is violated (after 4 steps)

  1. start          created = None, shown_at_age = 0
  2. log_in()       created = 1700000000.0
  3. time_passes()  the clock = 30.0
  4. time_passes()  the clock = 60.0
  5. show_page()    shown_at_age = 60.0

Assumed, not checked:
  two_minutes is true: states where it isn't are left out
```

A session is still accepted at exactly 60 seconds, because of the `<=`.

- **Bound the time** with [`@assume.within`](decorators.md#assumewithin). Every moment is a state of its own, so the
  search has no end otherwise.
- **`time.sleep`** takes no real time. It moves the clock for the rest of its step, unless the step has started a thread.
- **`async` actions** can't call `advance`. Their clock moves when every task waits.
