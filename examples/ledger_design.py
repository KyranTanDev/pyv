"""The simple design that ledger.py is checked against: a transfer happens in one step."""

from typing import Annotated, Literal

from pyv import assume, invariant

Owner = Annotated[Literal["alice", "bob"], assume.symmetric]

balances: dict[Owner, int] = {"alice": 2, "bob": 2}


@assume.values(amount=[1, 2])
def transfer(source: Owner, to: Owner, amount: int):
    if source != to and balances[source] >= amount:
        balances[source] -= amount
        balances[to] += amount


@invariant
def no_overdraft():
    return balances["alice"] >= 0 and balances["bob"] >= 0
