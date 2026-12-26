"""The HIL Lab home directory (decision D1) and its ``config.yaml`` (decision D3)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

# The entry-point groups that fill a ``kind:`` or ``backend:`` here, also imported from here by
# the plug-ins. Core only checks the names (``registry.declared``); the plug-in that uses a group
# loads it.
from hillab.extensions import AUDIT_SINKS, FORGES, MIRRORS, NOTIFIERS, SANDBOXES, SECRET_STORES
from hillab.util import hostos, registry
from hillab.util.timefmt import parse_duration
from hillab.util.yamlio import load_yaml


def _check_duration(v: str | int) -> str | int:
    parse_duration(v)  # ValueError: "invalid duration ..."
    return v


def _check_positive(v: str | int) -> str | int:
    if parse_duration(v) <= 0:
        raise ValueError("must be more than 0")
    return v


def _check_size(v: str) -> str:
    if not re.fullmatch(r"\d+(\.\d+)?\s?([kmgtp]i?b?|b)?", v, re.IGNORECASE):
        raise ValueError(f"invalid size {v!r}; use e.g. 512m or 4g")
    return v


def _check_tmpfs(v: str) -> str:
    if not re.fullmatch(r"\d+[kmgt%]?", v, re.IGNORECASE):  # as the kernel's size= takes it
        raise ValueError(f"invalid tmpfs size {v!r}; use e.g. 512m or 1g")
    return v


# Checked when the config loads: a value found bad only when it's used stops whatever used it.
DurationValue = Annotated[str | int, AfterValidator(_check_duration)]
PositiveDuration = Annotated[str | int, AfterValidator(_check_positive)]
MemorySize = Annotated[str, AfterValidator(_check_size)]  # the engines' --memory


def resolve_secret(value: str | None) -> str | None:
    """A config secret: ``env:NAME`` reads the environment; anything else is the value."""
    if value and value.startswith("env:"):
        return os.environ.get(value[4:]) or None
    return value


class ForgeConfig(BaseModel):
    """Where to publish commit statuses and the PR comment for a repo (decision D16)."""

    model_config = ConfigDict(extra="forbid")
    # github | gitlab | gitea | forgejo, or a plug-in's (hillab.forges); None: from the host
    # (github.com, gitlab.*, codeberg.org)
    kind: str | None = None
    api: str | None = None  # default: https://api.github.com, https://<host>/api/v4 or /api/v1
    project: str | None = None  # owner/repo (GitLab: group/project); default: from the URL
    token: str | None = None  # "env:NAME" (recommended) or the token itself
    statuses: bool = True
    pr_comment: bool = True
    timeout: PositiveDuration = "15s"  # for each request to it

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str | None) -> str | None:
        return None if v is None else registry.check(FORGES, v, "forge kind")


class RolesConfig(BaseModel):
    """Read only by ``hil access import`` (decision 0043): a project's roles are in the access
    file now. Subjects such as ``github:alice``,
    ``github:@acme/fw-leads``, ``github:id/583231`` or ``"*"`` (viewer only). Each role includes
    the ones before it."""

    model_config = ConfigDict(extra="forbid")
    viewer: list[str] = Field(default_factory=list)
    developer: list[str] = Field(default_factory=list)
    maintainer: list[str] = Field(default_factory=list)


class ProjectPolicy(BaseModel):
    """Who may approve an untrusted commit and override a run (decision 0016, section 4.3)."""

    model_config = ConfigDict(extra="forbid")
    approve: list[Literal["maintainer", "lab-admin"]] = Field(
        default_factory=lambda: ["maintainer"], min_length=1
    )
    override: list[Literal["maintainer", "lab-admin"]] = Field(
        default_factory=lambda: ["maintainer"], min_length=1
    )
    self_approve: bool = False


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    name: str | None = None
    poll_interval: PositiveDuration = "60s"
    # a clone or a fetch; a first clone cut short starts again from nothing
    fetch_timeout: PositiveDuration = "5m"
    plan: str = "hillab.yaml"
    # Shared secret for this repo's webhooks (GitHub, GitLab, Forgejo/Gitea). "env:NAME" reads
    # it from the environment. A verified push webhook makes the daemon poll the repo now.
    webhook_secret: str | None = None
    forge: ForgeConfig | None = None
    # Poll pull/merge request heads too (refs/pull/*/head, refs/merge-requests/*/head). PRs from
    # forks are untrusted until approved (decision D17); the plan needs an ``events.pr``.
    pull_requests: bool = False
    # who had which role here before the access file: gives nothing, and the daemon won't start
    # while it holds anything (decision 0043, section 6)
    roles: RolesConfig | None = None
    policy: ProjectPolicy = Field(default_factory=lambda: ProjectPolicy())
    # its weight in fair share (decision 0017, section 1.3): 2 gets twice the station time of 1
    share: float = Field(default=1.0, gt=0)

    def secret(self) -> str | None:
        return resolve_secret(self.webhook_secret)


class ApiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # TCP listener for the HTTP API, e.g. "127.0.0.1:8470" or "0.0.0.0:8470"; off by default
    # (the CLI uses the Unix socket). Every TCP request needs a token (`hillab token create`).
    # Put TLS in front with a reverse proxy.
    listen: str | None = None


# What a room can be told about. On the room's branches: main_failed (a run failed), main_fixed
# (the first pass after a failure), and run_<outcome> for every finished run with that outcome
# (run_failed is the code, run_incomplete the lab: never one event for both). A station
# becoming quarantined, suspect or drained; shared equipment quarantined (one message for all
# the stations behind it; a room told of quarantines is told of it too). A run sends a room one
# message at most: main_* wins.
NotifyEvent = Literal[
    "main_failed",
    "main_fixed",
    "run_passed",
    "run_failed",
    "run_incomplete",
    "run_error",
    "quarantined",
    "suspect",
    "drained",
    "equipment_quarantined",
]


class NotifyConfig(BaseModel):
    """A chat room to tell about runs and station states (incoming webhooks)."""

    model_config = ConfigDict(extra="forbid")
    # slack | matrix | zulip | ntfy, or a plug-in's (hillab.notifiers)
    kind: str = "slack"
    url: str  # the incoming webhook URL (ntfy: the topic's URL); "env:NAME" reads the environment
    token: str | None = None  # ntfy access token, for servers that require one; "env:NAME"
    events: list[NotifyEvent] = Field(
        default_factory=lambda: ["main_failed", "main_fixed", "quarantined"]
    )
    branches: list[str] = Field(default_factory=lambda: ["main", "master"])
    timeout: PositiveDuration = "15s"  # for each message
    options: dict[str, Any] = Field(default_factory=dict)  # a plug-in notifier's own settings

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        return registry.check(NOTIFIERS, v, "notify kind")


class HealthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canary_idle: DurationValue | None = "30m"  # null disables canaries before a lease
    ewma_alpha: float = Field(default=0.3, gt=0, le=1)
    quarantine_threshold: float = Field(default=0.5, ge=0, le=1)
    quarantine_min_jobs: int = Field(default=4, ge=0)
    retry_budget: int = Field(default=2, ge=0)
    requalify_cycles: int = Field(default=3, ge=1)
    # Reflash the station's canary after every job and lease, so no test's firmware (or a
    # half-flashed image) is left running and the next job starts from a known state.
    reflash_after_job: bool = True
    notify_command: str | None = None
    notify_timeout: PositiveDuration = "30s"  # then notify_command is stopped
    # Shared equipment (decision 0039): bench faults with the same code on this many stations
    # behind one piece, within the window, are charged to that piece and quarantine it. 0: never.
    equipment_min_stations: Annotated[int, Field(ge=0)] = 2
    equipment_window: PositiveDuration = "10m"
    # An idle, powered board missing from USB this long makes its station suspect, before a job
    # finds out (its serial ports; on Linux its probe's serial number). null: no such check.
    board_check: DurationValue | None = "15s"


class LeasesConfig(BaseModel):
    """Interactive leases (decision 0022)."""

    model_config = ConfigDict(extra="forbid")
    # a lease driven through the station proxy ends after this long with no operation and no
    # open stream; null: only its time and its heartbeats end it
    idle: DurationValue | None = "30m"


class WorkerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: int = Field(default=2, ge=1)
    emulated: int = Field(default=2, ge=1)
    build: int = Field(default=1, ge=1)


class AdaptersConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    git_notes: bool = False


class ReportConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto: bool = True  # regenerate after every run
    out: str | None = None  # default <home>/report
    history: int = Field(default=20, ge=1)
    # Where the report is served (e.g. https://bench.example.com/hillab); statuses, PR
    # comments and chat messages link to it.
    url: str | None = None


class DashboardConfig(BaseModel):
    """The live dashboard under ``/ui`` (decision 0023): on whenever its plug-in is installed."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True


