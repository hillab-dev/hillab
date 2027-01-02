"""The daemon API's request and response models (its OpenAPI document is generated from them)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hillab.sched.engine import Priority

# ------------------------------------------------------------------ models
# A commit is hex; a ref is what git names one. Neither may look like an option to git. Shared by
# POST /runs and POST /submit.
COMMIT = r"^[0-9a-fA-F]{7,64}$"
REF = r"^[A-Za-z0-9_][A-Za-z0-9_./+@-]{0,254}$"


class FiltersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tests: list[str] | None = None
    variants: list[str] | None = None
    kinds: list[str] | None = None
    targets: list[str] | None = None
    builds_only: bool = False


class AgentAdopt(BaseModel):
    """`hil agent adopt`: the token the agent registers with."""

    token: str = Field(description="The token's name or id, as `hil token list` shows it")


class AgentRegistration(BaseModel):
    """What `hil agent` sends to register (and to heartbeat)."""

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
    # where the coordinator reaches the agent's API; "tunnel" for an agent that dials out
    # (decision D39): its URL is then its tunnel's port on the coordinator
    url: str = Field(pattern=r"^(https?://|tunnel$)")
    key: str = Field(min_length=16)
    # It accepts secrets for trusted attempts (decision 0016): not if it sandboxes trusted runs,
    # takes only untrusted ones or was started with --no-secrets.
    secrets: bool = False
    protocol: int = 1
    version: str = ""
    stations: list[dict[str, Any]] = []
    # its stations' named consoles, by station and role (decision 0045); older agents send none
    consoles: dict[str, dict[str, Any]] = {}
    leases: dict[str, str] = {}
    busy: list[str] = []
    profile: dict[str, Any] = {}  # its host (decision 0009); older agents send none
    # shared equipment its stations depend on (decision 0039); older agents send none
    equipment: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)
    builds: list[str] = []  # a worker's systems (decision 0011)
    holds: list[str] = []  # and the Yocto work dirs it has
    runs: list[str] = []  # a worker's other jobs: tests, sims (decision 0015)
    sandbox: str | None = None  # its sandbox's engine: it takes untrusted work
    untrusted_only: bool = False  # and nothing else


class SubmitRequest(BaseModel):
    """Start a run: a configured repo at a ref or commit (or, over the Unix socket only, a
    local plan directory)."""

    model_config = ConfigDict(extra="forbid")
    repo: str | None = Field(None, description="Repo URL; over TCP one of the daemon's repos")
    ref: str | None = Field(None, pattern=REF)
    commit: str | None = Field(None, pattern=COMMIT)
    event: str = Field("manual", description="Over TCP always manual (another is refused)")
    filters: FiltersIn = Field(default_factory=FiltersIn)
    station: str | None = None
    priority: Priority = "interactive"
    trigger: Literal["manual", "api", "hook"] | None = Field(
        None, description="hook: a git post-receive hook (hil enqueue); over TCP always api"
    )
    requested_by: str | None = Field(None, description="Set from the token over TCP")
    project: str | None = None
    plan_root: str | None = Field(None, description="Local plan directory (Unix socket only)")
    inventory: str | None = Field(None, description="Local inventory path (Unix socket only)")


class SubmitResponse(BaseModel):
    run_id: str


class RunEvents(BaseModel):
    events: list[dict[str, Any]]
    next: int
    done: bool


class StationOut(BaseModel):
    id: str
    state: str
    health: float | None = None
    owner: str | None = None
    labels: dict[str, Any] = Field(default_factory=dict)


class EquipmentOut(BaseModel):
    id: str  # <agent>/<kind>:<address>
    kind: str
    address: str
    agent: str
    name: str | None = None
    label: str | None = None
    behind: str | None = None
    stations: list[str] = Field(default_factory=list)
    declared: str = "driver"
    # the inventory's own check of it: usb, ping, tcp or command (never what it runs), and
    # whether it passed when it last ran
    check: str | None = None
    check_ok: bool | None = None
    state: str = "ready"  # ready, suspect, quarantined or drained (decision 0039)
    detail: str = ""
    since: str = ""


class ByRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    by: str | None = None  # Unix socket only; over TCP it's the token's name


class RequalifyRequest(ByRequest):
    cycles: int | None = Field(
        None, ge=1, le=20, description="Canary cycles; the config's default if unset"
    )
    drained_for: str | None = Field(
        None,
        max_length=500,
        description="End only the drains asked for with this reason. If there are others, the "
        "station stays drained and no canary runs",
    )


class DrainRequest(ByRequest):
    reason: str = Field("", max_length=500)


class LeaseRequest(ByRequest):
    selector: str = Field(description="A station id, or labels: board=nrf52840dk[,k=v]")
    seconds: float = Field(1800, gt=0, le=24 * 3600, description="How long; at most a day")
    via_proxy: bool = Field(
        False,
        description="The holder drives the station only through the station proxy, with the "
        "lease's token (from any machine): the canary runs at the end only if it flashed or "
        "forwarded a port, and "
        "the lease ends after leases.idle without use (decision 0022)",
    )


class ReproRequest(ByRequest):
    station: str | None = None
    any_station: bool = False


class ArtifactFile(BaseModel):
    name: str
    sha256: str
    size: int


class JobArtifact(BaseModel):
    artifact: str
    commit: str | None
    trust: str = Field(description="trusted, or approved (an approved commit from a fork)")
    files: list[ArtifactFile]
    locks: list[str] = Field(
        description="Settings of the build that would lock the board or burn its fuses"
    )


class ApproveRequest(BaseModel):
    commit: str = Field(min_length=7, max_length=40, description="SHA (or a 7+ digit prefix)")
    repo: str | None = Field(
        None, description="The repo the commit waits in; needed if it waits in more than one"
    )
    by: str | None = None  # Unix socket only; over TCP it's the token's name


class OverrideRequest(BaseModel):
    """Publish a lab-blocked run as success. Refused unless every non-passing job has only
    station diagnoses."""

    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1)
    by: str | None = Field(None, description="Who decided; set from the token over TCP")


class Ok(BaseModel):
    ok: bool = True
