"""Where audit events go: the month's JSONL file and the index (decision 0016, section 6.2).
Stream A."""

from __future__ import annotations

from typing import TYPE_CHECKING

from jigworks.audit import NullSink, Sink

if TYPE_CHECKING:
    from jigworks.home import Config, Home


def open_sink(home: Home, config: Config) -> Sink:
    """The daemon's sink (also offline CLI commands that change state)."""
    return NullSink()
