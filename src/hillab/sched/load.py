"""How busy each worker is with this coordinator's jobs, over all its runs (issue #146).

A worker is filled a step at a time, not a job at a time: a small run stays on one worker, where
its images already are, and a busy one goes on to the next."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

TEST = 1
BUILD = 4  # it takes every core it gets, where most tests wait for a board
STEP = 4


class WorkerLoad:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._builds: Counter[str] = Counter()
        self._weight: Counter[str] = Counter()

    def take(
        self, workers: Iterable[Any], rank: Callable[[Any, int, int], Any], weight: int
    ) -> Any:
        """The worker with the lowest ``rank(worker, builds, steps)``, counted as busy with this
        job until ``done``; None if there is none. Chosen and counted at once: of two jobs that
        start together, the second sees the first."""
        with self._lock:
            best = min(
                workers,
                key=lambda w: rank(w, self._builds[w.name], self._weight[w.name] // STEP),
                default=None,
            )
            if best is not None:
                self._count(best.name, weight)
            return best

    def add(self, name: str, weight: int) -> None:
        """A job that can run nowhere else."""
        with self._lock:
            self._count(name, weight)

    def _count(self, name: str, weight: int) -> None:
        self._weight[name] += weight
        self._builds[name] += weight == BUILD

    def done(self, name: str, weight: int) -> None:
        with self._lock:
            self._weight[name] -= weight
            self._builds[name] -= weight == BUILD
            if not self._weight[name]:
                del self._weight[name], self._builds[name]

    def jobs(self) -> dict[str, int]:
        """Each busy worker's load, for tests."""
        with self._lock:
            return dict(self._weight)
