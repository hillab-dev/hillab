"""Run one test attempt in a child process; enforce the timeout; always run station teardown.

The parent holds the lease (and its heartbeat) and the station lock; the child runs the test. If
the child hangs it gets SIGTERM (it then runs test teardown), then SIGKILL after a grace period.
Station teardown runs here, in the parent, whatever happened in the child.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from hillab.home import Config
from hillab.records.models import LINK_CODES, DiagnosisRecord, TestRecord
from hillab.records.writer import ResultsTree
from hillab.runners.spec import AttemptSpec
from hillab.sched.attempt import STOP, base_record
from hillab.secrets.deliver import preexec
from hillab.station.drivers.base import ActionLog, DriverError
from hillab.station.inventory import Station
from hillab.util import hostos
from hillab.util.fs import atomic_write_text
from hillab.util.timefmt import parse_duration

TERM_GRACE_S = 20.0
# The test process writes its record as its last step: if it hasn't exited this long after, it
# is stuck on the way out (a sandbox container that podman doesn't finish removing), and the
# attempt stops waiting for it. The record's verdict stands; the test isn't at fault.
EXIT_GRACE_S = 30.0


@dataclass(frozen=True)
class Graces:
    """How long a stopped attempt, and one that wrote its record, get to exit."""

    stop_s: float
    exit_s: float

    @classmethod
    def of(cls, config: Config) -> Graces:
        e = config.execution
        return cls(parse_duration(e.stop_grace), parse_duration(e.exit_grace))

    def to_body(self) -> dict[str, float]:
        """For a worker: the coordinator's, so that it knows how long to wait for it."""
        return {"stop_s": self.stop_s, "exit_s": self.exit_s}

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> Graces:
        sent = body.get("graces") or {}
        return cls(float(sent.get("stop_s", TERM_GRACE_S)), float(sent.get("exit_s", EXIT_GRACE_S)))


@dataclass
class AttemptResult:
    record: TestRecord
    teardown_ok: bool = True
    teardown_message: str = ""
    teardown: dict[str, bool] = field(default_factory=dict)  # station -> its teardown worked


class Teardown(NamedTuple):
    ok: bool
    message: str
    code: str | None = None  # the error code when it failed on one: agent_unreachable is the link's
    equipment: str | None = None  # the shared equipment the error named (decision 0039)


def station_teardown(station: Station, attachments: Path | None) -> Teardown:
    """Stop captures, power off (or reset when there's no power control), release handles."""
    from hillab.station.handle import open_station, placeholders

    if placeholders(station):  # never opened: the attempt was refused as bad_config
        return Teardown(True, "nothing to tear down: the inventory isn't filled in")
    if station.agent is not None:
        from hillab.remote.client import remote_teardown

        return remote_teardown(station, attachments)

    actions = ActionLog(path=attachments / "station-teardown.log" if attachments else None)
    try:
        handle = open_station(station, actions=actions, open_consoles=False)
    except DriverError as e:
        return Teardown(False, f"teardown could not open station: {e}", e.code, e.equipment)
    errors = []
    code = equipment = None
    try:
        for node in handle.nodes.values():
            power_driver = getattr(node.power, "name", "none")
            try:
                if power_driver != "none":
                    node.power.off()
                else:
                    node.reset()
            except DriverError as e:
                errors.append(f"{node.role}: {e}")
                code = code or e.code
                equipment = equipment or e.equipment
    finally:
        handle.close()
    return Teardown(not errors, "; ".join(errors) or "station powered off", code, equipment)


