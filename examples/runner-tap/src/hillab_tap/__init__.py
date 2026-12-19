"""A HIL Lab runner for test programs that print TAP, the Test Anything Protocol.

A separately installed package, as any team's own runner would be. The test's ``args`` are the
command; it runs in the plan's directory and prints TAP on its standard output, or writes it to a
file in ``$HILLAB_OUT``. Each ``ok`` or ``not ok`` line becomes a case on the record.

Plan::

    tests:
      - id: selftest
        runner: tap
        args: ["./scripts/selftest.sh"]
        with: { todo: fail }
        variants:
          host: { provider: native_sim, target: native_sim }

Settings (``with:``): ``file``, a file in ``$HILLAB_OUT`` to read the TAP from instead of the
standard output; ``todo``, how a failing ``# TODO`` case counts: ``skip`` (the default, as TAP
says) or ``fail``.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hillab.records.models import CaseRecord, DiagnosisRecord, TestRecord

__all__ = ["Tap", "TapRunner", "TapSettings", "parse_tap"]


class TapSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str | None = Field(
        default=None, description="Read TAP from this file in $HILLAB_OUT, not standard output"
    )
    todo: Literal["skip", "fail"] = Field(
        default="skip", description="How a failing # TODO case counts"
    )


PLAN = re.compile(r"^1\.\.(\d+)")
RESULT = re.compile(r"^(not )?ok\b\s*(\d+)?\s*(?:-\s*)?([^#]*?)\s*(?:#\s*(\w+)\b\s*(.*))?$")


@dataclass
class Tap:
    """What a TAP stream said."""

    planned: int | None = None
    cases: list[CaseRecord] = field(default_factory=list)
    bailed: str | None = None


def parse_tap(text: str, todo: str = "skip") -> Tap:
    """The top-level lines of a TAP stream: its plan, its results and any ``Bail out!``.
    Indented lines (YAML diagnostics, subtests) and anything else are left out."""
    tap = Tap()
    for line in text.splitlines():
        if m := PLAN.match(line):
            tap.planned = int(m.group(1))
        elif line.startswith("Bail out!"):
            tap.bailed = line[len("Bail out!") :].strip() or "bailed out"
            break
        elif m := RESULT.match(line):
            failed, number, desc, directive, reason = m.groups()
            directive = (directive or "").upper()
            if directive == "SKIP":
                status = "skipped"
            elif directive == "TODO":
                status = "failed" if failed and todo == "fail" else "skipped"
            else:
                status = "failed" if failed else "passed"
            name = desc or f"test {number or len(tap.cases) + 1}"
            tap.cases.append(
                CaseRecord(
                    name=name, status=status, message=(reason or None) if directive else None
                )
            )
    return tap


def _diag(record: TestRecord, code: str, kind: str, message: str) -> None:
    record.diagnoses.append(DiagnosisRecord(code=code, kind=kind, message=message))  # type: ignore[arg-type]


class TapRunner:
    name = "tap"
    needs_station = False  # the command reaches whatever it tests itself
    needs_entry = False  # the command is the test's args
    Settings = TapSettings

    def run(self, spec: Any, station: Any, record: TestRecord) -> TestRecord:
        settings = spec.settings_as(self.Settings)
        argv = list(spec.test.get("args") or [])
        attachments = Path(spec.attempt_dir) / "attachments"
        out_dir = attachments / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        log_path = attachments / "tap.log"
        record.attachments.append("attachments/tap.log")
        if not argv:
            record.status = "broken"
            _diag(record, "no_command", "test", "the tap runner needs 'args' (the command)")
            return record
        env = {**os.environ, **spec.env, "HILLAB_OUT": str(out_dir)}
        try:
            proc = subprocess.run(
                argv,
                cwd=spec.plan_root,
                env=env,
                capture_output=True,
                text=True,
                timeout=spec.timeout_s,
                check=False,
            )
        except FileNotFoundError as e:
            record.status = "broken"
            _diag(record, "tool_missing", "station", str(e))
            return record
        except subprocess.TimeoutExpired as e:
            log_path.write_text(
                f"$ {shlex.join(argv)}\n{_text(e.stdout)}{_text(e.stderr)}", encoding="utf-8"
            )
            record.status = "failed"
            _diag(record, "timeout", "code", f"no result after {spec.timeout_s:.0f}s")
            return record
        log_path.write_text(f"$ {shlex.join(argv)}\n{proc.stdout}{proc.stderr}", encoding="utf-8")

        if settings.file:
            source = out_dir / settings.file
            if not source.is_file():
                record.status = "broken"
                _diag(record, "no_results", "test", f"$HILLAB_OUT/{settings.file} not written")
                return record
            text = source.read_text(encoding="utf-8")
        else:
            text = proc.stdout
        tap = parse_tap(text, settings.todo)
        record.cases = [CaseRecord(name=str(spec.test.get("id", "tap")), children=tap.cases)]
        return _verdict(record, tap, proc.returncode)


def _text(out: str | bytes | None) -> str:
    return out.decode(errors="replace") if isinstance(out, bytes) else (out or "")


def _verdict(record: TestRecord, tap: Tap, rc: int) -> TestRecord:
    """The attempt's status. The firmware's fault (``code``) is ``failed``; a run that said
    nothing at all is ``broken``, since that's the test's set-up."""
    statuses = {c.status for c in tap.cases}
    if tap.bailed:
        _diag(record, "tap_bailed", "code", f"Bail out! {tap.bailed}")
    if tap.planned is not None and tap.planned != len(tap.cases) and not tap.bailed:
        _diag(record, "tap_plan", "code", f"planned {tap.planned} tests, ran {len(tap.cases)}")
    if not tap.cases and tap.planned is None:
        record.status = "broken"
        _diag(record, "no_results", "test", f"no TAP in the output (exit code {rc})")
    elif tap.bailed or "failed" in statuses or record.diagnoses:
        record.status = "failed"
    elif rc != 0:
        record.status = "failed"
        _diag(record, "command_failed", "code", f"every case passed, but exit code {rc}")
    elif statuses <= {"skipped"}:
        record.status = "skipped"
    else:
        record.status = "passed"
    failed = [c.name for c in tap.cases if c.status == "failed"]
    if failed:
        record.message = f"{len(failed)} of {len(tap.cases)} failed: " + ", ".join(failed[:5])
    return record
