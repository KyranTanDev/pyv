"""How far a search has got: said on the terminal while a long one runs, and looked at for its time limit."""

import contextlib
import sys
from collections.abc import Callable, Iterator
from time import perf_counter as _clock  # the real one, whatever clock the model is given
from typing import Any

from ..errors import PyvIncompleteError

# The seconds before a search says how far it has got, and between one time and the next.
_QUIET, _EVERY = 3.0, 1.0
# Where that is written, for as long as `on_terminal` is held.
_screen: Any = None


@contextlib.contextmanager
def on_terminal() -> Iterator[None]:
    """A search that takes long says so on stderr while this is held, on one line that is gone in the
    end. Nothing is written where stderr is not a terminal."""
    global _screen
    _screen = sys.stderr if sys.stderr is not None and sys.stderr.isatty() else None
    try:
        yield
    finally:
        _screen = None


class Progress:
    """How far one search has got. `limit` is the seconds it may take, None or 0 for no limit."""

    def __init__(self, limit: float | None = None) -> None:
        self.limit = limit or None
        self.begun = _clock()
        self.next = self.begun + (min(_QUIET, limit) if limit else _QUIET)
        self.written = 0
        self.depths: list[int] = []
        # The orders the threads of the step in hand were run in so far.
        self.orders = 0
        # What to say is making the search long.
        self.why: Callable[[], str] = str

    def follow(self, depths: list[int], why: Callable[[], str]) -> None:
        """`depths` is the list a search adds to: how many steps lead to each state."""
        self.depths, self.why, self.orders = depths, why, 0

    def look(self) -> None:
        """Called at every call the search makes."""
        now = _clock()
        if now < self.next:
            return
        spent = now - self.begun
        if self.limit is not None and spent >= self.limit:
            fewer = " Run its threads in fewer orders with --max-switches 1." if self.orders > 1 else ""
            raise PyvIncompleteError(
                f"pyv stopped after {self.limit:g}s, before the search was finished: {self.found()}, and no violation "
                f"so far. Make the model smaller, or raise --max-time.{fewer}{self.why()}"
            )
        self.next = now + _EVERY if self.limit is None else min(now + _EVERY, self.begun + self.limit)
        if _screen is not None and spent >= _QUIET:
            orders = f", {self.orders:,} orders of one step's threads" if self.orders > 1 else ""
            self.write(f"{self.found()}{orders}, {spent:.0f}s")

    def found(self) -> str:
        count, depth = len(self.depths), max(self.depths, default=0)
        return f"{count:,} state{'' if count == 1 else 's'}, up to {depth:,} step{'' if depth == 1 else 's'} deep"

    def write(self, text: str) -> None:
        _screen.write(f"\r{text.ljust(self.written)}")
        _screen.flush()
        self.written = len(text)

    def close(self) -> None:
        """Takes the line away."""
        if self.written and _screen is not None:
            self.write("")
            _screen.write("\r")
            _screen.flush()
            self.written = 0
