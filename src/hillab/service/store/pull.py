"""``hillab store pull``: a bucket's runs, station histories and audit log back into a home
(decision 0017, section 2.11).

A run is restored only if its ``MANIFEST.json`` is in the bucket and every file it lists
downloads with its size and SHA-256 (that manifest's, or ``MANIFEST.next.json``'s for a run
whose re-upload didn't finish); otherwise it's skipped and reported, as is a run whose manifest
is malformed. Files the mirror skipped (over 5 GiB) are reported per run. Files are fetched into
a scratch directory beside ``results/runs`` and moved into place whole. A home that has runs,
station histories or an audit log is refused unless ``merge``; no file already in the home is
ever overwritten. Without ``merge`` the home takes the bucket's store id.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hillab.service.store.bucket import Bucket, BucketError
from hillab.service.store.mirror import MANIFEST, MANIFEST_NEXT, MARKER
from hillab.util.fs import atomic_write_bytes, atomic_write_json
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.home import Home

log = logging.getLogger("hillab.service.store.pull")


class PullRefused(Exception):
    pass


@dataclass
class PullReport:
    runs: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)  # {run, why}
    kept: list[str] = field(default_factory=list)  # already in the home (merge)
    not_mirrored: dict[str, list[str]] = field(default_factory=dict)  # run -> files (> 5 GiB)
    stations: int = 0
    audit_files: int = 0
    store_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "skipped": self.skipped,
            "kept": self.kept,
            "not_mirrored": self.not_mirrored,
            "stations": self.stations,
            "audit_files": self.audit_files,
            "store_id": self.store_id,
        }


SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _safe(rel: str) -> bool:
    p = Path(rel)
    return bool(rel) and not p.is_absolute() and ".." not in p.parts and "\\" not in rel


def _entries(manifest: Any) -> dict[str, tuple[int, str]]:
    """A manifest's files (relative path to size and SHA-256), checked; ValueError if it's
    malformed."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise ValueError("no files in it")
    out: dict[str, tuple[int, str]] = {}
    for rel, want in manifest["files"].items():
        if not _safe(rel):
            raise ValueError(f"{rel}: not a path inside the run")
        if not isinstance(want, dict):
            raise ValueError(f"{rel}: not a size and a SHA-256")
        size, sha = want.get("size"), want.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"{rel}: no size")
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise ValueError(f"{rel}: no SHA-256")
        out[Path(rel).as_posix()] = (size, sha)
    dirs = {str(d) for rel in out for d in Path(rel).parents if str(d) != "."}
    clash = sorted(dirs & set(out))
    if clash:
        raise ValueError(f"{clash[0]}: both a file and a directory")
    return out


