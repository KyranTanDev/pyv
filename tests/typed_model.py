"""Checked by mypy --strict and Pyright, not by pytest: a mark leaves the type of what it is put on alone."""

import functools
from collections.abc import Awaitable, Callable
from typing import Any, assert_type

from pyv import action, always, assume, invariant, leads_to, may_raise


def logged[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(function)
    def inner(*args: P.args, **kwargs: P.kwargs) -> R:
        return function(*args, **kwargs)

    return inner


@assume.fair
def pay(amount: int) -> str:
    return str(amount)


@may_raise(ValueError, KeyError)
@assume.max_calls(2)
def several(amount: int, *, note: str = "") -> str:
    return note * amount


@assume.fair
@logged
def mark_outside(amount: int) -> str:
    return str(amount)


@logged
@assume.fair
def mark_inside(amount: int) -> str:
    return str(amount)


@assume.fair
async def fetch(key: str) -> bytes:
    return key.encode()


@action
def same[T](item: T) -> T:
    return item


@assume.values(customer=["alice", "bob"], amount=range(3))
def buy(customer: str, amount: int = 1) -> str:
    return customer * amount


@assume.within
def small() -> bool:
    return True


@invariant
def holds() -> bool:
    return True


@leads_to(holds)
def leads() -> bool:
    return True


@always
def step_rule(before: Any) -> bool:
    return True


class Counter:
    @action
    def add(self, amount: int) -> str:
        return str(amount)

    @invariant
    @staticmethod
    def fixed() -> bool:
        return True

    @action
    @classmethod
    def make(cls, size: int) -> "Counter":
        return cls()


assert_type(pay(1), str)
assert_type(several(1, note="a"), str)
assert_type(mark_outside(1), str)
assert_type(mark_inside(1), str)
fetched: Callable[[str], Awaitable[bytes]] = fetch
assert_type(same(1), int)
assert_type(buy("any name"), str)
assert_type(small(), bool)
assert_type(holds(), bool)
assert_type(leads(), bool)
assert_type(step_rule(None), bool)
assert_type(Counter().add(1), str)
assert_type(Counter.fixed(), bool)
assert_type(Counter.make(1), Counter)

# Each of these must be an error. mypy --strict reports an ignore that nothing needed.
pay("1")  # type: ignore[arg-type]
several(1, note=2)  # type: ignore[arg-type]
mark_outside("1")  # type: ignore[arg-type]
mark_inside("1")  # type: ignore[arg-type]
Counter().add("1")  # type: ignore[arg-type]
buy(3)  # type: ignore[arg-type]
fetch(3)  # type: ignore[arg-type,unused-coroutine]
assume.fair(3)  # type: ignore[type-var]


@action
class Door:
    def push(self, times: int) -> str:
        return "." * times


assert_type(Door(), Door)
assert_type(Door().push(2), str)
