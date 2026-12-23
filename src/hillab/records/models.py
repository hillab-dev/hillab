"""Record formats: test record, build record (same shape), run record, provenance.

Records are the source of truth; the SQLite index is rebuilt from them.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hillab.util.ci import check_ci_url

RECORD_SCHEMA_VERSION = "1"

Status = Literal["passed", "failed", "broken", "skipped"]
PhaseResult = Literal["continue", "stop", "repeat", "skip", "fail", "error"]
Outcome = Literal["pass", "fail", "unset"]
DiagnosisKind = Literal["station", "code", "test", "info"]
# What a station-kind diagnosis is about (decision 0024, section 4): the device, what connects it
# (hub, cable, host, tools), the way to its agent, or shared equipment it depends on (decision
# 0039, named in ``equipment``). Link and equipment faults don't count against the board.
DiagnosisScope = Literal["board", "bench", "link", "equipment", "image"]
BOARD_CODES = frozenset(
    {
        "flash_failed",
        "image_write_failed",
        "bootloader_timeout",
        "recovery_timeout",
        "unexpected_reset",
        "reset_failed",
        "gpio_failed",
        "boot_banner_missing",
        "console_went_silent",
        "hang_confirmed",
        "boot_failure_confirmed",
    }
)
LINK_CODES = frozenset({"agent_unreachable", "agent_stopping"})
# The image doesn't fit the station (an RTT console, and no RTT in the firmware): retried on
# another station, and not counted against this one's board.
IMAGE_CODES = frozenset({"no_rtt_block"})


def scope_of(code: str) -> DiagnosisScope:
    """A station diagnosis's scope from its code; codes not known here are the bench's."""
    if code in LINK_CODES:
        return "link"
    if code in IMAGE_CODES:
        return "image"
    return "board" if code in BOARD_CODES else "bench"


# awaiting_approval: an untrusted run (a fork PR) whose jobs wait for a maintainer (D17)
RunOutcome = Literal[
    "passed", "failed", "incomplete", "awaiting_approval", "running", "queued", "error"
]
Trust = Literal["trusted", "untrusted", "approved"]
GateResult = Literal["passed", "failed", "unknown"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Bound(_Model):
    op: Literal["<=", ">=", "==", "matches", "within_pct"]
    value: Any
    of: float | None = None  # within_pct reference


class MeasurementPoint(_Model):
    """One value of a measurement with dimensions (decision 0025): where, what, and its verdict."""

    at: dict[str, Any]  # dimension -> coordinate, e.g. {"channel": 11, "power": "0dBm"}
    value: Any = None  # as `value` below: SI base for numbers
    outcome: Outcome = "unset"
    is_marginal: bool = False


class MeasurementRecord(_Model):
    name: str
    value: Any = None  # SI base for numbers; strings/bools as-is; None when unset
    unit: str = ""
    display_unit: str = ""
    validators: list[Bound] = Field(default_factory=list)
    marginal: list[Bound] = Field(default_factory=list)
    outcome: Outcome = "unset"
    is_marginal: bool = False
    limit_source: Literal["test", "plan", "none"] = "none"
    dimensions: list[str] = Field(default_factory=list)
    # with dimensions: one point per value, each judged by the limits; value stays None and
    # outcome is the worst point's (fail if any fails)
    points: list[MeasurementPoint] = Field(default_factory=list)
    # monitors: limits apply to every sample; value stays None, the series is an attachment
    samples: int | None = None
    summary: dict[str, float] = Field(default_factory=dict)  # min, max, mean, p99 (SI)
    series: str | None = None  # attachment path of the CSV (t_s, value)


class DiagnosisRecord(_Model):
    code: str
    kind: DiagnosisKind
    message: str = ""
    phase: str | None = None
    scope: DiagnosisScope | None = None  # station-kind only; from the code unless a driver says
    # the shared equipment at fault (decision 0039), ``agent/kind:address``: scope
    # ``equipment``. Inferred from several stations' faults, the code stays the station's own.
    equipment: str | None = None

    @model_validator(mode="after")
    def _scope(self) -> DiagnosisRecord:
        # v1 records have no scope: theirs comes from the code, as a new record's does
        if self.kind == "station" and self.equipment:
            self.scope = "equipment"
        elif self.kind == "station" and self.scope in (None, "equipment"):
            self.scope = scope_of(self.code)
        elif self.kind != "station":
            self.scope = self.equipment = None
        return self


class PhaseRecord(_Model):
    name: str
    kind: Literal["setup", "main", "teardown"] = "main"
    subtest: str | None = None  # "wifi", or "radio/wifi" when nested
    result: PhaseResult = "continue"
    started_at: str | None = None
    duration_ms: int = 0
    message: str | None = None
    measurements: list[MeasurementRecord] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    # attached series -> when its t_s was 0 (UTC): a meter's by the meter host's clock, a monitor's
    # by the clock of the host the test ran on
    series_started_at: dict[str, str] = Field(default_factory=dict)


class CaseRecord(_Model):
    """A leaf (case) or a group in the runner's results tree."""

    name: str
    status: Status | None = None  # set on leaves; groups derive counts
    duration_ms: int = 0
    message: str | None = None
    attachments: list[str] = Field(default_factory=list)
    measurements: list[MeasurementRecord] = Field(default_factory=list)
    children: list[CaseRecord] = Field(default_factory=list)

    @property
    def is_leaf(self) -> bool:
        return not self.children

    def leaves(self, prefix: str = "") -> list[tuple[str, CaseRecord]]:
        path = f"{prefix}/{self.name}" if prefix else self.name
        if self.is_leaf:
            return [(path, self)]
        out: list[tuple[str, CaseRecord]] = []
        for c in self.children:
            out.extend(c.leaves(path))
        return out


