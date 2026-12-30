"""Stand-ins for `functools.lru_cache` and `functools.cache` on the model's own functions.

Python keeps what such a function remembers in memory of its own, where it can't be read,
copied or put back: a value remembered in one state would be handed out in every other. While
a model is loaded and checked, a function of the user's that is given a cache gets one written
here instead, which keeps what it remembers in an ordinary dict, so that is part of the state
like anything else. A function that isn't the user's keeps Python's own cache."""

import contextlib
import functools
from collections.abc import Iterator
from types import MethodType
from typing import Any

from ..errors import PyvUnsupportedError
from .values import _is_project_file

_REAL = functools.lru_cache
_depth = 0


class Cached:
    """A function with a cache, as `functools.lru_cache` makes one."""

    __pyv_state__ = True
    # Put there by `update_wrapper`.
    __wrapped__: Any
    __qualname__: str

    def __init__(self, function: Any, maxsize: int | None, typed: bool, counted: bool) -> None:
        functools.update_wrapper(self, function)
        self.kept: dict[Any, Any] = {}
        self.maxsize, self.typed = maxsize, typed
        # How often it was asked and found, kept only for a file that reads `cache_info`: a
        # count that goes up with every call would make every state a new one.
        self.counted = counted
        self.hits = self.misses = 0

    def __call__(self, *arguments: Any, **keywords: Any) -> Any:
        key: Any = (arguments, tuple(keywords.items())) if keywords else arguments
        if self.typed:
            key = (key, tuple(map(type, arguments)), tuple(map(type, keywords.values())))
        kept = self.kept
        if key in kept:
            if self.counted:
                self.hits += 1
            if self.maxsize is not None:
                kept[key] = kept.pop(key)  # the one used last is the last to go
            return kept[key]
        result = self.__wrapped__(*arguments, **keywords)
        if self.counted:
            self.misses += 1
        if self.maxsize is None or self.maxsize > 0:
            kept[key] = result
            if self.maxsize is not None and len(kept) > self.maxsize:
                del kept[next(iter(kept))]
        return result

    def __get__(self, owner: Any, kind: Any = None) -> Any:
        return self if owner is None else MethodType(self, owner)

    def cache_info(self) -> Any:
        if not self.counted:
            raise PyvUnsupportedError(
                f"{self.__qualname__}.cache_info() counts every call, and pyv keeps that count only for a "
                "file that reads it by name: write `cache_info` in the file that makes the cache"
            )
        return functools._CacheInfo(self.hits, self.misses, self.maxsize, len(self.kept))

    def cache_clear(self) -> None:
        self.kept.clear()
        self.hits = self.misses = 0

    def cache_parameters(self) -> dict[str, Any]:
        return {"maxsize": self.maxsize, "typed": self.typed}

    def __copy__(self) -> "Cached":
        return self

    def __deepcopy__(self, memo: dict[Any, Any]) -> "Cached":
        return self

    def __repr__(self) -> str:
        return f"cache({self.kept!r})"


@functools.cache
def _reads_counts(name: str) -> bool:
    try:
        with open(name, encoding="utf-8", errors="replace") as file:
            return "cache_info" in file.read()
    except OSError:
        return True


def _wrap(function: Any, maxsize: int | None, typed: bool) -> Any:
    code = getattr(function, "__code__", None)
    if code is None or not _is_project_file(code.co_filename):
        return _REAL(maxsize, typed)(function)
    if maxsize is not None and maxsize < 0:
        maxsize = 0
    return Cached(function, maxsize, typed, _reads_counts(code.co_filename))


def lru_cache(maxsize: Any = 128, typed: bool = False) -> Any:
    """`functools.lru_cache`, for as long as a model is loaded and checked."""
    if callable(maxsize) and isinstance(typed, bool) and not isinstance(maxsize, int):
        return _wrap(maxsize, 128, typed)
    if maxsize is not None and not isinstance(maxsize, int):
        raise TypeError("Expected first argument to be an integer, a callable, or None")
    return lambda function: _wrap(function, maxsize, typed)


@contextlib.contextmanager
def held() -> Iterator[None]:
    """In place for as long as a model's file is being run, and while it is checked."""
    global _depth
    _depth += 1
    if _depth == 1:
        functools.lru_cache = lru_cache
    try:
        yield
    finally:
        _depth -= 1
        if _depth == 0:
            functools.lru_cache = _REAL
