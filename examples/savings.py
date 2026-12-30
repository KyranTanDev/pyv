from pyv import assume, invariant

balance = 0
deposited = 0
withdrawn = 0


@assume.values(amount=[1, 2, 3])
def deposit(amount: int):
    global balance, deposited
    balance += amount
    deposited += amount


@assume.values(amount=[1, 2, 3])
def withdraw(amount: int):
    global balance, withdrawn
    if amount > balance:
        return
    balance -= amount
    withdrawn += amount


@assume.within
def small_amounts() -> bool:
    return deposited <= 10


@invariant
def never_negative() -> bool:
    return balance >= 0


@invariant
def books_balance() -> bool:
    return balance == deposited - withdrawn