class TrustConfig(BaseModel):
    """What untrusted code (PRs from forks, by authors without write access) may do (D17)."""

    model_config = ConfigDict(extra="forbid")
    # Before approval: "wait" runs nothing; "build" runs builds, host and emulated tests on this
    # machine (as the daemon's user: only on a bench host with nothing else to lose).
    # Hardware jobs always wait for approval.
    untrusted: Literal["wait", "build"] = "wait"
    # Extra environment variables untrusted runs keep (util/env.py has the defaults).
    env_allow: list[str] = Field(default_factory=list)


class ExecutionConfig(BaseModel):
    """Where jobs run (decision 0015): on workers (``hillab worker``), or here."""

    model_config = ConfigDict(extra="forbid")
    # When no connected worker may take a job: run it in the daemon (true), or wait for one
    # (false: the daemon runs no project code; criterion 3 of the Phase 3 plan).
    local: bool = True
    # with local: false, a job no connected worker could take is unschedulable after this
    wait: Annotated[str, AfterValidator(_check_duration)] = "10m"
    # how long a test that timed out or was cancelled gets for its own teardown before it's killed
    stop_grace: PositiveDuration = "20s"
    # how long a test process may take to exit once it has written its result
    exit_grace: PositiveDuration = "30s"


class SandboxConfig(BaseModel):
    """A worker's sandbox (decision 0015, section 4): a rootless container per attempt of
    code the coordinator doesn't trust (``hillab worker --sandbox podman``)."""

    model_config = ConfigDict(extra="forbid")
    # what runs the sandbox: oci (a container through ``--sandbox podman|docker``), or a
    # plug-in's (hillab.sandboxes), which reads its own settings from ``options``
    backend: str = "oci"
    options: dict[str, Any] = Field(default_factory=dict)
    # the image for a job without a runtime, by its build's system (zephyr, esp-idf, ...), then
    # default_image; none: such a job is broken (sandbox_needs_image)
    images: dict[str, str] = Field(default_factory=dict)
    default_image: str | None = None
    # the OCI runtime the engine runs the sandbox with (decision 0015, section 6): the engine's
    # default (crun or runc), or runsc (gVisor), kata, ...
    runtime: str | None = None
    # the trusted Yocto caches (a directory with downloads/ and sstate/, like a home's
    # cache/yocto) untrusted builds read as mirrors, read-only; default: this home's own
    yocto_mirrors: str | None = None
    # registries an untrusted plan's runtime image may come from (a prefix each); empty: any
    registries: list[str] = Field(default_factory=list)
    trusted: bool = False  # sandbox trusted runs' attempts too
    cpus: float | None = Field(default=2, ge=0)  # 0 or null: no limit
    memory: MemorySize | None = "4g"
    pids: int = Field(default=1024, ge=1)
    # the size of each writable tmpfs (HOME, /tmp)
    tmpfs: Annotated[str, AfterValidator(_check_tmpfs)] = "1g"
    # a rootful engine (Docker as root, or a user in the docker group): only for tests; a
    # container escape there is root on the worker
    allow_rootful: bool = False

    @field_validator("backend")
    @classmethod
    def _backend(cls, v: str) -> str:
        return registry.check(SANDBOXES, v, "sandbox backend")


