# Troubleshooting

## The search does not finish

Some value takes a new form in every state, such as a counter or a log. With `--max-states` or
`--max-time`, the report names the variables responsible:

```python
# growing.py
from pyv import invariant

light = "red"
history = []


def change():
    global light
    light = "green" if light == "red" else "red"
    history.append(light)


@invariant
def known_colour():
    return light in ("red", "green")
```

```text
$ pyv growing.py --max-states 100
pyv: stopped after 100 distinct states: bound the model with a @assume.within, or raise --max-states

What makes them, going by all 101:
  history  101 values; without it, 2 states
```

| Remedy | Applies when |
| --- | --- |
| Remove the variable | No rule or action needs it |
| Bound it in the action, or with [`@assume.within`](decorators.md#assumewithin) | Small sizes are enough |
| Leave it out with [`@assume.view`](decorators.md#assumeview) | It doesn't affect any rule |
| Fewer values, or [`@assume.max_calls`](decorators.md#assumemax_calls) | No single variable is responsible |

## A rule fails at the start, though it holds

A rule marked `@invariant` has to return `True`. One that only has an `assert` returns `None`, which counts as false:

```python
# no_return.py
from pyv import invariant

x = 0


def go():
    global x
    x = 1


@invariant
def small():
    assert x < 5
```

```text
$ pyv no_return.py
Violation: small is violated (after 0 steps)
```

Write `return x < 5`, or add `return True` after the `assert`.

## A model passes unexpectedly

| Sign | Cause |
| --- | --- |
| The rule is missing from `invariants:` | It isn't marked `@invariant` |
| `1 distinct` in the last line | No action changed the state, or the change was in a library's own data. See [`pyv.state`](outside-services.md#pyvstate) |
| A note that a variable "isn't part of the state" | A rule that reads the variable is not reliable |
| An entry under "Assumed, not checked" | The violation lies in what was left out |
| None of these | The limits may be too low. See [Choosing limits](checking-real-code.md#choosing-limits) |

## A violation can't happen in the real program

An action was called at a moment when the real program wouldn't call it. Make the function a helper, with a
name that starts with `_`, and call it from an action that follows the real order. If outside code can call
the function, the violation is real.

## A helper is called as an action

Every function without a leading `_` is an action, so a helper is also called on its own, which makes the
search larger and can break rules. A note says so when another function of the file uses it:

```python
# refunds.py
paid = 1


def refund():
    global paid
    paid = 0


def cancel_order():
    if paid:
        refund()
```

```text
$ pyv refunds.py
Note: refund is an action, called at any moment, and cancel_order uses it as well. If it is only a helper, name it _refund or mark it @assume.uncalled; if not, mark it @action
```

## A method is not called

Methods are not actions in a file that has functions. Mark the method or its class with
[`@action`](decorators.md#action).

## "Give parameter ... a type"

```python
# untyped.py
total = 0


def add(amount):
    global total
    total = amount
```

```text
$ pyv untyped.py
pyv: Give parameter amount of add a type, so pyv knows which values to try, or list them with @assume.values(amount=[...]). If add is a helper and not a step, name it _add or mark it @assume.uncalled
```

Every parameter of an action needs a type with known values, or
[`@assume.values`](decorators.md#assumevalues).

## "Two results from the same state"

Every call is made twice, and the two calls ended differently. The action depends on something outside the
state, such as a file, the network or a library's own data. Move it into a variable, replace it with a
[stand-in](outside-services.md), or track it with [`pyv.state`](outside-services.md#pyvstate).

## The check stops at a file write

Writes to disk can't be undone, so the check stops before the write is made. Keep the content in a variable
of the model.

## A model with threads is slow

The number of orders grows quickly with the number of threads and shared operations. Use two threads, reduce
the work in each, or limit the orders with `--max-switches`. See
[Keeping the search small](finding-bugs.md#keeping-the-search-small).