def _fetch(client: Bucket, key: str, dest: Path) -> tuple[int, str]:
    """Download ``key`` to ``dest``: its size and SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w+b") as f:
        client.get_to(key, f)
        f.flush()
        got = f.tell()
        f.seek(0)
        h = hashlib.sha256()
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return got, h.hexdigest()


def _not_empty(d: Path) -> bool:
    return d.is_dir() and any(d.iterdir())


def pull(home: Home, client: Bucket, *, merge: bool = False) -> PullReport:
    from hillab.service.audit.chain import FILE_RE

    runs_dir = home.runs
    if not merge:
        busy = [str(d) for d in (runs_dir, home.stations, home.audit) if _not_empty(d)]
        if busy:
            raise PullRefused(
                f"{', '.join(busy)} not empty: pull into a new home (one whose daemon never "
                "started), or use --merge to add the bucket's runs to this one"
            )
    report = PullReport()
    try:
        sid = client.get(client.key("store-id")).decode().strip()
    except BucketError as e:
        if e.status != 404:
            raise
        sid = None
    if sid and not merge:
        atomic_write_bytes(home.store_id_file, (sid + "\n").encode())
    report.store_id = home.ensure_store_id()

    # runs: grouped by id, each restored only with a manifest that holds
    base = client.key("results", "runs") + "/"
    have_manifest: set[str] = set()
    seen: set[str] = set()
    for obj in client.list(base):
        rel = obj.key[len(base) :]
        run_id, _, rest = rel.partition("/")
        if not run_id:
            continue
        seen.add(run_id)
        if rest == MANIFEST:
            have_manifest.add(run_id)
    runs_dir.mkdir(parents=True, exist_ok=True)
    for run_id in sorted(seen):
        if not _safe(run_id) or "/" in run_id:
            report.skipped.append({"run": run_id, "why": "not a run id"})
            continue
        if (runs_dir / run_id).exists():
            report.kept.append(run_id)
            continue
        if run_id not in have_manifest:
            report.skipped.append({"run": run_id, "why": "no manifest: its upload didn't finish"})
            continue
        try:
            why, not_mirrored = _pull_run(client, home, run_id)
        except (OSError, ValueError, KeyError, TypeError) as e:
            why, not_mirrored = f"{type(e).__name__}: {e}", []
        if why:
            report.skipped.append({"run": run_id, "why": why})
            log.warning("run %s not restored: %s", run_id, why)
        else:
            report.runs.append(run_id)
            if not_mirrored:
                report.not_mirrored[run_id] = not_mirrored
                log.warning(
                    "run %s: %d files were never mirrored (over 5 GiB): %s",
                    run_id,
                    len(not_mirrored),
                    ", ".join(not_mirrored),
                )

    # station histories and audit month files: whole, never over a file already here
    sbase = client.key("results", "stations") + "/"
    for obj in client.list(sbase):
        rel = obj.key[len(sbase) :]
        station, _, name = rel.partition("/")
        if name != "history.jsonl" or not _safe(station) or "/" in station:
            continue
        dest = home.stations / station / name
        if dest.exists():
            continue
        atomic_write_bytes(dest, client.get(obj.key))
        report.stations += 1
    abase = client.key("audit") + "/"
    for obj in client.list(abase):
        name = obj.key[len(abase) :]
        if not FILE_RE.fullmatch(name):
            continue
        dest = home.audit / name
        if dest.exists():
            continue
        home.audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_bytes(dest, client.get(obj.key))
        os.chmod(dest, 0o600)
        report.audit_files += 1
    return report


def _pull_run(client: Bucket, home: Home, run_id: str) -> tuple[str | None, list[str]]:
    """Restore one run: (why it wasn't, or None; the files its manifest says were never
    mirrored)."""
    prefix = client.key("results", "runs", run_id)
    try:
        manifest = json.loads(client.get(f"{prefix}/{MANIFEST}"))
        files = _entries(manifest)
    except (BucketError, ValueError) as e:
        return f"its manifest: {e}", []
    not_mirrored = manifest.get("skipped") or []
    if not isinstance(not_mirrored, list) or not all(isinstance(n, str) for n in not_mirrored):
        return "its manifest: skipped isn't a list of files", []
    if "run.json" not in files:
        return "its manifest lists no run.json", []
    # a re-upload that didn't finish: files already sent match the next manifest
    try:
        nxt = _entries(json.loads(client.get(f"{prefix}/{MANIFEST_NEXT}")))
    except BucketError as e:
        if e.status != 404:
            return f"{MANIFEST_NEXT}: {e}", []
        nxt = {}
    except ValueError as e:
        log.warning("run %s: %s: %s; ignored", run_id, MANIFEST_NEXT, e)
        nxt = {}
    scratch = Path(tempfile.mkdtemp(prefix=f".pull-{run_id}-", dir=home.runs))
    try:
        marker: dict[str, Any] = {}
        current = True  # every file as MANIFEST.json says
        for rel, want in sorted(files.items()):
            try:
                got = _fetch(client, f"{prefix}/{rel}", scratch / rel)
            except BucketError as e:
                return f"{rel}: {e}", []
            if got != want and got != nxt.get(rel):
                if got[0] != want[0]:
                    return f"{rel}: {got[0]} bytes, the manifest says {want[0]}", []
                return f"{rel}: its SHA-256 doesn't match the manifest", []
            current = current and got == want
            st = (scratch / rel).stat()
            marker[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": got[1]}
        # the run is in the bucket as it is here: the mirror needn't upload it again (only the
        # manifest, if a file matched the next one)
        atomic_write_json(
            scratch / MARKER,
            {"at": iso(), "complete": current, "manifest": True, "files": marker},
        )
        os.replace(scratch, home.runs / run_id)
        return None, list(not_mirrored)
    finally:
        if scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)
