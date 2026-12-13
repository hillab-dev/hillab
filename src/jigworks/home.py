"""The Jigworks home directory (decision D1) and its ``config.yaml`` (decision D3)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from jigworks.util.yamlio import load_yaml


def resolve_secret(value: str | None) -> str | None:
    """A config secret: ``env:NAME`` reads the environment; anything else is the value."""
    if value and value.startswith("env:"):
        return os.environ.get(value[4:]) or None
    return value


class ForgeConfig(BaseModel):
    """Where to publish commit statuses and the PR comment for a repo (decision D16)."""

    model_config = ConfigDict(extra="forbid")
    # github | gitlab | gitea (Forgejo too); None: from the host (github.com, gitlab.*)
    kind: Literal["github", "gitlab", "gitea", "forgejo"] | None = None
    api: str | None = None  # default: https://api.github.com, https://<host>/api/v4 or /api/v1
    project: str | None = None  # owner/repo (GitLab: group/project); default: from the URL
    token: str | None = None  # "env:NAME" (recommended) or the token itself
    statuses: bool = True
    pr_comment: bool = True


class RolesConfig(BaseModel):
    """A project's roles (decision 0016, section 4.2): subjects such as ``github:alice``,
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
    poll_interval: str | int = "60s"
    plan: str = "jigworks.yaml"
    # Shared secret for this repo's webhooks (GitHub, GitLab, Forgejo/Gitea). "env:NAME" reads
    # it from the environment. A verified push webhook makes the daemon poll the repo now.
    webhook_secret: str | None = None
    forge: ForgeConfig | None = None
    # Poll pull/merge request heads too (refs/pull/*/head, refs/merge-requests/*/head). PRs from
    # forks are untrusted until approved (decision D17); the plan needs an ``events.pr``.
    pull_requests: bool = False
    # Who may do what for this project (decision 0016, section 4); None: admins only
    roles: RolesConfig | None = None
    policy: ProjectPolicy = Field(default_factory=lambda: ProjectPolicy())

    def secret(self) -> str | None:
        return resolve_secret(self.webhook_secret)


class ApiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # TCP listener for the HTTP API, e.g. "127.0.0.1:8470" or "0.0.0.0:8470"; off by default
    # (the CLI uses the Unix socket). Every TCP request needs a token (`jigworks token create`).
    # Put TLS in front with a reverse proxy.
    listen: str | None = None


NotifyEvent = Literal["main_failed", "main_fixed", "quarantined"]


class NotifyConfig(BaseModel):
    """A chat room to tell about failures on main and station quarantines (incoming webhooks)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["slack", "matrix", "zulip", "ntfy"] = "slack"
    url: str  # the incoming webhook URL (ntfy: the topic's URL); "env:NAME" reads the environment
    token: str | None = None  # ntfy access token, for servers that require one; "env:NAME"
    events: list[NotifyEvent] = Field(
        default_factory=lambda: ["main_failed", "main_fixed", "quarantined"]
    )
    branches: list[str] = Field(default_factory=lambda: ["main", "master"])


class HealthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canary_idle: str | int | None = "30m"  # null disables canaries before a lease
    ewma_alpha: float = 0.3
    quarantine_threshold: float = 0.5
    quarantine_min_jobs: int = 4
    retry_budget: int = 2
    requalify_cycles: int = 3
    # Reflash the station's canary after every job and lease, so no test's firmware (or a
    # half-flashed image) is left running and the next job starts from a known state.
    reflash_after_job: bool = True
    notify_command: str | None = None


class WorkerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: int = 2
    emulated: int = 2
    build: int = 1


class AdaptersConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    git_notes: bool = False


class ReportConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto: bool = True  # regenerate after every run
    out: str | None = None  # default <home>/report
    history: int = 20
    # Where the report is served (e.g. https://bench.example.com/jigworks); statuses, PR
    # comments and chat messages link to it.
    url: str | None = None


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
    """Where jobs run (decision 0015): on workers (``jigworks worker``), or here."""

    model_config = ConfigDict(extra="forbid")
    # When no connected worker may take a job: run it in the daemon (true), or wait for one
    # (false: the daemon runs no project code; criterion 3 of the Phase 3 plan).
    local: bool = True
    # with local: false, a job no connected worker could take is unschedulable after this
    wait: str = "10m"


class SandboxConfig(BaseModel):
    """A worker's sandbox (decision 0015, section 4): a rootless container per attempt of
    code the coordinator doesn't trust (``jigworks worker --sandbox podman``)."""

    model_config = ConfigDict(extra="forbid")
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
    cpus: float | None = 2
    memory: str | None = "4g"
    pids: int = 1024
    tmpfs: str = "1g"  # the size of each writable tmpfs (HOME, /tmp)
    # a rootful engine (Docker as root, or a user in the docker group): only for tests; a
    # container escape there is root on the worker
    allow_rootful: bool = False


class EnvironmentsConfig(BaseModel):
    """Environments Jigworks builds itself (decision 0010)."""

    model_config = ConfigDict(extra="forbid")
    build: Literal["auto", "off"] = "auto"  # off: only the ambient and adopted ones
    keep_days: float = 90  # an unused built environment (or SDK) is deleted after this
    min_free_gb: float = 20  # below this, the least recently used go; none is built


class BuildsConfig(BaseModel):
    """This machine's share for builds in a container runtime (decision 0011): a Yocto build
    takes every core it's given, and a shared machine has other work."""

    model_config = ConfigDict(extra="forbid")
    cpus: float | None = None  # the container's --cpus; bitbake's threads and make jobs
    memory: str | None = None  # the container's --memory (and --memory-swap), e.g. "24g"
    # licenses this machine's owner accepts for its builds (decision 0012): never a plan's to
    # accept. fsl-eula: NXP's binary EULA (i.MX firmware), ACCEPT_FSL_EULA in Yocto.
    accept_licenses: list[Literal["fsl-eula"]] = Field(default_factory=list)


