"""``jigworks store pull``: a bucket's runs, station histories and audit log back into a home
(decision 0017, section 2.11).

A run is restored only if its ``MANIFEST.json`` is in the bucket and every file it lists
downloads with its size and SHA-256; otherwise it's skipped and reported. Files are fetched into
a scratch directory beside ``results/runs`` and moved into place whole. A home whose
``results/runs`` already has runs is refused unless ``merge`` (then runs, histories and month
files already there are kept). Without ``merge`` the home takes the bucket's store id.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.store.mirror import MANIFEST, MARKER
from jigworks.store.s3 import S3, S3Error
from jigworks.util.fs import atomic_write_bytes, atomic_write_json
from jigworks.util.timefmt import iso

if TYPE_CHECKING:
    from jigworks.home import Home

log = logging.getLogger("jigworks.store.pull")


class PullRefused(Exception):
    pass


@dataclass
class PullReport:
    runs: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)  # {run, why}
    kept: list[str] = field(default_factory=list)  # already in the home (merge)
    stations: int = 0
    audit_files: int = 0
    store_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "runs": self.runs,
            "skipped": self.skipped,
            "kept": self.kept,
            "stations": self.stations,
            "audit_files": self.audit_files,
            "store_id": self.store_id,
        }


def _safe(rel: str) -> bool:
    p = Path(rel)
    return bool(rel) and not p.is_absolute() and ".." not in p.parts and "\\" not in rel


def _fetch(client: S3, key: str, dest: Path, size: int | None, sha256: str | None) -> str | None:
    """Download ``key`` to ``dest``; the reason it doesn't match, or None."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w+b") as f:
        client.get_to(key, f)
        f.flush()
        got = f.tell()
        f.seek(0)
        h = hashlib.sha256()
        while chunk := f.read(1 << 20):
            h.update(chunk)
    if size is not None and got != size:
        return f"{dest.name}: {got} bytes, the manifest says {size}"
    if sha256 is not None and h.hexdigest() != sha256:
        return f"{dest.name}: its SHA-256 doesn't match the manifest"
    return None


def pull(home: Home, client: S3, *, merge: bool = False) -> PullReport:
    from jigworks.audit.chain import FILE_RE

    runs_dir = home.runs
    if not merge and runs_dir.is_dir() and any(runs_dir.iterdir()):
        raise PullRefused(f"{runs_dir} isn't empty: pull into an empty home, or use --merge")
    report = PullReport()
    try:
        sid = client.get(client.key("store-id")).decode().strip()
    except S3Error as e:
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
        why = _pull_run(client, home, run_id)
        if why:
            report.skipped.append({"run": run_id, "why": why})
            log.warning("run %s not restored: %s", run_id, why)
        else:
            report.runs.append(run_id)

    # station histories and audit month files: whole
    sbase = client.key("results", "stations") + "/"
    for obj in client.list(sbase):
        rel = obj.key[len(sbase) :]
        station, _, name = rel.partition("/")
        if name != "history.jsonl" or not _safe(station) or "/" in station:
            continue
        dest = home.stations / station / name
        if merge and dest.exists():
            continue
        atomic_write_bytes(dest, client.get(obj.key))
        report.stations += 1
    abase = client.key("audit") + "/"
    for obj in client.list(abase):
        name = obj.key[len(abase) :]
        if not FILE_RE.match(name):
            continue
        dest = home.audit / name
        if merge and dest.exists():
            continue
        home.audit.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_bytes(dest, client.get(obj.key))
        os.chmod(dest, 0o600)
        report.audit_files += 1
    return report


def _pull_run(client: S3, home: Home, run_id: str) -> str | None:
    prefix = client.key("results", "runs", run_id)
    try:
        manifest = json.loads(client.get(f"{prefix}/{MANIFEST}"))
        files: dict[str, dict[str, Any]] = manifest["files"]
    except (S3Error, ValueError, KeyError, TypeError) as e:
        return f"its manifest: {e}"
    if "run.json" not in files:
        return "its manifest lists no run.json"
    scratch = Path(tempfile.mkdtemp(prefix=f".pull-{run_id}-", dir=home.runs))
    try:
        marker: dict[str, Any] = {}
        for rel, want in sorted(files.items()):
            if not _safe(rel):
                return f"{rel}: not a path inside the run"
            try:
                why = _fetch(
                    client, f"{prefix}/{rel}", scratch / rel, want.get("size"), want.get("sha256")
                )
            except S3Error as e:
                return f"{rel}: {e}"
            if why:
                return why
            st = (scratch / rel).stat()
            marker[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": want["sha256"]}
        # the run is in the bucket as it is here: the mirror needn't upload it again
        atomic_write_json(scratch / MARKER, {"at": iso(), "complete": True, "files": marker})
        os.replace(scratch, home.runs / run_id)
        return None
    finally:
        if scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)
