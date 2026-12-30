"""The pyv command."""

import argparse
import builtins
import io
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .errors import PyvError, PyvIncompleteError, PyvPythonError
from .graph import DRAWN_LIMIT, render_graph
from .model import Model, load_model
from .running import guard
from .search.explore import check
from .search.progress import on_terminal
from .search.results import CheckResult, Violation, format_result

# TLC's exit statuses.
EXIT_CODES = {"deadlock": 11, "invariant": 12, "step": 12, "exception": 12, "refinement": 12, "liveness": 13}
ERROR_EXIT_CODE = 1
INCOMPLETE_EXIT_CODE = 2
# Stopped by Ctrl-C, as a shell reports it.
INTERRUPTED_EXIT_CODE = 130
# How many hash seeds a pass that may rest on the order of a set is tried with, when nobody says,
# and the seconds each further one is given at least.
HASH_SEEDS = 3
SEED_TIME = 10.0


def _flags(options: argparse.Namespace) -> str:
    """The options a schedule was found with that it needs to be run again: they number its
    tasks, let its calls fail and say what counts as a failure."""
    flags = ""
    for name, usual in (("max_tasks", 3), ("max_faults", 1), ("call_timeout", guard.DEFAULT_TIMEOUT)):
        value = getattr(options, name)
        if value != usual:
            flags += f" --{name.replace('_', '-')} {value:g}"
    for name in ("deadlock", "crashes"):
        if getattr(options, name):
            flags += f" --{name.replace('_', '-')}"
    for name in ("may_raise", "step_into", "only"):
        flags += "".join(f" --{name.replace('_', '-')} {shlex.quote(value)}" for value in getattr(options, name))
    return flags


def _seed() -> str:
    """The hash seed this run was given, as the start of a command, unless it is the usual one."""
    seed = os.environ.get("PYTHONHASHSEED", "random")
    return f"PYTHONHASHSEED={seed} " if seed.isdecimal() and int(seed) else ""


def _explain(model: Model) -> str:
    """What pyv made of each function of a model's file, as JSON."""
    roles = {action.name: "action" for action in model.actions}
    roles.update({rule.name: "invariant" for rule in model.invariants if rule.variable is None})
    roles.update({rule.name: "step rule" for rule in model.step_properties})
    roles.update({item.name: f"property ({item.kind})" for item in model.temporal})
    roles.update({rule.name: "assumption (within)" for rule in model.constraints})
    roles.update({rule.name: "assumption (steps)" for rule in model.action_constraints})
    roles.update({name: "not called (assume.uncalled)" for name in model.uncalled})
    functions = []
    for name, role in roles.items():
        entry: dict[str, Any] = {"name": name, "role": role}
        action = next((item for item in model.actions if item.name == name), None)
        if action is not None:
            entry["calls"] = len(list(action.calls()))
            entry["async"] = action.is_async
            if action.max_calls is not None:
                entry["max_calls"] = action.max_calls
        functions.append(entry)
    explained = {
        "file": model.path.name,
        "state": list(model.state_names),
        "starting_states": len(model.initials),
        "functions": functions,
        "notes": model.notes,
    }
    return json.dumps(explained, indent=2)


def _exception(name: str) -> type:
    found = getattr(builtins, name, None)
    if not (isinstance(found, type) and issubclass(found, BaseException)):
        raise PyvPythonError(f"--may-raise takes the name of a built-in exception, such as ValueError, not {name}")
    return found


def _said(error: BaseException) -> int:
    """Prints why a check has no result. Returns the exit status."""
    if isinstance(error, PyvIncompleteError):
        print(f"pyv: {str(error).removeprefix('pyv ')}", file=sys.stderr)
        return INCOMPLETE_EXIT_CODE
    if isinstance(error, PyvError):
        text = str(error)
        print(text if text.startswith("pyv") else f"pyv: {text}", file=sys.stderr)
        return ERROR_EXIT_CODE
    if isinstance(error, guard.Ended):
        # Stopped somewhere a result can't name: between the steps of a model with tasks.
        print(f"pyv: {guard.describe('a step of the model', error)}", file=sys.stderr)
        return ERROR_EXIT_CODE
    if guard.interrupted():
        raise error
    print(
        "pyv: the model raised KeyboardInterrupt in a rule or in a step of an async action, where "
        "pyv can't say which it was. A KeyboardInterrupt is never a way to turn a call "
        "down: raise an exception of your own instead",
        file=sys.stderr,
    )
    return ERROR_EXIT_CODE