class EnvironmentsConfig(BaseModel):
    """Environments HIL Lab builds itself (decision 0010)."""

    model_config = ConfigDict(extra="forbid")
    build: Literal["auto", "off"] = "auto"  # off: only the ambient and adopted ones
    # each step of preparing one (a west update, an SDK, pip); null: 4h for the big downloads,
    # 1h for the rest
    timeout: PositiveDuration | None = None
    # an unused built environment (or SDK) is deleted after this
    keep_days: float = Field(default=90, ge=0)
    # below this, the least recently used go; none is built
    min_free_gb: float = Field(default=20, ge=0)


class ArtifactsConfig(BaseModel):
    """How long build artifacts are kept (decision 0044). 0: no such limit."""

    model_config = ConfigDict(extra="forbid")
    keep_days: float = Field(default=30, ge=0)  # not used for this long: removed
    max_gb: float = Field(default=20, ge=0)  # above this, the least recently used go


class BuildsConfig(BaseModel):
    """This machine's share for builds in a container runtime (decision 0011): a Yocto build
    takes every core it's given, and a shared machine has other work."""

    model_config = ConfigDict(extra="forbid")
    # builds a worker runs at once; cpus and memory are each one's
    at_once: int = Field(default=1, ge=1)
    # the container's --cpus; bitbake's threads and make jobs. 0 or null: no limit
    cpus: float | None = Field(default=None, ge=0)
    memory: MemorySize | None = None  # the container's --memory (and --memory-swap), e.g. "24g"
    # licenses this machine's owner accepts for its builds (decision 0012): never a plan's to
    # accept. fsl-eula: NXP's binary EULA (i.MX firmware), ACCEPT_FSL_EULA in Yocto.
    accept_licenses: list[Literal["fsl-eula"]] = Field(default_factory=list)


