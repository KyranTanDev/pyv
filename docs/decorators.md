# Decorators

Decorators attach a label and return the function unchanged, with its type. All are imported from
`pyv`; assumptions are attributes of `pyv.assume`.

| Rules | Checked |
| --- | --- |
| [`@invariant`](#invariant) | True in every state |
| [`@always`](#always) | True of every step |
| [`@eventually`](#eventually) | Becomes true in every run |
| [`@leads_to`](#leads_to) | When true, another condition follows |
| [`@always_eventually`](#always_eventually) | Keeps becoming true |
| [`@eventually_always`](#eventually_always) | Becomes true and stays true |
| [`@refines`](#refines) | Every step is a step of a simpler model |

| Actions | Effect |
| --- | --- |
| [`@action`](#action) | Makes a method, or the methods of a class, actions |
| [`@may_raise`](#may_raise) | Allows an exception |

| Assumptions | Effect |
| --- | --- |
| [`@assume.values`](#assumevalues) | Sets the values of parameters |
| [`@assume.max_calls`](#assumemax_calls) | Limits the number of calls |
| [`@assume.within`](#assumewithin) | Leaves out states |
| [`@assume.steps`](#assumesteps) | Leaves out steps |
| [`@assume.view`](#assumeview) | Merges states that differ in irrelevant ways |
| [`assume.symmetric`](#assumesymmetric) | Merges states that differ by swapping values |
| [`@assume.fair`](#assumefair) | An action is not postponed forever |
| [`@assume.strong_fair`](#assumestrong_fair) | The same, for one that is possible only at times |
| [`@assume.uncalled`](#assumeuncalled) | A function is not an action |

## Rules

### `@invariant`

```python
@invariant
def name() -> bool
```

The condition must be true in every reachable state, including the starting states.

```python
# stock.py
from pyv import invariant

stock = 1


def buy():
    global stock
    stock -= 1


@invariant
def never_negative():
    return stock >= 0
```

```text
$ pyv stock.py
Violation: never_negative is violated (after 2 steps)

  1. start  stock = 1
  2. buy()  stock = 0
  3. buy()  stock = -1
```

### `@always`

```python
@always
def name(before) -> bool
```

The condition must be true of every step. `before` is a copy of the state before the step, with the
model's variables as attributes. The current state is read from the variables themselves.

```python
# versions.py
from pyv import always

version = 1


def save():
    global version
    version = min(version + 1, 3)


def restore_backup():
    global version
    version = 1


@always
def never_goes_down(before):
    return version >= before.version
```

```text
$ pyv versions.py
Violation: never_goes_down is violated by a step (after 2 steps)

  1. start             version = 1
  2. save()            version = 2
  3. restore_backup()  version = 1
```

### `@eventually`

```python
@eventually
def name() -> bool
```

The condition must become true at some point in every run.

A run may stop at any point unless an action is [fair](#assumefair), so this rule nearly always needs
a fair action. The example fails without `@assume.fair`.

```python
# job.py
from pyv import assume, eventually

done = False


@assume.fair
def work():
    global done
    done = True


@eventually
def finishes():
    return done
```

```text
$ pyv job.py
No violations found: finishes

Assumed, not checked:
  work runs eventually, as long as it stays possible
```

### `@leads_to`

```python
@leads_to(target)
def name() -> bool
```

Whenever the condition is true, `target` must be true then or later. `target` is a function that takes
no parameters. This rule also needs a [fair](#assumefair) action.

```python
# support.py
from pyv import assume, leads_to

waiting = False


def ask():
    global waiting
    waiting = True


@assume.fair
def answer():
    global waiting
    waiting = False


def _answered():
    return not waiting


@leads_to(_answered)
def every_question_is_answered():
    return waiting
```

```text
$ pyv support.py
No violations found: every_question_is_answered

Assumed, not checked:
  answer runs eventually, as long as it stays possible
```

### `@always_eventually`

```python
@always_eventually
def name() -> bool
```

The condition must keep becoming true. It may become false in between.

```python
# light.py
from pyv import always_eventually, assume

light = "red"


@assume.fair
def change():
    global light
    light = "green" if light == "red" else "red"


@always_eventually
def turns_green():
    return light == "green"
```

```text
$ pyv light.py
No violations found: turns_green

Assumed, not checked:
  change runs eventually, as long as it stays possible
```

### `@eventually_always`

```python
@eventually_always
def name() -> bool
```

From some point on, the condition must stay true.

```python
# settles.py
from pyv import assume, eventually_always

light = "red"


@assume.fair
def change():
    global light
    light = "green" if light == "red" else "red"


@eventually_always
def stays_green():
    return light == "green"
```

```text
$ pyv settles.py
Violation: stays_green keeps becoming false (after 0 steps)

  1. start  light = 'red'

  then these steps repeat forever:
  2. change()  light = 'green'
  3. change()  light = 'red'

Assumed, not checked:
  change runs eventually, as long as it stays possible
```

### `@refines`

```python
@refines(path)
def name() -> dict[str, object]
```

Every step must be a step of the simpler model at `path`, or leave that model's variables alone. The
function returns the values of those variables, computed from the current state. `path` is relative to
the model's file.

```python
# transfer_design.py
balances = {"alice": 1, "bob": 0}


def transfer():
    if balances["alice"] > 0:
        balances["alice"] -= 1
        balances["bob"] += 1
```

```python
# transfer.py
from pyv import refines

balances = {"alice": 1, "bob": 0}
pending = False


def begin():
    global pending
    pending = True


def commit():
    global pending
    if pending and balances["alice"] > 0:
        balances["alice"] -= 1
        pending = False


@refines("transfer_design.py")
def as_design():
    return {"balances": balances}
```

```text
$ pyv transfer.py
Violation: as_design: commit() is not a step of transfer_design.py, which can't go from balances = {'alice': 1, 'bob': 0} to balances = {'alice': 0, 'bob': 0} (after 2 steps)

  1. start     balances = {'alice': 1, 'bob': 0}, pending = False
  2. begin()   pending = True
  3. commit()  balances = {'alice': 0, 'bob': 0}, pending = False
```

Not supported for models with `async` actions.

## Actions

Public functions are actions without a mark.

### `@action`

```python
@action
def method(self, ...)

@action
class Name: ...
```

Makes a method an action, in a file that also has functions that are actions. On a class, it applies to
every public method written in the project, including those of subclasses. Methods inherited from an
installed package are left out.

An object of the class must be held in a module-level variable, or in a list, tuple or dict in one.

```python
# door.py
from pyv import action, invariant


@action
class Door:
    def __init__(self):
        self.opened = 0

    def push(self):
        self.opened = min(self.opened + 1, 3)

    def pull(self):
        self.opened = max(self.opened - 1, 0)

    def _oil(self):
        self.opened = 99


door = Door()


def reset():
    door.opened = 0


@invariant
def not_too_wide():
    return door.opened <= 3
```

```text
$ pyv door.py
No violations found: not_too_wide
```

On a function, `@action` has no effect.

### `@may_raise`

```python
@may_raise(*exceptions)
def name(...)
```

The action may end with one of the exceptions. The call is then refused, as if it had not been made.

```python
# users.py
from pyv import assume, may_raise

users = {"alice": 1}


def delete():
    users.pop("alice", None)


@may_raise(KeyError)
@assume.values(name=["alice", "bob"])
def show(name: str):
    users[name]
```

```text
$ pyv users.py
No violations found

Assumed, not checked:
  show is called only with name = 'alice' or 'bob'
```

- Needed for exceptions Python raises, and with `--crashes` for the model's own.
- The exception is permitted, not required. This differs from `pytest.raises`.
- Applies to every exception of the class in the action, whatever raised it.
- `--may-raise NAME` applies to every action.

## Assumptions

Assumptions check nothing. They limit the search, or state something about the real system that pyv
relies on. A wrong assumption can hide a bug. Those in effect are listed in each result under
"Assumed, not checked".

### `@assume.values`

```python
@assume.values(parameter=[...], ...)
def name(...)
```

Calls the action only with the listed values. They replace those of the parameter's type and its
default. Parameters that aren't listed keep the values of their type.

```python
# login.py
from pyv import assume, invariant

current = None


@assume.values(name=["alice", "bob"])
def login(name: str):
    global current
    current = name


@invariant
def known_user():
    return current in (None, "alice", "bob")
```

```text
$ pyv login.py
No violations found: known_user

Assumed, not checked:
  login is called only with name = 'alice' or 'bob'
```

### `@assume.max_calls`

```python
@assume.max_calls(n)
def name(...)
```

Calls the action at most `n` times in one run. Mostly used with `async` actions, where every further
call multiplies the number of orders.

```python
# last_item.py
import asyncio
from pyv import assume, invariant

stock = 1


@assume.max_calls(2)
async def buy():
    global stock
    if stock > 0:
        await asyncio.sleep(0)
        stock -= 1


@invariant
def never_oversold():
    return stock >= 0
```

```text
$ pyv last_item.py
Violation: never_oversold is violated (after 4 steps)

  1. start                   stock = 1
  2. buy() [task 1]          (nothing changed)
  3. buy() [task 2]          (nothing changed)
  4. buy() resumes [task 1]  stock = 0
  5. buy() resumes [task 2]  stock = -1

Assumed, not checked:
  buy is called at most 2 times

Replay it: pyv last_item.py --replay 'init 0; start buy 0; start buy 0; resume 1; resume 2'
```

### `@assume.within`

```python
@assume.within
def name() -> bool
```

States where the condition is false are not explored, nor is anything after them. Used to bound a model
that would otherwise grow without end.

```python
# visits.py
from pyv import assume, invariant

visits = 0


def visit():
    global visits
    visits += 1


@assume.within
def a_quiet_day():
    return visits <= 5


@invariant
def never_negative():
    return visits >= 0
```

```text
$ pyv visits.py
No violations found: never_negative

Assumed, not checked:
  a_quiet_day is true: states where it isn't are left out
```

### `@assume.steps`

```python
@assume.steps
def name(before) -> bool
```

Steps where the condition is false are not taken. `before` is the state before the step, as for
[`@always`](#always), and may be omitted.

`@always` reports such a step; `@assume.steps` skips it. Without the assumption, the rule in this
example is violated.

```python
# clock.py
from pyv import always, assume

time = 0


@assume.values(to=[0, 1, 2])
def set_clock(to: int):
    global time
    time = to


@assume.steps
def clock_moves_forward(before):
    return time >= before.time


@always
def never_goes_back(before):
    return time >= before.time
```

```text
$ pyv clock.py
No violations found: never_goes_back

Assumed, not checked:
  clock_moves_forward is true of every step: steps where it isn't are left out
  set_clock is called only with to = 0, 1 or 2
```

### `@assume.view`

```python
@assume.view
def name() -> object
```

States for which the function returns the same value are treated as one. Correct only when nothing left
out of the value affects a rule. A model can have one view. It is not applied when the model has rules about
the future.

```python
# logged_light.py
from pyv import assume, invariant

light = "red"
log = []


def change():
    global light
    light = "green" if light == "red" else "red"
    log.append(light)


@assume.view
def what_matters():
    return light


@invariant
def known_colour():
    return light in ("red", "green")
```

```text
$ pyv logged_light.py
No violations found: known_colour

Assumed, not checked:
  states with the same what_matters behave the same
```

Without the view, `log` makes every state different and the search does not finish.

### `assume.symmetric`

```python
Name = Annotated[Literal[...], assume.symmetric]
```

An annotation for a type, not a decorator. States that differ only by swapping the type's values are
treated as one. Correct only when no code treats one of the values specially.

Variables that hold the values must be annotated with the type too, as `online` is here. Otherwise
nothing is merged.

```python
# online.py
from typing import Annotated, Literal
from pyv import assume, invariant

User = Annotated[Literal["alice", "bob", "carol"], assume.symmetric]
online: set[User] = set()


def login(user: User):
    online.add(user)


@invariant
def at_most_three():
    return len(online) <= 3
```

```text
$ pyv online.py
No violations found: at_most_three

Assumed, not checked:
  'alice', 'bob' and 'carol' are interchangeable
```

Not applied when the model has rules about the future. Not supported for models with `async` actions.

### `@assume.fair`

```python
@assume.fair
def name(...)
```

If the action stays possible, it eventually runs. An action is possible when calling it would change the
state. Used with [`@eventually`](#eventually) and the other rules about the future, and has no effect on
the rest.

### `@assume.strong_fair`

```python
@assume.strong_fair
def name(...)
```

If the action keeps becoming possible, it eventually runs, even when it isn't possible all the time. In
this example `enter` is possible only while the door is open, and `@assume.fair` would not be enough.

```python
# entrance.py
from pyv import assume, eventually

door = "closed"
inside = False


@assume.fair
def toggle():
    global door
    if not inside:
        door = "open" if door == "closed" else "closed"


@assume.strong_fair
def enter():
    global inside
    if door == "open":
        inside = True


@eventually
def gets_in():
    return inside
```

```text
$ pyv entrance.py
No violations found: gets_in

Assumed, not checked:
  toggle runs eventually, as long as it stays possible
  enter runs eventually, as long as it keeps becoming possible
```

### `@assume.uncalled`

```python
@assume.uncalled
def name(...)
```

The function is not an action. Equivalent to a name that starts with `_`. Also applies to methods.

```python
# reset.py
from pyv import assume, invariant

n = 0


def step():
    global n
    n = 1


@assume.uncalled
def wipe_everything():
    global n
    n = 99


@invariant
def small():
    return n < 2
```

```text
$ pyv reset.py
No violations found: small

Assumed, not checked:
  wipe_everything is never called from outside this file
```