def _check_model(model: Model, options: argparse.Namespace) -> CheckResult:
    with on_terminal():
        return check(
            model,
            deadlock=options.deadlock,
            max_states=options.max_states,
            repeat=not options.no_repeat,
            crashes=options.crashes,
            may_raise=[_exception(name) for name in options.may_raise],
            max_tasks=options.max_tasks,
            max_faults=options.max_faults,
            replay=options.replay,
            workers=options.workers or 0,
            max_switches=options.max_switches,
            call_timeout=options.call_timeout,
            max_time=options.max_time,
            only=options.only or None,
        )


def _report(model: Model, result: CheckResult, options: argparse.Namespace) -> None:
    replay = f"{_seed()}pyv {model.path.name} --replay '{result.schedule}'{_flags(options)}"
    print(format_result(result, replay, options.full_trace), flush=True)
    for note in result.notes:
        if options.workers is None and "one core" in note:
            continue  # nobody asked for more than one
        if note in result.assumed:
            continue  # listed above, under what is assumed
        print(f"\nNote: {note}.")


def _set_aside(model: Model, violation: Violation) -> str | None:
    """Takes out of a model the rule that broke, or lets the action that failed end with any exception,
    so that another search finds what else is wrong. Returns its name, or None where it can't be done."""
    name = violation.name
    for rules in (model.invariants, model.step_properties, model.temporal, model.refinements):
        kept: list[Any] = [rule for rule in rules if rule.name != name]
        if len(kept) < len(rules):
            rules[:] = kept
            return name
    name = name.partition("(")[0]
    action = next((action for action in model.actions if action.name == name), None)
    if violation.kind != "exception" or action is None or BaseException in action.may_raise:
        return None
    action.may_raise = (BaseException,)
    return name


def _keep_going(model: Model, violation: Violation, options: argparse.Namespace) -> None:
    """Searches again without what broke, for as long as something else does."""
    aside = []
    while True:
        name = _set_aside(model, violation)
        if name is None:
            print("\nThe search can't go on past this one: it is no rule or action that can be left out")
            return
        aside.append(name)
        print(f"\nWithout {', '.join(aside)}:\n", flush=True)
        try:
            result = _check_model(model, options)
        except (PyvError, guard.Ended, KeyboardInterrupt) as error:
            _said(error)
            return
        if result.violation is None:
            print("No other violation found")
            return
        _report(model, result, options)
        violation = result.violation


def _other_seeds(path: str, options: argparse.Namespace, took: float) -> int:
    """Checks the file again with other orders for sets of strings. Each is a run of its own, since
    Python takes its hash seed when it starts. Unless the number was asked for, each is given about
    the time the first took. Returns the exit status of the first that finds something."""
    first = int(os.environ["PYTHONHASHSEED"])
    limit = max(SEED_TIME, 2 * took) if options.hash_seeds is None else None
    if options.max_time:
        limit = min(limit or options.max_time, options.max_time)
    # The folder pyv is run from isn't searched for modules, as it isn't by the `pyv` command.
    home = Path(__file__).resolve().parent.parent
    command = [sys.executable, *([] if home == Path.cwd() else ["-P"]), "-m", "pyv", path, "--hash-seeds", "1", "--max-states", str(options.max_states)]
    command += shlex.split(_flags(options))
    for name in ("no_repeat", "full_trace", "keep_going"):
        command += [f"--{name.replace('_', '-')}"] if getattr(options, name) else []
    for name in ("workers", "max_switches"):
        command += [f"--{name.replace('_', '-')}", str(getattr(options, name))] if getattr(options, name) is not None else []
    command += ["--max-time", f"{limit:g}"] if limit else []
    passed, unfinished = [], []
    for seed in range(first + 1, first + (options.hash_seeds or HASH_SEEDS)):
        made = subprocess.run(command, env={**os.environ, "PYTHONHASHSEED": str(seed)}, capture_output=True, text=True, errors="replace")
        if made.returncode in EXIT_CODES.values():
            print(f"\nWith PYTHONHASHSEED={seed}, which gives sets of strings another order:\n\n{made.stdout.rstrip()}")
            return made.returncode
        if made.returncode == INCOMPLETE_EXIT_CODE:
            unfinished.append(str(seed))
        elif made.returncode:
            print(f"\nWith PYTHONHASHSEED={seed} the check could not be made:\n{made.stderr.rstrip()}")
            return made.returncode
        else:
            passed.append(str(seed))
    if passed:
        print(f"\nNo violations found with PYTHONHASHSEED={' or '.join(passed)} either")
    if unfinished:
        print(f"\nNot finished with PYTHONHASHSEED={' or '.join(unfinished)}: give it longer with --hash-seeds {options.hash_seeds or HASH_SEEDS}")
    return 0


