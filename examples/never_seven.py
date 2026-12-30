from pyv import assume, invariant

x = 0


def step():
    global x
    x += 2


@assume.within
def small_numbers() -> bool:
    return x <= 20


@invariant
def never_seven() -> bool:
    return x != 7
