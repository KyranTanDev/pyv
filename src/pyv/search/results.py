"""What a search gives back."""

from dataclasses import dataclass, field
from typing import Any

from ..memory.state import State, shown
from ..model import format_state
from .differences import changes


@dataclass
class TraceStep:
    label: str
    state: State | None
    # The step's place among the explored states, when the state it reaches is one of them.
    node: int | None = None


@dataclass
class Violation:
    kind: str
    name: str
    message: str
    trace: list[TraceStep]
    # The steps a liveness counterexample repeats forever. Empty means it stays put.
    loop: list[TraceStep] | None = None
    # The lines an exception came from, with what a failed `assert` compared; for a deadlock, the
    # line where each thread or task waits.
    where: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    ok: bool
    states_generated: int
    distinct_states: int
    depth: int
    violation: Violation | None = None
    checked: list[str] = field(default_factory=list)
    # For a run with tasks: the schedule that reaches the violation, to run again with `replay`.
    schedule: str | None = None
    # State kept outside the file's variables that changed during the run.
    tracked: list[str] = field(default_factory=list)
    # The states and steps that were explored, for drawing.
    graph: Any = field(default=None, repr=False, compare=False)
    # Things a reader should know about how the run went.
    notes: list[str] = field(default_factory=list)
    # What the result takes on trust, one sentence each: the marks under `assume`, and what a
    # limit such as `max_tasks` kept from being tried.
    assumed: list[str] = field(default_factory=list)
    # For a run of one schedule (`replay`): the steps it took.
    replayed: list[TraceStep] | None = None

    def __str__(self) -> str:
        """The report the command prints."""
        notes = [f"\n\nNote: {note}." for note in self.notes if note not in self.assumed]
        return format_result(self, f"check(..., replay={self.schedule!r})") + "".join(notes)


# A run with more steps than this ends with the whole of its last state: what it holds is spread
# over too many lines above.
_LONG = 10


def _format_steps(steps: list[TraceStep], is_full: bool, before: list[TraceStep] | None = None) -> list[str]:
    """Each step with what it changed. `before` is the steps these follow, if they do; else the
    first is where the run starts, and is written in full."""
    width = max(len(step.label) for step in steps)
    last = before[-1].state if before else None
    lines: list[str] = []
    label, first = "", 0  # of the steps last written
    for number, step in enumerate(steps, len(before or ()) + 1):
        if step.state is None:
            values = "(raised here)"
        else:
            values = format_state(shown(step.state)) if is_full or last is None else changes(last, step.state)
            last = step.state
        if step.label == label and values == "(nothing changed)" and lines[-1].endswith("(nothing changed)"):
            lines[-1] = f"  {first}. {step.label.ljust(width)}  {number - first + 1} times (nothing changed)"
            continue
        label, first = step.label, number
        lines.append(f"  {number}. {step.label.ljust(width)}  {values}")
    if len(steps) > _LONG and not is_full and last is not None:
        lines += ["", f"  The last state in full: {format_state(shown(last))}"]
    return lines


def format_result(result: CheckResult, replay: str, is_full: bool = False) -> str:
    """The report on a result. `replay` is how to run a violation's schedule again. A step of a trace
    is printed with the variables it changed, or with `is_full` with all of them."""
    lines = []
    violation = result.violation
    if violation is None:
        checked = f": {', '.join(result.checked)}" if result.checked else ""
        lines.append(f"No violations found{' on this schedule' if result.replayed else ''}{checked}")
        if result.replayed:
            lines += ["", *_format_steps(result.replayed, is_full)]
    else:
        steps = len(violation.trace) - 1
        lines += [f"Violation: {violation.message} (after {steps} step{'s' if steps != 1 else ''})", ""]
        lines += _format_steps(violation.trace, is_full)
        if violation.loop:
            lines += ["", "  then these steps repeat forever:", *_format_steps(violation.loop, is_full, violation.trace)]
        elif violation.loop is not None:
            lines += ["", "  then nothing has to happen: the run can stay in this state forever"]
    if violation is not None and violation.where:
        heading = "Where each one waits:" if violation.kind == "deadlock" else "Where it happened:"
        lines += ["", heading, *(f"  {line}" for line in violation.where)]
    if result.assumed:
        # Part of every report, so a pass is never read without it.
        lines += ["", "Assumed, not checked:", *(f"  {line}" for line in result.assumed)]
    if result.tracked:
        lines += ["", f"Also kept as state, though not variables of this file: {', '.join(result.tracked)}"]
    if result.schedule is not None and violation is not None:
        lines += ["", f"Replay it: {replay}"]
    lines += [
        "",
        f"{result.states_generated:,} states generated, {result.distinct_states:,} distinct, depth {result.depth}",
    ]
    return "\n".join(lines)
