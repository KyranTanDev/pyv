from pyv import assume, invariant


class Wallet:
    def __init__(self):
        self.balance = 0
        self.spent = 0

    @property
    def total(self):
        return self.balance + self.spent

    def top_up(self, amount):
        self.balance += amount

    def pay(self, amount):
        if amount > self.balance:
            return False
        self.balance -= amount
        self.spent += amount
        return True


wallet = Wallet()
received = 0


@assume.values(amount=[1, 2, 3])
def top_up(amount: int):
    global received
    wallet.top_up(amount)
    received += amount


@assume.values(amount=[1, 2, 3])
def pay(amount: int):
    wallet.pay(amount)


@assume.within
def small_amounts() -> bool:
    return received <= 10


@invariant
def never_negative():
    return wallet.balance >= 0 and wallet.spent >= 0


@invariant
def nothing_lost():
    return wallet.total == received
