"""Plan v1 models: the public contract in ``hillab.yaml``.

The models accept the whole v1 field reference so plans stay forward compatible; fields that this
version of HIL Lab can't execute yet are reported by ``hillab check`` (see ``check.py``), not
rejected by the schema.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from hillab.util.quantity import parse_quantity
from hillab.util.timefmt import parse_duration

SCHEMA_VERSION = "1"

Ident = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", max_length=64)]


def _check_duration(v: str | int) -> str | int:
    parse_duration(v)
    return v


def _check_quantity(v: str | int | float) -> str | int | float:
    parse_quantity(v)
    return v


Duration = Annotated[str | int, AfterValidator(_check_duration)]
QuantityValue = Annotated[str | int | float, AfterValidator(_check_quantity)]

# An installed provider's name (decision 0031): the built-ins (lab, qemu, native_sim, bsim) or a
# plug-in's; `hillab check` and the compiler report one that isn't installed.
Provider = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
# A registered runner's name (decision 0025): the built-ins (hillab, twister, pytest, command,
# ptest, oeqa) or a plug-in's; `hillab check` reports one that isn't installed.
Runner = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]
# Runners whose test code drives the attempt's nodes from the host (decision 0025: pytest as the
# test kit): what a simulator needs, where it runs and its runtime apply to them alike.
NODE_RUNNERS = frozenset({"hillab", "pytest"})
VariantKind = Literal["host", "emulated", "hardware"]

BUILTIN_EVENTS = ("push", "pr", "tag", "manual", "submit")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=False)


class ContainerRuntime(StrictModel):
    """A container runtime (decision 0008): the job's processes run in this image, pinned by
    digest, through Docker or Podman (the first on PATH when ``engine`` isn't set)."""

    image: str
    # An engine in hillab.station.container.KINDS (checked below); the examples are for editors
    engine: str | None = Field(default=None, examples=["docker", "podman"])

    @field_validator("engine")
    @classmethod
    def _engine(cls, v: str | None) -> str | None:
        # imported here: the container module imports this one
        from hillab.station.container import KINDS

        if v is not None and v not in KINDS:
            raise ValueError(f"unknown container engine {v!r} (known: {', '.join(KINDS)})")
        return v

    @property
    def digest(self) -> str | None:
        """``sha256:...``: a registry digest (``name@sha256:...``), or a local image's id
        (``sha256:...``, an image built here and never pushed), both content-addressed."""
        if self.image.startswith("sha256:"):
            return self.image
        return self.image.partition("@")[2] or None


# The kas image Yocto builds run in by default (decision 0011): kas 5.5, by digest.
KAS_IMAGE = (
    "ghcr.io/siemens/kas/kas:5.5"
    "@sha256:4b210b0be3c887875973c4f4c35470b4ecf3edd2346c9de1bdd33feae5b86e94"
)

# Where a job's processes run: on the host (the default) or in a container.
RuntimeSpec = Literal["host"] | ContainerRuntime


class ZephyrEnv(StrictModel):
    """Which Zephyr a build uses (decision 0010): the project's own west manifest, or a ref of
    Zephyr's repo (a tag, branch or commit), optionally narrowed to some of its projects."""

    manifest: str | None = None
    version: str | None = None
    projects: list[str] | None = None

    @model_validator(mode="after")
    def _one_source(self) -> ZephyrEnv:
        if (self.manifest is None) == (self.version is None):
            raise ValueError("zephyr: give either manifest (a path) or version (a ref)")
        if self.projects is not None and self.version is None:
            raise ValueError("zephyr.projects narrows a version; a manifest lists its own")
        return self

    def describe(self) -> str:
        if self.manifest is not None:
            return f"manifest {self.manifest}"
        extra = f" ({len(self.projects)} projects)" if self.projects else ""
        return f"{self.version}{extra}"


# ``zephyr: v4.5.0`` is short for ``zephyr: { version: v4.5.0 }``.
ZephyrSpec = str | ZephyrEnv


def zephyr_env(spec: ZephyrSpec | None) -> ZephyrEnv | None:
    if spec is None or isinstance(spec, ZephyrEnv):
        return spec
    return ZephyrEnv(version=spec)


class Defaults(StrictModel):
    toolchain: str | None = None
    manifest: str | None = None  # short for zephyr: { manifest: ... }
    zephyr: ZephyrSpec | None = None
    esp_idf: str | None = Field(default=None, alias="esp-idf")
    timeout: Duration = "10m"
    env: dict[str, str] = Field(default_factory=dict)
    runtime: RuntimeSpec = "host"

    @model_validator(mode="after")
    def _manifest_alias(self) -> Defaults:
        if self.manifest is not None:
            if self.zephyr is not None:
                raise ValueError("set defaults.zephyr or defaults.manifest, not both")
            self.zephyr = ZephyrEnv(manifest=self.manifest)
        return self


# A build system's name (decision 0032): checked against the installed ones by ``hillab check``
# and at compile, not here, so a plan that names a plug-in's system still loads without it.
BuildSystemName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]


