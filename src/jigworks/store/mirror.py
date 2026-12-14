"""Records mirrored to S3-compatible storage (decision 0017, section 2.9).

Records stay a local directory; the bucket is a copy. Every ``interval`` a daemon thread uploads
each finished run (``run.json``'s outcome final) that has no ``.mirrored.json`` marker, or whose
``run.json`` is newer than it (an override): every file of the run, skipping those unchanged
since the marker (size and mtime, else the SHA-256), then ``MANIFEST.json`` (relative path to
size and SHA-256) last, then the marker. A run whose upload stopped half way has no manifest in
the bucket; the next sweep finishes it. Station histories and the audit log's month files are
uploaded whole when they change, at most every ``history_interval``.

Keys: ``<prefix>/results/runs/<run>/...``, ``<prefix>/results/stations/<station>/history.jsonl``,
``<prefix>/audit/<month file>``, ``<prefix>/store-id``. Never mirrored: secrets, tokens, pins,
agents, config (nothing outside ``results/`` and the audit log's month files). Deletions aren't
mirrored.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks.store.s3 import MAX_PUT, S3, S3Error, describe
from jigworks.util.fs import atomic_write_json, sha256_file
from jigworks.util.timefmt import iso, parse_duration

if TYPE_CHECKING:
    from jigworks.home import Home, MirrorConfig

log = logging.getLogger("jigworks.store.mirror")

MARKER = ".mirrored.json"
MANIFEST = "MANIFEST.json"
FINAL = frozenset({"passed", "failed", "incomplete", "error"})
# never uploaded: the marker, attempts' records not yet redacted and moved into place, and the
# markers of attempts that had secrets (sched/executor.py, secrets/leftovers.py)
SKIP_PREFIXES = (".record-", ".secrets-")
# a run with one of these in a job's directory has an attempt whose files may still hold a
# secret's value (not yet redacted, or left so by a stopped daemon until its start redacts
# them): none of the run goes up until they're gone
HELD_GLOBS = tuple(f"jobs/*/{p}*" for p in SKIP_PREFIXES)
_held_logged: set[str] = set()


class RunHeld(Exception):
    """A run whose attempts may hold unredacted secrets: not mirrored yet."""


def _skipped(rel: Path) -> bool:
    return rel.name == MARKER or any(p.startswith(SKIP_PREFIXES) for p in rel.parts)


def held(run_dir: Path) -> bool:
    """An attempt of the run had secrets and isn't redacted yet (``jobs/*/.secrets-*``), or its
    record isn't in place yet (``jobs/*/.record-*``)."""
    return any(next(run_dir.glob(g), None) is not None for g in HELD_GLOBS)


def run_files(run_dir: Path) -> list[Path]:
    """A run's files to mirror, relative to its directory, sorted."""
    out = []
    for p in run_dir.rglob("*"):
        rel = p.relative_to(run_dir)
        if _skipped(rel) or p.is_symlink() or not p.is_file():
            continue
        out.append(rel)
    return sorted(out)


