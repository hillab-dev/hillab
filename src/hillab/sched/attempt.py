"""The test process: ``python -m hillab.sched.attempt <spec.json>``.

Runs one attempt of one test job and writes ``record.json``. The parent (executor) owns the lease
and station teardown; this process owns test phases and test teardown. On SIGTERM (timeout) the
current phase is interrupted and teardown phases still run.
"""

from __future__ import annotations

import os
import signal
import socket
import sys
import time
import traceback
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from hillab.build.artifacts import ArtifactBlobs
from hillab.records.models import DiagnosisRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.station.drivers.base import DriverError
from hillab.station.inventory import Inventory
from hillab.testkit.runner import TestTimeout
from hillab.util.timefmt import iso

_interrupted = False


def _on_term(signum: int, frame: Any) -> None:
    global _interrupted
    if _interrupted:
        return  # already unwinding into teardown
    _interrupted = True
    raise TestTimeout("the test exceeded its timeout and was stopped")


def base_record(spec: AttemptSpec) -> TestRecord:
    test = spec.test
    labels = {k: v for k in ("owner", "severity") if (v := test.get(k))}
    return TestRecord(
        test_id=f"{spec.plan_name}/{test['id']}",
        job_id=spec.job_id,
        attempt=spec.attempt,
        run_id=spec.run_id,
        variant=spec.variant,
        provider=spec.provider,
        runner=test.get("runner"),
        seed=spec.seed,
        params=dict(spec.params),
        target=spec.target,
        artifact=spec.artifact,
        station_id=spec.station_id,
        status="broken",
        started_at=iso(),
        labels=labels,
        environment={
            **spec.environment,
            "host": socket.gethostname(),
            **({"topology": spec.topology} if spec.topology != "dut" else {}),
            **({"medium": spec.medium} if spec.medium else {}),
            **(
                {"stations": {r: s for r, (s, _) in spec.stations.items()}} if spec.stations else {}
            ),
        },
    )


def execute(spec: AttemptSpec, store: ArtifactBlobs | None = None) -> TestRecord:
    t0 = time.monotonic()
    record = base_record(spec)
    attempt_dir = Path(spec.attempt_dir)
    attachments = attempt_dir / "attachments"
    attachments.mkdir(parents=True, exist_ok=True)
    name = spec.test.get("runner", "hillab")
    try:
        from hillab.runners import registry

        runner = registry.get(name)
        if runner is None:
            record.diagnoses.append(
                DiagnosisRecord(
                    code="unsupported_runner",
                    kind="test",
                    message=f"runner {name!r} is not installed here"
                    + (f" (installed: {', '.join(registry.names())})" if registry.names() else ""),
                )
            )
        elif bad := _bad_settings(runner, spec):
            record.status = "broken"
            record.diagnoses.append(
                DiagnosisRecord(code="bad_settings", kind="test", message=f"runner {name!r}: {bad}")
            )
        else:
            needs = runner.needs_station
            if callable(needs):
                needs = needs(spec)
            if needs:
                record = _run_on_node(runner.run, spec, record, attachments)
            elif getattr(runner, "wants_store", False):
                record = runner.run(spec, None, record, store)  # type: ignore[call-arg]
            else:
                record = runner.run(spec, None, record)
    except TestTimeout as e:
        record.status = "failed"
        record.diagnoses.append(DiagnosisRecord(code="timeout", kind="code", message=str(e)))
    except Exception as e:  # never die without a record
        traceback.print_exc()  # to runner.log
        record.status = "broken"
        record.diagnoses.append(
            DiagnosisRecord(code="runner_error", kind="test", message=f"{type(e).__name__}: {e}")
        )
    record.duration_ms = int((time.monotonic() - t0) * 1000)
    record.attachments = sorted(set(record.attachments) | _attachment_list(attempt_dir))
    return record


def _bad_settings(runner: Any, spec: AttemptSpec) -> str | None:
    """Why the runner here refuses the test's ``with:`` (decision 0030), or None. Where the run
    was planned without this runner, nothing checked them before."""
    from hillab.plan import extension_settings as ext

    checked = ext.check(runner, spec.settings, from_json=True)
    return "; ".join(ext.describe(loc, msg) for loc, msg in checked.errors) or None


def _attachment_list(attempt_dir: Path) -> set[str]:
    root = attempt_dir / "attachments"
    if not root.exists():
        return set()
    return {str(p.relative_to(attempt_dir)) for p in root.rglob("*") if p.is_file()}


# What a simulated network needs in a runtime's image: ip and tc, and the tools tests run on
# it (t.network.run)
NETWORK_PACKAGES = ("iproute2", "iputils-ping", "netcat-openbsd")


def _start_container(spec: AttemptSpec, extra_mounts: Iterable[Path] = ()) -> tuple[Any, str]:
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


