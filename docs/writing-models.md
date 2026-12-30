# Models

A model is a Python file. The role of each name follows from how it is written.

| In the file | Role |
| --- | --- |
| Module-level variable | State |
| `UPPER_CASE` variable | Constant. Not part of the state |
| Public function | Action |
| `async def` function | Action that runs as a task. See [Concurrency](async-and-threads.md) |
| Function starting with `_` | Helper. Never called by pyv |
| Function marked `@invariant` or another [rule](decorators.md#rules) | Rule |
| Method | See [Classes](#classes) |

If the file defines `__all__`, only the names in it are public. Imported functions are actions only
when `__all__` lists them.

## State

State includes module-level variables and anything else the model's own code can change: attributes of
objects, class attributes, closures, `functools` caches, and the variables of other project files that
the model imports.

The state is saved before each call and restored after it. Two states are the same when they hold equal
data of the same types.

Not included:

- Data an installed package keeps for itself. See [`pyv.state`](outside-services.md#pyvstate).
- Values that can't be copied, such as locks and open connections. These are left out with a note, and a call
  that changes one stops the run.
- Files, databases and the network. See [Stand-ins](outside-services.md).

A variable with a type and no value starts once from each value of the type:

```python
locked: bool    # two starting states
```

## Actions

Every public function is called from every state, with every combination of its parameters' values.

An action is one step: rules are checked when it returns, not during it. An `async` action is
several steps, divided where it waits.

A function that never happens by itself in the real program should not be an action. Prefix its name
with `_`, or mark it [`@assume.uncalled`](decorators.md#assumeuncalled):

```python
# shop.py
from pyv import invariant

paid = 0
shipped = 0


def _charge():
    global paid
    paid += 1


def _ship():
    global shipped
    shipped += 1


def buy():
    if paid < 3:
        _charge()
        _ship()


@invariant
def nothing_ships_unpaid():
    return shipped <= paid
```

```text
$ pyv shop.py
No violations found: nothing_ships_unpaid
```

With the names `charge` and `ship`, pyv would also call `ship` alone, and report a violation.

## Parameters

The values tried for a parameter come from its type:

| Type | Values |
| --- | --- |
| `bool` | `False`, `True` |
| `Enum` | Every member |
| `int` | `-3` to `3` |
| `str` | `""`, `"a"`, `"b"` |
| `X \| None` | The values of `X`, and `None` |
| `list[X]` | Every list of up to 3 items |
| Dataclass | Every combination of its fields |

A default value is tried as well. The [complete table](llms/values.md) lists every supported type.

[`@assume.values`](decorators.md#assumevalues) replaces these with an explicit list, and leaves the type
as it is:

```python
@assume.values(customer=["alice", "bob"])
def buy(customer: str): ...
```

The number of calls from each state is the product of the number of values of each parameter.

## Rules

A rule is a function that returns a true value while the condition holds. Rules read the state and
may not change it.

| Rule | Checked |
| --- | --- |
| [`@invariant`](decorators.md#invariant) | In every state |
| [`@always`](decorators.md#always) | On every step |
| [`@eventually`](decorators.md#eventually), [`@leads_to`](decorators.md#leads_to) and similar | Over whole runs |
| `assert` in an action | Where it stands |

Rules are never inferred. An unmarked function that returns a `bool` is an action.

## Exceptions

| In an action | Result |
| --- | --- |
| The model's code runs `raise` | The call is refused, as if it had not been made |
| Python raises, such as a `KeyError` | Violation |
| `assert` fails | Violation |
| `sys.exit` is called | Violation |
| The call takes more than 10 seconds | Violation. See `--call-timeout` |

[`@may_raise`](decorators.md#may_raise) allows an exception Python raises. `--crashes` reports the
model's own `raise` statements as well.

## Classes

An object in a module-level variable is state. Whether its methods are actions depends on the file:

| File | Methods that are actions |
| --- | --- |
| Has functions that are actions | Those marked [`@action`](decorators.md#action), directly or on the class |
| Has none | Every public method |

This applies to classes defined in the project, not to those of installed packages.
