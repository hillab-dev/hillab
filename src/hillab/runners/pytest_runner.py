"""The ``pytest`` runner: tests written in pytest, run in the attempt's process against its node.

The plan entry names what pytest collects (a file, a directory, or a node id); ``args`` are
extra pytest arguments::

    - id: smoke-pytest
      runner: pytest
      entry: tests/hil/test_smoke.py
      args: ["-k", "not slow"]

Tests get the node and the record through fixtures (decision 0025). One lease serves the whole
attempt:

* ``dut``: the device under test; ``node(role)``: another node; ``station``: the handle;
* ``measure(name, value, unit="", *, min=, max=, marginal_min=, marginal_max=, equals=,
  matches=, dims=None)``: a measurement of the current test, judged by its limits (the plan's
  ``limits`` for that name win, as in the test kit); ``dims={"channel": 11}`` for one point of a
  measurement with dimensions;
* ``attach(name, data, mime=None)``: a file on the current test;
* ``monitor(name, sample, every="100ms", unit="", **limits)``: ``with monitor(...):`` samples
  ``sample()`` while its block runs, every sample judged by the limits, as the kit's monitors;
* ``subtest(name)``: ``with subtest("wifi"):`` a failure inside fails that subtest and the
  test, and the test goes on; each subtest is a case under the test's;
* ``params``: the test's params (the plan's ``params:``, its variant's over them);
* ``hillab``: the test kit's ``t`` (``artifact``, ``clock``, ``meter``, ...).

Each collected test becomes a phase of the record, and a case under its file. Failures are
diagnosed by the kit's rules: an ``assert`` or ``pytest.fail`` is the code's fault
(``failed``), a driver error the station's or the test's (``broken``), a fixture or collection
error the test's (``broken``). The fixtures exist only under ``hillab run``: plain ``pytest``
reports them as not found.
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hillab.plan.models import Limit, Test
from hillab.records.models import CaseRecord, DiagnosisRecord, PhaseRecord, TestRecord
from hillab.runners.spec import AttemptSpec, node_images
from hillab.station.handle import StationHandle
from hillab.testkit.context import TestContext
from hillab.testkit.diagnosers import diagnose_exception, status_from
from hillab.testkit.measurement import Measurement
from hillab.testkit.monitor import MonitorRun, as_monitor
from hillab.testkit.runner import (
    TestOutcome,
    TestTimeout,
    _case_status,
    _record_measurements,
    _record_monitors,
)
from hillab.util.quantity import parse_unit
from hillab.util.timefmt import iso

LOG = "pytest.log"


class PytestContext(TestContext):
    """``hillab``: the test kit's ``t``, with measurements declared where they're recorded."""

    def measure(  # type: ignore[override]
        self,
        name: str,
        value: Any,
        unit: str = "",
        *,
        min: Any = None,
        max: Any = None,
        marginal_min: Any = None,
        marginal_max: Any = None,
        equals: Any = None,
        matches: str | None = None,
        dims: dict[str, Any] | None = None,
    ) -> None:
        """Record a measurement: numbers in SI base units, or strings with a unit (``"12uA"``).
        The keywords are the test's limits; the plan's limits for ``name`` replace them.
        ``dims`` places the value at a point of a measurement with dimensions."""
        limits = (min, max, marginal_min, marginal_max, equals, matches)
        m = self._declared.get(name)
        if m is None or unit or any(v is not None for v in limits):
            m = Measurement(name).with_unit(parse_unit(unit))
            if dims:
                m.with_dimensions(*dims)
            if any(v is not None for v in (min, max, marginal_min, marginal_max)):
                m.in_range(min, max, marginal_min=marginal_min, marginal_max=marginal_max)
            if equals is not None:
                m.equals(equals)
            if matches is not None:
                m.matches(matches)
            self._declared[name] = m
        self._put(m, value, dict(dims or {}))

    def _folder(self) -> str:
        return re.sub(r"[^\w.\-\[\]]+", "_", self._phase or "test")


def _phase_name(item: pytest.Item) -> str:
    """``tests/hil/test_smoke.py::test_crc[a]`` -> ``test_smoke.py::test_crc[a]``."""
    path, _, rest = item.nodeid.partition("::")
    return f"{Path(path).name}::{rest}" if rest else Path(path).name


class HillabPlugin:
    """Fixtures and hooks: one phase per test item, the record filled as pytest reports."""

    def __init__(self, t: PytestContext, limits: dict[str, Limit]):
        self.t = t
        self.limits = limits
        self.outcome = TestOutcome()
        self.cases: dict[str, CaseRecord] = {}
        self.collected = 0
        self._item: dict[str, Any] | None = None
        self._spoke = False

    # fixtures
    @pytest.fixture(scope="session")
    def hillab(self) -> PytestContext:
        return self.t

    @pytest.fixture(scope="session")
    def dut(self) -> Any:
        return self.t.dut

    @pytest.fixture(scope="session")
    def station(self) -> StationHandle:
        return self.t.station

    @pytest.fixture(scope="session")
    def node(self) -> Callable[[str], Any]:
        return self.t.node

    @pytest.fixture(scope="session")
    def params(self) -> dict[str, Any]:
        return self.t.params

    @pytest.fixture(scope="session")
    def measure(self) -> Callable[..., None]:
        return self.t.measure

    @pytest.fixture(scope="session")
    def attach(self) -> Callable[..., str]:
        return self.t.attach

    @pytest.fixture(scope="session")
    def monitor(self) -> Callable[..., contextlib.AbstractContextManager[MonitorRun]]:
        return self._monitor

    @pytest.fixture(scope="session")
    def subtest(self) -> Callable[[str], contextlib.AbstractContextManager[None]]:
        return self._subtest

    @contextlib.contextmanager
    def _monitor(
        self,
        name: str,
        sample: Callable[[], Any],
        every: str | float = "100ms",
        unit: str = "",
        **limits: Any,
    ) -> Iterator[MonitorRun]:
        """Sample ``sample()`` every ``every`` while the block runs."""
        cur = self._item
        if cur is None:
            raise RuntimeError("monitor(): use it inside a test")
        m = Measurement(name).with_unit(parse_unit(unit))
        bounds = {k: limits.pop(k, None) for k in ("min", "max", "marginal_min", "marginal_max")}
        if any(v is not None for v in bounds.values()):
            m.in_range(
                bounds["min"],
                bounds["max"],
                marginal_min=bounds["marginal_min"],
                marginal_max=bounds["marginal_max"],
            )
        if limits:
            raise TypeError(f"monitor(): unknown limits {sorted(limits)}")
        run = MonitorRun(as_monitor(m, lambda _t: sample(), every), self.t).start()
        cur["monitors"].append(run)
        try:
            yield run
        finally:
            run.stop()

    @contextlib.contextmanager
    def _subtest(self, name: str) -> Iterator[None]:
        """A named part of the test: what fails inside is recorded, fails the test, and the
        test goes on after the block."""
        cur = self._item
        if cur is None:
            raise RuntimeError("subtest(): use it inside a test")
        if not name or "/" in name:
            raise ValueError(f"subtest name {name!r}: must be non-empty, without '/'")
        parent = cur["subtests"][-1] if cur["subtests"] else None
        case = CaseRecord(name=name)
        (parent.children if parent is not None else cur["subcases"]).append(case)
        cur["subtests"].append(case)
        path = "/".join(c.name for c in cur["subtests"])
        t0 = time.monotonic()
        try:
            yield
            inner = {c.status for c in case.children}  # nested subtests
            case.status = (
                "broken" if "broken" in inner else "failed" if "failed" in inner else "passed"
            )
        except (pytest.skip.Exception, KeyboardInterrupt, TestTimeout):
            raise  # a skip, an interrupt or the test's timeout isn't the subtest's
        except Exception as e:
            diag = diagnose_exception(e, cur["name"], "main", self._console_spoke())
            if isinstance(e, pytest.fail.Exception):
                diag.code, diag.kind = "assertion_failed", "code"
            diag.message = f"subtest {path}: {diag.message or type(e).__name__}"
            self.outcome.diagnoses.append(diag)
            case.status = "broken" if diag.kind in ("station", "test") else "failed"
            case.message = diag.message.splitlines()[0]
            cur["subtest_failures"].append(case.message)
        finally:
            case.duration_ms = int((time.monotonic() - t0) * 1000)
            cur["subtests"].pop()

    # collection
    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.outcome.diagnoses.append(
                DiagnosisRecord(
                    code="collection_error",
                    kind="test",
                    message=f"{report.nodeid or 'collection'}: {report.longreprtext[-2000:]}",
                )
            )

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.collected = len(session.items)  # after -k/-m deselection

    # one item = one phase
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        name = _phase_name(item)
        self.t._begin_phase(name, {})
        self._item = {
            "name": name,
            "file": Path(item.nodeid.partition("::")[0]).name,
            "started_at": iso(),
            "t0": time.monotonic(),
            "err": None,
            "when": None,
            "skipped": None,
            "failed_report": None,
            "monitors": [],
            "subtests": [],  # the open subtests, outermost first
            "subcases": [],  # the test's subtests, as cases
            "subtest_failures": [],
        }

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo[Any]) -> Any:
        rep = (yield).get_result()
        cur = self._item
        if cur is None:
            return
        if rep.failed and cur["err"] is None:
            cur["err"] = call.excinfo.value if call.excinfo else None
            cur["when"] = rep.when
            cur["failed_report"] = rep
            if isinstance(cur["err"], TestTimeout):
                item.session.shouldstop = "the test exceeded its timeout and was stopped"
        elif rep.skipped and cur["skipped"] is None:
            reason = getattr(rep, "wasxfail", None)
            if reason is not None:
                cur["skipped"] = f"xfail: {reason}" if reason else "xfail"
            else:
                longrepr = rep.longrepr
                cur["skipped"] = (
                    str(longrepr[2]) if isinstance(longrepr, tuple) else str(longrepr or "skipped")
                )
        if rep.when == "teardown":
            self._finish()

    def _console_spoke(self) -> bool:
        for n in self.t.station.nodes.values():
            if n.has_console and n._console is not None and n._console.received_any:
                self._spoke = True
        return self._spoke

    def _finish(self) -> None:
        cur, self._item = self._item, None
        assert cur is not None
        t, out = self.t, self.outcome
        name = cur["name"]
        rec = PhaseRecord(name=name, kind="main", started_at=cur["started_at"])
        rec.duration_ms = int((time.monotonic() - cur["t0"]) * 1000)
        err: BaseException | None = cur["err"]
        failure = _record_measurements(
            SimpleNamespace(name=name),  # type: ignore[arg-type]
            dict(t._declared),
            t,
            rec,
            self.limits,
            out,
            allow_unset=True,
        )
        monitor_failure = _record_monitors(
            SimpleNamespace(name=name),  # type: ignore[arg-type]
            cur["monitors"],
            t,
            rec,
            self.limits,
            out,
        )
        failure = failure or monitor_failure
        if cur["subtest_failures"] and not failure:
            failure = cur["subtest_failures"][0]
        rec.attachments = list(t._attachments)
        rec.series_started_at = dict(t._series_started_at)
        if err is not None:
            if isinstance(err, pytest.fail.Exception):
                diag = DiagnosisRecord(
                    code="assertion_failed", kind="code", message=str(err), phase=name
                )
            elif isinstance(err, TestTimeout):
                diag = DiagnosisRecord(code="timeout", kind="code", message=str(err), phase=name)
            else:
                kind = "setup" if cur["when"] == "setup" else "main"
                diag = diagnose_exception(err, name, kind, self._console_spoke())
                if diag.code == "test_error" and cur["failed_report"] is not None:
                    # pytest's own report reads better than a raw traceback
                    text = cur["failed_report"].longreprtext
                    diag.message = f"{type(err).__name__}: {err}\n{text[-1500:]}"
            if diag.code == "assertion_failed" and cur["failed_report"] is not None:
                diag.message = _assert_message(err, cur["failed_report"].longreprtext)
            out.diagnoses.append(diag)
            rec.result = "error"
            rec.message = diag.message.splitlines()[0] if diag.message else type(err).__name__
        elif cur["skipped"] is not None:
            rec.result = "skip"
            rec.message = cur["skipped"]
        elif failure:
            rec.result = "fail"
            rec.message = failure
        else:
            rec.result = "continue"
        if rec.result in ("fail", "error"):
            out.any_failure = True
            out.message = out.message or f"{name}: {rec.message or rec.result}"
        out.phases.append(rec)
        group = self.cases.setdefault(cur["file"], CaseRecord(name=cur["file"]))
        group.children.append(
            CaseRecord(
                name=name.partition("::")[2] or name,
                status=_case_status(rec, out),
                duration_ms=rec.duration_ms,
                message=rec.message,
                measurements=rec.measurements,
                attachments=rec.attachments,
                # its subtests, then what it collected itself (unity.run's cases)
                children=[*cur["subcases"], *t._cases],
            )
        )
        group.duration_ms += rec.duration_ms
        t._cases = []


def _assert_message(err: BaseException | None, longrepr: str) -> str:
    """The assertion as pytest explains it (``assert 'pong' in 'pnog'``), without the source."""
    lines = [ln[2:] for ln in longrepr.splitlines() if ln.startswith("E ")]
    text = "\n".join(lines).strip() or str(err) or "assertion failed"
    return text[:2000]


def entry_args(plan_root: Path, entry: str) -> list[str]:
    """The entry as an absolute pytest argument (``path`` or ``path::node``)."""
    path, sep, node = entry.partition("::")
    return [str((plan_root / path).resolve()) + sep + node]


def run(spec: AttemptSpec, station: StationHandle, record: TestRecord) -> TestRecord:
    test = Test.model_validate(spec.test)
    plan_root = Path(spec.plan_root)
    attempt_dir = Path(spec.attempt_dir)
    attachments = attempt_dir / "attachments"
    image = node_images(spec, station)
    t = PytestContext(
        station,
        image,
        attachments,
        target=spec.target,
        variant=spec.variant,
        provider=spec.provider,
        test_id=test.id,
        seed=spec.seed,
        params=dict(spec.params),
    )
    plugin = HillabPlugin(t, test.limits)
    entry = entry_args(plan_root, test.entry or "")
    if not Path(entry[0].partition("::")[0]).exists():
        record.status = "broken"
        record.message = f"pytest entry {test.entry} not found"
        record.diagnoses.append(
            DiagnosisRecord(code="entry_error", kind="test", message=record.message)
        )
        return record
    argv = [
        *entry,
        *test.args,
        f"--rootdir={plan_root}",
        "-p",
        "no:cacheprovider",
        "--color=no",
        "-rfEs",
    ]
    log = attachments / LOG
    with (
        log.open("w", encoding="utf-8") as f,
        contextlib.redirect_stdout(f),
        contextlib.redirect_stderr(f),
    ):
        f.write(f"$ pytest {' '.join(argv)}\n")
        f.flush()
        code = pytest.main(argv, plugins=[plugin])
    record.attachments.append(f"attachments/{LOG}")
    out = plugin.outcome
    if code in (pytest.ExitCode.INTERRUPTED, pytest.ExitCode.INTERNAL_ERROR) and not out.phases:
        out.diagnoses.append(
            DiagnosisRecord(code="pytest_error", kind="test", message=f"pytest exited {code!s}")
        )
    elif code == pytest.ExitCode.USAGE_ERROR:
        out.diagnoses.append(
            DiagnosisRecord(
                code="pytest_usage_error",
                kind="test",
                message=f"pytest rejected its arguments (see {LOG}): {argv[len(entry) :]}",
            )
        )
    elif not plugin.collected and not any(d.code == "collection_error" for d in out.diagnoses):
        out.diagnoses.append(
            DiagnosisRecord(code="no_tests", kind="test", message=f"no tests in {test.entry}")
        )
    record.phases = out.phases
    record.cases = list(plugin.cases.values())
    record.diagnoses += out.diagnoses
    record.marginal = out.marginal
    record.message = out.message or next((d.message for d in out.diagnoses), None)
    record.status = status_from(record.diagnoses, out.any_failure)  # type: ignore[assignment]
    return record
