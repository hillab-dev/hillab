"""Stations and leases: the station list and events, requalify, drain and undrain, and interactive leases."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Query

from hillab import policy
from hillab.api import visibility
from hillab.api.access import Access
from hillab.api.models import (
    ByRequest,
    DrainRequest,
    EquipmentOut,
    LeaseRequest,
    RequalifyRequest,
    StationOut,
)
from hillab.principal import Principal

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon


def router(daemon: Daemon, acc: Access, *, tcp: bool) -> APIRouter:
    r = APIRouter()
    from hillab.remote.proxy import LEASES, add_station_proxy

    # a lease's holder drives its station from any machine, with the lease's token (0022)
    add_station_proxy(r, lambda: daemon.lease_grants, LEASES)
    who = acc.who
    station_lab = acc.station_lab
    read = acc.read
    lease_scope = acc.lease_scope
    operate_scope = acc.operate_scope
    undrain_scope = acc.undrain_scope
    requalify_scope = acc.requalify_scope

    @r.get("/stations", response_model=list[StationOut])
    def stations(token: Principal = read) -> list[StationOut]:
        """Stations with their state, health, owner and labels."""
        assert daemon.stations is not None
        inv = {s.qualified_id: s for s in (daemon.inventory.stations if daemon.inventory else [])}
        return [
            StationOut(
                id=sid,
                state=i.state,
                health=round(i.health, 3),
                owner=i.owner,
                labels=dict(inv[sid].labels) if sid in inv else {},
            )
            for sid, i in sorted(daemon.stations.info.items())
            if visibility.sees_station(daemon, token, sid)
        ]

    @r.get("/equipment", response_model=list[EquipmentOut])
    def equipment(token: Principal = read) -> list[EquipmentOut]:
        """Shared equipment (hubs, hub ports, network plugs) and the stations behind each, as
        far as the token sees them. In the routes below, write a piece's id with `~` for `/` and
        `%23` for `#`, such as `bench-pi~hub-port:1-1.2%234`."""
        from hillab.sched.equipment import of_daemon, status

        out = []
        for p in status(daemon) if daemon.equipment is not None else of_daemon(daemon):
            seen = [s for s in p["stations"] if visibility.sees_station(daemon, token, s)]
            if seen:
                out.append(EquipmentOut(**{**p, "stations": seen}))
        return out

    @r.get("/stations/{station_id}/events")
    def station_events(
        station_id: str, limit: int = Query(50, le=500), token: Principal = read
    ) -> list[dict[str, Any]]:
        """A station's recent events (state changes, canaries, quarantines). Use ``~`` for ``/`` in the id."""
        assert daemon.index is not None
        if not visibility.sees_station(daemon, token, station_id.replace("~", "/")):
            raise HTTPException(404, f"no station {station_id}")
        return daemon.state.station_events(station_id.replace("~", "/"), limit=limit)

    @r.get("/leases")
    def leases(token: Principal = read) -> list[dict[str, Any]]:
        """Active leases (on the stations the token sees)."""
        assert daemon.index is not None
        return [
            x
            for x in daemon.state.active_leases()
            if visibility.sees_station(daemon, token, x.get("station_id"))
        ]

    @r.post("/stations/{station_id}/requalify")
    def requalify(
        station_id: str, body: RequalifyRequest | None = None, token: Principal = requalify_scope
    ) -> dict[str, Any]:
        """Return a quarantined or suspect station to ready after repeated canary cycles pass."""
        sid = station_lab(token, station_id, "station.operate", "station.requalified")
        try:
            return daemon.requalify(
                sid,
                cycles=body.cycles if body else None,
                drained_for=body.drained_for if body else None,
                principal=token,
            )
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e

    @r.post("/stations/{station_id}/drain")
    def drain(
        station_id: str, body: DrainRequest, token: Principal = operate_scope
    ) -> dict[str, Any]:
        """Take a station out of scheduling; a busy one drains when its job or lease ends."""
        sid = station_lab(token, station_id, "station.operate", "station.drained")
        try:
            return daemon.drain(sid, by=who(token, body.by), reason=body.reason, principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e

    @r.post("/stations/{station_id}/undrain")
    def undrain(
        station_id: str, body: ByRequest, token: Principal = undrain_scope
    ) -> dict[str, Any]:
        """Return a drained station to scheduling."""
        from hillab.sched.operator import OperatorError

        sid = station_lab(token, station_id, "station.operate", "station.returned")
        try:
            return daemon.undrain(sid, by=who(token, body.by), principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e
        except OperatorError as e:
            raise HTTPException(409, str(e)) from e

    # Shared equipment (decision 0039): ``~`` for ``/`` in its id, ``%23`` for ``#``. The
    # caller must be allowed the action in the lab of every station behind the piece.
    def piece_labs(token: Principal, piece_id: str, action: str, audit_kind: str) -> str:
        pid = piece_id.replace("~", "/")
        assert daemon.equipment is not None
        p = daemon.equipment.pieces().get(pid)
        if p is None or not any(visibility.sees_station(daemon, token, s) for s in p["stations"]):
            raise HTTPException(404, f"no equipment {pid}")
        for sid in p["stations"]:
            station_lab(token, sid, action, audit_kind)
        return pid

    def equipment_call(fn: Any, *a: Any, **kw: Any) -> dict[str, Any]:
        from hillab.sched.equipment import EquipmentError

        try:
            return fn(daemon, *a, **kw)
        except KeyError as e:
            raise HTTPException(404, str(e).strip("'\"")) from e
        except EquipmentError as e:
            raise HTTPException(409, str(e)) from e

    @r.get("/equipment/{piece_id}/events")
    def equipment_events(
        piece_id: str, limit: int = Query(50, le=500), token: Principal = read
    ) -> list[dict[str, Any]]:
        """A piece's history: faults by station, state changes, requalifications."""
        pid = piece_id.replace("~", "/")
        assert daemon.equipment is not None
        p = daemon.equipment.pieces().get(pid)
        if p is None or not any(visibility.sees_station(daemon, token, s) for s in p["stations"]):
            raise HTTPException(404, f"no equipment {pid}")
        return daemon.equipment.events(pid, limit)

    @r.post("/equipment/{piece_id}/requalify")
    def equipment_requalify(piece_id: str, token: Principal = requalify_scope) -> dict[str, Any]:
        """Run the piece's check, then one canary per port behind it with a station; it returns
        its stations if they all pass."""
        from hillab.sched import equipment

        pid = piece_labs(token, piece_id, "station.operate", "equipment.requalified")
        return equipment_call(equipment.requalify, pid, principal=token)

    @r.post("/equipment/{piece_id}/drain")
    def equipment_drain(
        piece_id: str, body: DrainRequest, token: Principal = operate_scope
    ) -> dict[str, Any]:
        """Take a piece out of service: its stations get no jobs or canaries."""
        from hillab.sched import equipment

        pid = piece_labs(token, piece_id, "station.operate", "equipment.drained")
        return equipment_call(
            equipment.drain, pid, by=who(token, body.by), reason=body.reason, principal=token
        )

    @r.post("/equipment/{piece_id}/undrain")
    def equipment_undrain(
        piece_id: str, body: ByRequest, token: Principal = undrain_scope
    ) -> dict[str, Any]:
        """Return a drained piece to service."""
        from hillab.sched import equipment

        pid = piece_labs(token, piece_id, "station.operate", "equipment.returned")
        return equipment_call(equipment.undrain, pid, by=who(token, body.by), principal=token)

    @r.post("/stations/{station_id}/forget")
    def forget(
        station_id: str, body: ByRequest, token: Principal = operate_scope
    ) -> dict[str, Any]:
        """Forget a station that's no longer in the inventory: it leaves the station list and
        the report; its events and results stay. 409 while an agent or station file still
        offers it."""
        from hillab.audit import Subject
        from hillab.sched.operator import OperatorError, forgotten_lab

        sid = station_id.replace("~", "/")
        lab = forgotten_lab(sid)
        if not policy.may(token, "station.operate", lab=lab, config=daemon.config):
            err = acc.forbid(token, f"lab {lab!r}")
            policy.audit_refused(
                "station.forgotten", token, Subject("station", sid), None, str(err.detail), lab=lab
            )
            raise err
        try:
            return daemon.forget_station(sid, by=who(token, body.by), principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e
        except OperatorError as e:
            raise HTTPException(409, str(e)) from e

    def check_lease(token: Principal, lease_id: str) -> None:
        sid = daemon.lease_station(lease_id)
        if sid is not None:  # an unknown lease: the route's own answer
            station_lab(token, sid, "lease")

    @r.post("/leases", status_code=201)
    def lease_start(body: LeaseRequest, token: Principal = lease_scope) -> dict[str, Any]:
        """Lease a station to a person for interactive work (``hil lab lease``)."""
        from hillab.sched.operator import OperatorError

        inv = daemon.inventory.stations if daemon.inventory is not None else []
        labs = policy.visible(
            token, "lease", config=daemon.config, labs={s.lab for s in inv if s.lab}
        ).labs
        try:
            return daemon.lease_start(
                body.selector,
                by=who(token, body.by),
                seconds=body.seconds,
                via_proxy=body.via_proxy,
                labs=list(labs) if labs is not None else None,
                principal=token,
            )
        except OperatorError as e:
            raise HTTPException(409, str(e)) from e

    @r.post("/leases/{lease_id}/heartbeat")
    def lease_heartbeat(lease_id: str, token: Principal = lease_scope) -> dict[str, Any]:
        """Keep a lease alive; 410 once it has ended or was revoked."""
        check_lease(token, lease_id)
        if not daemon.lease_heartbeat(lease_id):
            raise HTTPException(410, f"lease {lease_id} has ended or was revoked")
        return {"ok": True}

    @r.post("/leases/{lease_id}/end")
    def lease_end(lease_id: str, token: Principal = lease_scope) -> dict[str, Any]:
        """End a lease: the station's teardown (and canary reflash) runs."""
        from hillab.sched.operator import OperatorError

        check_lease(token, lease_id)
        try:
            return daemon.lease_end(lease_id, principal=token)
        except OperatorError as e:
            raise HTTPException(404, str(e)) from e

    return r
