"""The lab's live changes as server-sent events: ``GET /events`` (decision 0023, section 3).

Each connection compares what its caller may see, as the API's own routes show it, from one
moment to the next and sends what changed. Built from the same reads as ``/status``, ``/runs``
and ``/runs/{id}/jobs``, the stream can't show a caller more than those routes would.

Events, each a JSON object:

* ``snapshot``: everything, first on every connection (and every reconnection): ``status``
  (as ``GET /status``), ``runs`` (as ``GET /runs``) and ``jobs`` (each running run's, as
  ``GET /runs/{id}/jobs``).
* ``station``: ``{"id", "station"}``, the station's ``/status`` entry; ``null`` when it's gone.
* ``agent``: ``{"name", "agent"}``, the agent's ``/status`` entry, sent when it changes, and
  at most every :data:`AGENT_REFRESH_S` for its link quality and last contact; ``null`` when gone.
* ``equipment``: ``{"equipment"}``, the shared equipment not ready (as ``/status``), when it
  changes. A station behind it has ``held`` in its own entry.
* ``queue``: ``{"queue", "running", "leases"}`` (and ``share`` with fair share).
* ``run``: ``{"run"}``, a recent run's row, new or changed.
* ``job``: ``{"run_id", "job"}``, a running run's job, new or changed: ``id`` (the plan's job
  key), ``state`` (``running``, ``waiting``, then its status), ``attempt``, ``station`` or
  ``agent`` (the worker or build agent its code runs on, decision 0026; a hardware test on a
  worker has both), and once finished ``reason`` and ``flaky``. From the run's live log (``GET
  /runs/{id}/events``), so only for a caller who sees the whole run.
"""

from __future__ import annotations

import json
from typing import Any

TICK_S = 1.0  # how often a connection looks for changes
AGENT_REFRESH_S = 5.0  # an agent's link quality and last contact, at most this often
KEEPALIVE_S = 15.0  # a comment line, so proxies don't close a quiet stream
RECENT_RUNS = 20

_VOLATILE = ("last_seen_s", "quality")  # an agent's fields that change all the time


def frame(kind: str, data: Any, seq: int | None = None) -> str:
    """One server-sent event."""
    head = f"id: {seq}\n" if seq is not None else ""
    return f"{head}event: {kind}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


def keepalive() -> str:
    return ": keep-alive\n\n"


def _steady(agent: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in agent.items() if k not in _VOLATILE}


class Differ:
    """One connection's view: what changed since the last snapshot it was given."""

    def __init__(self) -> None:
        self.prev: dict[str, Any] | None = None
        self._agent_sent: dict[str, float] = {}

    def changes(self, cur: dict[str, Any], now: float) -> list[tuple[str, Any]]:
        """The events that take the last snapshot to ``cur`` (a ``snapshot`` the first time)."""
        prev, self.prev = self.prev, cur
        if prev is None:
            self._agent_sent = dict.fromkeys(cur["status"].get("agents", {}), now)
            return [("snapshot", cur)]
        out: list[tuple[str, Any]] = []
        ps, cs = prev["status"], cur["status"]

        for sid in sorted(set(ps["stations"]) | set(cs["stations"])):
            if ps["stations"].get(sid) != cs["stations"].get(sid):
                out.append(("station", {"id": sid, "station": cs["stations"].get(sid)}))

        pa, ca = ps.get("agents", {}), cs.get("agents", {})
        for name in sorted(set(pa) | set(ca)):
            old, new = pa.get(name), ca.get(name)
            if new is None:
                if old is not None:
                    out.append(("agent", {"name": name, "agent": None}))
                    self._agent_sent.pop(name, None)
                continue
            due = now - self._agent_sent.get(name, 0.0) >= AGENT_REFRESH_S
            if old is None or _steady(old) != _steady(new) or (due and old != new):
                out.append(("agent", {"name": name, "agent": new}))
                self._agent_sent[name] = now

        if ps.get("equipment") != cs.get("equipment"):  # the pieces not ready, few
            out.append(("equipment", {"equipment": cs.get("equipment", [])}))

        queue = {k: cs.get(k) for k in ("queue", "running", "leases", "share") if k in cs}
        if queue != {k: ps.get(k) for k in queue}:
            out.append(("queue", queue))

        old_runs = {r["id"]: r for r in prev["runs"]}
        for r in reversed(cur["runs"]):  # oldest first, so a client can prepend each
            if old_runs.get(r["id"]) != r:
                out.append(("run", {"run": r}))

        for run_id, jobs in cur["jobs"].items():
            old_jobs = {j["id"]: j for j in prev["jobs"].get(run_id, [])}
            for j in jobs:
                if old_jobs.get(j["id"]) != j:
                    out.append(("job", {"run_id": run_id, "job": j}))
        return out


def live_jobs(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A running run's jobs so far, from its event log: the latest of each."""
    jobs: dict[str, dict[str, Any]] = {}
    for ev in events:
        data = ev.get("data") or {}
        key = data.get("job")
        if not key:
            continue
        j = jobs.setdefault(key, {"id": key})
        kind = ev.get("kind")
        if kind == "job_started":
            j.update(state="running", attempt=data.get("attempt"))
            for k in ("station", "agent"):
                if data.get(k):
                    j[k] = data[k]
        elif kind == "job_worker":  # the worker its test code went to (decision 0026)
            j["agent"] = data.get("agent")
        elif kind == "waiting":
            j.update(state="waiting", detail=data.get("for"))
        elif kind == "job_retry":
            j["retry"] = data.get("why")
        elif kind == "job_finished":
            j.update(
                state=data.get("status"),
                reason=data.get("reason"),
                flaky=data.get("flaky"),
            )
            if data.get("station"):
                j["station"] = data["station"]
    return list(jobs.values())
