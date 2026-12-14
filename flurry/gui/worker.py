"""Runs index queries on one background thread, which owns the index connection.

Callbacks run on the main thread. Searches are latest-wins: a search that a newer one has
replaced is skipped if it hasn't started, and its results are dropped if it has.
"""

import logging
import queue
import threading
from pathlib import Path
from typing import Any, Callable

from gi.repository import GLib

from ..core.index.query import Index

log = logging.getLogger(__name__)

_REOPEN = object()


def on_main(func: Callable, *args) -> None:
    """Calls func(*args) on the main thread."""

    def call():
        func(*args)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(call)


def _log_error(e: Exception) -> None:
    log.error("index query failed: %s", e)


class Worker:
    def __init__(self, path: Path | None = None):
        self._path = path
        self._index: Index | None = None
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._search = 0  # the newest search
        threading.Thread(target=self._loop, name="flurry-index", daemon=True).start()

    def submit(self, func: Callable[[Index], Any], done: Callable[[Any], None] | None = None,
               error: Callable[[Exception], None] | None = None) -> None:
        """Runs func(index) in the background, then done(result) or error(exception)."""
        self._queue.put((func, done, error or _log_error, None))

    def search(self, func: Callable[[Index], list], done: Callable[[list], None]) -> None:
        """Runs func(index) as the newest search: done(results) only if no newer search began."""
        self._search += 1
        n = self._search

        def finished(results):
            if n == self._search:
                done(results)

        self._queue.put((func, finished, _log_error, n))

    def cancel_search(self) -> None:
        self._search += 1

    def reopen(self) -> None:
        """Uses the index file again on the next query, after it was rebuilt."""
        self._queue.put(_REOPEN)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _REOPEN:
                if self._index is not None:
                    self._index.close()
                    self._index = None
                continue
            func, done, error, search = item
            if search is not None and search != self._search:
                continue
            try:
                if self._index is None:
                    self._index = Index(self._path)
                result = func(self._index)
            except Exception as e:  # reported to the caller
                on_main(error, e)
            else:
                if done is not None:
                    on_main(done, result)
