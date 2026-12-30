# Seeing the states

`--graph` writes a page that draws what a run explored. It is one file with nothing to
install, so it opens in any browser and can be sent to someone else.

```shell
pyv counter.py --graph            # writes counter.states.html
pyv counter.py --graph out.html   # or name the file
```

- Each circle is a state and each arrow is one call. Rows go by the number of calls from the
  start.
- Clicking a state shows its values, the shortest way to reach it, and the calls from it.
- A failing run is drawn in red, with buttons to walk through it a call at a time. A call that
  raised, or broke a rule about a step, ends in a cross. Steps that repeat forever are dashed.
- Clicking an action's name hides its arrows, which helps once there are many.
- A call that leaves a state as it was isn't drawn. "Show calls that change nothing" draws
  each as a dashed loop, and `page.html#all` opens with them shown.
- `page.html#state=5` or `#step=2` opens with that state or step selected.

Up to 1,500 states are drawn.
