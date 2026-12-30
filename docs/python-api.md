# Python API

## `check`

```python
check(model, *, deadlock=False, max_states=1_000_000, repeat=True, crashes=False, may_raise=(),
      max_tasks=3, max_faults=1, replay=None, workers=1, max_switches=None, call_timeout=10.0,
      max_time=None, step_into=None, only=None)
```

Checks a model and returns a [`CheckResult`](#checkresult). `model` is a path, or a `Model` from
[`load_model`](#load_model).

| Parameter | Meaning |
| --- | --- |
| `deadlock` | Report states that no action changes |
| `max_states` | Raise `PyvIncompleteError` after this many distinct states |
| `max_time` | Raise `PyvIncompleteError` when the search isn't finished after this many seconds. `None` or `0` is no limit |
| `repeat` | Make every call twice, to detect hidden state |
| `crashes` | Report the model's own `raise` statements |
| `may_raise` | Exception classes any action may raise |
| `max_tasks` | `async` actions running at once |
| `max_faults` | Calls on a stand-in that fail in one run |
| `replay` | A schedule to run instead of searching |
| `workers` | Processes that share the search. `0` is one for each core |
| `max_switches` | Thread switches per order. `None` is every order |
| `call_timeout` | Seconds one call may take. `None` or `0` is no limit |
| `step_into` | Installed packages to follow as the model's own code: a name or a list. Only when `model` is a path |
| `only` | Actions to run, leaving out the rest: a name or a list |

The model is imported and run in the current process, and parts of the standard library are replaced
during the check. A process runs one check at a time.

### In a test

```python
from pyv import check

def test_checkout():
    result = check("models/checkout.py")
    assert result.ok, str(result)
    assert "never_oversold" in result.checked
```

pytest shows the `repr` of a failed value, so `str(result)` is needed for the trace.

## `CheckResult`

`str(result)` is the report the command prints.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `ok` | `bool` | Whether no violation was found |
| `violation` | `Violation \| None` | The violation |
| `checked` | `list[str]` | Names of the rules that were checked |
| `assumed` | `list[str]` | What the result relies on or leaves out |
| `notes` | `list[str]` | Remarks on how the file was read and run |
| `states_generated` | `int` | States reached, counting repeats |
| `distinct_states` | `int` | Different states reached |
| `depth` | `int` | Steps in the longest path explored |
| `tracked` | `list[str]` | State kept besides the file's variables |
| `schedule` | `str \| None` | For `async` models, the value for `replay` |
| `replayed` | `list[TraceStep] \| None` | The steps run by `replay` |

## `Violation`

| Attribute | Type | Meaning |
| --- | --- | --- |
| `kind` | `str` | `"invariant"`, `"step"`, `"exception"`, `"deadlock"`, `"liveness"` or `"refinement"` |
| `name` | `str` | The rule or action |
| `message` | `str` | One sentence |
| `trace` | `list[TraceStep]` | The steps that lead to it |
| `loop` | `list[TraceStep] \| None` | Steps that repeat forever, for a rule about the future |
| `where` | `list[str]` | Source lines an exception came from, or where each thread or task of a deadlock waits |

A `TraceStep` has a `label`, such as `"request(5)"`, and a `state`, a dict of every value after
the step. The printed trace shows only what a step changed. `state` is `None` for a call that raised.

## `load_model`

```python
load_model(path, *, step_into=None)
```

Imports a file and returns a `Model` without checking it. `Model.actions` and `Model.invariants` list
what was found, each with a `name`; `Model.notes` has remarks on how the file was read. `step_into` is as for `check`.

## `advance`

```python
advance(seconds)
```

Lets time pass, in an action. See [Time](outside-services.md#time).

## `render_graph`, `graph_data`

```python
render_graph(model, result)
graph_data(model, result)
```

`render_graph` returns the HTML page that `--graph` writes. `graph_data` returns the same content as a
dict.

```python
from pathlib import Path
from pyv import check, load_model, render_graph

model = load_model("checkout.py")
Path("checkout.html").write_text(render_graph(model, check(model)))
```

## Exceptions

A violation is not an exception. These are raised when a check has no result:

| Exception | Raised when |
| --- | --- |
| `PyvError` | Base class of the others |
| `PyvPythonError` | The file can't be loaded, or isn't a valid model |
| `PyvUnsupportedError` | The model uses something pyv can't follow |
| `PyvIncompleteError` | The search reached a limit |
