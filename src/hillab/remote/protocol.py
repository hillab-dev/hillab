"""The remote agent protocol (decisions D18, 0021), shared by ``hillab agent`` and the
coordinator.

* **One generic call per slot** (decision 0021): ``POST /leases/{lease}/nodes/{role}/call``
  with ``{"slot", "op", "args", "kwargs"}`` runs a slot's method (``slots.REMOTE``) on the
  agent's own :class:`~hillab.station.handle.Node`, so guardrails, console handover around
  power cycles and the shared-port dance happen where the board is.
  ``POST /leases/{lease}/instruments/{id}/call`` with ``{"op", "args", "kwargs"}`` does the
  same for an instrument. Results are JSON; meter samples cross as float32.
  The node's own operations keep their routes: ``.../nodes/{role}/oeqa``, ``.../self_check``.
* **Streams** (``/leases/{lease}/streams/{kind}/{name}``), a WebSocket each; ``console`` is the
  first kind (``.../console/{role}`` is a device's default console, ``.../console/{role}/{name}``
  a named one, decision 0045): console text from the agent (everything since the lease began, then live), bytes
  to send from the coordinator. The coordinator's console keeps the buffer, so ``expect`` and
  the console log work as locally.
* **Artifacts by hash**: ``HEAD``/``PUT /artifacts/{sha256}``; a flash names files by hash, and the
  agent keeps a cache.
* **Leases and heartbeats**: the coordinator leases a station for a job and heartbeats it every
  :data:`HEARTBEAT_S`. With no heartbeat for :data:`LOST_S` the agent runs station teardown and
  frees the station on its own (D19). The agent registers with the coordinator (an ``agent``
  token) and re-registers every :data:`HEARTBEAT_S` as its own heartbeat; its profile lists the
  drivers it has, and a station naming one it lacks doesn't fit there (decision 0021).

Driver errors cross the wire as ``{"error": {"type", "code", "message", "detail", ...}}`` and are
raised again on the coordinator as the same exception types, so diagnoses don't change. A
coordinator that can't reach the agent raises ``agent_unreachable`` (a station diagnosis).
"""

from __future__ import annotations

import os
from typing import Any

from hillab.station.drivers.base import (
    DeviceGone,
    DriverError,
    ExpectTimeout,
    NotSupported,
)

PROTOCOL_VERSION = 3  # 2: the generic call and streams (0021); 3: streamed, resumable uploads
# and the tunnel's ping frame (0022)
# D19: no heartbeat for LOST_S and the other side is gone. HILLAB_AGENT_LOST_S shortens it for
# tests (the test process is a child of the coordinator, so it has to be the environment).
LOST_S = float(os.environ.get("HILLAB_AGENT_LOST_S") or 15.0)
HEARTBEAT_S = min(5.0, LOST_S / 3)
# After the coordinator restarts, an agent it knows has RECONNECT_FACTOR times LOST_S (60 s) to
# register again before it's lost. Its first reconnect can hang on a proxy until it times out
# (15 s), so agents are back after 21 to 24 s (bench, Dec 2026): with LOST_S alone every restart
# made healthy stations suspect.
RECONNECT_FACTOR = 4


def consoles_apart(station: dict[str, Any]) -> dict[str, Any]:
    """Take a station's named consoles (decision 0045) out of its JSON, leaving each device its
    default one as ``console``. Returns them by role. They cross in a field of their own, which an
    earlier release passes over: it would refuse a key it doesn't know in a device, and with it
    every station of that agent."""
    apart = {}
    for device in station.get("devices") or []:
        named = device.pop("consoles", None)
        if named:
            apart[device["role"]] = named
            default = next(c for c in named.values() if c.get("default"))
            own = ("default", "board_powered")
            device["console"] = {k: v for k, v in default.items() if k not in own}
    return apart


def consoles_back(station: dict[str, Any], apart: dict[str, Any] | None) -> dict[str, Any]:
    """The station with the named consoles ``consoles_apart`` took out of it."""
    if not apart:
        return station
    devices = [
        {**d, "console": None, "consoles": apart[d["role"]]} if d.get("role") in apart else d
        for d in station.get("devices") or []
    ]
    return {**station, "devices": devices}


def error_json(err: BaseException) -> dict[str, Any]:
    if isinstance(err, AgentUnreachable):  # the coordinator's station proxy lost the agent
        kind = "AgentUnreachable"
    elif isinstance(err, ExpectTimeout):
        kind = "ExpectTimeout"
    elif isinstance(err, DeviceGone):
        kind = "DeviceGone"
    elif isinstance(err, NotSupported):
        kind = "NotSupported"
    elif isinstance(err, DriverError):
        kind = "DriverError"
    else:
        kind = "Exception"
    out = {
        "type": kind,
        "code": getattr(err, "code", "agent_error"),
        "message": str(err),
        "detail": getattr(err, "detail", None),
    }
    if isinstance(err, DriverError) and err.equipment:
        out["equipment"] = err.equipment
    if isinstance(err, DriverError):
        # a driver's own code, mapped here where the driver is (decision 0021): the
        # coordinator may not have it installed
        from hillab.station.drivers.registry import diagnosis_for

        diagnosis = err.diagnosis or diagnosis_for(err.code)
        if diagnosis is not None:
            out["diagnosis"] = list(diagnosis)
    return out


def raise_error(e: dict[str, Any], agent: str | None = None) -> None:
    """Raise what an agent's error says. ``agent``: its name, which an equipment id it names
    gets in front (``pi/hub:1-1.2``), unless it has one already (through a station proxy)."""
    kind, code, message, detail = (
        e.get("type"),
        e.get("code"),
        e.get("message", ""),
        e.get("detail"),
    )
    equipment = e.get("equipment") if isinstance(e.get("equipment"), str) else None
    # a station the coordinator serves itself has no agent: its stays bare (``local/`` later)
    if equipment and "/" not in equipment and agent and "/" not in agent:
        equipment = f"{agent}/{equipment}"
    if kind == "AgentUnreachable":
        raise AgentUnreachable(message, detail=detail)
    if kind == "DeviceGone":
        raise DeviceGone(message, code=code or "device_gone", detail=detail, equipment=equipment)
    if kind == "NotSupported":
        raise NotSupported(message)
    if kind in ("DriverError", "ExpectTimeout"):
        err = DriverError(message, code=code, detail=detail, equipment=equipment)
        mapped = e.get("diagnosis")
        if isinstance(mapped, list) and len(mapped) == 2:
            err.diagnosis = (str(mapped[0]), str(mapped[1]))
        raise err
    # An agent bug: not the station's fault, not the code's.
    raise DriverError(f"agent error: {message}", code="agent_error", detail=detail)


class AgentUnreachable(DriverError):
    code = "agent_unreachable"

    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message, code="agent_unreachable", detail=detail)


# Secrets for one attempt (decision 0016, section 5.2): the job body's own field, never in
# ``env`` or the spec; a worker takes it out of the body before storing the job.
SECRETS = "secrets"


class JobError(Exception):
    """A worker refused or failed a job request (``status``: the HTTP status; ``code``: a
    stable code the coordinator acts on, ``secrets_refused`` say)."""

    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
