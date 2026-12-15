"""What an attempt with secrets leaves if its daemon dies mid-attempt (decision 0016, section 5.3).

An attempt's files are redacted before its ``record.json`` is written, and the API serves an
attempt's files only once it has one. While the attempt runs, a marker beside its directory
(``jobs/<job>/.secrets-<n>``: the project and the secrets' names, never a value) says it has
secrets; the coordinator's redaction pass removes it. A marker found when the daemon starts is
an attempt that never finished: its files are redacted with the secrets' current values (or
removed, if a value can't be read) before anything can serve them or a requeued run can reuse
the directory. The test process's own record, kept beside the attempt until redaction
(``executor.pending_dir``), goes too, and so do the secrets' file directories (``jw-secrets-*``)
of processes that are gone. A worker does the same for itself at start (``recover_worker``):
its attempt directories without a record go, as do its dead processes' ``jw-secrets-*``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jigworks.home import Home
    from jigworks.secrets import Source

log = logging.getLogger(__name__)

MARKER = ".secrets-"  # + the attempt number, in the job's directory
PENDING = ".record-"  # + the attempt number: sched/executor.pending_dir
TEMP_PREFIX = "jw-secrets-"  # deliver.py's directories: jw-secrets-<pid>-<random>
LEGACY_TEMP_AGE_S = 24 * 3600  # one named without a pid: removed once this old


def marker(attempt_dir: Path) -> Path:
    return attempt_dir.parent.parent / f"{MARKER}{attempt_dir.name}"


def mark(attempt_dir: Path, project: str | None, names: list[str]) -> None:
    """Before an attempt gets its secrets: it has some (names only)."""
    m = marker(attempt_dir)
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text(json.dumps({"project": project, "names": sorted(set(names))}))


def unmark(attempt_dir: Path) -> None:
    """After the attempt's files were redacted."""
    marker(attempt_dir).unlink(missing_ok=True)


def recover(home: Home, source: Source | None) -> list[str]:
    """At daemon start: every attempt a dead daemon left with secrets and no redaction, redacted
    with the values ``source`` (the secrets plug-in's) reads now, or its files removed (no
    source: no secrets plug-in loaded); stale pending records and secrets' directories removed.
    Returns the attempt directories handled. Never raises."""
    done: list[str] = []
    try:
        done = _attempts(home, source)
    except Exception as e:  # pragma: no cover - start-up goes on; logged
        log.warning("secrets: checking attempts left by a stopped daemon failed: %s", e)
    with contextlib.suppress(Exception):
        sweep_temp()
    return done


def _attempts(home: Home, src: Source | None) -> list[str]:
    from jigworks.secrets import best_effort
    from jigworks.secrets.redact import Redactor

    runs = home.results / "runs"
    if not runs.is_dir():
        return []
    done: list[str] = []
    for m in sorted(runs.glob(f"*/jobs/*/{MARKER}*")):
        n = m.name.removeprefix(MARKER)
        job_dir = m.parent
        adir = job_dir / "attempts" / n
        project, names = _read(m)
        values: list[tuple[str, str]] | None = [] if names else None
        for name in names:
            cfg = src.binding(project, name) if src is not None else None
            value = src.value(cfg) if cfg is not None and src is not None else None
            if value is None or values is None:
                values = None
                break
            values.append((name, value))
        found: set[str] = set()
        if adir.is_dir():
            if values is not None:
                found = Redactor(values).tree(adir)
                why = "redacted with the secrets' current values"
            else:
                shutil.rmtree(adir, ignore_errors=True)
                why = "removed: a secret's value can't be read now to redact them"
            log.warning(
                "secrets: attempt %s was left unredacted by a stopped daemon: %s", adir, why
            )
            done.append(str(adir))
        shutil.rmtree(job_dir / f"{PENDING}{n}", ignore_errors=True)
        m.unlink(missing_ok=True)
        if found:
            best_effort(
                "secret.redacted",
                subject_id=job_dir.name,
                project=project,
                names=sorted(found),
                run=job_dir.parent.parent.name,
                attempt=int(n) if n.isdigit() else n,
                where="coordinator",
                recovered=True,
            )
    for pending in runs.glob(f"*/jobs/*/{PENDING}*"):  # without a marker: never needed again
        shutil.rmtree(pending, ignore_errors=True)
    return done


WORKER_PENDING = ".secrets-pending"


def mark_worker_attempt(jobs_root: Path, run_id: str, job_id: str, key: str) -> Path:
    """A worker's mark (no values) that an attempt holding secrets hasn't been redacted yet;
    removed after the redaction pass. Its job's attempt directories are removed at the next
    start if it's still there."""
    d = jobs_root / WORKER_PENDING
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    m = d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json"
    m.write_text(json.dumps({"run": run_id, "job": job_id}))
    return m


def recover_worker(jobs_root: Path) -> list[Path]:
    """At a worker's (agent's) start (R-S3): the attempt directories a killed worker left with
    no ``record.json`` (its redaction never ran: they may hold a secret's value in plain text)
    removed, and dead processes' secrets' directories (``jw-secrets-*``) wiped. A worker keeps
    no job across a restart, so nothing serves those directories again. Returns the attempt
    directories removed. Never raises."""
    gone: list[Path] = []
    try:
        # attempts that held secrets and were never redacted, even with a record (R-S3)
        for m in sorted((jobs_root / WORKER_PENDING).glob("*.json")):
            try:
                info = json.loads(m.read_text())
                run, job = str(info["run"]), str(info["job"])
            except (OSError, ValueError, KeyError, TypeError):
                run = job = ""
            jdir = jobs_root / "runs" / run / "jobs" / job / "attempts"
            if run and job and "/" not in run + job and ".." not in run + job and jdir.is_dir():
                shutil.rmtree(jdir, ignore_errors=True)
                gone.append(jdir)
                log.warning("removed %s: a stopped worker left it before redacting it", jdir)
            m.unlink(missing_ok=True)
        for adir in sorted((jobs_root / "runs").glob("*/jobs/*/attempts/*")):
            if adir.is_dir() and not adir.is_symlink() and not (adir / "record.json").exists():
                shutil.rmtree(adir, ignore_errors=True)
                gone.append(adir)
                log.warning("removed attempt %s: a stopped worker left it without a record", adir)
    except Exception as e:  # pragma: no cover - start-up goes on; logged
        log.warning("secrets: checking attempts left by a stopped worker failed: %s", e)
    with contextlib.suppress(Exception):
        sweep_temp()
    return gone


def _read(m: Path) -> tuple[str | None, list[str]]:
    try:
        info = json.loads(m.read_text())
        return info.get("project"), [str(x) for x in info.get("names") or []]
    except (OSError, ValueError, AttributeError):
        return None, []


_TEMP = re.compile(re.escape(TEMP_PREFIX) + r"(\d+)-")


def sweep_temp(root: Path | None = None) -> list[Path]:
    """Secrets' directories (deliver.py) of processes that are gone (a killed daemon or
    worker): overwritten and removed. A live process's are kept."""
    from jigworks.secrets.deliver import wipe

    root = Path(root or tempfile.gettempdir())
    gone: list[Path] = []
    for d in root.glob(f"{TEMP_PREFIX}*"):
        try:
            st = d.lstat()
        except OSError:
            continue
        if not d.is_dir() or d.is_symlink() or st.st_uid != os.getuid():
            continue
        m = _TEMP.match(d.name)
        if m is not None:
            if _alive(int(m.group(1))):
                continue
        elif time.time() - st.st_mtime < LEGACY_TEMP_AGE_S:
            continue
        wipe(d)
        gone.append(d)
    return gone


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
