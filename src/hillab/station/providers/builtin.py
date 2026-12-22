"""The built-in providers, registered under ``hillab.providers`` in ``pyproject.toml`` like a
plug-in's (decision 0031). Each wraps its module's ``open_*``; the modules load only when an
attempt opens its nodes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, ConfigDict

from hillab.plan.models import Duration
from hillab.station.drivers.base import DriverError
from hillab.station.providers.base import Kind, Opened, Opening

if TYPE_CHECKING:
    from hillab.placement import Requirement
    from hillab.runners.spec import AttemptSpec


class LabProvider:
    """A leased station's devices (one station, or one per role for a topology)."""

    name = "lab"
    kind: Kind = "hardware"
    multi_node = True  # one station per role, leased together
    media: ClassVar[frozenset[str]] = frozenset({"ble"})  # the air between the boards

    def requires(self, target: str | None) -> list[Requirement]:
        return []  # the station's host, through its drivers

    def open(self, ctx: Opening) -> Opened:
        from hillab.station.handle import open_station, open_stations

        spec = ctx.spec
        if spec.stations:
            inv = stations(spec)
            picked = {}
            for role, (sid, dev_role) in spec.stations.items():
                st = inv.get(sid)
                picked[role] = (st, next(d for d in st.devices if d.role == dev_role))
            return Opened(open_stations(picked, attachments=ctx.attachments))
        if not spec.station_id:
            raise DriverError("no station leased for a lab job", code="bad_config")
        station = stations(spec).get(spec.station_id)
        return Opened(open_station(station, attachments=ctx.attachments))


def stations(spec: AttemptSpec) -> Any:
    """The attempt's stations: through the daemon's station proxy with the attempt's token
    (decision 0015), or from the inventory files (``hillab run`` without a daemon)."""
    from hillab.station.inventory import AgentRef, Inventory, Station

    if spec.station_proxy is None:
        return Inventory.load_many([Path(p) for p in spec.inventory])
    inv = Inventory()
    for sid, d in spec.station_defs.items():
        st = Station.model_validate(d["station"])
        st._lab_labels = dict(d.get("lab_labels") or {})
        st._agent = AgentRef(
            name=d.get("agent") or sid,
            url=f"{spec.station_proxy}/attempts/{spec.job_id}-{spec.attempt}/stations/"
            + sid.replace("/", "~"),
            key="env:HILLAB_ATTEMPT_TOKEN",
        )
        inv.stations.append(st)
    return inv


class QemuProvider:
    """One node in QEMU, booted with the command its build captured."""

    name = "qemu"
    kind: Kind = "emulated"

    def requires(self, target: str | None) -> list[Requirement]:
        from hillab.station.providers.qemu import requirements

        return requirements(target)

    def realizes(self, target: str) -> bool:
        from hillab.station.providers.esp_qemu import CHIPS

        return target.startswith("qemu") or target in CHIPS

    def claims(self, target: str) -> bool:
        return target.startswith("qemu")  # an ESP32 build runs on a board as well

    def open(self, ctx: Opening) -> Opened:
        from hillab.station.providers.qemu import open_qemu

        spec = ctx.spec
        first = next(iter(spec.nodes.values()), None)
        # the node's image carries it; a spec from before topologies, the spec itself
        command = first.qemu_command if first is not None else None
        handle, qemu = open_qemu(
            spec.target or "",
            ctx.workdir("qemu"),
            ctx.attachments,
            command or spec.qemu_command,
            qemu_bin=os.environ.get("HILLAB_QEMU_BIN"),
        )

        def stop() -> list[str]:
            qemu.stop()
            qemu.cleanup()
            return [] if qemu.verify_stopped() else ["QEMU"]

        return Opened(handle, stop)


class NativeSimProvider:
    """Each node a Zephyr native_sim executable; an ip or ethernet medium is a simulated
    network between them."""

    name = "native_sim"
    kind: Kind = "host"
    multi_node = True
    media: ClassVar[frozenset[str]] = frozenset({"ip", "ethernet"})
    seeded = True
    runs_in_runtime = True

    def requires(self, target: str | None) -> list[Requirement]:
        from hillab.station.providers.native_sim import requirements

        return requirements(target)

    def realizes(self, target: str) -> bool:
        return target.split("/")[0] in ("native_sim", "native_posix", "native_sim_64")

    def open(self, ctx: Opening) -> Opened:
        from hillab.station.providers.native_sim import open_native_sim

        spec = ctx.spec
        handle, sim = open_native_sim(
            ctx.roles,
            spec.target or "native_sim",
            ctx.workdir("sim"),
            ctx.attachments,
            spec.seed,
            medium=spec.medium,
            container=ctx.container(),
        )

        def stop() -> list[str]:
            sim.stop()
            return sim.verify_stopped()

        return Opened(handle, stop)


class BsimSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sim_length: Duration = "60s"  # simulated time; the simulation ends after it


class BsimProvider:
    """A topology's nodes as BabbleSim devices on one simulated 2.4 GHz PHY."""

    name = "bsim"
    kind: Kind = "host"
    multi_node = True
    media: ClassVar[frozenset[str]] = frozenset({"ble"})
    seeded = True
    runs_in_runtime = True
    Settings = BsimSettings

    def requires(self, target: str | None) -> list[Requirement]:
        from hillab.station.providers.bsim import requirements

        return requirements(target)

    def realizes(self, target: str) -> bool:
        return target.split("/")[0].endswith("_bsim")

    def open(self, ctx: Opening) -> Opened:
        import secrets

        from hillab.station.providers.bsim import open_bsim
        from hillab.util.timefmt import parse_duration

        spec = ctx.spec
        assert isinstance(ctx.settings, BsimSettings)
        if "sim_length" not in spec.provider_settings and spec.sim_length_s is not None:
            length = spec.sim_length_s  # a spec from a coordinator before provider settings
        else:
            length = parse_duration(ctx.settings.sim_length)
        out = bsim_in_runtime(spec) if spec.runtime_image else None
        container = ctx.container([out]) if out is not None else None
        handle, sim = open_bsim(
            ctx.roles,
            spec.target or "nrf52_bsim",
            f"hl_{secrets.token_hex(6)}",  # the simulation id: FIFOs and radio dumps
            ctx.attachments,
            spec.seed,
            sim_length_s=length,
            container=container,
            out=out,
            workdir=ctx.workdir("bsim"),
        )

        def stop() -> list[str]:
            sim.stop()
            return sim.verify_stopped()

        return Opened(handle, stop)


def bsim_in_runtime(spec: AttemptSpec) -> Path:
    """BabbleSim built in the attempt's runtime (the one its builds used: same image, same
    sources, so this finds what they built)."""
    from hillab.build.runner import NO_BSIM_SOURCES, bsim_components, bsim_runtime_root
    from hillab.plan.models import ContainerRuntime
    from hillab.station.container import ContainerEngine, RuntimeUnavailable

    assert spec.runtime_image is not None
    components = bsim_components(os.environ, Path(spec.attempt_dir))
    if components is None:
        raise DriverError(NO_BSIM_SOURCES, code="sim_setup_failed")
    work = Path(spec.work_dir).parent.parent if spec.work_dir else Path(spec.attempt_dir)
    try:
        engine = ContainerEngine(
            ContainerRuntime(image=spec.runtime_image, engine=spec.runtime_engine)  # type: ignore[arg-type]
        )
        return engine.babblesim(components, bsim_runtime_root(components, work))
    except RuntimeUnavailable as e:
        raise DriverError(str(e), code="sim_setup_failed") from e
