"""Removing old build artifacts (decision 0044): by age, then by total size.

It covers a home's own store (``artifacts/``) and, on an agent or worker, what the coordinator
sent it (``agent/artifacts/``: images and packed sources). Both are caches: every rerun builds
again, so nothing reads a finished run's artifacts but people.

A build's files go together, when the build was last used long enough ago. Files are stored once
by content, so one goes only when no build that stays has it. "Used" is the file's modification
time, which ``ArtifactBlobs`` and the agent's store set again on every use. So the clean-up needs
no word from the processes that share a home: what was used in the last day (``FRESH_S``) stays,
and so does what an unfinished run, a release or a kept run has.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hillab.build.artifacts import ArtifactBlobs, use_lock
from hillab.records.writer import ResultsTree
from hillab.util.fs import atomic_write_json, file_lock
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.home import ArtifactsConfig, Home

log = logging.getLogger("hillab.artifacts")

DAY_S = 86400.0
FRESH_S = DAY_S  # used this recently: a job may need it now, so it stays, whatever the limits
UNFINISHED = ("queued", "running", "awaiting_approval")
_MANIFEST_HEAD = b'{"files":{'  # how ArtifactBlobs.put_json writes one: compact, keys sorted
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass
class Unit:
    """What goes or stays together: a build's manifest and files, or one file of no build."""

    path: Path
    used: float
    files: set[Path]  # ``path`` too
    build: bool = False


@dataclass
class Removal:
    path: Path
    used: float
    build: bool
    files: list[Path]  # what goes with it: nothing that stays has them
    size: int
    why: str


@dataclass
class Plan:
    total: int  # bytes on disk now, each file once
    builds: int
    removals: list[Removal] = field(default_factory=list)
    over: int = 0  # bytes still over ``max_gb`` afterwards: all of it must stay

    @property
    def freed(self) -> int:
        return sum(r.size for r in self.removals)


# ------------------------------------------------------------------------------- kept runs
def _kept_file(home: Home) -> Path:
    return home.artifacts / "kept.json"  # beside what it's about: a cache lost takes it along


