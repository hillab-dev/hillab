"""Secrets for trusted runs (decision 0016, section 5).

The engine asks a ``Broker`` whether a run's jobs may have the secrets their plan names
(``check_run``, when the run is prepared), and for the values of each attempt
(``deliveries``: the binding checked again, the value read now, the delivery audited). A
broker with no config has no secrets, so a job that names one fails as it would with an
unknown secret.

Values come from a ``SecretSource``: ``config.yaml``'s ``secrets:`` (``env:NAME`` or a 0600
file) and the secret store (``store.py``: files under ``<home>/secrets/``, or the backend
``secret_store`` names). GitHub App installation tokens can be another source later.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from hillab.secrets import (  # noqa: F401 (core's, re-exported for the plug-in's callers)
    MISSING,
    NOT_BOUND,
    NOT_CONFIGURED,
    REFUSED,
    UNKNOWN,
    WORKER_REDACTED,
    Delivery,
    SecretRefused,
    best_effort,
    job_secrets,
)
from hillab.util import hostos

if TYPE_CHECKING:
    from hillab.home import Config, Home, SecretConfig
    from hillab.service.secrets.binding import RunFacts
    from hillab.service.secrets.store import SecretStore


class SecretSource(Protocol):
    """Where a project's named secret comes from: its binding, and its value now."""

    def binding(self, project: str | None, name: str) -> SecretConfig | None: ...

    def value(self, cfg: SecretConfig) -> str | None: ...


class StaticSource:
    """``config.yaml``'s secrets, then the store's (decision 0016, section 5.1)."""

    def __init__(self, config: Config, store: SecretStore | None):
        self.config = config
        self.store = store

    def binding(self, project: str | None, name: str) -> SecretConfig | None:
        for s in self.config.secrets:
            if s.name == name and (s.projects == "*" or project in s.projects):
                return s
        if self.store is not None and project is not None:
            from hillab.service.secrets.store import NAME, PROJECT

            if PROJECT.match(project) and NAME.match(name):
                return self.store.binding(project, name)
        return None

    def value(self, cfg: SecretConfig) -> str | None:
        from hillab.service.secrets.store import read_value

        if self.store is None or any(s is cfg for s in self.config.secrets):
            return read_value(cfg)
        return self.store.value(cfg)  # a binding the store gave


