# How it works

You don't need this page to use pyv. It is for reading the code, or judging how far to trust a result.

## A run

1. **Read the file.** pyv imports the model, so its top-level code runs. Public functions become
   actions, marked functions become rules, and type hints give the values each argument is tried with.
2. **Find the state.** The state is the file's variables, and whatever else its code can change: the
   variables of your other files, class attributes, closures and caches.
3. **Search.** From each state pyv puts the variables back, makes one call for real, and looks at what
   it left. A state it has not seen before joins the queue. The search goes breadth first, so the first
   run found that breaks an invariant is one of the shortest.
4. **Check the rules.** Invariants are checked in each state, and `@always` rules on each step. Rules
   about the future are checked once every state is known, by looking for a loop that never does what the
   rule asks.

Each call is made twice from the same state. If the two differ, something that matters is not in the
state, and pyv stops instead of giving an answer it can't stand behind.

## Threads

The threads are real, but only one runs at a time, and pyv picks which. It follows each thread one
bytecode at a time and works out what the next one touches. Switching threads only matters where two of
them touch the same thing and one writes to it, so those are the places it tries. The call is made again
for each order.

## Async

Tasks run on an event loop that decides nothing for itself. Wherever more than one thing could happen
next, the search tries each. A task that is halfway through can't be copied, so pyv gets back to a state
by running its steps again from the start.

## Where things are

| Folder or file | What it does |
| --- | --- |
| `cli.py` | The command and what it prints |
| `model.py` | Reads a file into actions, rules and values to try |
| `tags.py`, `assume.py`, `refine.py` | The marks and types a model imports |
| `graph.py` | Draws the states |
| `search/explore.py` | The search, and sharing it between processes |
| `search/liveness.py` | Rules about the future |
| `search/outcomes.py` | What the end of a call means: a pass, a refusal or a failure |
| `search/differences.py` | What sets two states apart, in words |
| `search/places.py` | The source line of an exception or a wait |
| `search/progress.py` | How far a search has got, and its time limit |
| `search/results.py` | `CheckResult`, `Violation` and `TraceStep` |
| `search/symmetry.py` | Whether interchangeable values can safely be treated as one |
| `memory/state.py` | Finds the state, copies it and puts it back |
| `memory/values.py` | Compares and copies single values |
| `memory/outside.py`, `memory/caches.py` | Changes outside the model, and `functools` caches |
| `running/guard.py` | Time limits, `sys.exit`, stdin and new processes |
| `running/bytecode.py` | What each bytecode touches |
| `running/threads.py` | The thread scheduler, and its locks and pools |
| `running/tasks.py` | The event loop, and the search for async models |

Only what `import pyv` offers is public. The modules above can change in any release.
