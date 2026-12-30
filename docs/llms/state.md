# What counts as state

The state is the file's module-level variables, and with them everything else the file's code
can change:

| Kept as state | Example |
| --- | --- |
| A variable of another file of yours that the model imports | `store.count` |
| A class attribute, of a class inside a class or one made in a function too | `Ticket.issued`, `Outer.Inner.count` |
| What an enum member's value holds, and what a descriptor on a class keeps | `Colour.RED.value.append(1)` |
| A variable of a closure | `total` inside a function made by `_counter()` |
| An attribute set on a function | `bump.calls` |
| A default argument that gets changed, keyword-only ones and a method's too | `def keep(item, kept=[])` |
| What a `functools.partial` or a bound method kept in a variable carries | `add = partial(_add, [])`, `push = bag.add`, `push = items.append` |
| What `functools.lru_cache`, `cache` and `singledispatch` remember for a function of yours | `_cost.cache_info()`, `_show.register(int, ...)` |
| A variable of a file of yours that a call imports for the first time | `import helper` inside an action |
| A name in capitals that a function sets with `global` | `global _CONN; _CONN = connect()` |
| A variable an action creates with `global`, or deletes with `del` | `no x` in a trace |
| Which function or class a name holds | `handler = on_error` |
| What a `ContextVar` or a `threading.local` holds | `request_id.get()` |
| An attribute a call sets on a module that isn't yours | `string.x = 1`, `os.getpid = fake`, `builtins.x = 1` |
| A module your program makes and puts in `sys.modules` | `sys.modules["store"].count` |
| The environment variables and the working directory | `os.environ`, `os.getcwd()` |
| Settings of the interpreter that your code changes | `decimal.getcontext().prec`, `sys.setrecursionlimit`, `sys.argv`, `warnings.filters`, a logger's level and handlers, the locale |

All of it is copied before each call and put back after, and two states that differ in any
of it are different states. A trace prints the ones that changed during the run, and the result
names them:

```
  3. bump()  store.count = 2
  4. bump()  store.count = 3

Also kept as state, though not variables of this file: store.count
```

Two states are the same when they hold the same data, of the same types, in the same order,
shared the same way. `1`, `True` and `1.0` are three values, `0.0` and `-0.0` are two, and so
are `Decimal("1.0")` and `Decimal("1.00")`, or `Decimal("0")` and `Fraction(0)`. A dict with its
keys in another order is another dict, an `OrderedDict` after `move_to_end` is another
`OrderedDict`, and a set that gives its items in another order is another set, since code that
goes through one can tell. Two names for one list are not the same as two equal lists: a change
made through one name shows under the other only in the first. An object is compared field by
field, whatever its `__eq__` says, and copied field by field, whatever its `__deepcopy__`,
`__copy__` or `__reduce__` say. That holds for an object of a library's class written in
Python as much as for one of yours; only a class written in C is copied the way it says to
pickle one, and then the copy is compared with the original. One whose copy differs can't be state, and
is treated as any other value pyv can't copy (below).

Putting a state back fills the objects the program already has: a list, dict or object that
was there before a call is the same object after the state is put back, so `x is y`, a dict
keyed by `id(obj)` and a sentinel compared with `is` go on working.

The settings in the last row of the table are looked at only when the words for them appear
in your code (`getcontext`, `setrecursionlimit`, `argv`, `warnings`, `logging`, `locale`).

Three things are not state, and each is tested for:

- **A constant.** A name in capitals, in your file or one it imports, is never copied, and
  what it holds is the same object in every state. It is looked at after every call: when a call
  has changed what it holds, or made the name hold something else, the run stops and names the
  constant and the call. A name in capitals that one of your functions sets with `global NAME`
  is plainly not a constant, and is state. So is one your file hands to `pyv.state(...)`, for a
  library that changes what it keeps under such a name: `pyv.state(Lock._EVENTS, name="events")`.
- **A file.** pyv can't put a file back as it was. A call that opens one for writing, or
  removes, renames or makes one, stops the run with an error that names the file, and the
  write is not made. Reading a file is fine. Keep what the file holds in a variable while
  checking, or use a stand-in for it.
- **Anything else pyv can't see or rewind**: a database,
  a counter a library keeps for itself, a list an installed package changes in place, a value
  kept by code written in C. Two tests look for it, and the run stops with what they found,
  naming the variable and, where the two results print alike, the field that differs:
  - Every call is made twice from the same state, and the two must leave the same state. With
    an `@assume.view`, they may differ in what it leaves out.
  - When the search is over, the calls of the trace it found are made once more, or one call
    of each action when it found nothing, and each must do what it did the first time. This
    catches one action changing something hidden that another reads.

  `--no-repeat` skips both, which halves the time a run takes.

The environment variables, the working directory, and what a call sets on a module that isn't
yours are put back before every call and when the check is over, and a trace names them when
they changed. On such a module only setting an attribute is followed (`json.x = 1`,
`time.sleep = fake`): a list or dict of Python's own that is changed in place
(`sys.path.append(...)`) is not.

A value pyv can't copy and compare, such as a lock or an open connection, is put back as the
same object. A variable of the file that holds one is left out of the state, and the run says
so in a note. A model that only reads it works. If a call changes it, the run stops and names
the variable and the call, since that change would stay behind in every other state: keep a list
of the calls instead, and make them on a new object at each step
([Replay](finding-bugs.md#replay)). A change is seen in the fields pyv can read and in how the object
is pickled. An object that shows neither, such as a database connection or a `hashlib` hash, is
named under "Assumed, not checked": if a call changes it, the result means nothing. A list or
object that holds one is an error that names the variable and the value: keep it in a variable
of its own. A lock inside an object is the exception: it is the same lock in every state, and
is fine for as long as nobody holds it when a call is over; one still held is an error. A
generator or an iterator can't be rewound to where it was, so one in a variable is always an
error: keep a list and an index into it. An object of a class written in Python that has a
`__next__` is not one of these, since where it is, is in its fields.

A finalizer (`__del__`) or a weak reference's callback runs in the call that drops the object,
as it does in Python, and not when pyv throws a copy away. Two things are refused where the state
has a finalizer or a weak reference in it. One is a call that drops a function made inside
another, when that function held such an object: pyv keeps every such function, so the object would
not go. The other is an object that was dropped, comes back when an earlier state is put back, and
whose `id()` is kept in the state: it would be another object.

A rule only reads the state. A rule that changes it stops the run and says what it changed.
One change is let through, with a note: a rule that reads a value which is worked out on the
first read and kept (a field that goes from `None` to a value, a key added to a dict), when
reading it again gives the same answer and changes nothing more. What the rule kept is thrown
away, so the next call starts from the state the last call left. The `before` that a rule about
a step is given is a copy, so what the rule does to that goes no further.

`@assume.view` still decides what makes two states the same, so it can leave any of this out.
