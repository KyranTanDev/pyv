# Coming from TLA+ or tla-ts

pyv follows the conventions of [tla-ts](https://github.com/aidenybai/tla-ts), written the way Python
does things.

| TLA+ | tla-ts | pyv |
| --- | --- | --- |
| `VARIABLES` | top-level `let` | module-level variable |
| `CONSTANTS` | `const` | `UPPER_CASE` variable |
| an action in `Next` | exported function | public function |
| an invariant | exported boolean function | function marked `@invariant` |
| `<>P` | `@eventually` | `@eventually` |
| `[]<>P` | `@alwaysEventually` | `@always_eventually` |
| `<>[]P` | `@eventuallyAlways` | `@eventually_always` |
| `P ~> Q` | `@leadsTo target` | `@leads_to(target)` |
| `[][A]_vars` | `@always` | `@always` |
| `WF_vars(A)` | `@fair` | `@assume.fair` |
| `SF_vars(A)` | `@strongFair` | `@assume.strong_fair` |
| `CONSTRAINT` | `@constraint` | `@assume.within` |
| `ACTION_CONSTRAINT` | `@actionConstraint` | `@assume.steps` |
| `VIEW` | `@view` | `@assume.view` |
| `SYMMETRY` | `@symmetric` | `assume.symmetric` |

The differences that matter:

- pyv checks by running your Python directly, and writes no TLA+.
- tla-ts takes any exported boolean function for an invariant. pyv asks for `@invariant`.
- `@refines` takes another Python model, not a `.tla` file.
- pyv finds a program's state by looking for it, where tla-ts runs the program in an interpreter of
  its own.