class LabConfig(BaseModel):
    """A lab as an owner boundary (decision 0014): who may use its stations, and labels for all
    of them."""

    model_config = ConfigDict(extra="forbid")
    id: str
    # The coordinator's repos (a ``repos:`` entry's name, else its URL's last part) allowed on
    # its stations; "public": every project.
    projects: list[str] | Literal["public"] = "public"
    labels: dict[str, str] = Field(default_factory=dict)
    # people with lab-admin here (decision 0016, section 4.1): subjects as in RolesConfig
    admins: list[str] = Field(default_factory=list)


def repo_project(repo: RepoConfig) -> str:
    """A configured repo's project name for lab and token rules: never the plan's ``name``,
    which a pull request can change."""
    if repo.name:
        return repo.name
    tail = repo.url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return tail.removesuffix(".git")


class AllowConfig(BaseModel):
    """Who may log in through a provider (decision 0016, section 3.1). At least one is needed."""

    model_config = ConfigDict(extra="forbid")
    users: list[str] = Field(default_factory=list)
    orgs: list[str] = Field(default_factory=list)
    teams: list[str] = Field(default_factory=list)  # org/team
    groups: list[str] = Field(default_factory=list)  # an OIDC provider's groups claim
    domains: list[str] = Field(default_factory=list)  # verified email domains

    def empty(self) -> bool:
        return not (self.users or self.orgs or self.teams or self.groups or self.domains)


class ProviderConfig(BaseModel):
    """A login provider: ``github`` (OAuth 2.0) or ``oidc`` (any OpenID Connect issuer)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    kind: Literal["github", "oidc"]
    client_id: str
    client_secret: str | None = None  # "env:NAME" (recommended)
    issuer: str | None = None  # oidc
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
    admins: list[str] = Field(default_factory=list)  # subjects with every right
    providers: list[ProviderConfig] = Field(default_factory=list)
    session: SessionConfig = Field(default_factory=SessionConfig)
    fresh: str = "1h"  # sensitive actions need a login at least this recent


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


class AuditConfig(BaseModel):
    """The audit log (decision 0016, section 6)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    keep_days: int = Field(default=400, ge=0)  # 0: keep everything
    rate_limit: int = Field(default=20, ge=1)  # best-effort events per actor and kind, per minute


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = "1"
    inventory: str | None = None
    repos: list[RepoConfig] = Field(default_factory=list)
    workers: WorkerConfig = Field(default_factory=WorkerConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    adapters: AdaptersConfig = Field(default_factory=AdaptersConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    notify: list[NotifyConfig] = Field(default_factory=list)
    trust: TrustConfig = Field(default_factory=TrustConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    build_cache_size: int = 20
    builds: BuildsConfig = Field(default_factory=BuildsConfig)
    environments: EnvironmentsConfig = Field(default_factory=EnvironmentsConfig)
    labs: list[LabConfig] = Field(default_factory=list)
    auth: AuthConfig | None = None
    secrets: list[SecretConfig] = Field(default_factory=list)
    audit: AuditConfig = Field(default_factory=AuditConfig)

    @model_validator(mode="after")
    def _m4_checks(self) -> Config:
        """Decision 0016's config checks, one per stream: roles, login, secrets."""
        from jigworks import secrets
        from jigworks.auth import oidc, roles

        errors = self._unique_names()  # first: the checks below rely on unique names
        if errors:
            raise ValueError("; ".join(errors))
        errors = [*roles.validate_config(self), *oidc.validate_config(self)]
        errors += secrets.validate_config(self)
        if errors:
            raise ValueError("; ".join(errors))
        return self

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

    def lab(self, lab_id: str) -> LabConfig:
        """A lab's config; a lab with no entry is public, with no labels."""
        for lab in self.labs:
            if lab.id == lab_id:
                return lab
        return LabConfig(id=lab_id)

    def project_of(self, repo_url: str | None) -> str | None:
        """The project a run of this repo is, for lab rules; None for a local directory (the
        daemon's own user: every lab)."""
        if repo_url is None:
            return None
        for rc in self.repos:
            if rc.url == repo_url:
                return repo_project(rc)
        return repo_project(RepoConfig(url=repo_url))

    def lab_allows(self, lab_id: str, project: str | None) -> bool:
        allowed = self.lab(lab_id).projects
        return project is None or allowed == "public" or project in allowed


def default_home() -> Path:
    env = os.environ.get("JIGWORKS_HOME")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "jigworks"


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
        return self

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
    def index_location(self) -> Path | str:
        """Where the index lives: ``$JIGWORKS_INDEX_URL`` (a SQLAlchemy URL, e.g. PostgreSQL)
        if set, else ``index.db`` in the home."""
        return os.environ.get("JIGWORKS_INDEX_URL") or self.index_db

    def has_index(self) -> bool:
        return "JIGWORKS_INDEX_URL" in os.environ or self.index_db.exists()

    @property
    def locks(self) -> Path:
        """Per-station lock files. Host-wide, not per home: two Jigworks homes on one bench host
        must never drive the same board. ``$JIGWORKS_LOCK_DIR`` overrides (tests use it)."""
        env = os.environ.get("JIGWORKS_LOCK_DIR")
        return Path(env) if env else Path("/tmp") / f"jigworks-locks-{os.getuid()}"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def toolchains(self) -> Path:
        """Toolchains Jigworks finds first (``zephyr-sdk-<version>``; decision 0010)."""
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
            Path("/tmp")
            / f"jigworks-{hashlib.sha256(str(self.root).encode()).hexdigest()[:12]}.sock"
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
