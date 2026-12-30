# Checking against a simpler model

`@refines` checks a file against a second, simpler one that says what should happen. The
function returns the simpler model's variables, worked out from this file's state.

```python
# ledger.py: a transfer in two steps, begin then commit
@refines("ledger_design.py")
def as_design():
    return {"balances": balances}
```

Every step must then either leave those variables alone or change them the way one action of
`ledger_design.py` would. A step the design has no action for fails, with the calls that led
to it:

```text
Violation: as_design: commit() is not a step of ledger_design.py, which can't go
from balances = {'alice': 2, 'bob': 2} to balances = {'alice': 1, 'bob': 2}
```

What the design's `@assume.within` or `@assume.steps` leaves out is no step of the design: its own
check never looked there, so its rules say nothing about it. A design with `async` actions or
`@assume.max_calls` is refused.

A step that changes nothing the design can see always passes, so this never shows that
anything happens. That takes an "eventually" rule. See `examples/ledger.py`.