def _bsim_in_runtime(spec: AttemptSpec) -> Path:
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


def _stations(spec: AttemptSpec) -> Any:
    """The attempt's stations: through the daemon's station proxy with the attempt's token
    (decision 0015), or from the inventory files (``hillab run`` without a daemon)."""
    if spec.station_proxy is None:
        return Inventory.load_many([Path(p) for p in spec.inventory])
    from hillab.station.inventory import AgentRef, Station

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


def _run_on_node(
    run: Callable[[AttemptSpec, Any, TestRecord], TestRecord],
    spec: AttemptSpec,
    record: TestRecord,
    attachments: Path,
) -> TestRecord:
    """Open the attempt's node (a leased station, or QEMU) and run ``run`` against it."""
    handle = None
    qemu = None
    sim = None
    try:
        if spec.provider == "lab" and spec.stations:
            from hillab.station.handle import open_stations

            inv = _stations(spec)
            picked = {}
            for role, (sid, dev_role) in spec.stations.items():
                st = inv.get(sid)
                picked[role] = (st, next(d for d in st.devices if d.role == dev_role))
            handle = open_stations(picked, attachments=attachments)
        elif spec.provider == "lab":
            from hillab.station.handle import open_station

            if not spec.station_id:
                raise DriverError("no station leased for a lab job", code="bad_config")
            station = _stations(spec).get(spec.station_id)
            handle = open_station(station, attachments=attachments)
        elif spec.provider == "qemu":
            from hillab.station.providers.qemu import open_qemu

            handle, qemu = open_qemu(
                spec.target or "",
                Path(spec.work_dir or spec.attempt_dir) / "qemu",
                attachments,
                spec.qemu_command,
                qemu_bin=os.environ.get("HILLAB_QEMU_BIN"),
            )
        elif spec.provider == "native_sim":
            from hillab.station.providers.native_sim import open_native_sim

            container = _start_container(spec) if spec.runtime_image else None
            try:
                handle, sim = open_native_sim(
                    list(spec.nodes) or ["dut"],
                    spec.target or "native_sim",
                    Path(spec.work_dir or spec.attempt_dir) / "sim",
                    attachments,
                    spec.seed,
                    medium=spec.medium,
                    container=container,
                )
            except BaseException:
                if container is not None:
                    container[0].remove(container[1])
                raise
        elif spec.provider == "bsim":
            import secrets

            from hillab.station.providers.bsim import open_bsim

            out = _bsim_in_runtime(spec) if spec.runtime_image else None
            container = _start_container(spec, [out]) if out is not None else None
            try:
                handle, sim = open_bsim(
                    list(spec.nodes) or ["dut"],
                    spec.target or "nrf52_bsim",
                    f"hl_{secrets.token_hex(6)}",  # the simulation id: FIFOs and radio dumps
                    attachments,
                    spec.seed,
                    sim_length_s=spec.sim_length_s,
                    container=container,
                    out=out,
                    workdir=Path(spec.work_dir or spec.attempt_dir) / "bsim",
                )
            except BaseException:
                if container is not None:
                    container[0].remove(container[1])
                raise
        else:
            raise DriverError(
                f"provider {spec.provider!r} can't run the test kit yet", code="not_supported"
            )
        handle.bind_roles(list(spec.nodes) or ["dut"])
        # several nodes: the record's device is the first node's (each node's console is attached)
        record.dut_id = (handle.nodes.get("dut") or next(iter(handle.nodes.values()))).dut_id
        return run(spec, handle, record)
    except DriverError as e:
        from hillab.testkit.diagnosers import diagnose_exception

        record.status = "broken"
        record.message = f"could not open {spec.provider} node: {e}"
        record.diagnoses.append(diagnose_exception(e, "open", "setup", False))
        return record
    finally:
        if handle is not None:
            handle.close()
        if sim is not None:
            sim.stop()
            left = sim.verify_stopped()
            if left:
                record.diagnoses.append(
                    DiagnosisRecord(
                        code="sim_cleanup_failed",
                        kind="station",
                        message=f"still running after teardown: {', '.join(left)}",
                    )
                )
                record.status = "broken"
        if qemu is not None:
            qemu.stop()
            qemu.cleanup()
            if not qemu.verify_stopped():
                record.diagnoses.append(
                    DiagnosisRecord(
                        code="sim_cleanup_failed", kind="station", message="QEMU did not stop"
                    )
                )
                record.status = "broken"


def main(argv: list[str]) -> int:
    spec = AttemptSpec.model_validate_json(Path(argv[1]).read_text())
    signal.signal(signal.SIGTERM, _on_term)
    store_root = os.environ.get("HILLAB_ARTIFACTS")
    record = execute(spec, ArtifactBlobs(Path(store_root)) if store_root else None)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ResultsTree(Path(spec.results_root)).write_record(record)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
