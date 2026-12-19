"""Records mirrored to object storage (decision 0017, section 2.9): S3-compatible, or the
backend ``store.mirror.backend`` names (``bucket.py``).

Records stay a local directory; the bucket is a copy. Every ``interval`` a daemon thread uploads
each finished run (``run.json``'s outcome final) that has no ``.mirrored.json`` marker, or whose
``run.json`` is newer than it (an override): every file of the run, skipping those unchanged
since the marker (size and mtime, else the SHA-256), then ``MANIFEST.json`` (relative path to
size and SHA-256) last, then the marker. A run whose upload stopped half way has no manifest in
the bucket; the next sweep finishes it. A run with an attempt not yet redacted waits
(:func:`held`). A bucket that's down stops a sweep; a run it refuses is recorded and skipped.
Station histories and the audit log's month files are uploaded whole when they change, at most
every ``history_interval``. The bucket's ``store-id`` is written if missing and never
overwritten: another tree's stops the mirror.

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

from hillab.service.store.bucket import Bucket, BucketError, bucket_for
from hillab.util.fs import atomic_write_json, sha256_file
from hillab.util.timefmt import iso, parse_duration

if TYPE_CHECKING:
    from hillab.home import Home, MirrorConfig

log = logging.getLogger("hillab.service.store.mirror")

MARKER = ".mirrored.json"
MAX_PUT = 5 * 1024**3  # the largest file mirrored, whatever the backend takes
MANIFEST = "MANIFEST.json"
MANIFEST_NEXT = "MANIFEST.next.json"  # a re-uploaded run's new manifest, sent before its files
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


class OtherTree(Exception):
    """The bucket prefix's ``store-id`` is another results tree's."""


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
        data = json.loads((run_dir / MARKER).read_text(encoding="utf-8"))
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
        return (
            json.loads((run_dir / "run.json").read_text(encoding="utf-8")).get("outcome") in FINAL
        )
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


def upload_run(client: Bucket, run_dir: Path) -> dict[str, int]:
    """Mirror one run: changed files, then the manifest, then the marker. Returns counts
    (``uploaded``, ``unchanged``, ``skipped``). A file over 5 GiB (or the backend's ``max_put``) isn't uploaded; the manifest
    lists it under ``skipped``. A run uploaded before (an override) first gets its new manifest
    as ``MANIFEST.next.json``, so files sent before the new ``MANIFEST.json`` still check out
    (``store pull``). An error leaves a marker without ``complete`` for the files already up,
    and no new manifest."""
    run_id = run_dir.name
    limit = min(MAX_PUT, client.max_put)
    if held(run_dir):
        raise RunHeld(f"run {run_id}: an attempt's secrets aren't redacted yet")
    old = read_marker(run_dir) or {}
    known: dict[str, dict[str, Any]] = old.get("files") or {}
    run_json_mtime = (run_dir / "run.json").stat().st_mtime_ns
    files: dict[str, dict[str, Any]] = {}  # every file's entry, as it is here
    changed: list[tuple[str, Path, str]] = []  # to upload: (name, path, sha256)
    skipped: list[str] = []
    counts = {"uploaded": 0, "unchanged": 0, "skipped": 0}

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
        if st.st_size > limit:
            log.warning("mirror %s/%s: over %d bytes, not mirrored", run_id, name, limit)
            skipped.append(name)
            counts["skipped"] += 1
            continue
        digest = sha256_file(path)
        files[name] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
        if prev and prev.get("sha256") == digest and prev.get("size") == st.st_size:
            counts["unchanged"] += 1
        else:
            changed.append((name, path, digest))
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "at": iso(),
        "files": {k: {"size": v["size"], "sha256": v["sha256"]} for k, v in files.items()},
    }
    if skipped:
        manifest["skipped"] = skipped
    body = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    up: set[str] = set()
    in_bucket = bool(old.get("manifest") or old.get("complete"))  # a MANIFEST.json is up

    def save(complete: bool) -> None:
        # a changed file not up yet: what the bucket has of it, if anything
        waiting = {name for name, _, _ in changed} - up
        have = {k: v for k, v in files.items() if k not in waiting}
        have.update({k: known[k] for k in waiting if k in known})
        atomic_write_json(
            run_dir / MARKER,
            {"at": iso(), "complete": complete, "manifest": in_bucket, "files": have},
        )

    try:
        if changed and in_bucket:
            client.put(client.key("results", "runs", run_id, MANIFEST_NEXT), body)
        for name, path, digest in changed:
            client.put(client.key("results", "runs", run_id, name), path, sha256=digest)
            up.add(name)
            counts["uploaded"] += 1
        client.put(client.key("results", "runs", run_id, MANIFEST), body)
        in_bucket = True
    except BaseException:
        if up or known:
            save(False)
        raise
    up.update(name for name, _, _ in changed)
    # run.json rewritten while this ran (an override): not complete, so the next sweep looks
    save((run_dir / "run.json").stat().st_mtime_ns == run_json_mtime)
    return counts


class Mirror:
    """The daemon's mirror thread (``store.mirror``)."""

    def __init__(self, home: Home, cfg: MirrorConfig, client: Bucket | None = None):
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
        self.run_errors: dict[str, str] = {}  # run id -> why it didn't go up (tried again)

    @property
    def client(self) -> Bucket:
        if self._client is None:
            self._client = bucket_for(self.cfg)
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
                self._claim_prefix()
                self._store_id_done = True
            ok = self.sweep_runs()
            due = time.monotonic() - self._last_history >= self.history_interval
            if histories or (histories is None and due):
                self.sweep_histories()
                self._last_history = time.monotonic()
        except Exception as e:  # BucketError, OSError, a bad credential reference...
            self._failed(e)
            return False
        if ok:
            self.last_success = iso()
        return ok

    def _claim_prefix(self) -> None:
        """The bucket's ``store-id``: written if missing; another results tree's is refused
        (:class:`OtherTree`), never overwritten."""
        mine = self.home.ensure_store_id()
        key = self.client.key("store-id")
        try:
            theirs: str | None = self.client.get(key).decode(errors="replace").strip()
        except BucketError as e:
            if e.status != 404:
                raise
            theirs = None
        if theirs is None:
            self.client.put(key, (mine + "\n").encode())
        elif theirs != mine:
            raise OtherTree(
                f"this bucket prefix belongs to another results tree (store id {theirs}; this "
                f"home's is {mine}): mirror to another prefix"
            )

    def _failed(self, e: BaseException) -> None:
        self.last_error = str(e)
        self.last_error_at = iso()
        log.warning("mirror to %s: %s", self.cfg.url, e)

    def sweep_runs(self) -> bool:
        """Pending runs, oldest first. The bucket down (a server or connection error) stops
        the sweep; a run the bucket refuses (4xx) or that can't be read here is recorded in
        ``run_errors`` and the sweep goes on."""
        pending = pending_runs(self.home.results)
        self.runs_pending = len(pending)
        ok = True
        for run_id in pending:
            if self._stop.is_set():
                break
            try:
                upload_run(self.client, self.home.runs / run_id)
            except BucketError as e:
                ok = False
                if e.status == 0 or e.status >= 500:
                    self._failed(RuntimeError(f"run {run_id}: {e}"))
                    break  # the bucket is likely down: try again next interval
                self._run_failed(run_id, e)
                continue
            except (OSError, ValueError, RunHeld) as e:
                ok = False
                self._run_failed(run_id, e)
                continue
            self.run_errors.pop(run_id, None)
            self.runs_uploaded += 1
            self.runs_pending -= 1
        return ok

    def _run_failed(self, run_id: str, e: BaseException) -> None:
        self.run_errors[run_id] = str(e)
        self._failed(RuntimeError(f"run {run_id}: {e}"))

    def _changed_files(self) -> list[tuple[str, Path]]:
        from hillab.service.audit.chain import files as audit_files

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
            "url": self._client.describe() if self._client is not None else self.cfg.url,
            "running": self._thread is not None and self._thread.is_alive(),
            "runs_pending": self.runs_pending,
            "runs_uploaded": self.runs_uploaded,
            "last_success": self.last_success,
            "last_error": self.last_error,
            "last_error_at": self.last_error_at,
            "run_errors": dict(self.run_errors),
        }


S3Mirror = Mirror  # its name when S3 was the only backend
