# Values tried for each type

To choose the values yourself, list them by parameter:

```python
@assume.values(customer=["alice", "bob"])
async def buy(customer: str): ...
```

They stand in for what the type would give, and for the default. The type can be anything, or
left out, so a type checker still lets the rest of your code call `buy(user.name)`. The result
lists the values under "Assumed, not checked". `Literal["alice", "bob"]` tries the same two, and is
right when no other value is allowed. Parameters that aren't listed get the values of their type:

| Hint | Values |
| --- | --- |
| `Literal[1, 5, 20]` | `1`, `5`, `20` |
| `bool` | `False`, `True` |
| an `Enum` | each member |
| a `Flag` | every combination of its members, and none of them |
| `Annotated[int, range(4)]` | `0`, `1`, `2`, `3` |
| `X \| Y`, `Optional[X]` | the values of each: `int \| bool` tries `1` and `True` both |
| `tuple[X, Y]` | every pair |
| `list[X]`, `tuple[X, ...]` | every list of up to 3 items |
| `set[X]`, `frozenset[X]`, `dict[K, V]` | every set or dict of up to 3 keys |
| `Sequence[X]`, `Iterable[X]`, `Collection[X]` | as `list[X]` |
| `Mapping[K, V]`, `MutableMapping[K, V]` | as `dict[K, V]` |
| `collections.abc.Set[X]` | as `frozenset[X]` |
| a dataclass, `NamedTuple` or `TypedDict` | every combination of its fields that the class accepts |
| a `TypedDict` key that is `NotRequired`, or in one with `total=False` | there with each value, and left out |
| a type that names itself, such as `type Tree = int \| list[Tree]` | followed two levels down: numbers, and lists of numbers and of `[]` |
| `*args: X`, `**kwargs: X` | every tuple of up to 3; every dict under the keys `a` and `b` |
| `str` | `""`, `"a"`, `"b"` |
| `int` | the integers from `-3` to `3` |
| `float` | `-1.5`, `0.0`, `0.5`, `2.0` |
| `bytes` | `b""`, `b"a"`, `b"b"` |
| `complex` | `0j`, `1+0j`, `1j`, `-1.5+2j` |
| `Decimal` | `-1.5`, `0`, `0.1`, `2` |
| `Fraction` | `-3/2`, `0`, `1/2`, `2` |
| `date` | 1 January, 29 February and 31 December 2024 |
| `datetime` | midnight on 1 January, 12:30 on 29 February and 23:59:59 on 31 December 2024 |
| `time` | `00:00`, `12:30`, `23:59:59` |
| `timedelta` | minus one day, zero, one second, one day |
| a `NewType`, `type X = ...`, `Final[X]` | the values of the type it names |
| a `TypeVar` with constraints or a bound | the values of each constraint, or of the bound |
| a class of yours whose `__init__` gives each parameter a type | every object those types make |
| a parameter with a default | the default too, when the type doesn't list it |
| `Annotated[int, lambda n: n > 0]` | the integers from `-3` to `3` that fit your condition |
| `Annotated[int, is_positive]`, where `def is_positive(n) -> bool` | the same: a named function counts when its return type is `bool` |
| `Annotated[int, annotated_types.Gt(0)]`, pydantic's `Field(gt=0)` | the same, for `Gt`, `Ge`, `Lt`, `Le`, `Interval` and `MultipleOf` |

Anything else in an `Annotated[...]` belongs to another tool and limits nothing: a validator
that hands back a cleaned-up value, a `Doc(...)`, a marker object. A function among them is
named in a note. A condition must answer `True` or `False`; one that returns anything else,
or raises for a value of its type, stops the load.

Values that are equal and of different types are different values, as they are different
states: `1`, `True` and `1.0` are each tried, and so are `0.0` and `-0.0`.

A type whose values come to more than 1,000,000, such as `list[list[list[int]]]`, is an error
before any of them is made. A parameter type that names something missing when the file runs,
such as an import kept under `if TYPE_CHECKING:`, is an error that names the parameter; a
return type like that is ignored.

`Any`, `object`, a `TypeVar` with no constraint or bound, `Callable`, a `Protocol` and an
abstract class name no values to try, and the error says what to write in their place. A
parameter whose type leaves no value at all is an error too, since its action would never
be called.