class Broker:
    """Checks bindings and hands out values. ``Broker()`` has no secrets."""

    def __init__(self, config: Config | None = None, home: Home | None = None):
        self.config = config
        self.home = home
        self._lock = threading.Lock()
        self._live: dict[tuple[str, str, int], list[str]] = {}  # attempt -> names (no values)

    # ------------------------------------------------------------------ sources
    def source(self) -> SecretSource | None:
        if self.config is None:
            return None
        from hillab.service.secrets.store import store_for

        store = store_for(self.home, self.config) if self.home is not None else None
        return StaticSource(self.config, store)

    def facts(self, prepared: Any) -> RunFacts:
        from hillab.service.secrets.binding import RunFacts

        req = prepared.request
        repo = req.repo if self.from_checkout(prepared) else None
        project = self.config.project_of(repo) if self.config is not None else None
        return RunFacts(
            trust=req.trust,
            repo=repo,
            project=project,
            event=req.event,
            ref=req.ref or prepared.run.ref,
            commit=req.commit or prepared.run.commit,
            base_ref=req.base_ref,
            pr=req.pr,
        )

    def empty(self) -> Broker:
        return Broker()

    def project(self, prepared: Any) -> str | None:
        return self.facts(prepared).project

    def from_checkout(self, prepared: Any) -> bool:
        """Was the run's plan read from a checkout this coordinator made of a configured repo
        (the daemon's ``work/checkouts/<run>``, ``hillab repro``'s ``work/repro/``)? Only
        such a run is its repo's. A plan a local client names with ``plan_root`` is a local
        directory's, whatever ``repo`` it gives (decision 0016, section 5.1)."""
        req = prepared.request
        if self.home is None or self.config is None or req.repo is None or req.plan_root is None:
            return False
        from hillab.policy import repo_config

        if repo_config(self.config, req.repo) is None:
            return False  # a repo config.yaml doesn't list (a local path repro clones, say)
        try:
            root = Path(req.plan_root).resolve()
            work = self.home.work.resolve()
        except OSError:
            return False
        run_id = prepared.run.run_id
        if run_id and root.is_relative_to(work / "checkouts" / run_id):
            return True
        return root.is_relative_to(work / "repro") and root != work / "repro"

    def _git(self, repo: str | None) -> Any:
        if self.home is None or repo is None:
            return None
        from hillab.service.secrets.binding import mirror_git

        return mirror_git(self.home.work / "repos", repo)

    def bindings(self, prepared: Any, job: Any) -> list[SecretConfig]:
        """The bindings of the secrets a job names; raises SecretRefused for the first one it
        may not have."""
        names = job_secrets(prepared, job)
        if not names:
            return []
        from hillab.service.secrets.binding import run_why, why_not

        facts = self.facts(prepared)
        src = self.source()
        j = job.job if hasattr(job, "job") else job
        out = []
        git = None
        for name in names:
            cfg = src.binding(facts.project, name) if src is not None else None
            why = run_why(facts)
            if why is not None:
                # said first, whether the secret exists or not: an untrusted run learns nothing
                raise SecretRefused(NOT_BOUND, f"{name}: {why}")
            if cfg is None:
                raise SecretRefused(
                    UNKNOWN, f"{name}: no such secret for project {facts.project!r}"
                )
            if git is None:  # every event: the mirror decides whether the commit is on the ref
                git = self._git(facts.repo)
            why = why_not(cfg, facts, j.kind, git=git)
            if why is not None:
                raise SecretRefused(NOT_BOUND, f"{name}: {why}")
            out.append(cfg)
        return out

    # ------------------------------------------------------------------ the engine's calls
    def check_run(self, prepared: Any) -> dict[str, str]:
        """Job id -> why its secrets are refused ("code: message"), for each job that can't
        have them. Checked when the run is prepared, and again for each attempt."""
        out: dict[str, str] = {}
        for js in prepared.jobs.values():
            try:
                self.bindings(prepared, js)
            except SecretRefused as e:
                out[js.job_id] = str(e)
                self._refused(prepared, js, e)
        return out

    def worker_ok(self, prepared: Any, job: Any, worker: str | None) -> bool:
        """May the job's secrets go to this worker (None: the coordinator)? A job with no
        secrets: always. Refusals other than the worker's are the attempt's to report."""
        if not job_secrets(prepared, job):
            return True
        from hillab.service.secrets.binding import worker_ok

        try:
            cfgs = self.bindings(prepared, job)
        except SecretRefused:
            return True
        return all(worker_ok(c, worker) is None for c in cfgs)

    def pinned(self, prepared: Any, job: Any) -> bool:
        """True if a secret the job names may go only to pinned workers."""
        if not job_secrets(prepared, job):
            return False
        try:
            return any(c.workers for c in self.bindings(prepared, job))
        except SecretRefused:
            return False

    def deliveries(
        self, prepared: Any, job: Any, attempt: int, worker: str | None
    ) -> list[Delivery]:
        """The values for one attempt, read now (a rotated secret applies to the next retry),
        after checking each binding again. Raises SecretRefused, or audit.AuditUnavailable if
        the delivery can't be recorded (then nothing is handed over)."""
        if not job_secrets(prepared, job):
            return []
        from hillab import audit
        from hillab.service.secrets.binding import worker_ok

        try:
            cfgs = self.bindings(prepared, job)
            for c in cfgs:
                why = worker_ok(c, worker)
                if why is not None:
                    raise SecretRefused(NOT_BOUND, f"{c.name}: {why}")
            src = self.source()
            assert src is not None
            out = []
            for c in cfgs:
                value = src.value(c)
                if value is None:
                    raise SecretRefused(MISSING, f"{c.name}: {_where(c)} has no value")
                out.append(Delivery(c.name, value, c.as_))
        except SecretRefused as e:
            self._refused(prepared, job, e, attempt=attempt)
            raise
        names = sorted(d.name for d in out)
        run_id = prepared.run.run_id
        # required: no record of it, no secret (decision 0016, section 6.2)
        audit.emit(
            "secret.delivered",
            actor=audit.SYSTEM,
            subject=audit.Subject("job", job.job_id),
            project=self.facts(prepared).project,
            names=names,
            run=run_id,
            attempt=attempt,
            worker=worker or "coordinator",
            commit=prepared.run.commit,
        )
        with self._lock:
            self._live[(run_id, job.job_id, attempt)] = names
        return out

    def ended(self, run_id: str, job_id: str, attempt: int) -> None:
        with self._lock:
            self._live.pop((run_id, job_id, attempt), None)

    def live(self) -> list[tuple[str, str, int]]:
        """Attempts holding secrets now (tests, /status)."""
        with self._lock:
            return sorted(self._live)

    def _refused(
        self, prepared: Any, job: Any, e: SecretRefused, attempt: int | None = None
    ) -> None:
        best_effort(
            "secret.refused",
            subject_id=job.job_id,
            project=self.facts(prepared).project,
            outcome="refused",
            code=e.code,
            reason=e.message,
            run=prepared.run.run_id,
            **({"attempt": attempt} if attempt is not None else {}),
        )


