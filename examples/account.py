from pyv import assume, invariant

balance = 10
locked = False


@assume.values(amount=[1, 5, 20])
def withdraw(amount: int):
    global balance
    if locked:
        return
    balance -= amount


def lock():
    global locked
    locked = True


@invariant
def never_negative() -> bool:
    return balance >= 0
