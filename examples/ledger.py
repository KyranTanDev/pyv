"""A ledger that moves money in two phases, checked against the one-step design."""

from typing import Annotated, Literal

from pyv import assume, invariant, refines

Owner = Annotated[Literal["alice", "bob"], assume.symmetric]

balances: dict[Owner, int] = {"alice": 2, "bob": 2}
pending: tuple[Owner, Owner, int] | None = None
log: list[str] = []


@assume.values(amount=[1, 2])
def begin(source: Owner, to: Owner, amount: int):
    global pending
    if pending is None and source != to and balances[source] >= amount:
        pending = (source, to, amount)
        log.append("begin")


def commit():
    global pending
    if pending is None:
        return
    source, to, amount = pending
    balances[source] -= amount
    balances[to] += amount
    pending = None
    log.append("commit")


@assume.view
def what_matters():
    """The log grows forever and decides nothing, so states that differ only by it are one state."""
    return balances, pending


@assume.steps
def small_transfers(before):
    """Leaves out steps that begin a transfer of the whole balance."""
    return pending is None or pending[2] < before.balances[pending[0]] or pending[2] == 1


@refines("ledger_design.py")
def as_design():
    return {"balances": balances}


@invariant
def no_overdraft():
    return balances["alice"] >= 0 and balances["bob"] >= 0