def run_attempt(
    spec: AttemptSpec,
    results: ResultsTree,
    *,
    station: Station | list[Station] | None = None,
    env: dict[str, str] | None = None,
    base_env: dict[str, str] | None = None,
    heartbeat: Callable[[], bool] | None = None,
    heartbeat_every: float = 15.0,
    on_start: Callable[[subprocess.Popen[bytes]], None] | None = None,
    cancelled: threading.Event | None = None,
    after_child: Callable[[], None] | None = None,
    sandbox: tuple[Callable[[list[str]], list[str]], Callable[[Path], None]] | None = None,
    no_core: bool = False,
    before_record: Callable[[TestRecord], None] | None = None,
    on_stuck: Callable[[Path], None] | None = None,
    graces: Graces | None = None,
) -> AttemptResult:
    """Run the attempt and return its record (also written to disk).

    ``heartbeat`` is called every ``heartbeat_every`` seconds; returning False means the lease was
    revoked and the attempt is stopped with a ``lease_revoked`` diagnosis. ``after_child`` runs
    once the test process is gone, before station teardown (the daemon revokes the attempt's
    token there). ``sandbox`` (wrap, register): the test process runs in a
    sandbox (decision 0015): ``wrap`` turns its command into the backend's; ``register`` puts
    the sandbox on the attempt's ledger first, so whatever ends the attempt removes it.
    ``no_core``: an attempt with secrets (decision 0016) gets a hard core-dump limit of 0,
    inherited by everything it starts.
    ``before_record``: called with the finished record (after station teardown) before it is
    written. An attempt with secrets is redacted there (decision 0016, section 5.3): until then
    its directory has no ``record.json`` (the API serves an attempt's files only once it has
    one), so the test process writes its own record into a private tree beside it
    (``pending_dir``), never into the attempt's.
    ``on_stuck``: called with the attachments directory when the test process wrote its record
    but didn't exit within ``graces.exit_s``, before it is stopped: a sandbox saves what its
    engine says about the container there.
    ``graces``: the coordinator's ``execution`` limits; None: the defaults.
    """
    graces = graces or Graces(TERM_GRACE_S, EXIT_GRACE_S)
    attempt_dir = Path(spec.attempt_dir)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    (attempt_dir / "record.json").unlink(missing_ok=True)
    stop = attempt_dir / STOP
    stop.unlink(missing_ok=True)
    pending: Path | None = None
    if before_record is not None:
        pending = pending_dir(attempt_dir)
        shutil.rmtree(pending, ignore_errors=True)
        pending.mkdir(mode=0o700, parents=True)
        spec = spec.model_copy(update={"results_root": str(pending)})
    spec_path = attempt_dir / "attempt-spec.json"
    atomic_write_text(spec_path, spec.model_dump_json(indent=2))
    record_path = (
        ResultsTree(pending).attempt_dir(spec.run_id, spec.job_id, spec.attempt) / "record.json"
        if pending is not None
        else attempt_dir / "record.json"
    )

    from hillab.station import children

    child_env = {**(os.environ if base_env is None else base_env), **(env or {})}
    ledger = Path(spec.work_dir or spec.attempt_dir) / children.LEDGER
    ledger.parent.mkdir(parents=True, exist_ok=True)
    children.sweep(ledger)  # a stale one from an earlier try of this attempt
    child_env[children.ENV] = str(ledger)
    src = str(Path(__file__).resolve().parents[2])
    child_env["PYTHONPATH"] = src + (
        os.pathsep + child_env["PYTHONPATH"] if child_env.get("PYTHONPATH") else ""
    )
    log = (attempt_dir / "attachments").mkdir(parents=True, exist_ok=True) or (
        attempt_dir / "attachments" / "runner.log"
    )
    argv = [sys.executable, "-m", "hillab.sched.attempt", str(spec_path)]
    if sandbox is not None:
        wrap, register = sandbox
        register(ledger)  # before it exists: a kill still sweeps it
        from hillab.station.container import HILLAB_PYTHON

        # the interpreter HIL Lab went into, whatever python3 the image's entrypoint puts first
        argv = wrap([HILLAB_PYTHON, "-m", "hillab.sched.attempt", str(spec_path)])
    with log.open("ab") as logf:
        proc: subprocess.Popen[bytes] = subprocess.Popen(  # type: ignore[call-overload]
            argv,
            stdout=logf,
            stderr=subprocess.STDOUT,
            env=child_env,
            preexec_fn=preexec(no_core),
            **hostos.group_popen_kwargs(),
        )
        hostos.group_started(proc)
        if on_start:
            on_start(proc)
        deadline = time.monotonic() + spec.timeout_s
        next_beat = time.monotonic() + heartbeat_every
        reason: str | None = None
        recorded_at: float | None = None  # when the test process's record appeared
        while proc.poll() is None:
            now = time.monotonic()
            if recorded_at is None and record_path.exists():
                recorded_at = now
            if recorded_at is not None and now - recorded_at >= graces.exit_s:
                reason = "exit_stuck"
                break
            if now >= deadline:
                # finished in time, but stuck on the way out: not the test's timeout
                reason = "exit_stuck" if recorded_at is not None else "timeout"
                break
            if cancelled is not None and cancelled.is_set():
                # Ctrl-C on the run: stop the test like a timeout does (its teardown phases
                # still run), then station teardown below.
                reason = "cancelled"
                break
            if heartbeat is not None and now >= next_beat:
                next_beat = now + heartbeat_every
                if not heartbeat():
                    reason = "lease_revoked"
                    break
            time.sleep(0.05)
        if reason == "exit_stuck" and on_stuck is not None:
            try:
                on_stuck(attempt_dir / "attachments")
            except Exception as e:  # evidence only: never in the way of ending the attempt
                (attempt_dir / "attachments" / "exit-stuck.log").write_text(
                    f"collecting the evidence failed: {e}\n", encoding="utf-8"
                )
        if reason is not None:
            # the lease must outlive the test's own teardown
            beat = heartbeat if reason != "lease_revoked" else None
            _stop(proc, stop, graces.stop_s, beat, heartbeat_every)

    record: TestRecord | None = None
    if record_path.exists():
        try:
            record = results.read_record(record_path)
        except Exception:
            record = None
    stop.unlink(missing_ok=True)
    if pending is not None:
        shutil.rmtree(pending, ignore_errors=True)
    if record is None:
        record = base_record(spec)
        record.status = "broken"
        if reason == "timeout":
            record.diagnoses.append(
                DiagnosisRecord(
                    code="timeout",
                    kind="test",
                    message=f"test process did not stop after {spec.timeout_s:.0f}s timeout",
                )
            )
        else:
            record.diagnoses.append(
                DiagnosisRecord(
                    code="executor_lost",
                    kind="station",
                    message=f"test process exited {proc.returncode} without a record; see runner.log",
                )
            )
    if reason == "cancelled":
        record.status = "skipped"
        record.diagnoses = [
            d for d in record.diagnoses if d.code not in ("timeout", "test_timeout")
        ]
        record.diagnoses.append(
            DiagnosisRecord(code="cancelled", kind="info", message="run interrupted; test stopped")
        )
    elif reason == "lease_revoked":
        record.status = "broken"
        record.diagnoses.append(
            DiagnosisRecord(
                code="lease_revoked",
                kind="station",
                message="lease heartbeat lost; attempt stopped",
            )
        )
    elif reason == "exit_stuck":
        record.diagnoses.append(
            DiagnosisRecord(
                code="exit_stuck",
                kind="info",
                message=(
                    "the test finished and wrote its record, but its process didn't exit within "
                    f"{graces.exit_s:g}s; stopped (the result stands)"
                ),
            )
        )
    elif reason == "timeout" and not any(d.code == "timeout" for d in record.diagnoses):
        record.diagnoses.append(
            DiagnosisRecord(
                code="timeout", kind="code", message=f"timed out after {spec.timeout_s:.0f}s"
            )
        )
        if record.status == "passed":
            record.status = "failed"

    # Whatever the ending (a kill skips the attempt's own teardown), nothing it started lives on.
    left = children.sweep(ledger)
    if after_child is not None:
        after_child()
    if left:
        record.diagnoses.append(
            DiagnosisRecord(
                code="orphans_killed",
                kind="info",
                message=f"still running after the test process ended, killed: {', '.join(left)}",
            )
        )

    stations = [] if station is None else station if isinstance(station, list) else [station]
    result = teardown_stations(record, stations, attempt_dir)
    if before_record is not None:
        before_record(record)
    results.write_record(record)
    return result


