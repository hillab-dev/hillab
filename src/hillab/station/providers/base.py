"""Simulation providers: what a variant's ``provider`` names (decision 0031).

A provider opens an attempt's nodes. It is a class registered under the ``hillab.providers``
entry point group, as runners are under ``hillab.runners``::

    [project.entry-points."hillab.providers"]
    renode = "acme_hillab.renode:Renode"

    class Renode:
        name = "renode"
        kind = "emulated"          # host, emulated or hardware: the record's variant kind

        def requires(self, target):  # -> list[placement.Requirement]
            return []

        def open(self, ctx):  # -> Opened
            ...

The four built-in providers (``lab``, ``qemu``, ``native_sim``, ``bsim``) register the same
way (``providers/builtin.py``).

``open`` gets an ``Opening``: the attempt's spec, its attachments directory, the provider's
checked settings, and ``container()``, which starts the attempt's container when the job has a
container runtime. It returns ``Opened``: the ``StationHandle`` a runner drives, and ``stop``,
called once after the handle is closed, which stops what the provider started and returns what
is still running (a non-empty list is ``sim_cleanup_failed``). If ``open`` raises, a container
it started through ``ctx.container()`` is removed for it; a ``DriverError`` makes the attempt
``broken`` with the error's code.

Optional attributes, read with a default when a provider leaves them out:

* ``api``: the provider API version it was written against (decision 0029); 1 when it
  doesn't say.
* ``Settings``: a pydantic model for the variant's ``with:`` (decision 0030). Without one, a
  ``with:`` on the variant is an error.
* ``realizes(target) -> bool``: whether it can run a build for ``target``. A variant without
  its own ``target`` runs on the build targets this accepts. A provider without it runs any;
  a ``lab`` variant leaves out the targets a provider that has it accepts.
* ``claims(target) -> bool``: which of those targets are the simulator's alone, when a board
  can run some of them too; a ``lab`` variant then leaves out only these.
* ``multi_node`` (False): it opens a topology of several nodes.
* ``media`` (empty): the topology media it simulates (``ip``, ``ethernet``, ``ble``).
* ``seeded`` (False): an attempt without a seed gets a fresh one, recorded for a rerun.
* ``runs_in_runtime`` (False): it runs the binary its build made, in the container runtime
  the build ran in, so ``hillab check`` requires the two to match and the attempt may start a
  container.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from hillab.station.drivers.base import DriverError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from hillab.placement import Requirement
    from hillab.runners.spec import AttemptSpec
    from hillab.station.container import ContainerEngine
    from hillab.station.handle import StationHandle

Kind = Literal["host", "emulated", "hardware"]

# What a simulated network needs in a runtime's image: ip and tc, and the tools tests run on
# it (t.network.run)
NETWORK_PACKAGES = ("iproute2", "iputils-ping", "netcat-openbsd")


@dataclass
class Opened:
    """An attempt's nodes, opened: the handle a runner drives, and how to stop what is behind
    it. ``stop`` returns what outlived it (empty when teardown worked)."""

    handle: StationHandle
    stop: Callable[[], list[str]] | None = None


@dataclass
class Opening:
    """What a provider's ``open`` gets."""

    spec: AttemptSpec
    attachments: Path
    settings: BaseModel | None = None
    _containers: list[tuple[ContainerEngine, str]] = field(default_factory=list)

    @property
    def roles(self) -> list[str]:
        """The topology's roles, in plan order (``dut`` for a test without a topology)."""
        return list(self.spec.nodes) or ["dut"]

    def workdir(self, name: str) -> Path:
        """A directory for the provider's files, under the attempt's work directory (not made)."""
        return Path(self.spec.work_dir or self.spec.attempt_dir) / name

    def container(self, extra_mounts: Iterable[Path] = ()) -> tuple[ContainerEngine, str] | None:
        """The attempt's container, started, when the job has a container runtime (decision
        0008); None to run on the host. Its nodes' images, the work and attempt directories and
        ``extra_mounts`` are mounted at their own paths. The provider removes it in ``stop``;
        if ``open`` raises, it is removed for it."""
        if not self.spec.runtime_image:
            return None
        started = start_container(self.spec, extra_mounts)
        self._containers.append(started)
        return started

    def discard(self) -> None:
        """Remove the containers ``container()`` started (``open`` raised)."""
        while self._containers:
            engine, name = self._containers.pop()
            engine.remove(name)


class Provider(Protocol):
    name: str
    kind: Kind

    def requires(self, target: str | None) -> list[Requirement]: ...

    def open(self, ctx: Opening) -> Opened: ...


def start_container(spec: AttemptSpec, extra_mounts: Iterable[Path] = ()) -> tuple[Any, str]:
    """The attempt's container (decision 0008): the paths its nodes touch (their images, the
    work and attempt directories) mounted where they are, labelled with this process, and
    written to the attempt's ledger before anything runs in it."""
    from hillab.plan.models import ContainerRuntime
    from hillab.station import children
    from hillab.station.container import ContainerEngine, RuntimeUnavailable, owner_labels

    assert spec.runtime_image is not None
    try:
        engine = ContainerEngine(
            ContainerRuntime(image=spec.runtime_image, engine=spec.runtime_engine)  # type: ignore[arg-type]
        )
    except RuntimeUnavailable as e:
        raise DriverError(str(e), code="sim_setup_failed") from e
    name = f"hl-{spec.job_id}-{spec.attempt}".lower()
    mounts = {Path(spec.attempt_dir), Path(spec.work_dir or spec.attempt_dir)}
    for node in spec.nodes.values():
        mounts |= {Path(f).parent for f in node.files.values()}
    mounts |= {Path(f).parent for f in spec.artifact_files.values()}
    mounts |= set(extra_mounts)
    for m in mounts:
        m.mkdir(parents=True, exist_ok=True)
    network = (spec.medium or {}).get("kind") in ("ip", "ethernet")
    try:
        if network:  # the container is the simulated network (and the test's end of it)
            engine.derive(packages=NETWORK_PACKAGES)
    except RuntimeUnavailable as e:
        raise DriverError(str(e), code="sim_setup_failed") from e
    children.register_container(name, engine.cli)  # before it exists: a kill now still sweeps
    try:
        engine.start(
            name,
            mounts=mounts,
            labels={**owner_labels(), "attempt": f"{spec.job_id}-{spec.attempt}"},
            caps=["NET_ADMIN"] if network else [],
            devices=["/dev/net/tun"] if network else [],
        )
    except RuntimeUnavailable as e:
        raise DriverError(str(e), code="sim_setup_failed") from e
    return engine, name
