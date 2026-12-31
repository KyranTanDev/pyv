# pyv

**Formal verification in plain Python.** pyv is a model checker: write down what must always be
true, and it runs your functions in every order to find the shortest way to break it.

- **Runs your real code** in plain Python, including libraries with C extensions, with no dependencies
- **Finds race conditions** in `async` code and threads, and prints the exact steps to reproduce them
- **Checks more than safety**: deadlocks, timeouts, failed calls, and rules such as "every request is eventually answered"
- **Works with pytest**

## Installation

```shell
pip install pyv-model
```

Requires Python 3.13, 3.14 or 3.15.

## Example

A site sells one seat. Buying it puts a hold on the seat while the card is charged, and holds
expire so that an abandoned checkout doesn't block everyone else:

```python
# tickets.py
import asyncio
from pyv import assume, invariant

held_by = None
tickets = set()


@assume.values(customer=["alice", "bob"])
async def buy(customer: str):
    global held_by
    if held_by or tickets:
        return  # the seat is taken
    held_by = customer
    await asyncio.sleep(0)  # charge the card
    tickets.add(customer)


def hold_expires():
    global held_by
    held_by = None


@invariant
def seat_is_sold_once():
    return len(tickets) <= 1
```

The hold looks like it keeps two people from buying the same seat. pyv finds the case where it
doesn't:

```text
$ pyv tickets.py
Violation: seat_is_sold_once is violated (after 5 steps)

  1. start                          held_by = None, tickets = set()
  2. buy('alice') [task 1]          held_by = 'alice'
  3. hold_expires()                 held_by = None
  4. buy('bob') [task 2]            held_by = 'bob'
  5. buy('alice') resumes [task 1]  tickets = {'alice'}
  6. buy('bob') resumes [task 2]    tickets = {'alice', 'bob'}
```

Alice's hold runs out while her card is being charged, Bob takes the seat, and both payments go
through. The fix is to check the hold again after the wait:

```python
    await asyncio.sleep(0)  # charge the card
    if held_by != customer:
        return  # the hold ran out: refund the card
    tickets.add(customer)
```

```text
$ pyv tickets.py
No violations found: seat_is_sold_once
```

## How it works

A model is an ordinary Python file:

| In your file | What pyv does with it |
| --- | --- |
| Module-level variables | The **state**, saved and restored between steps |
| Public functions | The **actions**, called in every order |
| Parameter types | The **values** to try: `int`, `bool`, an `Enum`, a dataclass, ... `@assume.values` lists them by hand |
| `@invariant` functions | The **rules**, checked after every step |

These marks cover most models:

| Mark | Meaning |
| --- | --- |
| `@invariant` | Must be true in every state |
| `@always` | Must be true of every step, comparing before and after |
| `@assume.values(x=[...])` | Try only these inputs |
| `@assume.max_calls(n)` | Call the action at most `n` times |

pyv explores every state the actions can reach, breadth first, so the first violation it finds is
also the shortest. This is the approach of [TLA+](https://lamport.azurewebsites.net/tla/tla.html),
applied directly to Python.

## Usage

### Command line

```shell
pyv model.py               # check a model
```

### In your test suite

```python
from pyv import check

def test_ticket_sales():
    result = check("models/tickets.py")
    assert result.ok, str(result)
```

### Checking existing code

Import your code into a small model and write actions that call it:

```python
from myapp.cache import Cache
from pyv import assume, invariant

cache = Cache(maxsize=2)


@assume.values(key=["a", "b", "c"])
def put(key: str):
    cache[key] = 1


@assume.values(key=["a", "b", "c"])
def remove(key: str):
    cache.pop(key, None)


@invariant
def never_too_big():
    return len(cache) <= 2
```

## Documentation

- [Getting started](https://github.com/KyranTanDev/pyv/blob/main/docs/getting-started.md)
- [Writing a model](https://github.com/KyranTanDev/pyv/blob/main/docs/writing-models.md) and [every decorator, with examples](https://github.com/KyranTanDev/pyv/blob/main/docs/decorators.md)
- [Async and threads](https://github.com/KyranTanDev/pyv/blob/main/docs/async-and-threads.md)
- [Databases and APIs](https://github.com/KyranTanDev/pyv/blob/main/docs/outside-services.md)
- [Modelling existing code](https://github.com/KyranTanDev/pyv/blob/main/docs/checking-real-code.md) and [finding bugs in libraries](https://github.com/KyranTanDev/pyv/blob/main/docs/finding-bugs.md)
- [Command line](https://github.com/KyranTanDev/pyv/blob/main/docs/command-line.md) and [Python API](https://github.com/KyranTanDev/pyv/blob/main/docs/python-api.md)
- [Troubleshooting](https://github.com/KyranTanDev/pyv/blob/main/docs/troubleshooting.md) and [limitations](https://github.com/KyranTanDev/pyv/blob/main/docs/limitations.md)
- [Examples](https://github.com/KyranTanDev/pyv/tree/main/examples)
- [Bugs found with pyv](https://github.com/KyranTanDev/pyv/blob/main/examples/bugs-found.md): 173 in 44 projects, each with a script that shows it

For AI agents, [`llms.txt`](https://github.com/KyranTanDev/pyv/blob/main/docs/llms.txt) lists the complete reference.

## Contributing

Bug reports and pull requests are welcome on [GitHub](https://github.com/KyranTanDev/pyv/issues).
To run the tests:

```shell
git clone https://github.com/KyranTanDev/pyv.git
cd pyv
uv sync
uv run pytest
```

## License

[MIT](https://github.com/KyranTanDev/pyv/blob/main/LICENSE)
