# How it works

## The search

1. The file is imported, and its state, actions and rules are determined.
2. From each starting state, every action is called with every combination of values. The resulting state is
   recorded, and the previous one restored.
3. Step 2 is repeated from each new state until none remain.
4. Rules about states and steps are checked during the search. Rules about the future are checked at its end,
   on the complete graph of states.

The search is breadth-first, so the first violation of a state or step rule has a shortest trace. States
seen before are not explored again, so a model that can run forever is still finite if its states are.

Every call is made twice from the same state. If the results differ, the call depends on something outside
the state, and the check stops.

## Concurrency

- **Async:** tasks run on an event loop of pyv's own, which leaves every choice of the next task to the
  search.
- **Threads:** they are real threads, but one runs at a time. pyv uses Python's debugger hook to pause
  a thread between single instructions, and switches only where two threads touch the same thing.

## Changes to the standard library

While a check runs, some functions are replaced in the current process, and restored afterwards. Files and
the Python installation are not modified.

| Replaced | Behaviour during a check |
| --- | --- |
| The clock and random numbers | Give answers that can be repeated |
| Locks, thread start and join, `sleep` | Let pyv choose the next thread |
| Writing files | Stops the check |

## Equivalents in TLA+

Models are run directly as Python and are not translated to TLA+.

| TLA+ | pyv |
| --- | --- |
| `VARIABLES` | variables at the top of the file |
| `CONSTANTS` | `UPPER_CASE` variables |
| an action in `Next` | a public function |
| an invariant | `@invariant` |
| `[][A]_vars` | `@always` |
| `<>P` | `@eventually` |
| `[]<>P` | `@always_eventually` |
| `<>[]P` | `@eventually_always` |
| `P ~> Q` | `@leads_to` |
| `WF_vars(A)`, `SF_vars(A)` | `@assume.fair`, `@assume.strong_fair` |
| `CONSTRAINT`, `ACTION_CONSTRAINT` | `@assume.within`, `@assume.steps` |
| `VIEW`, `SYMMETRY` | `@assume.view`, `assume.symmetric` |

The layout of the source is described in [the detailed reference](llms/how-it-works.md#where-things-are).
