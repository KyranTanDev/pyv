# Getting started

## Installation

```shell
pip install pyv-model
```

pyv requires Python 3.13, 3.14 or 3.15 and has no other dependencies.

## A minimal model

```python
# account.py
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

| Part | Role |
| --- | --- |
| `balance`, `pending` | State |
| `request`, `pay_out` | Actions, called by pyv in every order |
| `@assume.values(amount=[1, 5])` | The values tried for `amount`. Without it, they come from the type |
| `never_overdrawn` | A rule, checked after every step |

## Running a check

```text
$ pyv account.py
Violation: never_overdrawn is violated (after 3 steps)

  1. start       balance = 5, pending = 0
  2. request(1)  pending = 1
  3. request(5)  pending = 6
  4. pay_out()   balance = -1, pending = 0

Assumed, not checked:
  request is called only with amount = 1 or 5
```

A violation is printed as a trace. Step 1 shows every variable, and each later step the ones
it changed. The trace is always one of the shortest that breaks the rule.

Here `request` compares `amount` with `balance` and ignores what is already pending. With
`if pending + amount <= balance:` in its place, the rule holds:

```text
No violations found: never_overdrawn
```

## Output

| Line | Meaning |
| --- | --- |
| `state:` | The variables that are tracked |
| `actions:` | The functions that are called |
| `invariants:`, `properties:` | The rules that are checked. A rule not listed here was not checked |
| `Note:` | Something about how the file was read |
| `Assumed, not checked:` | What limits the result |
| `N states generated, M distinct, depth D` | The size of the search |

## Use with pytest

```python
from pyv import check

def test_account():
    result = check("models/account.py")
    assert result.ok, str(result)
```

`str(result)` is the report the command prints. See [Python API](python-api.md).
