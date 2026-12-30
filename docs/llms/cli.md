# Command line

```shell
pyv counter.py                 # check the file
pyv counter.py --deadlock      # also report states no action changes
pyv counter.py --graph         # also draw the states, in counter.states.html
pyv counter.py --max-states N  # stop after N distinct states (default 1,000,000)
pyv counter.py --max-time S    # stop a search not finished after S seconds (default no limit)
pyv counter.py --no-repeat     # don't make each call twice
pyv counter.py --crashes       # report every exception, but for --may-raise NAME and @may_raise
pyv counter.py --max-tasks N   # async actions running at once (default 3)
pyv counter.py --max-faults N  # calls on a stand-in that may fail in one run (default 1)
pyv counter.py --keep-going    # after a violation, search again without the rule or action that failed
pyv counter.py --only NAME     # run this action and leave out the rest (repeatable)
pyv counter.py --step-into PKG # follow an installed package as your own code: races inside it (repeatable)
pyv counter.py --hash-seeds N  # orders of sets of strings to try before a pass (default 3)
pyv counter.py --full-trace    # print every variable at each step, not only what it changed
pyv counter.py --replay '...'  # run one printed schedule again
pyv counter.py --workers N     # processes that share the search (default auto: one a core)
pyv counter.py --max-switches N  # run threads with at most N switches, not in every order
pyv counter.py --call-timeout S  # report a call still going after S seconds (default 10; 0 for no limit)
pyv counter.py --explain       # print what pyv makes of the file, as JSON
pyv --version                  # print pyv's version
pyv one.py two.py              # check several files; the exit status is the worst of them
```

`--step-into cachetools` lets threads be switched inside an installed package, and makes what its modules keep part
of the state. The package's own `raise` is a violation unless `@may_raise` allows it. The package's functions and
methods do not become actions. Not for Python's own modules: copy the file beside the model under another name.

A pass that may rest on the order of a set of strings is checked again with `PYTHONHASHSEED` 1 and 2, each for twice as
long as the first check took and at least 10 seconds; the report ends with what came of it. A violation found that way has its
own exit status and trace. `--hash-seeds N` tries N seeds with no such limit, and `--hash-seeds 1` or a
`PYTHONHASHSEED` of your own tries one. `check()` always tries one.

A trace shows every variable at step 1, and at each later step the ones that changed:
`(nothing changed)` for none (a task may still have moved on), `no x` for a variable that was
deleted, `store._items['a'] = 1` for a part of a value too long to print again (over 200
characters; at most six parts, then how many more), and `box = Box() (hits changed from 0 to 1)` for a change that the value's own `repr`
leaves out. A trace of more than ten steps ends with the last state in full. `TraceStep.state` in the
Python API and the drawing always have every variable.

A search of more than three seconds shows how far it has got on stderr, when that is a terminal.

| Exit status | Meaning |
| --- | --- |
| `0` | no violation |
| `1` | an error in the model or the command |
| `2` | the search stopped at `--max-states` or `--max-time` before it finished |
| `11` | deadlock |
| `12` | an invariant or step rule broken, or an error in an action |
| `13` | a rule about the future broken |
| `130` | stopped by Ctrl-C |
