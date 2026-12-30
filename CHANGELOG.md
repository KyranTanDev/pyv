# Changelog

## 0.1.0

The first release.

- Search of every order of calls, with the shortest failing sequence.
- Rules about states, steps and the future; checking against a simpler model.
- Threads run in every order that can end differently; `async` actions with failing stand-ins.
- `@assume.values(name=[...])` lists the values an action is called with.
- Marks keep the type of what they are put on, for mypy and Pyright.
- `str(result)` is the report the command prints, and `result.assumed` what it took on trust.
- A wait with a time limit that runs out moves the clock on for the rest of its step.
- A pass says when every call of an action, or some orders of its threads, ended in a `raise`.
- A trace shows at each step only what it changed, and of a long value only the parts that did; `--full-trace` shows every variable.
- An exception is reported with its source line, a failed `assert` with the values it compared, and a deadlock with
  the line where each thread or task waits.
- What can't be kept in the state is named with the way to it: `tree.root.kids[0]`.
- Orders of threads with one switch are tried early, so most races are found soon.
- A note names an action that other functions of the file use, which may be meant as a helper.
- `asyncio.run` in an action that is not `async` works with threads and timers.
- `subprocess.run` works in a step on every system, also where Python reads its pipes in threads (Windows).
- `--keep-going` reports each rule and action that fails, not only the first.
- A pass that may rest on the order of a set of strings says which hash seed it was found with.
- A call that changes an object pyv can't copy stops the run. Where pyv can't see that, the result says so.
- A `TypeVar`, `ParamSpec` or `TypeVarTuple` can be in the state.
- Log messages of the code under check are not printed, unless the model sets up logging.
- `--max-time` stops a search that takes too long, and a long one shows how far it is on the terminal.
- `--step-into` follows an installed package as the model's own code, so that races between threads inside it are found.
- `--only` runs the actions it names and leaves out the rest.
- `--hash-seeds`: a pass that may rest on the order of a set of strings is tried with two further orders.
- `pyv.advance(seconds)` lets time pass in an action, and `time.sleep` moves the clock in a step without threads.
- `datetime.now()`, `date.today()`, `time.localtime()` and the like follow the clock that the check holds.
- `--graph`, `--explain`, `--replay` and a Python API.