def _where(c: SecretConfig) -> str:
    if c.value is not None:
        return c.value if c.value.startswith("env:") else "its value"
    return f"file {c.file}"


# ---------------------------------------------------------------------- config
def file_path(cfg: SecretConfig) -> Path | None:
    """A secret's file: ``file:`` or ``value: file:/path``."""
    if cfg.file is not None:
        return Path(cfg.file).expanduser()
    if cfg.value is not None and cfg.value.startswith("file:"):
        return Path(cfg.value[5:].strip()).expanduser()
    return None


def validate_config(config: Config) -> list[str]:
    """Errors in ``secrets:``: a literal value, a file others can read, a secret bound to no
    project or ref, a short ref pattern (``main``: write ``refs/heads/main``), the same name
    twice for a project."""
    from hillab.service.secrets.binding import pattern_errors

    errors: list[str] = []
    seen: dict[str, list[str | Literal["*"]]] = {}
    for s in config.secrets:
        where = f"secrets: {s.name}"
        if s.value is not None and s.file is not None:
            errors.append(f"{where}: give value or file, not both")
        elif s.value is None and s.file is None:
            errors.append(f"{where}: give value (env:NAME) or file")
        elif s.value is not None and not s.value.startswith(("env:", "file:")):
            errors.append(
                f"{where}: literal values are refused; use env:NAME or a file (mode 0600)"
            )
        elif s.value is not None and s.value.startswith("env:") and not s.value[4:].strip():
            errors.append(f"{where}: env: needs a variable name")
        path = file_path(s)
        if path is not None:
            try:
                st = os.stat(path)
            except OSError:
                st = None  # a missing file: secret_missing when a job asks for it
            if st is not None and hostos.others_can_read(st):
                mode = stat.S_IMODE(st.st_mode)
                errors.append(f"{where}: {path} is mode {mode:04o}; it must be 0600")
        if s.projects != "*" and not s.projects:
            errors.append(f"{where}: projects is empty: bind it to at least one project")
        if not s.refs:
            errors.append(f"{where}: refs is empty: bind it to at least one branch or tag")
        errors += [f"{where}: {e}" for e in pattern_errors(list(s.refs))]
        projects: list[str | Literal["*"]] = ["*"] if s.projects == "*" else list(s.projects)
        before = seen.setdefault(s.name, [])
        clash = sorted(
            str(p) for p in projects if p in before or (p == "*" and before) or "*" in before
        )
        if clash:
            errors.append(f"{where}: defined twice for project(s) {', '.join(clash)}")
        before += projects
    return errors
