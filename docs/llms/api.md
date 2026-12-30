# Python API

```python
from pyv import check

result = check("counter.py")
if not result.ok:
    print(result)                          # the report the command prints
    for step in result.violation.trace:    # or the steps, one by one
        print(step.label, step.state)
```

In a test, write `assert result.ok, str(result)`. pytest shows the `repr` of anything but a string.

pyv imports and runs the file it is given, in your process. While a check runs it stands in for
parts of Python, such as `threading.Lock` and `time.time`, so run one check at a time and nothing
else beside it.

## `check(model, **options)`

Searches the model, as the `pyv` command does. `model` is a path, or a model from `load_model`.

| Option | Default | Meaning |
| --- | --- | --- |
| `max_states` | `1_000_000` | Raise `PyvIncompleteError` after this many distinct states |
| `max_time` | `None` | Raise `PyvIncompleteError` when the search isn't finished after this many seconds; `None` or `0` is no limit |
| `workers` | `1` | Processes that share the search; `0` is one for each core. The command's default is one for each core |
| `deadlock` | `False` | Report states no action changes |
| `repeat` | `True` | Make every call twice, to find what isn't in the state |
| `crashes`, `may_raise` | `False`, `()` | Report every exception, but for the classes in `may_raise` |
| `max_tasks`, `max_faults` | `3`, `1` | Limits for a model with `async` actions |
| `max_switches` | `None` | Run threads with at most this many switches; `None` is every order |
| `call_timeout` | `10.0` | Seconds one call may take; `None` or `0` is no limit |
| `replay` | `None` | Run one printed schedule |
| `step_into` | `None` | Installed packages to follow as your own code, a name or a list. For a model already loaded, give it to `load_model` |
| `only` | `None` | The actions to run, a name or a list; `assumed` names the rest |

It returns a `CheckResult`:

| Field | Meaning |
| --- | --- |
| `ok` | Whether no rule was broken |
| `violation` | A `Violation`, or `None` |
| `checked` | The names of the rules that were checked |
| `states_generated`, `distinct_states`, `depth` | The size of the search |
| `notes` | What the command prints as notes |
| `assumed` | What the result takes on trust, one sentence each: the marks under `assume`, and what a limit such as `max_tasks` left out |
| `schedule` | For a model with tasks, what `replay` takes |
| `replayed` | With `replay`: the steps that were run |
| `tracked` | What was kept as state beside the file's variables |

A `Violation` has `kind` (`"invariant"`, `"step"`, `"exception"`, `"deadlock"`, `"liveness"` or
`"refinement"`), `name`, `message`, `trace`, `loop` and `where`. `loop` is the steps that repeat forever, for a
rule about the future. Each `TraceStep` has a `label` and a `state`, a dict of values; `state` is
`None` for a call that raised. `where` is a list of source lines, `"queue.py:40 in pop: return items[0]"`: for an
exception the last line of yours it came through and the line of a library's that raised it, with the values a
failed `assert` compared; for a deadlock, the line where each thread or task waits.

`load_model(path, step_into=None)` reads a file and returns a `Model`, which `check` and `render_graph` both
take. Read one with it when you want both. `model.actions` and `model.invariants` list
what pyv found, each with a `name`, and `model.notes` says what a reader should know about how the file
was read.

`model.assumptions()` gives what the marks under `assume` take on trust, before any search.
`result.assumed` has those and what the search itself left out.

`advance(seconds)` is for a model's file: called in an action, it moves the clock on, for later steps too. See
[Limitations](limitations.md#outside-your-program).

## Drawing the states

```python
from pathlib import Path
from pyv import check, load_model, render_graph

model = load_model("counter.py")
Path("counter.html").write_text(render_graph(model, check(model)))
```

`graph_data` gives the same as a dict.

## Errors

All are subclasses of `PyvError`.

| Error | When |
| --- | --- |
| `PyvPythonError` | The file can't be loaded, or isn't a model |
| `PyvUnsupportedError` | The file uses something pyv can't follow |
| `PyvIncompleteError` | The search stopped at a limit. It is neither a pass nor a failure |
