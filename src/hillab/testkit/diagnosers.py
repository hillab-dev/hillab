"""Diagnoses: structured explanations that decide ``broken`` (not the code's fault) vs ``failed``.

Built-in diagnosers map driver errors to station-kind diagnoses. Projects add their own with
``@diagnoses(fn)`` on a phase or ``test(..., diagnosers=[fn])``.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass

from hillab.records.models import DiagnosisRecord
from hillab.station.drivers.base import DeviceGone, DriverError, ExpectTimeout
from hillab.station.linux import BootFailed

# driver error code -> (diagnosis code, kind)
STATION_CODES: dict[str, tuple[str, str]] = {
    "flash_failed": ("flash_failed", "station"),
    "erase_failed": ("flash_failed", "station"),
    # Linux boards (decision 0012): the write to the eMMC, or U-Boot before it
    "image_write_failed": ("image_write_failed", "station"),
    "bootloader_timeout": ("bootloader_timeout", "station"),
    "recovery_timeout": ("recovery_timeout", "station"),
    "unexpected_reset": ("unexpected_reset", "station"),
    "reset_failed": ("reset_failed", "station"),
    "power_failed": ("power_failed", "station"),
    "device_gone": ("device_gone", "station"),
    "port_not_enumerating": ("port_not_enumerating", "station"),
    # shared equipment (decision 0039): a hub that hung uhubctl in the kernel, or failed it
    "hub_stuck": ("hub_stuck", "station"),
    "hub_failed": ("hub_failed", "station"),
    "console_open_failed": ("console_open_failed", "station"),
    # an RTT console that never found RTT in the firmware: the image doesn't fit the station
    "no_rtt_block": ("no_rtt_block", "station"),
    "tool_missing": ("tool_missing", "station"),
    "tool_timeout": ("tool_timeout", "station"),
    # a tool stopped by a signal HIL Lab didn't send (drivers.base.killed_by): the host's,
    # not the board's; agent_stopping when it was the agent's own service stopping (a link fault)
    "tool_killed": ("tool_killed", "station"),
    "lease_revoked": ("lease_revoked", "station"),
    # Remote agent (D19): the network or the agent, never the code.
    "agent_unreachable": ("agent_unreachable", "station"),
    "agent_stopping": ("agent_stopping", "station"),
    "agent_error": ("agent_error", "station"),
    "station_busy": ("station_busy", "station"),
    "sim_setup_failed": ("sim_setup_failed", "station"),
    "network_setup_failed": ("network_setup_failed", "station"),
    # dut.shell (decision 0025): the link to the board is the station's; a command that
    # doesn't finish or fails, the code's; asking a node with no shell, the test's
    "ssh_unreachable": ("ssh_unreachable", "station"),
    "shell_timeout": ("shell_timeout", "code"),
    "command_failed": ("command_failed", "code"),
    "no_shell": ("no_shell", "test"),
    "unknown_driver": ("unknown_driver", "test"),
    "bad_config": ("bad_config", "test"),
    "not_supported": ("unsupported_driver_call", "test"),
    "no_console": ("no_console", "test"),
    "no_gpio": ("no_gpio", "test"),
    "gpio_failed": ("gpio_failed", "station"),
    "no_meter": ("no_meter", "test"),
    "meter_failed": ("meter_failed", "station"),
    # No edge from the board: like an expect timeout, the firmware didn't answer.
    "edge_timeout": ("edge_timeout", "code"),
    # The image would lock the part (station/guard.py): the code asked for it.
    "guardrail_refused": ("guardrail_refused", "code"),
    # An image the chip's memory can't hold (probe-rs says so): built for another board.
    "bad_image": ("bad_image", "code"),
}


# Codes the diagnoser itself gives a meaning (below); a driver may not redefine them either.
CORE_CODES = frozenset(
    {
        *STATION_CODES,
        "driver_error",
        "expect_timeout",
        "boot_banner_missing",
        "console_went_silent",
        "assertion_failed",
        "timeout",
        "test_error",
        # an <error> in an imported JUnit file (records/importer.py): kind test, so broken
        "imported_error",
    }
)


def _driver_diagnosis(err: DriverError) -> tuple[str, str]:
    """A driver error's (diagnosis, kind): core codes first, then the raising driver's own table
    (decision 0021), carried by the error from an agent or looked up here; else the station's."""
    if err.code in STATION_CODES:
        return STATION_CODES[err.code]
    if err.diagnosis is not None:
        return err.diagnosis
    from hillab.station.drivers.registry import diagnosis_for

    return diagnosis_for(err.code) or (err.code, "station")