def pending_dir(attempt_dir: Path) -> Path:
    """Where an attempt with secrets has its test process write its record: the job's
    directory, beside (never under) ``attempts/`` (see ``run_attempt``)."""
    return attempt_dir.parent.parent / f".record-{attempt_dir.name}"


def teardown_stations(
    record: TestRecord, stations: list[Station], attempt_dir: Path
) -> AttemptResult:
    """Station teardown after an attempt, here or on a worker: its failures go on the record."""
    result = AttemptResult(record)
    for st in stations:
        ok, msg, code, equipment = station_teardown(st, attempt_dir / "attachments")
        if len(stations) > 1:
            msg = f"{st.qualified_id}: {msg}"
        result.teardown[st.qualified_id] = ok
        if not ok:
            result.teardown_ok = False
            result.teardown_message = "; ".join(filter(None, [result.teardown_message, msg]))
            # a teardown the link stopped says nothing about the board (decision 0024)
            scope = "link" if code in LINK_CODES else None
            record.diagnoses.append(
                DiagnosisRecord(
                    code="teardown_failed",
                    kind="station",
                    message=msg,
                    scope=scope,
                    equipment=_lab_wide(equipment),
                )
            )
            record.status = "broken"
        elif result.teardown_ok and not result.teardown_message:
            result.teardown_message = msg
    record.attachments = sorted(
        {
            *record.attachments,
            *(
                p.relative_to(attempt_dir).as_posix()
                for p in (attempt_dir / "attachments").rglob("*")
                if p.is_file()
            ),
        }
    )
    return result


def _lab_wide(equipment: str | None) -> str | None:
    from hillab.station.equipment import qualify

    return equipment if not equipment or "/" in equipment else qualify(None, equipment)


def _stop(
    proc: subprocess.Popen[bytes],
    request: Path,
    grace_s: float,
    heartbeat: Callable[[], bool] | None = None,
    every: float = 15.0,
) -> None:
    hostos.request_stop(proc, request)  # the group: what the attempt started, if it's gone
    deadline = time.monotonic() + grace_s
    while (left := deadline - time.monotonic()) > 0:
        try:
            proc.wait(timeout=min(left, every))
            break
        except subprocess.TimeoutExpired:
            if heartbeat is not None and not heartbeat():
                break  # the station isn't this test's any more
    if proc.poll() is None:
        hostos.kill_group(proc)
        proc.wait(timeout=10)