def read_marker(run_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((run_dir / MARKER).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _needs_upload(run_dir: Path) -> bool:
    """No complete marker, or ``run.json`` changed since it (stats only)."""
    marker = run_dir / MARKER
    try:
        m = marker.stat()
        r = (run_dir / "run.json").stat()
    except FileNotFoundError:
        return (run_dir / "run.json").exists()
    if r.st_mtime_ns > m.st_mtime_ns:
        return True
    data = read_marker(run_dir)
    return data is None or not data.get("complete")


def _final(run_dir: Path) -> bool:
    try:
        return json.loads((run_dir / "run.json").read_text()).get("outcome") in FINAL
    except (OSError, ValueError):
        return False


def pending_runs(results: Path) -> list[str]:
    """Finished runs not (completely) in the bucket yet, or changed since; not those
    :func:`held` (logged once each)."""
    runs = results / "runs"
    if not runs.is_dir():
        return []
    out = []
    for d in sorted(runs.iterdir()):
        if not (d.is_dir() and _needs_upload(d) and _final(d)):
            continue
        if held(d):
            if d.name not in _held_logged:
                _held_logged.add(d.name)
                log.warning(
                    "mirror: run %s waits: an attempt's secrets aren't redacted yet", d.name
                )
            continue
        _held_logged.discard(d.name)
        out.append(d.name)
    return out


def upload_run(client: S3, run_dir: Path) -> dict[str, int]:
    """Mirror one run: changed files, then the manifest, then the marker. Returns counts
    (``uploaded``, ``unchanged``, ``skipped``). An error leaves a marker without ``complete``
    for the files already up, and no new manifest."""
    run_id = run_dir.name
    if held(run_dir):
        raise RunHeld(f"run {run_id}: an attempt's secrets aren't redacted yet")
    old = read_marker(run_dir) or {}
    known: dict[str, dict[str, Any]] = old.get("files") or {}
    run_json_mtime = (run_dir / "run.json").stat().st_mtime_ns
    files: dict[str, dict[str, Any]] = {}
    counts = {"uploaded": 0, "unchanged": 0, "skipped": 0}

    def save(complete: bool) -> None:
        atomic_write_json(run_dir / MARKER, {"at": iso(), "complete": complete, "files": files})

    try:
        for rel in run_files(run_dir):
            path = run_dir / rel
            try:
                st = path.stat()
            except FileNotFoundError:
                continue  # gone meanwhile (a temporary file)
            name = rel.as_posix()
            prev = known.get(name)
            if prev and prev.get("size") == st.st_size and prev.get("mtime_ns") == st.st_mtime_ns:
                files[name] = prev
                counts["unchanged"] += 1
                continue
            if st.st_size > MAX_PUT:
                log.warning("mirror %s/%s: over 5 GiB, not mirrored", run_id, name)
                counts["skipped"] += 1
                continue
            digest = sha256_file(path)
            entry = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
            if not (prev and prev.get("sha256") == digest and prev.get("size") == st.st_size):
                client.put(client.key("results", "runs", run_id, name), path, sha256=digest)
                counts["uploaded"] += 1
            else:
                counts["unchanged"] += 1
            files[name] = entry
        manifest = {
            "run_id": run_id,
            "at": iso(),
            "files": {k: {"size": v["size"], "sha256": v["sha256"]} for k, v in files.items()},
        }
        client.put(
            client.key("results", "runs", run_id, MANIFEST),
            (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(),
        )
    except BaseException:
        if files:
            save(False)
        raise
    # run.json rewritten while this ran (an override): not complete, so the next sweep looks
    save((run_dir / "run.json").stat().st_mtime_ns == run_json_mtime)
    return counts


class Mirror:
    """The daemon's mirror thread (``store.mirror``)."""

    def __init__(self, home: Home, cfg: MirrorConfig, client: S3 | None = None):
        self.home = home
        self.cfg = cfg
        self.interval = parse_duration(cfg.interval)
        self.history_interval = parse_duration(cfg.history_interval)
        self._client = client
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, tuple[int, int]] = {}  # history/audit key -> (size, mtime_ns)
        self._last_history = 0.0
        self._store_id_done = False
        self.last_success: str | None = None
        self.last_error: str | None = None
        self.last_error_at: str | None = None
        self.runs_pending: int | None = None
        self.runs_uploaded = 0

    @property
    def client(self) -> S3:
        if self._client is None:
            self._client = S3.from_config(self.cfg)
        return self._client

    # -------------------------------------------------------------- the thread
    def start(self) -> Mirror:
        self._thread = threading.Thread(target=self._loop, name="mirror", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.sweep()
            self._stop.wait(self.interval)

    # -------------------------------------------------------------- sweeps
    def sweep(self, *, histories: bool | None = None) -> bool:
        """One pass: pending runs, then (when due, or ``histories``) histories and the audit
        log. True if everything went up."""
        try:
            if not self._store_id_done:
                self.client.put(
                    self.client.key("store-id"), (self.home.ensure_store_id() + "\n").encode()
                )
                self._store_id_done = True
            ok = self.sweep_runs()
            due = time.monotonic() - self._last_history >= self.history_interval
            if histories or (histories is None and due):
                self.sweep_histories()
                self._last_history = time.monotonic()
        except Exception as e:  # S3Error, OSError, a bad credential reference...
            self._failed(e)
            return False
        if ok:
            self.last_success = iso()
        return ok

    def _failed(self, e: BaseException) -> None:
        self.last_error = str(e)
        self.last_error_at = iso()
        log.warning("mirror to %s: %s", self.cfg.url, e)

    def sweep_runs(self) -> bool:
        pending = pending_runs(self.home.results)
        self.runs_pending = len(pending)
        ok = True
        for run_id in pending:
            if self._stop.is_set():
                break
            try:
                upload_run(self.client, self.home.runs / run_id)
            except (S3Error, OSError) as e:
                self._failed(RuntimeError(f"run {run_id}: {e}"))
                ok = False
                break  # the bucket is likely down: try again next interval
            self.runs_uploaded += 1
            self.runs_pending -= 1
        return ok

    def _changed_files(self) -> list[tuple[str, Path]]:
        from jigworks.audit.chain import files as audit_files

        out: list[tuple[str, Path]] = []
        stations = self.home.stations
        for f in sorted(stations.glob("*/history.jsonl")) if stations.is_dir() else []:
            out.append((self.client.key("results", "stations", f.parent.name, f.name), f))
        for f in audit_files(self.home.audit):
            out.append((self.client.key("audit", f.name), f))
        return out

    def sweep_histories(self) -> int:
        """Station histories and audit month files that changed, whole. Returns how many."""
        n = 0
        for key, path in self._changed_files():
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            stamp = (st.st_size, st.st_mtime_ns)
            if self._seen.get(key) == stamp:
                continue
            self.client.put(key, path)
            self._seen[key] = stamp
            n += 1
        return n

    def status(self) -> dict[str, Any]:
        return {
            "configured": True,
            "url": describe(self.client) if self._client is not None else self.cfg.url,
            "running": self._thread is not None and self._thread.is_alive(),
            "runs_pending": self.runs_pending,
            "runs_uploaded": self.runs_uploaded,
            "last_success": self.last_success,
            "last_error": self.last_error,
            "last_error_at": self.last_error_at,
        }
