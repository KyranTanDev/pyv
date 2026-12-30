# Command line

```shell
pyv [options] file ...
```

Checks each file and prints a report. With several files, the exit status is the highest one.

## Options

| Option | Default | Effect |
| --- | --- | --- |
| `--deadlock` | Off | Report states that no action changes |
| `--crashes` | Off | Report the model's own `raise` statements |
| `--may-raise NAME` | | Allow a built-in exception in every action. Repeatable |
| `--graph [FILE]` | `NAME.states.html` | Write a page that draws the states |
| `--explain` | | Print how the file was read, as JSON, without checking it |
| `--keep-going` | | After a violation, search again for others |
| `--only ACTION` | Every action | Run this action and leave out the rest. Repeatable |
| `--step-into PACKAGE` | | Follow an installed package as the model's own code. Repeatable |
| `--hash-seeds N` | 3 | Orders of sets of strings to try before a pass |
| `--full-trace` | | Print every variable at each step of a trace |
| `--replay SCHEDULE` | | Run one order of an `async` model |
| `--max-states N` | 1,000,000 | Stop after `N` distinct states |
| `--max-time S` | No limit | Stop a search that isn't finished after `S` seconds |
| `--max-tasks N` | 3 | `async` actions running at once |
| `--max-faults N` | 1 | Calls on a [stand-in](outside-services.md) that fail in one run |
| `--max-switches N` | Every order | Run threads only in orders with up to `N` switches |
| `--call-timeout S` | 10 | Report a call that takes longer than `S` seconds. `0` is no limit |
| `--workers N` | One per core | Processes that share the search. Doesn't affect the result |
| `--no-repeat` | | Don't make each call twice. Faster, but hidden state goes unnoticed |
| `--version` | | Print the version |

Lowering `--max-tasks`, `--max-faults` or `--max-switches`, or using `--only`, can hide a violation; what was left
out is listed in the result. A search that reaches `--max-states` or `--max-time` exits with status 2 and is not a pass.

## Exit status

| Status | Meaning |
| --- | --- |
| `0` | No violation |
| `1` | Error in the model or the command |
| `2` | Stopped at `--max-states` or `--max-time` |
| `11` | Deadlock |
| `12` | A rule about a state or a step was broken, or an action raised an exception |
| `13` | A rule about the future was broken |
| `130` | Interrupted with Ctrl-C |

## Long searches

After three seconds, a search shows on the terminal how many states it has found and how deep it is. The line
goes to stderr, only when stderr is a terminal, and disappears at the end.

```shell
pyv model.py --max-time 60
```

`--max-time` ends the search with the number of states found so far and the variables that make the most.
The time is looked at between calls, so a call under way is finished first.

## `--deadlock`

Reports a state in which no action changes anything. Intended for systems that should never stop. In a
model that can finish, the final state is reported too:

```python
# tickets_left.py
tickets = 2


def buy():
    global tickets
    if tickets > 0:
        tickets -= 1
```

```text
$ pyv tickets_left.py --deadlock
Violation: Deadlock: no action changes this state (after 2 steps)

  1. start  tickets = 2
  2. buy()  tickets = 1
  3. buy()  tickets = 0
```

Threads or tasks that wait for each other are reported without this option.

## `--full-trace`

A trace shows every variable at step 1, and at each later step the ones that changed. With this option
each step shows them all.

| In a trace | Meaning |
| --- | --- |
| `(nothing changed)` | The step changed no variable. An `async` action may still have moved on |
| `13 times (nothing changed)` | The same step, 13 times in a row |
| `no x` | The step deleted `x` |
| `box = Box() (hits changed from 0 to 1)` | `box` changed in a part that its `repr` leaves out |
| `store._items['a'] = 1` | A value of more than 200 characters is shown by the parts that changed |
| `(raised here)` | The call ended in an exception |
| `The last state in full:` | Every variable at the end, after more than ten steps |

## Where it happened

A violation by an exception names the line it came from: the last one in the project's own files, and the
one in a library that raised it, if any. A failed `assert` shows the values it compared, unless reading them
again would run code of the model (a call, a property), a `with` or `try` was left on the way, or
threads were running. For a deadlock, the report names the line where each thread or task waits.

## `--keep-going`

A check ends at the first violation. With this option pyv then searches again without the rule that was broken,
or with every exception of the failed action allowed, until nothing else is found. Each rule and
each action is reported once, with a shortest trace. The exit status is that of the first violation. A
deadlock or a call that never returns can't be left out, and ends it.

## `--only`

```shell
pyv model.py --only buy --only refund
```

Runs only the named actions, to look at one part of a model or to make a search smaller. A pass then says nothing
about the others, and the result names them.

## `--step-into`

```shell
pyv model.py --step-into cachetools --max-switches 1
```

Library code normally runs in one piece, so a race between threads inside it is not found. With this option pyv
switches threads inside the package too, and keeps the variables of its modules as state. It takes the name the
package is imported by, or a module of it such as `cachetools.func`. An exception the package raises is a violation,
unless allowed with `@may_raise` or `--may-raise`. See [A race inside a library](finding-bugs.md#a-race-inside-a-library).

Python's own modules can't be stepped into. Copy the module beside the model under another name instead.

## `--hash-seeds`

The order of a set of strings depends on Python's hash seed. pyv uses seed 0, so that a result can be repeated.
When a pass may rest on that order, pyv checks the file again with seeds 1 and 2:

```text
No violations found with PYTHONHASHSEED=1 or 2 either
```

Each further check gets twice the time of the first, and at least 10 seconds. One that doesn't finish is named, and
the pass stands. With `--hash-seeds N` there is no such limit. `--hash-seeds 1` turns this off, and so does
setting `PYTHONHASHSEED`.

## `--graph`

Writes one self-contained HTML file. Circles are states and arrows are calls. Selecting a state shows
its values and the shortest path to it. A violation is drawn in red and can be followed step by step. Up to
1,500 states are drawn.

## `--explain`

```text
$ pyv checkout.py --explain
{
  "file": "checkout.py",
  "state": [
    "stock",
    "sold"
  ],
  "starting_states": 1,
  "functions": [
    {
      "name": "buy",
      "role": "action",
      "calls": 1,
      "async": true
    },
    {
      "name": "never_oversold",
      "role": "invariant"
    }
  ],
  "notes": []
}
```

`role` is `action`, the kind of rule, or `not called` for a function marked `@assume.uncalled`. `calls` is the number of parameter combinations tried from
each state.

## `--replay`

A violation in a model with `async` actions ends with a command that repeats it:

```shell
pyv checkout.py --replay 'init 0; start buy 0; start buy 0; resume 1; resume 2'
```

| Element | Meaning |
| --- | --- |
| `init N` | Start from starting state `N`, counted from 0 |
| `start NAME N` | Start the action with its parameter combination `N`, counted from 0 |
| `resume N` | Continue task `N`, counted from 1 |

Other elements stand for events such as the answer of a stand-in. Only the given order is run, so a pass
says nothing about the others.
