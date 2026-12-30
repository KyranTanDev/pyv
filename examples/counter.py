from pyv import invariant

count = 0


def increment():
    global count
    count += 1


@invariant
def small() -> bool:
    return count < 3
