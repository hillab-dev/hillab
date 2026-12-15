"""The audit log's files and hash chain (decision 0016, section 6.2).

One file per month, ``audit-YYYY-MM.jsonl``, one JSON object per line. Each line's ``prev`` is
the SHA-256 of the line before it (without its newline); a month's first line chains to the
previous month's last. The very first line has ``prev: null``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FILE_RE = re.compile(r"audit-(\d{4})-(\d{2})\.jsonl\Z")  # \Z: no trailing newline
LOCK_NAME = ".lock"


def file_name(at: str) -> str:
    """The month file of an ISO time (``2026-12-13T...``)."""
    return f"audit-{at[:7]}.jsonl"


def files(directory: Path) -> list[Path]:
    """The month files, oldest first."""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if FILE_RE.fullmatch(p.name) and p.is_file())


def line_hash(line: bytes) -> str:
    return "sha256:" + hashlib.sha256(line.rstrip(b"\n")).hexdigest()


def encode(record: dict[str, Any]) -> bytes:
    """One line, without its newline. ASCII only: control characters are always escaped."""
    return json.dumps(record, separators=(",", ":"), ensure_ascii=True, default=str).encode()


@contextmanager
def locked(directory: Path, exclusive: bool = True) -> Iterator[None]:
    """The directory's append lock: the daemon and CLI commands take turns."""
    fd = os.open(directory / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def last_line(path: Path, end: int | None = None) -> bytes | None:
    """The last complete line (one ending in a newline) within the first ``end`` bytes
    (default: the whole file), without its newline; None if there's none. An incomplete line
    at the end (a write cut short) is skipped."""
    with path.open("rb") as f:
        size = f.seek(0, os.SEEK_END)
        pos = size if end is None else min(end, size)
        buf = b""
        start = pos
        while True:
            nl = buf.rfind(b"\n")
            if nl >= 0:
                prev = buf.rfind(b"\n", 0, nl)
                if prev >= 0 or start == 0:
                    return buf[prev + 1 : nl]
            if start == 0:
                return None
            step = min(65536, start)
            start -= step
            f.seek(start)
            buf = f.read(step) + buf


@dataclass(frozen=True)
class Problem:
    """Where the chain breaks: a file, a line number (1-based; 0 for the whole file), why."""

    file: str
    line: int
    message: str

    def __str__(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        return f"{where}: {self.message}"


@dataclass
class Walk:
    events: int = 0
    files: int = 0
    problems: list[Problem] | None = None
    last: str | None = None  # the hash of the last line


def lines(path: Path, start: int = 0) -> Iterator[tuple[int, bytes]]:
    """``(offset after the line, line)`` for each complete line from byte ``start``."""
    with path.open("rb") as f:
        f.seek(start)
        pos = start
        for raw in f:
            if not raw.endswith(b"\n"):
                return  # an incomplete last line: not an event (yet)
            pos += len(raw)
            yield pos, raw[:-1]


def verify(directory: Path, tails: dict[str, tuple[int, str | None]] | None = None) -> Walk:
    """Walk every file's chain. ``tails``: what the index last read of each file (its length
    and the hash of the line ending there), to find a cut or edited end the chain alone can't
    (the newest lines, or a whole newest file, removed)."""
    walk = Walk(problems=[])
    problems: list[Problem] = []
    expected: str | None = None
    first_prev: tuple[str, str] | None = None  # the oldest file's first prev (a pruned month?)
    pruned_lasts: set[str] = set()
    present = files(directory)
    for path in present:
        walk.files += 1
        n = 0
        end = 0
        for end, raw in lines(path):  # noqa: B007  (end: where the last line ends)
            n += 1
            try:
                rec = json.loads(raw)
                if not isinstance(rec, dict):
                    raise ValueError("not an object")
            except ValueError:
                problems.append(Problem(path.name, n, "not a JSON event"))
                expected = line_hash(raw)
                continue
            prev = rec.get("prev")
            if walk.events == 0 and n == 1:
                if prev is not None:
                    first_prev = (path.name, str(prev))
            elif prev != expected:
                problems.append(
                    Problem(
                        path.name,
                        n,
                        "the line before it was changed or removed"
                        if n > 1
                        else "the previous month's file ends differently (cut or edited)",
                    )
                )
            if rec.get("kind") == "audit.pruned":
                last = (rec.get("details") or {}).get("last")
                if isinstance(last, str):
                    pruned_lasts.add(last)
            expected = line_hash(raw)
            walk.events += 1
        size = path.stat().st_size
        if size != end:
            problems.append(Problem(path.name, n + 1, "an incomplete last line"))
        if tails and path.name in tails:
            offset, h = tails[path.name]
            if end < offset:
                problems.append(Problem(path.name, 0, f"cut: the index had read {offset} bytes"))
            elif offset and line_hash(last_line(path, offset) or b"") != h:
                problems.append(Problem(path.name, 0, "the lines the index had read changed"))
    if first_prev is not None and first_prev[1] not in pruned_lasts:
        problems.insert(
            0,
            Problem(first_prev[0], 1, "starts after a gap that no audit.pruned event explains"),
        )
    names = {p.name for p in present}
    for name in sorted(tails or {}):
        if name not in names and name not in _pruned_names(directory):
            problems.append(Problem(name, 0, "missing: indexed, but not pruned"))
    walk.problems = problems
    walk.last = expected
    return walk


def _pruned_names(directory: Path) -> set[str]:
    """Month files an ``audit.pruned`` event says were deleted."""
    out: set[str] = set()
    for path in files(directory):
        for _, raw in lines(path):
            if b'"audit.pruned"' not in raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if rec.get("kind") == "audit.pruned":
                out.update(str(f) for f in (rec.get("details") or {}).get("files") or [])
    return out
