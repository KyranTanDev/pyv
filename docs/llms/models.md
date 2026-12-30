# Writing a model

| In your file | Meaning |
| --- | --- |
| Module-level variable | State |
| Module-level variable with a type and no value | State that starts as every value of the type |
| `UPPER_CASE` variable | A constant, left out of the state |
| Public function | An action: one possible step |
| Public `async def` function | An action that runs as a task (see [Async actions](async.md)) |
| Method marked `@action`, on an object kept in a variable | An action, named `counter.increment` |
| Class marked `@action` | Every public method you wrote in it is an action, as if each were marked |
| Public method of such an object, in a file with no function that is an action | An action, the same |
| The same, for an object kept in a variable's list, tuple or dict | An action, named `counters[0].increment` |
| Public name for a `functools.partial` of a function | An action that takes the parameters still to be given |
| Public variable holding an object of a class of the file that has `__call__` | An action, named for the variable |
| Public function marked `@invariant` | An invariant, checked in every state |
| Method marked `@invariant`, on an object kept in a variable | An invariant about that object, named `counter.small` |
| Function marked `@invariant` in a class, with no `self` | An invariant, named `Rules.small` |
| Public function under `functools.cache`, `lru_cache` or `staticmethod` | An action or a rule, as the function would be; the wrapper is what is called |
| `_private` function, or one marked `@assume.uncalled` | A helper: never called by the tool, only by your code. A note names a public function without a mark that another one uses |
| Parameter type hint | The values to try |

A file that defines `__all__` exports exactly those names. A function imported from another
file of yours is an action only when `__all__` lists it.

A mark is never passed over. Loading stops, and names the function and the mark, when one is
on something pyv would not use: a `_private` function, one `__all__` leaves out, one written
inside another function, one a later `def` of the same name replaces, a method of a class no
variable holds an object of, a class (only `@action` goes on one), or a function imported from another file that `__all__`
doesn't list. The same goes for a function with two kinds of mark (`@invariant` and
`@assume.fair`), and for `@leads_to`, `@may_raise`, `@refines` or `@assume.max_calls` written
without its brackets. The other marks work on a method as `@invariant` does.

A public name the file gives something else that can be called, such as `push = items.append`
or `size = len`, is not an action, and a note names each one and says why.

A rule gives its answer when it is called, and the answer is read as Python reads it in an
`if`: `None`, `0` and an empty list are false. A rule that is an `async def` or has a `yield`
is refused when the file is loaded, and a rule that returns a generator, a coroutine, an
iterator such as `map(...)` or a function stops the run: each is true whatever the rule
meant, so it could never fail.

To run every public method of a class in a file that also has functions, mark the class:

```python
@action
class Door:
    def push(self): ...     # an action, door.push
    def pull(self): ...     # an action, door.pull
    def _oil(self): ...     # a helper

door = Door()
```

Methods it inherits from a library's class are left out, and so is one marked
`@assume.uncalled`. A class that inherits from a marked class is marked too.

A method counts whether it is plain, a `@classmethod` or a `@staticmethod`. The objects in a
list or dict are the ones there when the file is loaded; a step of one that has since left
its list does nothing.

A file inside a package (a folder with an `__init__.py`) is loaded as the module of the
package it is, so its relative imports work.

A rule is never guessed from a function's shape. pyv asks for `@invariant`, so a step such as a `pop` that
reports whether it removed anything stays an action.

A variable given a type and no value starts once from each value of that type, so the rules
are checked from every one of them:

```python
holder: Literal["alice", "bob"] | None    # three starting states
```

## When an action raises

| What happens in the call | What it means |
| --- | --- |
| Your code runs a `raise` of its own | The call is turned down, as if it had not been made |
| That `raise` is of `KeyboardInterrupt`, `SystemExit`, `GeneratorExit` or another `BaseException` that is not an `Exception` | A bug: these stop a program. `@may_raise(KeyboardInterrupt)` says otherwise |
| Python raises: a missing key, a bad index, `None` used as a number | A bug: the run fails with the steps that got there |
| An `assert` fails | A bug, the same |
| The call calls `sys.exit` or `os._exit` | A bug: "`go()` called sys.exit(3)", with the steps that got there |
| The call is still going after 10 seconds | A bug: "`go()` did not return within 10s". `--call-timeout SECONDS` changes the 10; `0` is no limit |
| The call reads from stdin, as `input()` does | Stdin is at its end, so Python raises `EOFError`: a bug, as above |
| The call starts a process (`multiprocessing`, `os.fork`) | The run stops with an error: hand the model a stand-in |

The time limit is for one call, however many calls a run makes, and a rule that never returns
is reported the same way.

So a `raise` is another way to write a guard. `--crashes` reports those too, except for
exceptions you say are part of the design, with `@may_raise(ValueError)` on the action or
`--may-raise ValueError` on the command line. Without it, a pass says in a note when every call of
an action ended in such a `raise`, or some orders of a call's threads did: those may be a bug, and
not a guard. A model with `async` actions has no such note.

`@assume.uncalled` keeps a public function out without renaming it. Use it for a function that only reads state, or that only your actions call. Leaving out
a function the real program can call hides whatever that call could break.