class LimitsConfig(BaseModel):
    """How much the coordinator sends on for a run."""

    model_config = ConfigDict(extra="forbid")
    # a plan's directory, sent to a worker: the plan, not a workspace
    source_mb: float = Field(default=200, gt=0, allow_inf_nan=False)
    # what one attempt, or one lease, may upload to its stations in all
    upload_gb: float = Field(default=8, gt=0, allow_inf_nan=False)


class AgentConfig(BaseModel):
    """What ``hillab agent`` and ``hillab worker`` take as options: an option given wins. The
    token isn't here: it's read from ``HILLAB_AGENT_TOKEN``."""

    model_config = ConfigDict(extra="forbid")
    coordinator: str | None = Field(default=None, pattern=r"^https?://[^/]+")
    name: str | None = Field(default=None, min_length=1)  # default: the host name
    listen: str | None = Field(default=None, pattern=r"^.*:\d{1,5}$")  # host:port
    advertise: str | None = Field(default=None, pattern=r"^https?://[^/]+")
    builds: list[str] = Field(default_factory=list)
    runs: list[Literal["sims", "tests"]] = Field(default_factory=list)  # a worker: both
    sandbox: str | None = None  # podman or docker
    untrusted_only: bool = False
    no_secrets: bool = False


class LabConfig(BaseModel):
    """A lab as an owner boundary (decision 0014): who may use its stations, and labels for all
    of them."""

    model_config = ConfigDict(extra="forbid")
    id: str
    # The coordinator's repos (a ``repos:`` entry's name, else its URL's last part) allowed on
    # its stations; "public": every project.
    projects: list[str] | Literal["public"] = "public"
    labels: dict[str, str] = Field(default_factory=dict)
    # who had lab-admin here before the access file (as RepoConfig.roles)
    admins: list[str] = Field(default_factory=list)
    # projects that go first on this lab's stations, within a priority class (decision 0017,
    # section 1.4): each a configured repo's project the lab allows
    own_projects: list[str] = Field(default_factory=list)


def repo_project(repo: RepoConfig) -> str:
    """A configured repo's project name for lab and token rules: never the plan's ``name``,
    which a pull request can change."""
    if repo.name:
        return repo.name
    url = repo.url.replace("\\", "/") if re.match(r"[A-Za-z]:\\", repo.url) else repo.url
    tail = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return tail.removesuffix(".git")


class AllowConfig(BaseModel):
    """Who may log in through a provider (decision 0016, section 3.1). At least one is needed."""

    model_config = ConfigDict(extra="forbid")
    users: list[str] = Field(default_factory=list)
    orgs: list[str] = Field(default_factory=list)
    teams: list[str] = Field(default_factory=list)  # org/team
    groups: list[str] = Field(
        default_factory=list
    )  # oidc's groups claim; entra: object ids; google: <domain>/<name>
    domains: list[str] = Field(
        default_factory=list
    )  # verified email domains; google: the Workspace's

    def empty(self) -> bool:
        return not (self.users or self.orgs or self.teams or self.groups or self.domains)


class ProviderConfig(BaseModel):
    """A login provider: ``github``, ``google``, ``entra`` (Microsoft Entra ID) or ``oidc`` (any
    other OpenID Connect issuer)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    kind: Literal["github", "google", "entra", "oidc"]
    client_id: str
    client_secret: str | None = None  # "env:NAME" (recommended)
    issuer: str | None = None  # oidc
    tenant: str | None = None  # entra: the Directory (tenant) ID
    scopes: list[str] | None = None
    groups_claim: str = "groups"  # oidc
    api: str | None = None  # github: https://api.github.com, or GitHub Enterprise's
    web: str | None = None  # github: https://github.com
    allow: AllowConfig = Field(default_factory=AllowConfig)

    def secret(self) -> str | None:
        return resolve_secret(self.client_secret)


class SessionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lifetime: str = "12h"
    idle: str = "2h"
    cli_lifetime: str = "12h"


class AuthConfig(BaseModel):
    """People's login and roles (decision 0016). None: tokens and the Unix socket only."""

    model_config = ConfigDict(extra="forbid")
    public_url: str  # https://..., where browsers reach the coordinator
    # subjects with every right: the first admin, and recovery (others are in the access file)
    admins: list[str] = Field(default_factory=list)
    providers: list[ProviderConfig] = Field(default_factory=list)
    session: SessionConfig = Field(default_factory=SessionConfig)
    fresh: str = "1h"  # sensitive actions need a login at least this recent
    # a person is forgotten this long after their last login; 0: never
    people_keep_days: int = Field(default=400, ge=0)
    # a personal token stops working this long after its owner's last login
    personal_token_login_days: int = Field(default=30, ge=1)
    # how long a personal token works unless its maker says, and at most
    personal_token_days: int = Field(default=90, ge=1)
    personal_token_max_days: int = Field(default=365, ge=1, le=3650)
    invite_days: int = Field(default=7, ge=1, le=365)  # an invitation's link

    @model_validator(mode="after")
    def _token_days(self) -> AuthConfig:
        if self.personal_token_days > self.personal_token_max_days:
            raise ValueError(
                f"auth.personal_token_days: {self.personal_token_days} is more than "
                f"personal_token_max_days ({self.personal_token_max_days})"
            )
        return self


