"""The test process: ``python -m hillab.sched.attempt <spec.json>``.

Runs one attempt of one test job and writes ``record.json``. The parent (executor) owns the lease
and station teardown; this process owns test phases and test teardown. On SIGTERM (timeout) the
current phase is interrupted and teardown phases still run. On Windows the parent asks with the file
``STOP`` beside the spec.
"""

from __future__ import annotations

import os
import socket
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hillab.build.artifacts import ArtifactBlobs
from hillab.records.models import DiagnosisRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.station.drivers.base import DriverError
from hillab.testkit.runner import TestTimeout
from hillab.util import hostos
from hillab.util.timefmt import iso

STOP = "stop"
_interrupted = False


def _on_term() -> None:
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
    return {p.relative_to(attempt_dir).as_posix() for p in root.rglob("*") if p.is_file()}


def _run_on_node(
    run: Callable[[AttemptSpec, Any, TestRecord], TestRecord],
    spec: AttemptSpec,
    record: TestRecord,
    attachments: Path,
) -> TestRecord:
    """Open the attempt's nodes through its provider (decision 0031: a leased station, QEMU,
    a simulator) and run ``run`` against them."""
    from hillab.plan import extension_settings as ext
    from hillab.station.providers import registry as providers
    from hillab.station.providers.base import Opened, Opening

    opened: Opened | None = None
    try:
        provider = providers.get(spec.provider)
        if provider is None:
            raise DriverError(
                f"provider {spec.provider!r} is not installed here (installed: "
                f"{', '.join(providers.names()) or 'none'})",
                code="not_supported",
            )
        # checked where the run was planned too; here, against the provider this worker has
        checked = ext.check(provider, spec.provider_settings, from_json=True)
        if not checked.ok:
            bad = "; ".join(ext.describe(loc, msg) for loc, msg in checked.errors)
            record.status = "broken"
            record.diagnoses.append(
                DiagnosisRecord(
                    code="bad_settings", kind="test", message=f"provider {spec.provider!r}: {bad}"
                )
            )
            return record
        ctx = Opening(spec, attachments, checked.settings)
        try:
            opened = provider.open(ctx)
        except BaseException:
            ctx.discard()
            raise
        handle = opened.handle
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
        if opened is not None:
            opened.handle.close()
            left = opened.stop() if opened.stop is not None else []
            if left:
                record.diagnoses.append(
                    DiagnosisRecord(
                        code="sim_cleanup_failed",
                        kind="station",
                        message=f"still running after teardown: {', '.join(left)}",
                    )
                )
                record.status = "broken"


def main(argv: list[str]) -> int:
    spec = AttemptSpec.model_validate_json(Path(argv[1]).read_text(encoding="utf-8"))
    global _interrupted
    hostos.on_stop_request(Path(argv[1]).with_name(STOP), _on_term)
    store_root = os.environ.get("HILLAB_ARTIFACTS")
    record = execute(spec, ArtifactBlobs(Path(store_root)) if store_root else None)
    _interrupted = True  # the verdict stands: a stop from here on changes nothing
    ResultsTree(Path(spec.results_root)).write_record(record)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
