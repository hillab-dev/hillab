"""Evidence shown inline on the report's test and case pages: the end of a console log, the
part of it a case ran in, images and short text attachments.

Everything here reads the copies under the report's ``files/``, which went through the token
scrub on the way in, never the results tree. Test code wrote these files and the report may
be published, so the text is returned as plain strings for the templates to escape, with
terminal escapes and control characters taken out; an SVG is only ever an ``<img>``.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from hillab.records.models import PhaseRecord, TestRecord
from hillab.secrets.redact import Redactor

TAIL_LINES = 200  # lines of a log shown inline; the whole file is a link
TEXT_MAX = 64 * 1024  # a text attachment up to this size is shown inline
LOGS_SHOWN = 3  # log files shown inline on one page
IMAGES = (".png", ".jpg", ".jpeg", ".svg")
# a console log's lines start "[2026-12-10T10:00:00.123Z] " (station/drivers/base.py)
STAMP = re.compile(r"^\[(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z)\] ?")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text: str) -> str:
    """Text as a page may show it: no terminal escapes, carriage returns or other control
    characters (tabs and newlines stay)."""
    return CONTROL.sub("", ANSI.sub("", text.replace("\r\n", "\n")))


def scrub(text: str | None) -> str:
    """A message from a record, scrubbed of HIL Lab's tokens as the copied files are."""
    return clean(Redactor().text(text)) if text else ""


def _split(line: str) -> tuple[str, str]:
    """(its timestamp or "", its text)."""
    m = STAMP.match(line)
    return (m[1], line[m.end() :]) if m else ("", line)


def tail(path: Path, n: int = TAIL_LINES) -> tuple[list[str], bool]:
    """The last ``n`` lines of a file, read from its end, and whether there are more."""
    block = 64 * 1024
    with path.open("rb") as f:
        f.seek(0, 2)
        end = pos = f.tell()
        data = b""
        while pos > 0 and data.count(b"\n") <= n:
            pos = max(0, pos - block)
            f.seek(pos)
            data = f.read(end - pos)
    lines = data.decode("utf-8", errors="replace").splitlines()
    more = pos > 0 or len(lines) > n
    return lines[-n:], more


@lru_cache(maxsize=4)
def _stamped(path: Path, mtime_ns: int, size: int) -> tuple[list[str], list[str]]:
    """A console log's lines and their times; a line with none takes the one before it."""
    stamps: list[str] = []
    texts: list[str] = []
    last = ""
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            ts, text = _split(line.rstrip("\n"))
            last = ts or last
            stamps.append(last)
            texts.append(text)
    return stamps, texts


def _view(name: str, href: str, pairs: list[tuple[str, str]], more: bool, **kw: Any) -> dict:
    stamped = any(ts for ts, _ in pairs)
    return {
        "name": name,
        "href": href,
        "lines": [{"t": ts[11:23] if ts else "", "text": clean(text)} for ts, text in pairs],
        "stamped": stamped,
        "more": more,
        **kw,
    }


def log_tail(path: Path, name: str, href: str) -> dict[str, Any] | None:
    """A log's last lines for a page: ``lines`` (``t``, its time of day if stamped, and
    ``text``), ``more`` when the file has more."""
    try:
        lines, more = tail(path)
    except OSError:
        return None
    return _view(name, href, [_split(ln) for ln in lines], more, kind="tail")


