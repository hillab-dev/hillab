"""Secrets in core (decisions 0016 and 0020): what a job is given, and how it is kept out of
what's recorded.

Core knows which secrets a job's plan entry names (``job_secrets``), how a value reaches a
process (``deliver``), how it is scrubbed from what the attempt wrote (``redact``), and what a
daemon that stopped mid-attempt left (``leftovers``). Where values come from, and who may have
them, is the secrets plug-in's (``jigworks.service.secrets``): its ``Broker``. With no plug-in
loaded, ``NoSecrets`` refuses every job that names a secret (``secrets_not_configured``).
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol

# why a job can't have its secrets: the job is broken with this code
UNKNOWN = "secret_unknown"
NOT_BOUND = "secret_not_bound"
MISSING = "secret_missing"
NOT_CONFIGURED = "secrets_not_configured"  # no secrets plug-in is loaded
REFUSED = "secrets_refused"  # a worker refused them (409)
# a worker's record: the names its redaction pass found, for the coordinator's secret.redacted
# (a worker's audit has no sink); taken off the record before it's kept
WORKER_REDACTED = "secrets_redacted"

NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")  # a secret's name: an environment variable's


@dataclass(frozen=True)
class Delivery:
    """One secret for one attempt. ``value`` is never logged, recorded or put in a spec."""

    name: str
    value: str
    as_: Literal["env", "file"] = "env"

    def __repr__(self) -> str:
        return f"Delivery({self.name!r}, value=***, as_={self.as_!r})"

    def to_body(self) -> dict[str, str]:
        """For the job body's ``secrets`` field (remote/protocol.SECRETS)."""
        return {"name": self.name, "value": self.value, "as": self.as_}

    @classmethod
    def from_body(cls, d: Any) -> Delivery:
        if not isinstance(d, dict):
            raise ValueError("a secret must be an object")
        name, value, as_ = d.get("name"), d.get("value"), d.get("as", "env")
        if not isinstance(name, str) or not isinstance(value, str) or as_ not in ("env", "file"):
            raise ValueError("a secret needs a name, a value and as: env or file")
        if not NAME.match(name):
            raise ValueError(f"bad secret name {name!r}")
        return cls(name, value, as_)


class SecretRefused(Exception):
    """A job may not have a secret it names: ``code`` is one of the codes above."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def job_secrets(prepared: Any, job: Any) -> list[str]:
    """The secrets a job's plan entry names (``Build.secrets``, ``Test.secrets``)."""
    j = job.job if hasattr(job, "job") else job
    plan = prepared.plan
    if j.kind == "build":
        b = plan.build_by_id(j.build_id or "")
        return list(b.secrets) if b is not None else []
    t = plan.test_by_id(j.test_id or "")
    return list(t.secrets) if t is not None else []


def best_effort(kind: str, *, subject_id: str, **fields: Any) -> None:
    """A best-effort audit event about a job (``secret.refused``, ``secret.redacted``): never
    raises."""
    from jigworks import audit

    with contextlib.suppress(Exception):
        audit.emit(kind, actor=audit.SYSTEM, subject=audit.Subject("job", subject_id), **fields)


class Source(Protocol):
    """Where a project's named secret's value is now (``leftovers.recover`` redacts with it)."""

    def binding(self, project: str | None, name: str) -> Any: ...

    def value(self, cfg: Any) -> str | None: ...


class Broker(Protocol):
    """What the engine asks about a run's secrets (the secrets plug-in's ``Broker``)."""

    def check_run(self, prepared: Any) -> dict[str, str]:
        """Job id -> ``"code: message"`` for each job that can't have the secrets it names."""
        ...

    def worker_ok(self, prepared: Any, job: Any, worker: str | None) -> bool: ...

    def pinned(self, prepared: Any, job: Any) -> bool: ...

    def deliveries(
        self, prepared: Any, job: Any, attempt: int, worker: str | None
    ) -> list[Delivery]: ...

    def project(self, prepared: Any) -> str | None:
        """The project the run's secrets are bound in (a leftover marker names it)."""
        ...

    def ended(self, run_id: str, job_id: str, attempt: int) -> None: ...

    def live(self) -> list[tuple[str, str, int]]: ...

    def source(self) -> Source | None: ...

    def empty(self) -> Broker:
        """A broker of the same kind with no secrets: for a run of a repo ``config.yaml``
        doesn't list (decision 0016, section 5.1)."""
        ...


class NoSecrets:
    """Core's broker: there are no secrets. A job that names one is refused, never run
    without it."""

    def check_run(self, prepared: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for js in prepared.jobs.values():
            names = job_secrets(prepared, js)
            if names:
                out[js.job_id] = str(_not_configured(names))
        return out

    def worker_ok(self, prepared: Any, job: Any, worker: str | None) -> bool:
        return True

    def pinned(self, prepared: Any, job: Any) -> bool:
        return False

    def deliveries(
        self, prepared: Any, job: Any, attempt: int, worker: str | None
    ) -> list[Delivery]:
        names = job_secrets(prepared, job)
        if names:
            raise _not_configured(names)
        return []

    def project(self, prepared: Any) -> str | None:
        return None

    def ended(self, run_id: str, job_id: str, attempt: int) -> None:
        pass

    def live(self) -> list[tuple[str, str, int]]:
        return []

    def source(self) -> Source | None:
        return None

    def empty(self) -> NoSecrets:
        return self


def _not_configured(names: list[str]) -> SecretRefused:
    return SecretRefused(
        NOT_CONFIGURED,
        f"{', '.join(names)}: this coordinator has no secrets (the secrets plug-in isn't loaded)",
    )
