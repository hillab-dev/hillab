"""``hillab agent``: serve a bench host's stations to a coordinator over the network (M5).

The agent owns its stations' host-wide locks, opens them for a coordinator's lease, runs every
node operation through its own :class:`~hillab.station.handle.Node`, streams consoles, keeps
flashed artifacts by hash, and runs station teardown itself when a lease ends or its heartbeats
stop (D19). Canaries run here too. See :mod:`hillab.remote.protocol`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import shutil
import threading
import time
import traceback
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

from hillab.remote.protocol import (
    HEARTBEAT_S,
    LOST_S,
    PROTOCOL_VERSION,
    consoles_apart,
    error_json,
)
from hillab.station.drivers.base import (
    ActionLog,
    DriverError,
    FlashImage,
    NotSupported,
    described,
)
from hillab.station.handle import StationHandle, open_station
from hillab.station.inventory import Inventory, Station
from hillab.station.lock import StationBusy, StationLock
from hillab.util.asgi import ReadBeforeAnswer
from hillab.util.hostos import clock_id
from hillab.util.ids import new_id

log = logging.getLogger("hillab.agent")

SHA256 = 64
# How long a tool killed from outside (``tool_killed``) waits for the agent's own stop to show:
# systemd's SIGTERM reaches the agent and its tools at the same instant (KillMode=control-group),
# and the tool's failure can come back before the signal handler has run.
STOP_SEEN_S = 3.0


@dataclass
class AgentSession:
    """The agent's end of a coordinator's lease on one of its stations (decision 0020,
    section 5): the open handle and the station's lock, until the lease ends or its heartbeats
    stop. ``id`` is the agent's own: one index lease can hold several stations on one agent."""

    id: str
    token: str
    station: Station
    lock: StationLock
    handle: StationHandle
    workdir: Path
    beat: float = field(default_factory=time.monotonic)
    # One board operation (power, flash, reset...) at a time. gpio and meter calls run alongside
    # them, as on a local station (a monitor reads the meter while the phase uses the console).
    ops: threading.Lock = field(default_factory=threading.Lock)
    _inflight: int = 0
    _idle: threading.Condition = field(default_factory=threading.Condition)

    @contextlib.contextmanager
    def operation(self, op: str) -> Iterator[None]:
        concurrent = op.startswith(("gpio/", "meter/"))
        with contextlib.nullcontext() if concurrent else self.ops:
            with self._idle:
                self._inflight += 1
            try:
                yield
            finally:
                with self._idle:
                    self._inflight -= 1
                    self._idle.notify_all()

    def wait_idle(self, timeout: float = 60.0) -> None:
        """Wait for operations in flight (the caller holds ``ops``, so no board op starts)."""
        with self._idle:
            self._idle.wait_for(lambda: self._inflight == 0, timeout)


PROFILE_S = 600.0  # how often an agent probes its host again


