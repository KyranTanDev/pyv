# Modelling existing code

A model of existing code imports it unchanged, and defines actions that call it. This page covers the
structure of such a model and the choice of its limits. [Finding bugs in libraries](finding-bugs.md)
describes methods for searching code that others wrote, with examples.

## Structure

The usual form compares the code with a simple reference that is evidently correct, such as a list or a
dict. This class loses items after the third:

```python
# small_queue.py
class SmallQueue:
    def __init__(self):
        self.items = []

    def add(self, item):
        if len(self.items) < 3:  # quietly drops the rest
            self.items.append(item)

    def take(self):
        return self.items.pop(0)

    def __len__(self):
        return len(self.items)
```

```python
# queue_model.py
from pyv import assume, invariant

from small_queue import SmallQueue

LIMIT = 4

queue = SmallQueue()
expected = []


@assume.values(item=["a", "b"])
def add(item: str):
    if len(expected) < LIMIT:
        queue.add(item)
        expected.append(item)


def take():
    if expected:
        assert queue.take() == expected.pop(0)


@invariant
def nothing_is_lost():
    return len(queue) == len(expected)
```

```text
$ pyv queue_model.py
Violation: nothing_is_lost is violated (after 4 steps)

  1. start     queue = SmallQueue(items=[]), expected = []
  2. add('a')  queue = SmallQueue(items=['a']), expected = ['a']
  3. add('a')  queue = SmallQueue(items=['a', 'a']), expected = ['a', 'a']
  4. add('a')  queue = SmallQueue(items=['a', 'a', 'a']), expected = ['a', 'a', 'a']
  5. add('a')  expected = ['a', 'a', 'a', 'a']

Assumed, not checked:
  add is called only with item = 'a' or 'b'
```

**Update the code and the reference in the same action.** If the code's methods were actions by
themselves, the reference would not follow, and the rule would fail without a fault in the code.

**Take rules from documented behaviour.** A rule derived from the implementation only confirms that the
code does what it does.

**Use one model for each property.** Several small models have far fewer states than one that covers
everything.

## Reducing the state space

The number of states grows with the product of all values and sizes.

| Technique | Example |
| --- | --- |
| Few values per parameter | Two keys and two values |
| Small capacities | A cache of 2, which overflows at the third key |
| A starting state near a boundary | A queue that is nearly full, an entry about to expire |
| A size limit in the actions | `LIMIT` in the model above |
| Few calls | [`@assume.max_calls`](decorators.md#assumemax_calls) on `async` actions |
| Two threads | Enough for most race conditions |
| No accumulated data | Logs and results removed, or left out with [`@assume.view`](decorators.md#assumeview) |

## Choosing limits

A limit below the size at which a fault appears hides the fault. Results of the model above for
different values of `LIMIT`:

| `LIMIT` | Distinct states | Result |
| --- | --- | --- |
| 1 | 3 | No violations found |
| 2 | 7 | No violations found |
| 3 | 15 | No violations found |
| 4 | 16 | Violation |

Limits should exceed the constants in the code under test, which here is `3`. If raising a limit by one
changes the result, the limit was too low. An unchanged result is no proof that it is high enough.

## Validating a model

| Check | Purpose |
| --- | --- |
| Introduce a fault in a copy of the code | A model that still passes doesn't cover that code |
| Inspect the `actions:` and `invariants:` lines | Confirms what was called and checked |
| Repeat the trace in plain Python | Confirms that a violation is in the code and not in the model |

A pass should be reported with its limits, for example "2 keys, up to 4 items".
