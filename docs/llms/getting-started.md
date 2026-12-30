# Getting started

## Install

```shell
pip install pyv-model
```

The package is called `pyv-model`. The command, and what you import, is `pyv`.

## A first model

Save this as `account.py`:

```python
from pyv import assume, invariant

balance = 5
pending = 0


@assume.values(amount=[1, 5])
def request(amount: int):
    global pending
    if amount <= balance:
        pending += amount


def pay_out():
    global balance, pending
    balance -= pending
    pending = 0


@invariant
def never_overdrawn():
    return balance >= 0
```

- `balance` and `pending` are the **state**.
- `request` and `pay_out` are the **actions**. pyv calls them in every order.
- `@assume.values(amount=[1, 5])` says which amounts to try.
- `never_overdrawn` is the **rule**. It is checked after every call.

```text
$ pyv account.py
Violation: never_overdrawn is violated (after 3 steps)

  1. start       balance = 5, pending = 0
  2. request(1)  pending = 1
  3. request(5)  pending = 6
  4. pay_out()   balance = -1, pending = 0
```

Step 1 shows every variable, and each later step the ones it changed (`--full-trace` prints them all).

`request` compares the amount with the balance and forgets what is already pending. Each call is
fine alone; it takes three in this order to go wrong. The fix is `if pending + amount <= balance:`,
and then:

```text
No violations found: never_overdrawn
```

## Checking code you already have

Leave your code where it is and write a small model beside it that imports it:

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

Good rules come from what the documentation promises. Use as few values as could show the bug: to
overfill a cache of 2, three keys are enough. To look for bugs in a library, follow
[Finding bugs in a library](finding-bugs.md).

## Is my model checking anything?

A pass from a model that never does anything interesting looks like any other pass. Two checks:

- **Break something on purpose.** Remove a lock or change `<=` to `<`. If pyv still passes, the
  model doesn't reach that code, or no rule covers it.
- **Look at the counts.** `1 distinct` state means no call changed anything. `--explain` prints
  which functions were taken for actions and rules, and how many ways each is called.

## When a run doesn't end

The number of states multiplies quickly, and a counter that only grows makes it endless.

1. Run with `--max-states 1000`. When it stops, pyv says which variables make the most states.
2. Drop what no rule needs, such as a list of past results.
3. Use fewer values, or bound the model with `@assume.within`.
4. See [Keeping the search small](search-size.md).

A run that stopped at a limit is not a pass: its exit status is 2.

## In a test suite

```python
from pyv import check

def test_the_account_model():
    result = check("models/account.py")
    assert result.ok, str(result)
```

A failure then prints the steps, as the command does.

## Next

- [Threads](threads.md) and [Async actions](async.md), where pyv finds what tests miss
- [Limitations](limitations.md), before you rely on a pass