def equipment_of(err: DriverError) -> str | None:
    """The equipment a driver error names, lab-wide: a station the coordinator serves itself
    names it bare (``local/hub:1-1.2``)."""
    from hillab.station.equipment import qualify

    e = getattr(err, "equipment", None)
    if not e:
        return None
    return e if "/" in e else qualify(None, e)


@dataclass
class Diagnosis:
    """What a project diagnoser returns."""

    code: str
    kind: str  # station | code | test | info
    message: str = ""

    def record(self, phase: str | None) -> DiagnosisRecord:
        return DiagnosisRecord(code=self.code, kind=self.kind, message=self.message, phase=phase)  # type: ignore[arg-type]


def diagnose_exception(
    err: BaseException, phase: str, phase_kind: str, console_ever_spoke: bool
) -> DiagnosisRecord:
    """Built-in diagnosis of an exception raised by a phase."""
    if isinstance(err, BootFailed):
        # A Linux boot step that didn't come (dut.boot_to_shell): the lab's, as in ptest, so
        # the job is retried elsewhere and the step's code is kept.
        return DiagnosisRecord(code=err.code, kind="station", message=str(err), phase=phase)
    if isinstance(err, ExpectTimeout):
        if not err.received_any and not console_ever_spoke:
            return DiagnosisRecord(
                code="console_silent", kind="station", message=str(err), phase=phase
            )
        if phase_kind == "setup":
            return DiagnosisRecord(
                code="boot_banner_missing", kind="station", message=str(err), phase=phase
            )
        if err.silent:
            # The console spoke earlier and then went completely silent: a hung firmware looks
            # the same as a target that lost power behind a connected probe. Station-kind, so
            # the job is retried; twice with healthy canaries -> hang_confirmed (decision 0004).
            return DiagnosisRecord(
                code="console_went_silent", kind="station", message=str(err), phase=phase
            )
        return DiagnosisRecord(code="expect_timeout", kind="code", message=str(err), phase=phase)
    if isinstance(err, DeviceGone):
        return DiagnosisRecord(
            code=err.code,
            kind="station",
            message=str(err),
            phase=phase,
            equipment=equipment_of(err),
        )
    if isinstance(err, DriverError):
        code, kind = _driver_diagnosis(err)
        msg = str(err) + (f"\n{err.detail}" if err.detail else "")
        return DiagnosisRecord(
            code=code,
            kind=kind,  # type: ignore[arg-type]
            message=msg,
            phase=phase,
            equipment=equipment_of(err) if kind == "station" else None,
        )
    if isinstance(err, AssertionError):
        return DiagnosisRecord(
            code="assertion_failed",
            kind="code",
            message=str(err) or "assertion failed",
            phase=phase,
        )
    if isinstance(err, TimeoutError):
        kind = "station" if phase_kind == "setup" else "code"
        return DiagnosisRecord(
            code="timeout", kind=kind, message=str(err) or "test timed out", phase=phase
        )  # type: ignore[arg-type]
    tb = "".join(traceback.format_exception(type(err), err, err.__traceback__)[-6:])
    return DiagnosisRecord(
        code="test_error", kind="test", message=f"{type(err).__name__}: {err}\n{tb}", phase=phase
    )


def status_from(diagnoses: list[DiagnosisRecord], any_failure: bool) -> str:
    """``broken`` if any station or test diagnosis, else ``failed`` if anything failed, else ``passed``."""
    if any(d.kind in ("station", "test") for d in diagnoses):
        return "broken"
    if any_failure or any(d.kind == "code" for d in diagnoses):
        return "failed"
    return "passed"