def _check_file(path: str, options: argparse.Namespace) -> int:
    begun = time.perf_counter()
    try:
        model = load_model(path, step_into=options.step_into or None)
        if options.explain:
            print(_explain(model))
            return 0
        print(f"{model.path.name}\n{model.describe()}\n", flush=True)
        for note in model.notes:
            print(f"Note: {note}\n", flush=True)
        result = _check_model(model, options)
    except (PyvError, guard.Ended, KeyboardInterrupt) as error:
        return _said(error)
    _report(model, result, options)
    if options.graph is not None:
        page = Path(options.graph or f"{model.path.stem}.states.html").resolve()
        try:
            page.write_text(render_graph(model, result), encoding="utf-8")
        except OSError as error:
            print(f"pyv: the drawing can't be written to {page}: {error.strerror or error}", file=sys.stderr)
            return ERROR_EXIT_CODE
        drawn = result.distinct_states
        note = f" (the first {DRAWN_LIMIT:,} of {drawn:,} states)" if drawn > DRAWN_LIMIT else ""
        print(f"\nDrawing written to {page}{note}")
    if result.violation is None:
        is_one_order = any("PYTHONHASHSEED=" in line for line in result.assumed)
        if is_one_order and options.hash_seeds != 1 and options.replay is None and os.environ.get("PYTHONHASHSEED", "").isdecimal():
            return _other_seeds(path, options, time.perf_counter() - begun)
        return 0
    if options.keep_going:
        _keep_going(model, result.violation, options)
    return EXIT_CODES[result.violation.kind]


def _fix_hash_seed() -> bool:
    """Starts pyv again with PYTHONHASHSEED=0 when Python chose a seed of its own, so that the
    order a set of strings gives its items in, which the model may follow, is the same on every
    run and a result can be had again. A seed the user set is kept. Returns whether one was."""
    if os.environ.get("PYTHONHASHSEED", "random") != "random":
        return os.environ.pop(_FIXED, None) is None
    if os.name != "posix":
        return True
    command = getattr(sys, "orig_argv", None)
    if not command or not sys.executable:
        return True
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execve(sys.executable, [sys.executable, *command[1:]], {**os.environ, "PYTHONHASHSEED": "0", _FIXED: "1"})
    except OSError:
        return True


# Tells the pyv that is started again that the seed is pyv's choice.
_FIXED = "PYV_CHOSE_HASH_SEED"


def _at_least(least: int) -> Callable[[str], int]:
    def number(text: str) -> int:
        if not text.strip().lstrip("+-").isdigit() or int(text) < least:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number, {least} or more")
        return int(text)

    return number


def _workers(text: str) -> int:
    return 0 if text == "auto" else _at_least(0)(text)