class Build(StrictModel):
    id: Ident
    system: BuildSystemName = "zephyr"
    # the build system's own settings (decisions 0030, 0032), validated by its Settings model
    with_: dict[str, Any] = Field(
        default_factory=dict,
        alias="with",
        description="Settings for the build system, checked against its Settings model",
    )
    source: str = "."
    targets: list[str] = Field(default_factory=list)
    extra_args: list[str] = Field(default_factory=list)
    snippets: list[str] = Field(default_factory=list)
    # globs in the build dir; unset: the system's own (zephyr: zephyr.elf, .hex and .bin)
    artifacts: list[str] | None = None
    command: str | list[str] | None = None
    # the coordinator's secrets this build needs (decision 0016): trusted runs only, by binding
    secrets: list[str] = Field(default_factory=list)
    # yocto (decision 0011): the kas file (``a.yml:b.yml`` to combine), the machine (short for
    # ``targets: [machine]``; unset: the kas file's) and the image recipe (unset: the kas file's)
    kas: str | None = None
    machine: str | None = None
    image: str | None = None
    timeout: Duration | None = None  # default: defaults.timeout (yocto: 6h)
    runtime: RuntimeSpec | None = None  # default: defaults.runtime (yocto: the kas image)
    # the framework it builds against (decision 0010); default: defaults.zephyr / esp-idf
    zephyr: ZephyrSpec | None = None
    esp_idf: str | None = Field(default=None, alias="esp-idf")

    @model_validator(mode="after")
    def _targets_required(self) -> Build:
        if self.system == "yocto":
            if self.kas is None and self.command is None:
                raise ValueError("a yocto build needs a kas file (kas: kas/image.yml)")
            if not self.targets:
                if self.machine is None:
                    raise ValueError("a yocto build needs targets (machines) or a machine")
                self.targets = [self.machine]
            elif self.machine is not None and self.targets != [self.machine]:
                raise ValueError("set a yocto build's targets or its machine, not both")
        elif not self.targets:
            raise ValueError(f"a {self.system} build needs at least one target")
        return self