def auth_days(config: Config) -> dict[str, int]:
    """How many days invitations and personal tokens last (without ``auth:``: the defaults)."""
    auth = config.auth or AuthConfig(public_url="")
    return {
        "invite": auth.invite_days,
        "personal_token": auth.personal_token_days,
        "personal_token_max": auth.personal_token_max_days,
    }


class SecretConfig(BaseModel):
    """A named secret and who may have it (decision 0016, section 5.1)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    value: str | None = None  # "env:NAME" only; literal values are refused
    file: str | None = None  # a 0600 file
    projects: list[str] | Literal["*"]
    refs: list[str]
    events: list[Literal["push", "tag", "pr", "schedule", "manual", "submit"]] = Field(
        default_factory=lambda: ["push", "tag", "schedule"]
    )
    jobs: Literal["tests", "builds", "both"] = "tests"
    workers: list[str] = Field(default_factory=list)
    as_: Literal["env", "file"] = Field("env", alias="as")


class SecretStoreConfig(BaseModel):
    """Where ``hillab secret set`` keeps values: files under the home, or a plug-in's store."""

    model_config = ConfigDict(extra="forbid")
    backend: str = "files"  # files, or a plug-in's (hillab.secret_stores)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("backend")
    @classmethod
    def _backend(cls, v: str) -> str:
        return registry.check(SECRET_STORES, v, "secret store backend")


class AuditConfig(BaseModel):
    """The audit log (decision 0016, section 6)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    keep_days: int = Field(default=400, ge=0)  # 0: keep everything
    rate_limit: int = Field(default=20, ge=1)  # best-effort events per actor and kind, per minute
    backend: str = "files"  # files, or a plug-in's (hillab.audit_sinks)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("backend")
    @classmethod
    def _backend(cls, v: str) -> str:
        return registry.check(AUDIT_SINKS, v, "audit backend")


class SchedulingConfig(BaseModel):
    """Fair share between projects (decision 0017, section 1)."""

    model_config = ConfigDict(extra="forbid")
    fair_share: bool = True  # false: priority, then oldest first, whatever the project
    half_life: str | int = "1h"  # how fast past station time stops counting

    @model_validator(mode="after")
    def _positive(self) -> SchedulingConfig:
        if _duration(self.half_life, "scheduling.half_life") <= 0:
            raise ValueError("scheduling.half_life: must be more than 0")
        return self


def _secret_ref(value: str, where: str) -> str:
    if not value.startswith(("env:", "file:")) or not value.split(":", 1)[1].strip():
        raise ValueError(f"{where}: literal values are refused; use env:NAME or file:/path")
    return value


def _duration(value: str | int, where: str) -> float:
    try:
        return parse_duration(value)
    except ValueError as e:
        raise ValueError(f"{where}: {e}") from None


class MirrorConfig(BaseModel):
    """Records mirrored to object storage (decision 0017, section 2.9): S3-compatible, or a
    plug-in's backend."""

    model_config = ConfigDict(extra="forbid")
    backend: str = "s3"  # s3, or a plug-in's (hillab.mirrors)
    url: str = Field(pattern=r"^[a-z][a-z0-9+.-]*://[^/]+")  # s3://bucket/prefix
    endpoint: str | None = None  # e.g. https://s3.lan:9000; None: AWS
    region: str = "us-east-1"
    path_style: bool = True
    access_key: str | None = None  # s3: env:NAME or file:/path; literal values are refused
    secret_key: str | None = None  # s3: env:NAME or file:/path; literal values are refused
    ca_file: str | None = None
    interval: str = "1m"  # finished runs uploaded this often
    history_interval: str = "5m"  # station histories and audit files
    timeout: PositiveDuration = "60s"  # s3: no answer to a request for this long
    retries: int = Field(default=4, ge=0)  # s3: of a request that failed
    options: dict[str, Any] = Field(default_factory=dict)  # a plug-in backend's own settings

    @field_validator("backend")
    @classmethod
    def _backend(cls, v: str) -> str:
        return registry.check(MIRRORS, v, "mirror backend")

    @model_validator(mode="after")
    def _checks(self) -> MirrorConfig:
        if self.backend == "s3":
            if not self.url.startswith("s3://"):
                raise ValueError("store.mirror.url: the s3 backend needs s3://bucket/prefix")
            for name in ("access_key", "secret_key"):
                if getattr(self, name) is None:
                    raise ValueError(f"store.mirror.{name}: the s3 backend needs it")
        for name, value in (("access_key", self.access_key), ("secret_key", self.secret_key)):
            if value is not None:
                _secret_ref(value, f"store.mirror.{name}")
        for name in ("interval", "history_interval"):
            if _duration(getattr(self, name), f"store.mirror.{name}") <= 0:
                raise ValueError(f"store.mirror.{name}: must be more than 0")
        return self