class TestRecord(_Model):
    """One test (or build) execution attempt."""

    __test__ = False  # not a pytest class

    # "2" (decision 0024): adds the flaky evidence, retried_pass, muted and diagnosis scopes.
    # v1 records load with those at their defaults.
    schema_version: Literal["1", "2"] = "2"
    kind: Literal["test", "build"] = "test"
    test_id: str  # "<plan>/<test id>" or "<plan>/build:<build id>"
    job_id: str
    attempt: int = 1
    run_id: str
    variant: str | None = None
    provider: str | None = None
    runner: str | None = None
    seed: int | None = None
    # the test's params with its variant's over them (decision 0025): what the test was told
    params: dict[str, Any] = Field(default_factory=dict)
    dut_id: str | None = None
    station_id: str | None = None
    target: str | None = None
    artifact: str | None = None
    status: Status
    marginal: bool = False
    # passed and failed on the same commit within the plan's window, this attempt included
    # (decision 0024, section 2); the evidence names the other side: run ids, or "attempt N"
    flaky: bool = False
    flaky_evidence: list[str] = Field(default_factory=list)
    flaky_cases: list[str] = Field(default_factory=list)  # case paths flaky on the same terms
    retried_pass: bool = False  # passed only on a retry of this job
    muted: str | None = None  # a failure a plan known_issues: entry mutes: its issue
    started_at: str
    duration_ms: int = 0
    message: str | None = None
    phases: list[PhaseRecord] = Field(default_factory=list)
    cases: list[CaseRecord] = Field(default_factory=list)
    diagnoses: list[DiagnosisRecord] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    labels: dict[str, str] = Field(default_factory=dict)
    environment: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)  # build records: relpath -> sha256:

    def measurement(self, phase: str | None, name: str) -> MeasurementRecord | None:
        """The measurement ``name`` of ``phase`` (None: the first phase that has one)."""
        for p in self.phases:
            if phase is None or p.name == phase:
                for m in p.measurements:
                    if m.name == name:
                        return m
        return None


class EnvironmentRecord(_Model):
    """What a run's builds of one framework resolved to (decision 0010): its key (a hash of the
    lock), where it was found, what the plan asked for, and the lock itself."""

    kind: str  # the build system's environment kind: zephyr, esp-idf, or a plug-in's
    key: str
    source: Literal["ambient", "adopted", "built"] = "ambient"
    path: str | None = None
    wanted: str | None = None  # the plan's zephyr: / esp-idf:, None when it names nothing
    lock: dict[str, Any] = Field(default_factory=dict)


