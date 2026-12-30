# Rules about the future and assumptions

## Rules about the future

| pyv | Meaning |
| --- | --- |
| `@eventually` | Becomes true at some point in every run |
| `@always_eventually` | Keeps becoming true |
| `@eventually_always` | Becomes true and stays true |
| `@leads_to(target)` | Whenever this is true, `target` follows |
| `@always` | A rule about each step; takes the state before it |
| `@assume.within` | States where it is false aren't explored, starting states included |
| `@assume.fair` | The action can't be ignored forever while possible |
| `@assume.strong_fair` | The action can't be ignored forever if it keeps becoming possible |

As in TLA+, a run may stop making progress at any point unless an action is fair, so most
"eventually" properties need at least one `@assume.fair` action. See `examples/traffic_light.py`.

## What a result takes on trust

Most marks add a check. These do the opposite: they tell pyv to leave something out, or to
take your word for something about the real system. A wrong one can hide a bug, so they all
live under one name, `assume`, and searching a file for `assume.` finds every one.

```python
from pyv import assume

@assume.fair
def collect_all(): ...
```

| Mark | What you are asking pyv to assume |
| --- | --- |
| `@assume.fair` | The action runs eventually, as long as it stays possible |
| `@assume.strong_fair` | The action runs eventually, as long as it keeps becoming possible |
| `@assume.within` | The condition holds; states where it doesn't are left out |
| `@assume.values(name=[...])` | The action is only called with these values for that parameter |
| `@assume.steps` | The condition holds for every step; other steps are left out |
| `@assume.uncalled` | Nothing outside the file calls the function, so it isn't a step |
| `@assume.max_calls(n)` | The action runs at most `n` times in one run |
| `@assume.view` | States with the same returned value behave the same |
| `assume.symmetric` | The type's values are interchangeable |

Every result prints what it rested on, so a pass is never read without its conditions:

```
No violations found: nothing_lost, something_on_loan

Assumed, not checked:
  first_few_days is true: states where it isn't are left out
  collect_all runs eventually, as long as it stays possible
```

Fairness is listed only when a rule about the future uses it.