class AgentError(Exception):
    def __init__(self, status: int, message: str, error: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.error = error or {"type": "AgentError", "code": "agent_error", "message": message}


class Agent:
    def __init__(
        self,
        inventory: Inventory,
        home: Path,
        locks: Path,
        *,
        name: str,
        key: str | None = None,
        lost_s: float = LOST_S,
        jobs: Any = None,  # AgentJobs: whole jobs, for an agent that offers builds
    ):
        self.inventory = inventory
        for line in getattr(inventory, "warnings", []):
            log.warning("inventory: %s", line)
        self.home = home
        self.locks = locks
        self.name = name
        self.key = key or secrets.token_urlsafe(32)  # the coordinator's key for calling us
        self.lost_s = lost_s
        self.leases: dict[str, AgentSession] = {}
        self._closing: set[str] = set()  # stations whose lease is being torn down
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # set by the service's signal handler on SIGTERM, before in-flight requests finish
        self.stopping = threading.Event()
        self.artifacts = home / "artifacts"
        from hillab.remote.artifacts import Store

        self.store = Store(self.artifacts)  # streamed, resumable uploads (decision 0022)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.started_at = time.time()
        self._profile: dict[str, Any] | None = None
        self._profiled_at = 0.0
        self.jobs = jobs
        from hillab.station.equipment import Watch

        self._watch = Watch()  # what's seen of the shared equipment (decision 0039)

    # ------------------------------------------------------------------ auth
    def check_key(self, presented: str | None) -> None:
        if not presented or not hmac.compare_digest(presented, self.key):
            raise AgentError(401, "bad or missing agent key")

    def lease_for(self, lease_id: str, presented: str | None) -> AgentSession:
        lease = self.leases.get(lease_id)
        if lease is None:
            raise AgentError(
                410,
                f"no lease {lease_id} (ended, or expired after {self.lost_s:g}s without heartbeats)",
            )
        ok = presented is not None and (
            hmac.compare_digest(presented, lease.token) or hmac.compare_digest(presented, self.key)
        )
        if not ok:
            raise AgentError(401, "bad or missing lease token")
        return lease

    # ------------------------------------------------------------------ info
    def info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "protocol": PROTOCOL_VERSION,
            "version": _version(),
            **stations_json(self.inventory.stations),
            "leases": {lid: lz.station.qualified_id for lid, lz in self.leases.items()},
            "busy": self.busy(),
            "profile": self.profile(),
            "equipment": self.equipment(),
            # idle, powered stations whose board is off the USB bus now: the coordinator
            # makes them suspect (after its grace) rather than wait for a job to find out
            "absent": self.absent(),
            # a worker (decision 0011): the systems it builds, the work dirs it holds
            # a worker (decision 0015): the jobs it takes, besides builds
            **(
                {
                    "builds": self.jobs.offers,
                    "holds": self.jobs.holds(),
                    "runs": self.jobs.runs,
                    **(
                        {"sandbox": self.jobs.sandbox.engine_name}
                        if self.jobs.sandbox is not None
                        else {}
                    ),
                    **({"untrusted_only": True} if self.jobs.untrusted_only else {}),
                    # it takes secrets for trusted attempts (decision 0016)
                    "secrets": self.jobs.takes_secrets(),
                }
                if self.jobs is not None
                else {}
            ),
        }

    def absent(self) -> dict[str, str]:
        try:
            busy = {lz.station.qualified_id for lz in list(self.leases.values())}
            busy |= set(self._closing) | set(self.busy())
            from hillab.station.presence import check

            return check(self.inventory.stations, busy)
        except Exception:  # pragma: no cover - a check that can't run says nothing
            return {}

    def equipment(self) -> list[dict[str, Any]]:
        """The shared equipment its stations depend on (decision 0039), from their drivers'
        settings and the inventory: nothing is opened."""
        from hillab.station.equipment import of_inventory

        try:
            # what's seen of each now: the coordinator sees it go and come back (decision 0039)
            return self._watch.report(self.inventory.stations, of_inventory(self.inventory))
        except Exception as e:  # never in the way of registering
            log.warning("can't work out this host's equipment: %s", e)
            return []

    def check_equipment(self, piece: str) -> dict[str, Any]:
        """A piece's check, which switches nothing (decision 0039)."""
        from hillab.station.equipment import check, parse

        try:
            parse(piece)
        except ValueError as e:
            raise AgentError(400, str(e)) from e
        ok, message = check(self.inventory.stations, piece, self.inventory.equipment)
        return {"ok": ok, "message": message}

    def profile(self) -> dict[str, Any]:
        """What this host has (decision 0009): probed at start and every PROFILE_S, so a tool
        installed or a probe plugged in shows up without a restart."""
        if self._profile is None or time.monotonic() - self._profiled_at > PROFILE_S:
            from hillab import placement
            from hillab.station.drivers import station_requirements

            tools = [
                r.value
                for st in self.inventory.stations
                for r in station_requirements(st)
                if r.axis == "tool"
            ]
            try:
                self._profile = placement.probe_profile(tools)
            except Exception as e:  # a probe must never stop registration
                log.warning("can't probe this host's profile: %s", e)
                self._profile = self._profile or {}
            # the drivers it has (decision 0021): a station naming another doesn't fit here
            self._profile = {**self._profile, "drivers": self._drivers()}
            self._profiled_at = time.monotonic()
        return self._profile

    def _drivers(self) -> list[str]:
        """``slot.name`` of every driver installed here, and of the ``module:Class`` drivers its
        inventory names that load."""
        from hillab.station.drivers import registry, station_requirements

        have = {f"{d.slot}.{d.name}" for d in registry.drivers()}
        for st in self.inventory.stations:
            for r in station_requirements(st):
                slot, _, name = r.value.partition(".")
                if r.axis == "driver" and ":" in name and registry.lookup(slot, name) is not None:
                    have.add(r.value)
        return sorted(have)

    def busy(self) -> list[str]:
        """Stations locked by something else on this host (its own daemon, `lab lease`)."""
        mine = {lz.station.qualified_id for lz in list(self.leases.values())} | set(self._closing)
        out = []
        for st in self.inventory.stations:
            if st.qualified_id in mine:
                continue
            try:
                StationLock(self.locks, st.qualified_id).acquire().release()
            except StationBusy:
                out.append(st.qualified_id)
        return out

    # ------------------------------------------------------------------ leases
    def lease(self, station: str, holder: str = "coordinator") -> dict[str, Any]:
        try:
            st = self.inventory.get(station)
        except KeyError as e:
            raise AgentError(404, str(e)) from e
        lock = StationLock(self.locks, st.qualified_id)
        try:
            lock.acquire()
        except StationBusy as e:
            raise AgentError(
                409, str(e), {"type": "DriverError", "code": "station_busy", "message": str(e)}
            ) from e
        lid = new_id("lease")
        workdir = self.home / "leases" / lid
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            handle = open_station(
                st, attachments=workdir, actions=ActionLog(path=workdir / "driver-actions.log")
            )
        except DriverError as e:
            lock.release()
            raise AgentError(424, str(e), error_json(e)) from e
        except Exception as e:
            lock.release()
            raise AgentError(500, f"opening {st.qualified_id}: {e}") from e
        lease = AgentSession(lid, secrets.token_urlsafe(24), st, lock, handle, workdir)
        with self._lock:
            self.leases[lid] = lease
        log.info("lease %s: %s for %s", lid, st.qualified_id, holder)
        return {
            "lease_id": lid,
            "token": lease.token,
            "station": st.qualified_id,
            "clock": clock_id(),  # whose clock this lease's times are on (util/hosttime.py)
        }

    def heartbeat(self, lease: AgentSession) -> None:
        lease.beat = time.monotonic()

    def end(self, lease_id: str, why: str) -> dict[str, Any]:
        """Close the station, run station teardown, free the lock."""

        with self._lock:
            lease = self.leases.pop(lease_id, None)
            if lease is not None:
                self._closing.add(lease.station.qualified_id)  # ours until the lock is free
        if lease is None:
            raise AgentError(410, f"no lease {lease_id}")
        try:
            return self._end(lease, lease_id, why)
        finally:
            self._closing.discard(lease.station.qualified_id)

    def _end(self, lease: AgentSession, lease_id: str, why: str) -> dict[str, Any]:
        from hillab.sched.executor import station_teardown

        with lease.ops:  # wait for operations in flight
            lease.wait_idle()
            try:
                lease.handle.close()
            except Exception:  # pragma: no cover - closing must not stop teardown
                log.warning("lease %s: close: %s", lease_id, traceback.format_exc())
            ok, message, code, equipment = station_teardown(lease.station, lease.workdir)
            lease.lock.release()
        log.info(
            "lease %s on %s ended (%s): teardown %s",
            lease_id,
            lease.station.qualified_id,
            why,
            "ok" if ok else message,
        )
        actions = ""
        for name in ("driver-actions.log", "station-teardown.log"):
            with contextlib.suppress(OSError):
                actions += (lease.workdir / name).read_text(errors="replace", encoding="utf-8")
        shutil.rmtree(lease.workdir, ignore_errors=True)
        return {
            "ok": ok,
            "message": message,
            "actions": actions,
            "code": code,
            "equipment": equipment,
        }

    def teardown_station(self, station: str) -> dict[str, Any]:
        """End whatever lease holds the station (the coordinator gave up on it), or tear it down."""
        from hillab.sched.executor import station_teardown

        try:
            st = self.inventory.get(station)
        except KeyError as e:
            raise AgentError(404, str(e)) from e
        for lid, lz in list(self.leases.items()):
            if lz.station.qualified_id == st.qualified_id:
                return self.end(lid, "teardown requested")
        try:
            lock = StationLock(self.locks, st.qualified_id).acquire()
        except StationBusy as e:
            raise AgentError(409, str(e)) from e
        workdir = self.home / "teardown" / new_id("lease")
        try:
            ok, message, code, equipment = station_teardown(st, workdir)
            actions = ""
            with contextlib.suppress(OSError):
                actions = (workdir / "station-teardown.log").read_text(
                    errors="replace", encoding="utf-8"
                )
        finally:
            lock.release()
            shutil.rmtree(workdir, ignore_errors=True)
        return {
            "ok": ok,
            "message": message,
            "actions": actions,
            "code": code,
            "equipment": equipment,
        }

    def expire(self) -> list[str]:
        now = time.monotonic()
        stale = [lid for lid, lz in list(self.leases.items()) if now - lz.beat > self.lost_s]
        for lid in stale:
            log.warning("lease %s: no heartbeat for %.0fs: tearing down", lid, self.lost_s)
            with contextlib.suppress(AgentError):
                self.end(lid, "heartbeats stopped")
        return stale

    # ------------------------------------------------------------------ node operations
    def node_op(self, lease: AgentSession, role: str, op: str, body: dict[str, Any]) -> Any:
        """The node's own operations, beside the slots' generic call: Yocto's exported tests
        and the self-check."""
        try:
            node = lease.handle.node(role)
        except KeyError as e:
            raise AgentError(404, str(e)) from e
        with lease.operation(op):
            lease.beat = time.monotonic()  # an operation is as good as a heartbeat
            try:
                if op == "oeqa":  # Yocto's exported tests, run here: the board's link is here
                    image = self._image(lease, body)
                    export = image.files.get("testexport.tar.gz")
                    if export is None:
                        raise AgentError(400, "oeqa needs testexport.tar.gz")
                    return node.oeqa(
                        export,
                        [str(s) for s in body.get("suites") or []],
                        float(body.get("timeout") or 1800),
                        lease.workdir / "oetest",
                    )
                if op == "self_check":
                    return [list(c) for c in node.self_check()]
                if op == "identify":  # which port is its console: the ports are here
                    from hillab.station.identify import LISTEN_S, identify, other_devices

                    st = lease.station
                    return identify(
                        node,
                        next(d for d in st.devices if d.role == role),
                        other_devices(st, role, self.inventory.stations),
                        float(body.get("seconds") or LISTEN_S),
                    )
                if op == "shell":  # dut.shell (decision 0025): the board's link is here
                    return self._shell(lease, node, body)
            except DriverError as e:
                raise AgentError(424, str(e), error_json(e)) from e
            finally:
                lease.beat = time.monotonic()
        raise AgentError(404, f"no operation {op!r}")

    def _shell(self, lease: AgentSession, node: Any, body: dict[str, Any]) -> Any:
        action = str(body.get("action"))
        timeout = float(body.get("timeout") or 60)
        if action == "run":
            r = node.shell.run(str(body.get("command")), timeout)
            return {"rc": r.rc, "output": r.output, "via": node.shell.via}
        if action == "put":
            image = self._image(lease, body)
            local = image.files.get("file")
            if local is None:
                raise AgentError(400, "shell put needs its file")
            node.shell.put(local, str(body.get("remote")), timeout)
            return {"via": node.shell.via}
        if action == "get":
            import base64

            data = node.shell.get(str(body.get("remote")), timeout)
            return {"data": base64.b64encode(data).decode(), "via": node.shell.via}
        raise AgentError(404, f"no shell action {action!r}")

    def call(self, lease: AgentSession, role: str, body: dict[str, Any]) -> Any:
        """A slot's method on a node (decision 0021): ``{"slot", "op", "args", "kwargs"}``.
        Only the methods ``slots.REMOTE`` lists run. The node, not the bare driver, takes them:
        guardrails, the console's handover around power cycles and the shared-port dance
        happen here, where the board is."""
        from hillab.station.drivers.slots import REMOTE

        slot, op = str(body.get("slot")), str(body.get("op"))
        if op not in REMOTE.get(slot, ()):
            raise AgentError(404, f"no remote operation {slot}.{op}")
        try:
            node = lease.handle.node(role)
        except KeyError as e:
            raise AgentError(404, str(e)) from e
        args, kwargs = list(body.get("args") or []), dict(body.get("kwargs") or {})
        with lease.operation(f"{slot}/{op}"):
            lease.beat = time.monotonic()
            try:
                if slot == "flash":
                    if op == "flash":  # the image crosses as digests of files uploaded first
                        node.flash(self._image(lease, kwargs))
                        return None
                    if op == "device_id":
                        return node.dut_id
                    return getattr(node, op)()
                from hillab.station.drivers.slots import SLOTS

                target = getattr(node, SLOTS[slot].handle or slot)
                return _wire(getattr(target, op)(*args, **kwargs))
            except DriverError as e:
                if self._stopped(e.code == "tool_killed"):  # as in canary(): the stop's
                    stopped = DriverError(
                        f"agent {self.name} stopped during {slot}.{op} ({e})",
                        code="agent_stopping",
                        detail=e.detail,
                    )
                    raise AgentError(424, str(stopped), error_json(stopped)) from e
                raise AgentError(424, str(e), error_json(e)) from e
            except TypeError as e:  # arguments the method doesn't take
                raise AgentError(400, f"{slot}.{op}: {e}") from e
            finally:
                lease.beat = time.monotonic()

    def instrument_call(self, lease: AgentSession, inst_id: str, body: dict[str, Any]) -> Any:
        """An instrument's method (decision 0021): a meter's, or what a plain instrument's
        driver offers (``slots.instrument_ops``)."""
        from hillab.station.drivers.slots import REMOTE, instrument_ops

        found = [
            n.instruments[inst_id]
            for n in lease.handle.nodes.values()
            if inst_id in getattr(n, "instruments", {})
        ]
        if not found:
            raise AgentError(404, f"no instrument {inst_id!r} on this station")
        inst = found[0]
        op = str(body.get("op"))
        # its kind is the inventory's, not the class's (a module:Class meter may not declare one)
        kind = next((i.kind for i in lease.station.instruments if i.id == inst_id), "instrument")
        allowed = REMOTE["meter"] if kind == "meter" else ()
        allowed = allowed or instrument_ops(type(inst))
        if op not in allowed:
            raise AgentError(404, f"instrument {inst_id!r} has no remote operation {op!r}")
        args, kwargs = list(body.get("args") or []), dict(body.get("kwargs") or {})
        with lease.operation(f"instrument/{inst_id}/{op}"):
            lease.beat = time.monotonic()
            try:
                return _wire(getattr(inst, op)(*args, **kwargs))
            except DriverError as e:
                raise AgentError(424, str(e), error_json(e)) from e
            except TypeError as e:
                raise AgentError(400, f"{inst_id}.{op}: {e}") from e
            finally:
                lease.beat = time.monotonic()

    def _image(self, lease: AgentSession, body: dict[str, Any]) -> FlashImage:
        files: dict[str, Path] = {}
        dest = lease.workdir / "artifact"
        for rel, digest in (body.get("files") or {}).items():
            src = self.artifact_path(digest)
            if not src.exists():
                raise AgentError(409, f"artifact {digest[:12]} ({rel}) not uploaded")
            out = (dest / rel).resolve()
            if dest.resolve() not in out.parents:
                raise AgentError(400, f"bad artifact path {rel!r}")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
            files[rel] = out
        return FlashImage(artifact=body.get("artifact"), files=files)

    # ------------------------------------------------------------------ artifacts
    def artifact_path(self, digest: str) -> Path:
        if len(digest) != SHA256 or any(c not in "0123456789abcdef" for c in digest):
            raise AgentError(400, "artifacts are named by their sha256 (64 hex digits)")
        return self.artifacts / digest[:2] / digest

    def put_artifact(self, digest: str, data: bytes) -> None:
        """A whole artifact at once (tests, small files); uploads go through ``store``."""
        if hashlib.sha256(data).hexdigest() != digest:
            raise AgentError(400, "content doesn't match its sha256")
        path = self.artifact_path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def _stopped(self, killed: bool) -> bool:
        """Whether a failure just now is the agent's stop: it is stopping, or a tool killed from
        outside (``killed``) sees the stop within ``STOP_SEEN_S``. The failure comes first when
        systemd signals the agent and its tools at once; without a stop by then, the kill was
        someone else's (``tool_killed`` stands)."""
        if self.stopping.is_set() or self._stop.is_set():
            return True
        if not killed:
            return False
        deadline = time.monotonic() + STOP_SEEN_S
        while time.monotonic() < deadline:
            if self.stopping.wait(0.05) or self._stop.is_set():
                return True
        return False

    # ------------------------------------------------------------------ stations
    def canary(self, station: str) -> dict[str, Any]:
        """Run the canary (and station teardown) on a free station."""
        from hillab.sched.executor import station_teardown
        from hillab.station.canary import CanaryResult, run_canary

        try:
            st = self.inventory.get(station)
        except KeyError as e:
            raise AgentError(404, str(e)) from e
        # A lease whose heartbeats stopped still holds the lock until the expiry loop runs: after
        # a link outage the coordinator's canary can arrive first (bench, Dec 16 2026: it found
        # the station "held by" this agent and the board was quarantined). End those first.
        self.expire()
        try:
            lock = StationLock(self.locks, st.qualified_id).acquire()
        except StationBusy as e:
            raise AgentError(409, str(e)) from e
        try:
            workdir = (
                self.home
                / "canary"
                / st.qualified_id.replace("/", "__")
                / str(int(time.time() * 1000))
            )
            res = run_canary(st, workdir)
            if not res.ok and self._stopped(res.code == "tool_killed"):
                # stopping: the service's SIGTERM reached the flash tool too, so the failure
                # is the restart's, not the board's (the coordinator doesn't count it)
                res = CanaryResult(
                    False,
                    f"agent {self.name} stopped during the canary ({res.message})",
                    res.duration_s,
                    "agent_stopping",
                )
            station_teardown(st, workdir)
            actions = ""
            for name in ("driver-actions.log", "station-teardown.log"):
                with contextlib.suppress(OSError):
                    actions += (workdir / name).read_text(errors="replace", encoding="utf-8")
        finally:
            lock.release()
        shutil.rmtree(workdir, ignore_errors=True)
        return {
            "ok": res.ok,
            "message": res.message,
            "duration_s": res.duration_s,
            "code": res.code,
            "equipment": res.equipment,
            "actions": actions,
        }

    # ------------------------------------------------------------------ loops
    def start_expiry(self) -> None:
        def loop() -> None:
            while not self._stop.wait(1.0):
                try:
                    self.expire()
                except Exception:  # pragma: no cover
                    log.error("expiry: %s", traceback.format_exc())

        threading.Thread(target=loop, name="lease-expiry", daemon=True).start()

    def start_clean_up(self, home: Any, cfg: Any) -> None:
        """Old artifacts go once a day: those sent here, and a worker's own (decision 0044)."""
        from hillab.build import retention

        threading.Thread(
            target=retention.loop, args=(home, cfg, self._stop), name="artifacts", daemon=True
        ).start()

    def start_registration(
        self, coordinator: str, token: str, advertise: str, http: Any = None
    ) -> None:
        """Register with the coordinator now and every HEARTBEAT_S (that's the agent's heartbeat)."""
        from hillab.util.http import call, urllib_http

        send = http or urllib_http
        url = coordinator.rstrip("/") + "/agents/register"

        def loop() -> None:
            ok_before: bool | None = None
            while True:
                body = {"name": self.name, "url": advertise, "key": self.key, **self.info()}
                try:
                    call(send, "POST", url, {"Authorization": f"Bearer {token}"}, body)
                    if ok_before is not True:
                        log.info("registered with %s as %s (%s)", coordinator, self.name, advertise)
                    ok_before = True
                except Exception as e:
                    if ok_before is not False:
                        log.warning("can't register with %s: %s (retrying)", coordinator, e)
                    ok_before = False
                if self._stop.wait(HEARTBEAT_S):
                    return

        threading.Thread(target=loop, name="register", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for lid in list(self.leases):
            with contextlib.suppress(AgentError):
                self.end(lid, "agent stopping")


def station_json(st: Station) -> dict[str, Any]:
    d = st.model_dump(mode="json")
    d["lab"] = st.lab
    for device in d["devices"]:
        # a coordinator of an earlier release refuses keys it doesn't know, so an agent upgraded
        # first would be turned away for a setting no board of its uses
        if device.get("boot") is None:
            device.pop("boot", None)
        if device.get("consoles") is None:
            device.pop("consoles", None)
        device.pop("probe", None)  # only the host it's attached to needs it
    return d


def stations_json(stations: list[Station]) -> dict[str, Any]:
    """What an agent registers about its stations: ``stations``, and ``consoles``, their named
    ones, for a coordinator that knows them (``protocol.consoles_apart``)."""
    sent = [station_json(s) for s in stations]
    apart = {
        s.qualified_id: named
        for s, d in zip(stations, sent, strict=True)
        if (named := consoles_apart(d))
    }
    return {"stations": sent, **({"consoles": apart} if apart else {})}


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("hillab")
    except PackageNotFoundError:  # pragma: no cover
        return "0.0.0"


# ---------------------------------------------------------------------- HTTP
def create_agent_app(agent: Agent) -> Any:
    app = FastAPI(title="HIL Lab agent", version=str(PROTOCOL_VERSION))
    app.add_middleware(ReadBeforeAnswer)

    @app.exception_handler(AgentError)
    def _agent_error(_: Request, e: AgentError) -> JSONResponse:
        return JSONResponse({"error": e.error}, status_code=e.status)

    def bearer(request: Request | WebSocket) -> str | None:
        h = request.headers.get("authorization") or ""
        return h[7:] if h.lower().startswith("bearer ") else None

    @app.get("/info")
    def info(request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return agent.info()

    @app.post("/equipment/check")
    async def equipment_check(request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        body = await request.json()
        return await asyncio.to_thread(agent.check_equipment, str(body.get("id") or ""))

    @app.post("/leases", status_code=201)
    async def lease(request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        body = await request.json()
        return await asyncio.to_thread(
            agent.lease, body["station"], body.get("holder", "coordinator")
        )

    @app.post("/leases/{lease_id}/heartbeat")
    def heartbeat(lease_id: str, request: Request) -> dict[str, Any]:
        agent.heartbeat(agent.lease_for(lease_id, bearer(request)))
        return {"ok": True}

    @app.post("/leases/{lease_id}/end")
    def end(lease_id: str, request: Request) -> dict[str, Any]:
        agent.lease_for(lease_id, bearer(request))
        return agent.end(lease_id, "ended by the coordinator")

    @app.post("/leases/{lease_id}/nodes/{role}/call")
    async def call(lease_id: str, role: str, request: Request) -> dict[str, Any]:
        lease = agent.lease_for(lease_id, bearer(request))
        raw = await request.body()
        body = json.loads(raw) if raw else {}
        return {"result": await asyncio.to_thread(agent.call, lease, role, body)}

    @app.post("/leases/{lease_id}/instruments/{inst_id}/call")
    async def instrument_call(lease_id: str, inst_id: str, request: Request) -> dict[str, Any]:
        lease = agent.lease_for(lease_id, bearer(request))
        raw = await request.body()
        body = json.loads(raw) if raw else {}
        return {"result": await asyncio.to_thread(agent.instrument_call, lease, inst_id, body)}

    @app.post("/leases/{lease_id}/nodes/{role}/{op:path}")
    async def node_op(lease_id: str, role: str, op: str, request: Request) -> dict[str, Any]:
        lease = agent.lease_for(lease_id, bearer(request))
        raw = await request.body()
        body = json.loads(raw) if raw else {}
        result = await asyncio.to_thread(agent.node_op, lease, role, op, body)
        return {"result": result}

    @app.head("/artifacts/{digest}")
    def has_artifact(digest: str, request: Request) -> Response:
        from hillab.remote.artifacts import OFFSET_HEADER

        agent.check_key(bearer(request)) if not _lease_token_ok(agent, bearer(request)) else None
        agent.artifact_path(digest)  # checks the name
        have = agent.store.offset(digest)
        if have is None:
            return Response(status_code=200)
        return Response(status_code=404, headers={OFFSET_HEADER: str(have)})

    @app.put("/artifacts/{digest}", status_code=201)
    async def put_artifact(digest: str, request: Request) -> Response:
        """Streamed to disk; resumable with ``Content-Range`` (decision 0022, section 5)."""
        from hillab.remote.artifacts import OFFSET_HEADER, UploadError, parse_range

        if not _lease_token_ok(agent, bearer(request)):
            agent.check_key(bearer(request))
        agent.artifact_path(digest)  # checks the name
        length = request.headers.get("content-length")
        try:
            start, total = parse_range(
                request.headers.get("content-range"), int(length) if length else None
            )
            agent.store.prune()
            left = await agent.store.receive(digest, start, total, request.stream())
        except UploadError as e:
            headers = {OFFSET_HEADER: str(e.offset)} if e.offset is not None else {}
            return JSONResponse(
                {"error": {"message": str(e)}}, status_code=e.status, headers=headers
            )
        if left is not None:  # the sender stopped early: where to go on from
            return JSONResponse(
                {"error": {"message": f"incomplete: resume from byte {left}"}},
                status_code=409,
                headers={OFFSET_HEADER: str(left)},
            )
        return JSONResponse({"ok": True}, status_code=201)

    @app.get("/artifacts/{digest}")
    def get_artifact(digest: str, request: Request) -> Response:
        """A file of a build this agent ran, for the coordinator's store."""
        agent.check_key(bearer(request))
        agent.artifact_path(digest)  # checks the name
        path = agent.jobs.artifact(digest) if agent.jobs is not None else None
        if path is None:
            raise AgentError(404, f"no artifact {digest[:12]} here")
        return FileResponse(path, media_type="application/octet-stream")

    def _jobs() -> Any:
        if agent.jobs is None:
            raise AgentError(404, "this agent runs no jobs (start it with --builds or --runs)")
        return agent.jobs

    def _job_call(fn: Any, *args: Any) -> Any:
        from hillab.remote.protocol import JobError

        try:
            return fn(*args)
        except JobError as e:
            if e.code:  # a stable code the coordinator acts on (secrets_refused)
                raise AgentError(
                    e.status,
                    str(e),
                    {"type": "DriverError", "code": e.code, "message": str(e)},
                ) from None
            raise AgentError(e.status, str(e)) from None

    @app.post("/jobs", status_code=201)
    async def start_job(request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return _job_call(_jobs().start, await request.json())

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str, request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return _job_call(lambda: _jobs().get(job_id).to_json())

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return _job_call(_jobs().cancel, job_id)

    @app.get("/jobs/{job_id}/attachments")
    async def job_attachments(job_id: str, request: Request) -> Response:
        agent.check_key(bearer(request))
        data = await asyncio.to_thread(_job_call, _jobs().attachments, job_id)
        return Response(data, media_type="application/gzip")

    @app.post("/stations/{station_id}/canary")
    async def canary(station_id: str, request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return await asyncio.to_thread(agent.canary, station_id.replace("~", "/"))

    @app.post("/stations/{station_id}/teardown")
    async def teardown(station_id: str, request: Request) -> dict[str, Any]:
        agent.check_key(bearer(request))
        return await asyncio.to_thread(agent.teardown_station, station_id.replace("~", "/"))

    @app.websocket("/leases/{lease_id}/streams/console/{role}")
    @app.websocket("/leases/{lease_id}/streams/console/{role}/{name}")
    async def console(ws: WebSocket, lease_id: str, role: str, name: str | None = None) -> None:
        try:
            lease = agent.lease_for(lease_id, bearer(ws))
            node = lease.handle.node(role)
            con = node.console if name is None else node.consoles[name]  # opens it if needed
        except (AgentError, KeyError, DriverError) as e:
            await ws.close(code=4404, reason=str(e)[:120])
            return
        await ws.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        def tap(kind: str, payload: Any) -> None:
            msg = (
                {"t": "data", "d": payload, "at": time.monotonic()}  # when it left the board
                if kind == "data"
                else {"t": "gone", "error": error_json(payload)}
            )
            loop.call_soon_threadsafe(queue.put_nowait, msg)

        def note(text: str, standing: bool) -> None:
            msg = {"t": "note", "d": text, "standing": standing}
            loop.call_soon_threadsafe(queue.put_nowait, msg)

        # before any output; a coordinator of an earlier release passes over both kinds
        await ws.send_text(json.dumps({"t": "about", "d": described(con)}))
        if standing := con.watch_notes(note):
            note(standing, True)
        backlog = con.subscribe(tap)
        if backlog:
            await ws.send_text(json.dumps({"t": "data", "d": backlog}))

        async def pump_out() -> None:
            while True:
                await ws.send_text(json.dumps(await queue.get()))

        sender = asyncio.create_task(pump_out())
        try:
            while True:
                data = await ws.receive_bytes()
                lease.beat = time.monotonic()
                sent = await asyncio.to_thread(_send, con, data)
                if sent is not None:  # in order with the output, for the coordinator's sent_at
                    queue.put_nowait({"t": "sent", "at": sent})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            con.unsubscribe(tap)
            con.unwatch_notes(note)
            sender.cancel()

    @app.websocket("/leases/{lease_id}/streams/tcp/{role}/{port}")
    async def tcp(ws: WebSocket, lease_id: str, role: str, port: int) -> None:
        """A TCP connection to a device's forwarded port (decision 0022, section 3): only a
        port its ``forward`` lists, at its address; bytes pass unchanged."""
        try:
            lease = agent.lease_for(lease_id, bearer(ws))
            host = await forward_target(lease, role, port)
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 15)
        except (AgentError, DriverError) as e:
            await ws.close(code=4403, reason=str(e)[:120])
            return
        except (OSError, TimeoutError) as e:
            await ws.close(code=4502, reason=f"{role} port {port}: {e or 'timed out'}"[:120])
            return
        await ws.accept()

        async def up() -> None:  # the laptop's bytes, to the board
            while True:
                writer.write(await ws.receive_bytes())
                lease.beat = time.monotonic()
                await writer.drain()

        async def down() -> None:  # the board's, to the laptop
            while data := await reader.read(64 * 1024):
                await ws.send_bytes(data)

        tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await ws.close()

    return app


async def forward_target(lease: AgentSession, role: str, port: int) -> str:
    """Where a forward to ``role``'s ``port`` goes; AgentError when the inventory doesn't
    allow it."""
    device = next((d for d in lease.station.devices if d.role == role), None)
    if device is None:
        raise AgentError(404, f"{lease.station.qualified_id} has no device {role!r}")
    fwd = device.forward
    if fwd is None or port not in fwd.ports:
        allowed = ", ".join(map(str, fwd.ports)) if fwd else "none"
        raise AgentError(
            403,
            f"{lease.station.qualified_id} {role}: port {port} isn't forwarded (the inventory's "
            f"forward allows: {allowed})",
        )
    if fwd.address != "link":
        return fwd.address
    return await asyncio.to_thread(lease.handle.node(role).network_host)


def _wire(result: Any) -> Any:
    """A driver method's result as JSON: meter samples as their float32 wire form; anything
    else must already be JSON."""
    to_wire = getattr(result, "to_wire", None)
    if to_wire is not None:
        return to_wire()
    try:
        json.dumps(result)
    except (TypeError, ValueError) as e:
        raise NotSupported(
            f"the result ({type(result).__name__}) can't cross to the coordinator: {e}"
        ) from e
    return result


def _send(con: Any, data: bytes) -> float | None:
    """Write to the console; when it went out (the agent's clock), or None if it didn't."""
    try:
        con.send(data)
    except DriverError:
        return None  # the "gone" message tells the coordinator
    return con.sent_at


def _lease_token_ok(agent: Agent, presented: str | None) -> bool:
    return presented is not None and any(
        hmac.compare_digest(presented, lz.token) for lz in list(agent.leases.values())
    )