class StoreConfig(BaseModel):
    """The index's pool (PostgreSQL) and the records' mirror (decision 0017, section 2)."""

    model_config = ConfigDict(extra="forbid")
    pool_size: int = Field(default=10, ge=1)
    max_overflow: int = Field(default=20, ge=0)
    connect_wait: str = "60s"  # how long the daemon waits for the database at start
    mirror: MirrorConfig | None = None

    @model_validator(mode="after")
    def _checks(self) -> StoreConfig:
        if _duration(self.connect_wait, "store.connect_wait") < 0:
            raise ValueError("store.connect_wait: must not be negative")
        return self


class ImportsConfig(BaseModel):
    """Results imported from a team's own CI (``hillab import junit``)."""

    model_config = ConfigDict(extra="forbid")
    # an imported run that no file has come to for this long is closed and its gate judged;
    # null: only ``--close`` closes it
    close_after: PositiveDuration | None = "2h"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = "1"
    inventory: str | None = None
    max_runs: int = Field(default=4, ge=1)  # runs the daemon executes at once
    repos: list[RepoConfig] = Field(default_factory=list)
    workers: WorkerConfig = Field(default_factory=WorkerConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    leases: LeasesConfig = Field(default_factory=LeasesConfig)
    adapters: AdaptersConfig = Field(default_factory=AdaptersConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    notify: list[NotifyConfig] = Field(default_factory=list)
    trust: TrustConfig = Field(default_factory=TrustConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    build_cache_size: int = Field(default=20, ge=0)
    artifacts: ArtifactsConfig = Field(default_factory=ArtifactsConfig)
    builds: BuildsConfig = Field(default_factory=BuildsConfig)
    environments: EnvironmentsConfig = Field(default_factory=EnvironmentsConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    labs: list[LabConfig] = Field(default_factory=list)
    auth: AuthConfig | None = None
    secrets: list[SecretConfig] = Field(default_factory=list)
    secret_store: SecretStoreConfig = Field(default_factory=SecretStoreConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    scheduling: SchedulingConfig = Field(default_factory=SchedulingConfig)
    store: StoreConfig = Field(default_factory=StoreConfig)
    imports: ImportsConfig = Field(default_factory=ImportsConfig)
    # Settings of plug-ins from other packages, by plug-in name (decision 0036). Each entry is
    # validated by that plug-in's own ``Settings`` model; read it with ``plugin_settings()``.
    # HIL Lab's own plug-ins keep their sections above.
    plugins: dict[str, dict[str, Any]] = Field(default_factory=dict)
    _plugin_settings: dict[str, Any] = PrivateAttr(default_factory=dict)

    @field_validator("plugins", mode="before")
    @classmethod
    def _empty_entries(cls, v: Any) -> Any:
        """``pager:`` with nothing after it is an empty entry."""
        if isinstance(v, dict):
            return {k: {} if e is None else e for k, e in v.items()}
        return v

    @model_validator(mode="after")
    def _m4_checks(self) -> Config:
        """Decision 0016's config checks, one per stream: roles, login, secrets."""
        from hillab import plugins

        errors = self._unique_names()  # first: the checks below rely on unique names
        errors += self._own_projects()
        if errors:
            raise ValueError("; ".join(errors))
        self._plugin_settings, errors = plugins.check_settings(self.plugins)
        errors += plugins.config_errors(self)  # roles and login (auth), secrets
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def plugin_settings(self, name: str) -> Any:
        """Plug-in ``name``'s entry under ``plugins:``, as its ``Settings`` model with the
        defaults filled in; None when there is no entry, or the plug-in has no ``Settings``."""
        return self._plugin_settings.get(name)

    def _unique_names(self) -> list[str]:
        """Two repos with one project name would share its secrets, tokens' and labs' rules and
        roles; two ``labs:`` entries with one id, its rules: both are errors, with or without
        ``auth:``."""
        errors: list[str] = []
        projects: dict[str, int] = {}
        for i, repo in enumerate(self.repos):
            project = repo_project(repo)
            if project in projects:
                errors.append(
                    f"repos[{i}]: project {project!r} is also repos[{projects[project]}]'s: "
                    "give each repo its own project name (name:)"
                )
            projects.setdefault(project, i)
        labs: dict[str, int] = {}
        for i, lab in enumerate(self.labs):
            if lab.id in labs:
                errors.append(f"labs[{i}]: lab {lab.id!r} is also labs[{labs[lab.id]}]")
            labs.setdefault(lab.id, i)
        return errors

    def _own_projects(self) -> list[str]:
        """A lab's ``own_projects`` (decision 0017, section 1.4): each a configured repo's
        project, and one the lab allows."""
        errors: list[str] = []
        projects = {repo_project(r) for r in self.repos}
        for i, lab in enumerate(self.labs):
            for p in lab.own_projects:
                if p not in projects:
                    errors.append(
                        f"labs[{i}]: own_projects: {p!r} is no configured repo's project "
                        f"(known: {', '.join(sorted(projects)) or 'none'})"
                    )
                elif lab.projects != "public" and p not in lab.projects:
                    errors.append(
                        f"labs[{i}]: own_projects: lab {lab.id!r} doesn't allow project {p!r} "
                        "(add it to projects:)"
                    )
        return errors

    def lab(self, lab_id: str) -> LabConfig:
        """A lab's config; a lab with no entry is public, with no labels."""
        for lab in self.labs:
            if lab.id == lab_id:
                return lab
        return LabConfig(id=lab_id)

    def fetch_timeout_s(self, repo_url: str | None) -> float:
        """How long a clone or fetch of this repo may take."""
        for rc in self.repos:
            if rc.url == repo_url:
                return parse_duration(rc.fetch_timeout)
        return parse_duration(RepoConfig(url="").fetch_timeout)

    def project_of(self, repo_url: str | None) -> str | None:
        """The project a run of this repo is, for lab rules; None for a local directory (the
        daemon's own user: every lab)."""
        if repo_url is None:
            return None
        for rc in self.repos:
            if rc.url == repo_url:
                return repo_project(rc)
        return repo_project(RepoConfig(url=repo_url))

    def report_url(self) -> str | None:
        """Where the report is, for statuses, PR comments, chat and the dashboard: ``report.url``,
        else the coordinator's own ``/report`` when it has a TCP listener and knows the URL
        browsers reach it at (``auth.public_url``). None: nowhere known."""
        if self.report.url:
            return self.report.url
        if self.api.listen and self.auth is not None and self.auth.public_url:
            return self.auth.public_url.rstrip("/") + "/report"
        return None

    def lab_allows(self, lab_id: str, project: str | None) -> bool:
        allowed = self.lab(lab_id).projects
        return project is None or allowed == "public" or project in allowed


def default_home() -> Path:
    env = os.environ.get("HILLAB_HOME")
    if env:
        return Path(env).expanduser()
    return hostos.user_dir("data")


@dataclass
class Home:
    root: Path

    @classmethod
    def resolve(cls, root: Path | None = None) -> Home:
        home = cls((root or default_home()).expanduser().resolve())
        return home

    def ensure(self) -> Home:
        for p in (self.results, self.artifacts, self.locks, self.work, self.stations):
            p.mkdir(parents=True, exist_ok=True)
        self.ensure_store_id()
        return self

    def ensure_store_id(self) -> str:
        """The results tree's id (decision 0017, section 2.4): a ULID in ``results/.store-id``,
        made once."""
        path = self.store_id_file
        if not path.exists():
            from ulid import ULID

            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                pass  # another process made it first: theirs it is
            else:
                with os.fdopen(fd, "w") as f:
                    f.write(f"{ULID()}\n")
        return path.read_text(encoding="utf-8").strip()

    def not_as_root(self) -> str | None:
        """Why this process mustn't write here (None: it may): root would leave files the daemon's
        own user can't read, and the daemon would then refuse everyone."""
        if not hasattr(os, "geteuid") or os.geteuid() != 0:
            return None
        try:
            uid = self.store_id_file.stat().st_uid  # the daemon made it
        except OSError:
            return None
        if uid == 0:
            return None
        import pwd

        try:
            name = pwd.getpwuid(uid).pw_name
        except KeyError:
            name = f"#{uid}"
        return (
            f"{self.root} belongs to user {name}, who couldn't read the files root writes. "
            f"Run this as that user: sudo -u {name} ..."
        )

    @property
    def store_id_file(self) -> Path:
        return self.results / ".store-id"

    @property
    def results(self) -> Path:
        return self.root / "results"

    @property
    def runs(self) -> Path:
        return self.results / "runs"

    @property
    def stations(self) -> Path:
        return self.results / "stations"

    @property
    def artifacts(self) -> Path:
        return self.root / "artifacts"

    @property
    def index_db(self) -> Path:
        return self.root / "index.db"

    @property
    def tokens(self) -> Path:
        return self.root / "tokens.json"

    @property
    def triage(self) -> Path:
        return self.root / "triage.json"

    @property
    def audit(self) -> Path:
        return self.root / "audit"

    @property
    def secrets(self) -> Path:
        return self.root / "secrets"

    @property
    def auth(self) -> Path:
        return self.root / "auth"

    @property
    def approvals(self) -> Path:
        return self.root / "approvals.json"

    @property
    def agents(self) -> Path:
        """Remote agents' registrations (their stations' inventories and keys)."""
        return self.root / "agents"

    @property
    def index_location(self) -> Path | str:
        """Where the index lives: ``$HILLAB_INDEX_URL`` (a SQLAlchemy URL, e.g. PostgreSQL),
        or the URL in the file ``$HILLAB_INDEX_URL_FILE`` names (systemd credentials,
        container secrets), else ``index.db`` in the home. Both set is an error."""
        url = os.environ.get("HILLAB_INDEX_URL")
        url_file = os.environ.get("HILLAB_INDEX_URL_FILE")
        if url and url_file:
            raise ValueError(
                "HILLAB_INDEX_URL and HILLAB_INDEX_URL_FILE are both set: set one of them"
            )
        if url_file:
            try:
                from_file = Path(url_file).expanduser().read_text(encoding="utf-8").strip()
            except OSError as e:
                raise ValueError(f"HILLAB_INDEX_URL_FILE: can't read {url_file}: {e}") from e
            if not from_file:
                raise ValueError(f"HILLAB_INDEX_URL_FILE: {url_file} is empty")
            return from_file
        return url or self.index_db

    def has_index(self) -> bool:
        return (
            "HILLAB_INDEX_URL" in os.environ
            or "HILLAB_INDEX_URL_FILE" in os.environ
            or self.index_db.exists()
        )

    @property
    def locks(self) -> Path:
        """Per-station lock files. Host-wide, not per home: two HIL Lab homes on one bench host
        must never drive the same board. ``$HILLAB_LOCK_DIR`` overrides (tests use it)."""
        env = os.environ.get("HILLAB_LOCK_DIR")
        return Path(env) if env else hostos.locks_dir()

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def toolchains(self) -> Path:
        """Toolchains HIL Lab finds first (``zephyr-sdk-<version>``; decision 0010)."""
        return self.root / "toolchains"

    @property
    def envs(self) -> Path:
        """Environments (decision 0010): ``locks/<key>.json`` now, instances later."""
        return self.root / "envs"

    @property
    def envs_untrusted(self) -> Path:
        """Environments an untrusted run prepared in a sandbox (decision 0015): only
        untrusted runs use them."""
        return self.root / "envs-untrusted"

    @property
    def toolchains_untrusted(self) -> Path:
        return self.root / "toolchains-untrusted"

    @property
    def socket(self) -> Path:
        """The daemon's Unix socket. Unix socket paths are limited to ~104 bytes, so long homes
        use a short path under /tmp derived from the home path."""
        path = self.root / "daemon.sock"
        if len(str(path)) <= 100:
            return path
        import hashlib

        return (
            Path("/tmp") / f"hillab-{hashlib.sha256(str(self.root).encode()).hexdigest()[:12]}.sock"
        )

    @property
    def report_dir(self) -> Path:
        return self.root / "report"

    @property
    def config_path(self) -> Path:
        return self.root / "config.yaml"

    def config(self) -> Config:
        if not self.config_path.exists():
            return Config()
        loaded = load_yaml(self.config_path)
        if loaded.lint:
            raise ValueError("\n".join(str(e) for e in loaded.lint))
        return Config.model_validate(loaded.data)
