"""Fair share between projects (decision 0017, section 1): usage per (lab, project), decaying,
for station arbitration and run admission. Stream F fills it; until then today's order holds."""

from __future__ import annotations

from typing import Any


def attach(daemon: Any) -> None:
    """At daemon start, once the station book exists: the usage ledger, seeded from the index's
    recent attempts, and the book's arbitration key. Stream F fills it: nothing yet."""


def rank(daemon: Any) -> Any:
    """The admission rank for ``Index.claim_next(rank=...)``; None keeps today's order
    (priority, then FIFO). Stream F fills it."""
    return None
