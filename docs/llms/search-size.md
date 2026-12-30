# Keeping the search small

Three marks cut down the states a run visits. None of them is a rule: each tells the
search what to skip, so a wrong one can hide a bug. [Finding bugs in a
library](finding-bugs.md#when-a-search-is-too-large) lists what to try first.

```python
from typing import Annotated, Literal
from pyv import assume

Owner = Annotated[Literal["alice", "bob"], assume.symmetric]


@assume.view
def what_matters():
    return balances, pending


@assume.steps
def small_step(before):
    return count - before.count <= 1
```

| Mark | Effect | Only right when |
| --- | --- | --- |
| `@assume.view` | States with the same returned value are explored once | Nothing left out of the value affects a rule |
| `assume.symmetric` on a type | States that differ by swapping the type's values are explored once | No code treats one of the values specially, and every variable that holds them says so in its type |
| `@assume.steps` | Steps where the function is false are skipped. It may take the state before | The skipped steps can't happen, or you don't mean to cover them |

When a search stops at `--max-states` or `--max-time`, pyv says which variables made it so long, and how many
states there would be without each. One that no rule or later step needs is the first to take out:

```
pyv: stopped after 1,000 distinct states: bound the model with a @assume.within, or raise --max-states

What makes them, going by all 1,001:
  history  1,001 values; without it, 10 states
```

`@assume.view` and `assume.symmetric` are switched off, with a note, in a file that has rules about the
future, since merging states can hide or invent the loops those rules look for.

A string doesn't say which type it came from, so a symmetric type of strings is swapped only
where a type says the value is one:

```python
owner: Owner | None = None
balances: dict[Owner, int] = {"alice": 2, "bob": 2}
```

- The type may be on a variable, on a field of a class or dataclass, or inside `list`, `set`,
  `tuple`, `dict` and `X | None`. What `@assume.view` returns is read with the types of the
  variables it returns.
- If any state holds one of the strings anywhere else (a variable with no type, or an unrelated
  `side = "left"`), swapping could merge states that differ. The search is then made again
  with `assume.symmetric` off, and a note names the variable.
- A symmetric type of enum members needs none of this, since a member carries its class.