def log_slice(path: Path, name: str, href: str, start: str, end: str) -> dict[str, Any] | None:
    """The lines of a console log stamped from ``start`` to ``end`` (ISO times), the last
    :data:`TAIL_LINES` of them; None if the log has no stamps or none in that span."""
    try:
        st = path.stat()
        stamps, texts = _stamped(path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    if not any(stamps):
        return None
    lo, hi = bisect_left(stamps, start), bisect_right(stamps, end)
    if lo >= hi:
        return None
    first = max(lo, hi - TAIL_LINES)
    pairs = list(zip(stamps[first:hi], texts[first:hi], strict=True))
    return _view(name, href, pairs, first > lo, kind="slice", count=hi - lo)


def logs_of(rec: TestRecord) -> list[str]:
    """The attempt's logs to show: its console logs, else its runner's log."""
    names = [a for a in rec.attachments if a.endswith(".log")]
    console = [a for a in names if a.split("/")[-1].startswith("console-")]
    if console:
        # a device's default console before its named ones (console-dut.m7.log)
        console.sort(key=lambda a: a.split("/")[-1].count(".") > 1)
        return console[:LOGS_SHOWN]
    runner = [a for a in names if a.split("/")[-1] != "driver-actions.log" and a.count("/") <= 1]
    return runner[:1]


def case_span(rec: TestRecord, path: str) -> tuple[str, str] | None:
    """When the case ran, from the phase the runner recorded for it: the pytest runner makes a
    phase ``file::test`` for the case ``file/test``, and a subtest takes its test's span. None
    when no phase with a start time matches."""
    best: tuple[int, str, str] | None = None
    for p in rec.phases:
        if not p.started_at:
            continue
        key = p.name.replace("::", "/", 1)
        if path != key and not path.startswith(key + "/"):
            continue
        try:
            t0 = datetime.fromisoformat(p.started_at.replace("Z", "+00:00"))
        except ValueError:
            continue
        t1 = t0 + timedelta(milliseconds=p.duration_ms)
        end = t1.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        if best is None or len(key) > best[0]:
            best = (len(key), p.started_at, end)
    return (best[1], best[2]) if best else None


def _is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def attachments(
    out: Path, folder: str, names: list[str], prefix: str, skip: Collection[str] = ()
) -> dict[str, list[dict[str, Any]]]:
    """An attempt's attachments for a page, from their copies in ``out/folder``: ``images``
    (shown as ``<img>``), ``texts`` (UTF-8 under :data:`TEXT_MAX`, their text), ``files``
    (the rest, links). ``prefix``: the page's way to ``folder``; ``skip``: names shown
    elsewhere on the page (logs, traces), left to ``files``."""
    got: dict[str, list[dict[str, Any]]] = {"images": [], "texts": [], "files": []}
    for name in dict.fromkeys(names):
        item = {"name": name, "short": name.removeprefix("attachments/"), "href": prefix + name}
        copy = out / folder / name
        if name in skip or not copy.is_file():
            got["files"].append(item)
        elif name.lower().endswith(IMAGES):
            got["images"].append(item)
        elif copy.stat().st_size <= TEXT_MAX and _is_text(data := copy.read_bytes()):
            got["texts"].append({**item, "text": clean(data.decode("utf-8"))})
        else:
            got["files"].append(item)
    return got


def page_evidence(
    out: Path, folder: str, rec: TestRecord, prefix: str, drawn: Collection[str] = ()
) -> dict[str, Any]:
    """A test page's evidence for its latest attempt: ``logs`` (each log's tail) and its
    attachments sorted as :func:`attachments` does. ``drawn``: names already drawn as traces."""
    names = logs_of(rec)
    logs = [v for n in names if (v := log_tail(out / folder / n, n, prefix + n))]
    console = any(n.split("/")[-1].startswith("console-") for n in names)
    title = ("Console logs" if len(logs) > 1 else "Console log") if console else "Runner log"
    return {
        "logs": logs,
        "log_title": title,
        **attachments(out, folder, rec.attachments, prefix, {*names, *drawn}),
    }


def phase_tree(phases: list[PhaseRecord]) -> list[dict[str, Any]]:
    """The phases in order, with a row for each subtest they sit in (its total time and
    whether a phase in it failed), each at its depth: ``{"group": name, ...}`` or
    ``{"phase": p, ...}``."""
    out: list[dict[str, Any]] = []
    open_: list[dict[str, Any]] = []  # the subtests the current phase is in, outermost first
    for p in phases:
        parts = p.subtest.split("/") if p.subtest else []
        keep = 0
        while keep < min(len(parts), len(open_)) and open_[keep]["name"] == parts[keep]:
            keep += 1
        del open_[keep:]
        for d in range(keep, len(parts)):
            g = {"group": parts[d], "name": parts[d], "depth": d, "ms": 0, "bad": None}
            out.append(g)
            open_.append(g)
        for g in open_:
            g["ms"] += p.duration_ms
            if p.result in ("fail", "error") and g["bad"] is None:
                g["bad"] = p.result
        out.append({"phase": p, "depth": len(parts)})
    return out