def main(arguments: list[str] | None = None) -> int:
    is_seed_given = True
    if arguments is None:
        is_seed_given = _fix_hash_seed()
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper):
                # A terminal that has no arrow or accent gets its code, not a crash.
                stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="pyv", description="Model check Python files.")
    parser.add_argument("--version", action="version", version=f"pyv {__version__}")
    parser.add_argument("files", nargs="*", metavar="file", help="a Python file to check, such as counter.py")
    parser.add_argument(
        "--deadlock", action="store_true", help="report states where nothing can happen"
    )
    parser.add_argument(
        "--graph",
        nargs="?",
        const="",
        metavar="FILE",
        help="draw the states and steps as a page to open in a browser (default: NAME.states.html)",
    )
    parser.add_argument(
        "--max-states",
        type=_at_least(1),
        default=1_000_000,
        metavar="N",
        help="stop after this many distinct states (default 1,000,000)",
    )
    parser.add_argument(
        "--max-time",
        type=float,
        default=None,
        metavar="SECONDS",
        help="stop a search that is not finished after this long (default no limit)",
    )
    parser.add_argument(
        "--no-repeat",
        action="store_true",
        help="don't run each call twice to test that it depends only on the state",
    )
    parser.add_argument(
        "--crashes", action="store_true", help="report every exception an action ends with, but for those it may raise"
    )
    parser.add_argument(
        "--may-raise", action="append", default=[], metavar="EXCEPTION", help="an exception any action may raise"
    )
    parser.add_argument("--max-tasks", type=_at_least(1), default=3, metavar="N", help="async actions running at once (default 3)")
    parser.add_argument("--max-faults", type=_at_least(0), default=1, metavar="N", help="calls on a stand-in that may fail in one run (default 1)")
    parser.add_argument("--keep-going", action="store_true", help="after a violation, search again without the rule or action that failed")
    parser.add_argument("--only", action="append", default=[], metavar="ACTION", help="run this action and leave out the rest; may be given again")
    parser.add_argument(
        "--step-into",
        action="append",
        default=[],
        metavar="PACKAGE",
        help="follow an installed package as the model's own code, to find races between threads inside it; may be given again",
    )
    parser.add_argument(
        "--hash-seeds",
        type=_at_least(1),
        default=None,
        metavar="N",
        help="orders of sets of strings to try before a pass that may rest on one (default 3, the further ones for a limited time)",
    )
    parser.add_argument("--full-trace", action="store_true", help="print every variable at each step, not only those it changed")
    parser.add_argument("--replay", metavar="SCHEDULE", help="run one printed schedule again")
    parser.add_argument(
        "--workers",
        type=_workers,
        default=None,
        metavar="N",
        help="processes that share the search: a number, or auto for one a core (default auto)",
    )
    parser.add_argument(
        "--max-switches",
        type=_at_least(0),
        default=None,
        metavar="N",
        help="run a step's threads only in the orders with up to N switches away from a thread that could "
        "go on (default: every order, and 2 switches for a step with too many)",
    )
    parser.add_argument(
        "--call-timeout",
        type=float,
        default=guard.DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help="report a call that is still going after this long (default 10; 0 for no limit)",
    )
    parser.add_argument("--explain", action="store_true", help="print what pyv makes of the file, as JSON")
    options = parser.parse_args(arguments)
    if is_seed_given and options.hash_seeds is None:
        options.hash_seeds = 1  # whoever chose the seed wants that one
    if options.graph and options.graph.endswith(".py"):
        # `--graph a.py b.py`: the name after --graph is a model, not where to draw.
        options.files.insert(0, options.graph)
        options.graph = ""
    if not options.files:
        parser.error("the following arguments are required: file")
    if options.graph and len(options.files) > 1:
        parser.error("--graph FILE takes one model: leave FILE out to draw each in a file of its own")
    if options.call_timeout != options.call_timeout or options.call_timeout < 0:
        parser.error("--call-timeout takes a number of seconds, or 0 for no limit")
    if options.keep_going and options.replay:
        parser.error("--keep-going has nothing to look for in one schedule (--replay)")
    if options.max_time is not None and not options.max_time >= 0:
        parser.error("--max-time takes a number of seconds, or 0 for no limit")

    worst = 0
    try:
        for index, path in enumerate(options.files):
            if index:
                print()
            worst = max(worst, _check_file(path, options))
    except KeyboardInterrupt:
        print("\npyv: interrupted", file=sys.stderr)
        return INTERRUPTED_EXIT_CODE
    return worst


if __name__ == "__main__":
    sys.exit(main())