def kept(home: Home) -> dict[str, dict[str, Any]]:
    """The runs whose artifacts someone chose to keep: run id -> ``at``, ``artifacts``."""
    try:
        return json.loads(_kept_file(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def run_artifacts(run: Any) -> list[str]:
    return sorted({j.artifact for j in run.jobs if j.artifact})


def keep(home: Home, run_id: str, artifacts: list[str]) -> None:
    with file_lock(home.artifacts / ".kept.lock"):
        runs = kept(home)
        runs[run_id] = {"at": iso(), "artifacts": artifacts}
        atomic_write_json(_kept_file(home), runs)


def unkeep(home: Home, run_id: str) -> bool:
    """False if it wasn't kept."""
    with file_lock(home.artifacts / ".kept.lock"):
        runs = kept(home)
        if runs.pop(run_id, None) is None:
            return False
        atomic_write_json(_kept_file(home), runs)
        return True


def protected(home: Home) -> set[str]:
    """The artifacts (hex digests) that stay whatever the limits: an unfinished run's, a
    release's (event ``tag``, as with environments) and a kept run's."""
    out = {a for k in kept(home).values() for a in k["artifacts"]}
    tree = ResultsTree(home.results)
    for rid in tree.run_ids():
        try:
            run = tree.read_run(rid)
        except (OSError, ValueError):
            continue
        if run.event == "tag" or run.outcome in UNFINISHED:
            out.update(run_artifacts(run))
    return {a.removeprefix("sha256:") for a in out}


# ------------------------------------------------------------------------------- what's there
def _files(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """The files named by their digest, ``<root>/<aa>/<digest>``: not those being written."""
    for p in root.glob("[0-9a-f][0-9a-f]/*"):
        if _DIGEST.fullmatch(p.name):
            with contextlib.suppress(FileNotFoundError):
                yield p, p.stat()


def _manifest(path: Path) -> dict[str, str] | None:
    """The files of the build whose manifest this is (None: it's no manifest)."""
    try:
        with path.open("rb") as f:
            if f.read(len(_MANIFEST_HEAD)) != _MANIFEST_HEAD:
                return None
            f.seek(0)
            obj = json.loads(f.read())
        if str(obj.get("kind", "")).endswith(".artifact/1"):
            return dict(obj["files"])
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass
    return None


def _units(home: Home) -> tuple[list[Unit], dict[Path, os.stat_result]]:
    store = ArtifactBlobs(home.artifacts)
    here = dict(_files(home.artifacts / "sha256"))
    units: list[Unit] = []
    in_builds: set[Path] = set()
    for p, st in here.items():
        manifest = _manifest(p)
        if manifest is not None:
            files = {store.path(d) for d in manifest.values()} & here.keys() | {p}
            units.append(Unit(p, st.st_mtime, files, build=True))
            in_builds |= files
    units += [Unit(p, st.st_mtime, {p}) for p, st in here.items() if p not in in_builds]
    sent = dict(_files(home.root / "agent" / "artifacts"))
    units += [Unit(p, st.st_mtime, {p}) for p, st in sent.items()]
    return units, here | sent


# ------------------------------------------------------------------------------- the rule
def plan(home: Home, cfg: ArtifactsConfig, now: float | None = None) -> Plan:
    """What the limits would remove now, least recently used first. Changes nothing."""
    now = time.time() if now is None else now
    units, stats = _units(home)
    stay = protected(home)
    users = Counter(f for u in units for f in u.files)
    # a file imported from what the coordinator sent is one file with two names
    names = Counter((st.st_dev, st.st_ino) for st in stats.values())
    sizes = {(st.st_dev, st.st_ino): st.st_size for st in stats.values()}
    total = sum(sizes.values())
    out = Plan(total, sum(u.build for u in units))
    limit = cfg.max_gb * 1e9
    left = total
    for u in sorted(units, key=lambda u: u.used):
        old = bool(cfg.keep_days) and u.used < now - cfg.keep_days * DAY_S
        over = bool(limit) and left > limit
        if not (old or over) or u.used > now - FRESH_S or (u.build and u.path.name in stay):
            continue
        gone, size = [], 0
        for f in sorted(u.files):
            users[f] -= 1
            if users[f]:
                continue
            gone.append(f)
            inode = stats[f].st_dev, stats[f].st_ino
            names[inode] -= 1
            if not names[inode]:
                size += sizes[inode]
        left -= size
        why = f"unused for {cfg.keep_days:g} days" if old else f"over {cfg.max_gb:g} GB"
        out.removals.append(Removal(u.path, u.used, u.build, gone, size, why))
    out.over = max(0, int(left - limit)) if limit else 0
    return out


def remove(p: Plan) -> None:
    """Do it. Whatever was used since the plan was made stays."""
    for r in p.removals:
        if _take(r.path, r.used):  # the manifest first: none is left without its files
            for f in r.files:
                if f != r.path:
                    _take(f, time.time() - FRESH_S)


def _take(path: Path, seen: float) -> bool:
    """Remove a file unless it was used after ``seen``."""
    try:
        with file_lock(use_lock(path)):
            if path.stat().st_mtime > seen:
                return False
            try:
                path.unlink()
            except PermissionError:  # Windows deletes no read-only file
                path.chmod(0o644)
                path.unlink()
    except FileNotFoundError:
        return False
    except OSError as e:  # open in another process on Windows, say: the next clean-up's
        log.warning("can't remove %s: %s", path, e)
        return False
    return True


def _leftovers(home: Home) -> None:
    """Temporary files of a write that was killed."""
    cutoff = time.time() - FRESH_S
    for root in (home.artifacts / "sha256", home.root / "agent" / "artifacts"):
        for p in root.glob("*/.*"):
            with contextlib.suppress(OSError):
                if p.stat().st_mtime < cutoff:
                    p.unlink()


# ------------------------------------------------------------------------------- when
def clean(home: Home, cfg: ArtifactsConfig, *, daily: bool = False) -> Plan | None:
    """Remove what the limits say. None when there was nothing to do: another process is at it,
    or (``daily``) it was done in the last day."""
    stamp = home.artifacts / ".last-clean"
    if daily and stamp.exists() and time.time() - stamp.stat().st_mtime < DAY_S:
        return None
    try:
        with file_lock(home.artifacts / ".clean.lock", wait=False):
            p = plan(home, cfg)
            remove(p)
            _leftovers(home)
            stamp.touch()
    except BlockingIOError:
        return None
    if p.removals:
        log.info("removed %d old artifacts, %s", len(p.removals), gb(p.freed))
    if p.over:
        log.warning(
            "artifacts are %s over artifacts.max_gb (%g): the rest is kept, or was used in the "
            "last day",
            gb(p.over),
            cfg.max_gb,
        )
    return p


def loop(home: Home, cfg: ArtifactsConfig, stop: threading.Event) -> None:
    """The daemon's and the agent's: at start, then once a day."""
    while True:
        try:
            clean(home, cfg)
        except Exception:  # a full or failing disk mustn't end the loop
            log.exception("cleaning up artifacts")
        if stop.wait(DAY_S):
            return


def iso_at(t: float) -> str:
    return iso(datetime.fromtimestamp(t, UTC))


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"