class Provenance(_Model):
    commit: str | None = None
    ref: str | None = None
    dirty: bool = False
    west_lock: str | None = None
    toolchain: str | None = None
    tools: dict[str, str] = Field(default_factory=dict)
    build_flags: dict[str, list[str]] = Field(default_factory=dict)
    builder: str | None = None
    python: str | None = None
    environments: dict[str, EnvironmentRecord] = Field(default_factory=dict)  # key -> env


class GateRecord(_Model):
    id: str
    result: GateResult
    kind: Literal["tests", "measurement"] | None = None  # None in records before 0.2
    baseline_run: str | None = None  # measurement gates: the run compared against
    details: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    muted: list[str] = Field(default_factory=list)  # "<test> (<issue>)": counted neither way


class JobSummary(_Model):
    job_id: str
    key: str
    kind: Literal["build", "test"]
    test_id: str | None = None
    build_id: str | None = None
    variant: str | None = None
    variant_kind: str | None = None
    target: str | None = None
    station_id: str | None = None
    artifact: str | None = None
    status: Status | Literal["queued", "running"] = "queued"
    flaky: bool = False
    flaky_evidence: list[str] = Field(default_factory=list)
    flaky_cases: list[str] = Field(default_factory=list)
    retried_pass: bool = False
    muted: str | None = None
    marginal: bool = False
    attempts: int = 0
    reason: str | None = None
    diagnoses: list[str] = Field(default_factory=list)
    novelty: str | None = None  # failures: new | persistent | new (no baseline)
    # Linux stations (criterion 7): the job's image written to the board, over its attempts
    # (0 when the lease was reused), and the known-good image written back after it
    image_writes: int | None = None
    known_good_writes: int | None = None


class ImportRecord(_Model):
    """Where an imported run's results came from (``hillab import junit``): no station ran
    them and no lab diagnosed them."""

    format: Literal["junit"] = "junit"
    key: str | None = None  # the --run-key the CI jobs importing into the run share
    files: list[str] = Field(default_factory=list)  # the files' names, in the order they came
    last_at: str | None = None  # when the last one came: an open run closes when idle


class RunRecord(_Model):
    schema_version: Literal["1", "2"] = "2"  # decision 0024: v1 runs load as they are
    run_id: str
    project: str
    repo: str | None = None
    commit: str | None = None
    ref: str | None = None
    event: str
    trigger: Literal[
        "manual", "poller", "hook", "api", "schedule", "approval", "repro", "submit", "import"
    ] = "manual"
    # trusted: the repo's own branches, or a PR by someone with write access; untrusted: a PR
    # from a fork; approved: an untrusted commit a maintainer approved (hillab approve).
    trust: Trust = "trusted"
    pr: int | None = None
    author: str | None = None  # the PR's author, for PR runs
    approval: dict[str, str] | None = None  # {by, at} for approved runs
    # the CI job that started it (hillab submit): a link back to it, checked when it came in
    ci_url: str | None = None
    # Only some of the event's jobs ran (filters, repro): such a run says nothing about the
    # commit as a whole, so it publishes no statuses, PR comment or chat message.
    partial: bool = False
    requested_by: str | None = None  # the API token's name for runs started over TCP
    priority: str = "interactive"
    plan_hash: str = ""
    # ran from a working tree with changes to the commit: its code isn't the commit's, so its
    # results are no evidence of flakiness on that commit (decision 0024)
    dirty: bool = False
    outcome: RunOutcome = "queued"
    started_at: str | None = None
    finished_at: str | None = None
    baseline_run: str | None = None
    jobs: list[JobSummary] = Field(default_factory=list)
    gates: list[GateRecord] = Field(default_factory=list)
    override: dict[str, str] | None = None
    message: str | None = None
    imported: ImportRecord | None = None  # trigger import: the files, the key

    @field_validator("ci_url")
    @classmethod
    def _ci_url(cls, v: str | None) -> str | None:
        return None if v is None else check_ci_url(v)