# A selector constraint: exact value, set of values, revision comparison (">=B"), or presence.
SelectorValue = str | int | bool | list[str | int]
# a test's params (decision 0025): plain values a test reads as t.params / the params fixture
ParamValue = str | int | float | bool | list[str | int | float | bool]
Params = dict[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")], ParamValue]


class NodeRequirement(StrictModel):
    """One entry of a multi-node ``requires`` list."""

    model_config = ConfigDict(extra="allow", strict=True)
    role: Ident


def _check_percent(v: str | int | float) -> str | int | float:
    text = str(v).strip()
    num = text[:-1] if text.endswith("%") else text
    try:
        f = float(num)
    except ValueError:
        raise ValueError(f"{v!r} is not a percentage (e.g. '2%')") from None
    if not 0 <= f <= 100:
        raise ValueError(f"{v!r} is not between 0% and 100%")
    return v


Percent = Annotated[str | int | float, AfterValidator(_check_percent)]

MediumKind = Literal["ble", "ethernet", "ip"]


class Impairment(StrictModel):
    """Network conditions on one link (``a-b`` between two roles) or every link (``*``)."""

    link: str = "*"
    delay: Duration | None = None
    jitter: Duration | None = None
    loss: Percent | None = None
    duplicate: Percent | None = None
    reorder: Percent | None = None
    rate: str | None = None  # e.g. 1mbit


class Medium(StrictModel):
    kind: MediumKind
    services: list[str] = Field(default_factory=list)
    impairments: list[Impairment] = Field(default_factory=list)


class TopologyNode(StrictModel):
    role: Ident
    build: Ident | None = None
    # Reserved for mixed topologies (Phase 3): `hillab check` rejects it until then.
    provider: Provider | None = None


class Topology(StrictModel):
    """The nodes a test needs, by role, and the medium connecting them."""

    nodes: list[TopologyNode] = Field(min_length=1)
    medium: Medium | None = None
    same_host: bool = Field(
        default=False,
        description="On the lab, lease every node's station from one bench host, so that their "
        "times share a clock",
    )

    @model_validator(mode="after")
    def _unique_roles(self) -> Topology:
        seen: set[str] = set()
        for n in self.nodes:
            if n.role in seen:
                raise ValueError(f"duplicate role {n.role!r}")
            seen.add(n.role)
        return self

    @property
    def roles(self) -> list[str]:
        return [n.role for n in self.nodes]

    def node(self, role: str) -> TopologyNode:
        return next(n for n in self.nodes if n.role == role)

    def link_roles(self, link: str) -> tuple[str, str] | None:
        """``a-b`` as two roles of this topology (roles may contain '-'), or None."""
        roles = set(self.roles)
        for i, ch in enumerate(link):
            if ch == "-" and link[:i] in roles and link[i + 1 :] in roles:
                return link[:i], link[i + 1 :]
        return None


IMPLICIT_TOPOLOGY = "dut"


class Variant(StrictModel):
    provider: Provider
    # the provider's own settings (decision 0031), validated by its Settings model
    with_: dict[str, Any] = Field(
        default_factory=dict,
        alias="with",
        description="Settings for the provider, checked against its Settings model",
    )
    target: str | None = None
    requires: dict[str, SelectorValue] | list[dict[str, SelectorValue]] | None = None
    seed: int | None = None
    # bsim's simulated time; the same as `with: { sim_length: ... }`, kept for older plans
    sim_length: Duration | None = None
    # Overrides the topology medium's impairments (e.g. a lossy nightly variant).
    impairments: list[Impairment] | None = None
    runtime: RuntimeSpec | None = None  # default: defaults.runtime
    params: Params = Field(default_factory=dict)  # over the test's, key by key

    @property
    def kind(self) -> VariantKind:
        """Its provider's kind; a ValueError when the provider isn't installed."""
        from hillab.station.providers.registry import kind_of

        return kind_of(self.provider)


class Limit(StrictModel):
    min: QuantityValue | None = None
    max: QuantityValue | None = None
    marginal_min: QuantityValue | None = None
    marginal_max: QuantityValue | None = None
    equals: str | int | float | bool | None = None
    regex: str | None = None

    @field_validator("regex")
    @classmethod
    def _regex_compiles(cls, v: str | None) -> str | None:
        if v is not None:
            re.compile(v)
        return v


class FlakyWindow(StrictModel):
    """How far back a test's history counts as evidence of flakiness (decision 0024): the last
    ``runs`` runs of the test, and no older than ``days``; whichever ends the window first."""

    runs: int = Field(default=20, ge=1, le=500)
    days: int = Field(default=14, ge=1, le=365)


MUTE_MAX_DAYS = 90


class KnownIssue(StrictModel):
    """A mute (decision 0024, section 3): a failure that matches is still recorded ``failed``,
    with ``muted: <issue>``, and gates count it neither way until ``expires``."""

    test: str = Field(
        description="A test id, a test::case path, or a glob of either (blink*, ptest::net-*)"
    )
    issue: str = Field(description="Where it is tracked: a link or an id")
    owner: str
    expires: date = Field(
        strict=False, description=f"The last day it mutes; at most {MUTE_MAX_DAYS} days ahead"
    )
    match: str | None = Field(None, description="Only failures whose message contains this")
    variant: str | None = None
    target: str | None = None
    station: str | None = None

    @field_validator("expires")
    @classmethod
    def _not_too_far(cls, v: date) -> date:
        if v > datetime.now(UTC).date() + timedelta(days=MUTE_MAX_DAYS):
            raise ValueError(
                f"expires {v} is more than {MUTE_MAX_DAYS} days ahead: a mute is for a known "
                "issue being fixed, so set a nearer date and renew it if need be"
            )
        return v

    def expired(self, today: date | None = None) -> bool:
        return (today or datetime.now(UTC).date()) > self.expires


class Test(StrictModel):
    id: Ident
    build: Ident | None = None
    runner: Runner = "hillab"
    # the runner's own settings (decision 0030), validated by its Settings model
    with_: dict[str, Any] = Field(
        default_factory=dict,
        alias="with",
        description="Settings for the runner, checked against its Settings model",
    )
    entry: str | None = None
    args: list[str] = Field(default_factory=list)
    packages: list[str] = Field(default_factory=list)
    # the coordinator's secrets this test needs (decision 0016): trusted runs only, by binding
    secrets: list[str] = Field(default_factory=list)
    topology: str | None = None
    variants: dict[Ident, Variant]
    needs: list[Ident] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    timeout: Duration | None = None
    retries: int = Field(default=0, ge=0, le=10)
    flaky: FlakyWindow | None = None  # the plan's window when unset
    owner: str | None = None
    severity: Literal["blocker", "critical", "normal", "minor", "trivial"] | None = None
    limits: dict[str, Limit] = Field(default_factory=dict)
    params: Params = Field(default_factory=dict)  # each variant's params override these
    share_lease: bool = False

    @model_validator(mode="after")
    def _shape(self) -> Test:
        if not self.variants:
            raise ValueError("a test needs at least one variant")
        if self.runner == "hillab" and not self.entry:
            raise ValueError("runner 'hillab' needs 'entry' (path.py:name)")
        if self.runner == "hillab" and self.entry and ":" not in self.entry:
            raise ValueError("entry must look like 'path/to/file.py:name'")
        if self.runner == "pytest" and not self.entry:
            raise ValueError("runner 'pytest' needs 'entry' (a file, directory or node id)")
        if self.runner == "command" and not self.args:
            raise ValueError("runner 'command' needs 'args' (the command to run)")
        return self


class Gate(StrictModel):
    id: Ident
    measurement: str | None = None
    # With a measurement: the test (or test:variant) whose phase measures it; without, a build's
    test: str | None = None
    tests: list[str] | None = None
    targets: list[str] = Field(default_factory=list)
    rule: str
    baseline: str | None = None

    @model_validator(mode="after")
    def _one_scope(self) -> Gate:
        if (self.measurement is None) == (self.tests is None):
            raise ValueError("a gate needs exactly one of 'measurement' or 'tests'")
        if self.measurement is not None and "." not in self.measurement and self.test is None:
            raise ValueError(
                "'measurement' must be 'phase.name', e.g. build.rom_bytes or idle.idle_current "
                "(a test's measurement may be its name alone, with 'test:')"
            )
        if self.test is not None and self.measurement is None:
            raise ValueError("'test' goes with 'measurement' (a 'tests' gate lists its tests)")
        return self

    @property
    def measurement_ref(self) -> tuple[str | None, str]:
        """``(phase, name)``: split at the last dot, since a pytest phase has dots
        (``test_power.py::test_idle.idle_current``); a name alone matches any phase."""
        assert self.measurement is not None
        phase, _, name = self.measurement.rpartition(".")
        return (phase or None), name


class Event(StrictModel):
    branches: list[str] | None = None
    tags: list[str] | None = None
    cron: str | None = None
    run: list[str] | None = None
    targets: list[str] | None = None


class Plan(StrictModel):
    schema_version: Literal["1"]
    name: Ident
    include: list[str] = Field(default_factory=list)
    defaults: Defaults = Field(default_factory=Defaults)
    builds: list[Build] = Field(default_factory=list)
    topologies: dict[Ident, Topology] = Field(default_factory=dict)
    tests: list[Test] = Field(default_factory=list)
    gates: list[Gate] = Field(default_factory=list)
    events: dict[Ident, Event] = Field(default_factory=dict)
    flaky: FlakyWindow = Field(default_factory=FlakyWindow)
    known_issues: list[KnownIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Plan:
        for kind, items in (("build", self.builds), ("test", self.tests), ("gate", self.gates)):
            seen: set[str] = set()
            for item in items:
                if item.id in seen:
                    raise ValueError(f"duplicate {kind} id {item.id!r}")
                seen.add(item.id)
        return self

    def build_runtime(self, build: Build) -> ContainerRuntime | None:
        """The build's container runtime, or None for the host. A Yocto build runs in the kas
        image unless it names its own runtime (``host``: kas installed here), whatever the
        plan's default (an image for Zephyr builds isn't one for bitbake; decision 0011)."""
        if build.system == "yocto" and build.command is None:
            rt = build.runtime if build.runtime is not None else ContainerRuntime(image=KAS_IMAGE)
        else:
            rt = build.runtime if build.runtime is not None else self.defaults.runtime
        return rt if isinstance(rt, ContainerRuntime) else None

    def build_timeout(self, build: Build) -> str | int:
        if build.timeout is not None:
            return build.timeout
        if build.system == "yocto" and "timeout" not in self.defaults.model_fields_set:
            return "6h"  # a first build takes hours; later ones minutes (decision 0011)
        return self.defaults.timeout

    def variant_runtime(self, variant: Variant) -> ContainerRuntime | None:
        """The variant's container runtime, or None for the host."""
        rt = variant.runtime if variant.runtime is not None else self.defaults.runtime
        return rt if isinstance(rt, ContainerRuntime) else None

    def build_by_id(self, build_id: str) -> Build | None:
        return next((b for b in self.builds if b.id == build_id), None)

    def test_by_id(self, test_id: str) -> Test | None:
        return next((t for t in self.tests if t.id == test_id), None)

    def topology_for(self, test: Test) -> tuple[str, Topology]:
        """The test's topology by name, or the implicit one-node ``dut`` topology with the
        test's ``build``. Raises KeyError for an unknown name (``hillab check`` reports it)."""
        if test.topology:
            return test.topology, self.topologies[test.topology]
        return IMPLICIT_TOPOLOGY, Topology(nodes=[TopologyNode(role="dut", build=test.build)])

    def test_builds(self, test: Test) -> list[str]:
        """The builds a test's nodes run, in role order, without repeats."""
        if not test.topology or test.topology not in self.topologies:
            return [test.build] if test.build else []
        out: list[str] = []
        for n in self.topologies[test.topology].nodes:
            if n.build and n.build not in out:
                out.append(n.build)
        return out

    def event(self, name: str) -> Event:
        """The named event, or an implicit one: ``manual`` with no config runs everything."""
        if name in self.events:
            return self.events[name]
        if name in BUILTIN_EVENTS:
            return Event()
        raise KeyError(name)
