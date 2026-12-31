# Limitations

## Meaning of a pass

A pass means that no order of the model's actions breaks its rules, for the values, sizes and limits that
were used. It is not a proof for all inputs.

- Only the listed or default values are tried.
- Only the model's actions are run. Behaviour of the real program that the model leaves out is not covered.
- Only the model's rules are checked, with exceptions and deadlocks between tasks or threads.
- Rules are checked between steps.
- Assumptions are not verified. Each result lists them.

## Violations that can be missed

| Area | Limitation |
| --- | --- |
| Async | At most 3 tasks at once by default. Deadlocks are not reported while that limit is reached |
| Threads | Library code is not interrupted, unless [`--step-into`](command-line.md#options) names the package. Threads don't outlive their step |
| `asyncio.run` in an action that is not `async` | Tasks run in the order asyncio gives them. An `async` action tries every order |
| Orders of threads | Above 2,000 per step, only orders with up to two switches are run. More than 10,000 of those stop the run |
| Library data | Data an installed package keeps for itself may not be tracked |
| Values that can't be copied | A variable that holds one, such as a NumPy array, is left out of the state with a note. A call that changes it stops the run. When pyv can't see whether one did, the result says so |
| Sets of strings | Three orders by default. [`--hash-seeds`](command-line.md#options) tries more. `check()` tries one |
| Random numbers | One fixed sequence is used |
| The clock | Stands still between steps, except in models with `async` actions and when an action calls [`pyv.advance`](outside-services.md#time). Within a step it moves at a sleep, or when a wait with a time limit runs out. A sleep doesn't move it once the step has started a thread |

## Unsupported

- **Databases, networks and other services.** They need a [stand-in](outside-services.md).
- **Writing files and starting processes** with `multiprocessing`. The check stops. `subprocess` is not
  intercepted, and the command runs each time, which gives [a way to check code that writes files](finding-bugs.md#code-that-writes-files).
- **Python versions** other than 3.13, 3.14 and 3.15.

## Resources

- Every state is kept in memory.
- Models with `async` actions use one core.
- On Windows, the search uses one core and calls have no time limit. A step that starts programs with `asyncio` fails
  there, since pyv uses an event loop that can't.

Models are executed as ordinary Python, with the permissions of the current user. Check only trusted files.

The [detailed list](llms/limitations.md) has further cases.
