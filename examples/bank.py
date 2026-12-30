import enum

from pyv import assume, invariant


class Status(enum.Enum):
    OPEN = "open"
    FROZEN = "frozen"


balances = {"alice": 2, "bob": 2}
status = Status.OPEN
last_sender: str | None = None


@assume.values(source=["alice", "bob"], to=["alice", "bob"])
def transfer(source: str, to: str, amount: int):
    global last_sender
    if status is Status.FROZEN or amount <= 0 or balances[source] < amount:
        return
    balances[source] -= amount
    balances[to] += amount
    assert balances[source] >= 0
    last_sender = source


def freeze():
    global status
    status = Status.FROZEN


@invariant
def no_overdraft():
    for owner in balances:
        if balances[owner] < 0:
            return False
    return True


@invariant
def total_is_kept():
    total = 0
    for balance in balances.values():
        total += balance
    return total == 4
