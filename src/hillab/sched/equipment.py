"""The lab's shared equipment (decision 0039), as the coordinator sees it: each agent's pieces,
and those of the stations it serves itself, under lab-wide ids (``pi/hub:1-1.2``)."""

from __future__ import annotations

import contextlib
import json
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hillab.station.equipment import LOCAL, Piece, of_inventory, qualify
from hillab.util.timefmt import iso

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon
    from hillab.station.inventory import Inventory


def lab_pieces(
    agents: dict[str, list[dict[str, Any]]], local: list[Piece] | None = None
) -> list[dict[str, Any]]:
    """Every piece, with its agent and lab-wide id; ``behind`` lab-wide too."""
    by_agent = dict(agents)
    if local:
        by_agent[LOCAL] = [p.as_json() for p in local]
    out = []
    for agent, pieces in sorted(by_agent.items()):
        for p in pieces:
            out.append(
                {
                    **p,
                    "id": qualify(agent, p["id"]),
                    "agent": agent,
                    "behind": qualify(agent, p["behind"]) if p.get("behind") else None,
                }
            )
    return sorted(out, key=lambda p: p["id"])


def _last_seen(pieces: list[dict[str, Any]], local: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The coordinator's own pieces with what was last seen of them, as the agents' have it, and
    for each piece with a check of its own, whether it passed (None: it hasn't run)."""
    last = {qualify(LOCAL, p["id"]): p["seen"] for p in local if "seen" in p}
    for p in pieces:
        if "seen" not in p and p["id"] in last:
            p["seen"] = last[p["id"]]
        if p.get("check"):
            p["check_ok"] = p["seen"] is not None if "seen" in p else None
    return pieces


def of_daemon(dm: Daemon) -> list[dict[str, Any]]:
    with dm._lock:
        agents = {name: list(a.equipment) for name, a in dm.agents.items() if a.equipment}
    local = of_inventory(dm.inventory) if dm.inventory else None
    return _last_seen(lab_pieces(agents, local), _local_report.get(dm, []))


def of_home(agents_dir: Any, inventory: Inventory | None) -> list[dict[str, Any]]:
    """What the CLI sees without the daemon: the agents' last reports and the local stations."""
    from hillab.remote.registry import read_equipment

    local = of_inventory(inventory) if inventory else None
    return _last_seen(
        lab_pieces(read_equipment(agents_dir), local), read_local(agents_dir.parent / "equipment")
    )


def tree(pieces: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """The pieces as an indented tree, each under what it's behind: ``(depth, piece)``."""
    ids = {p["id"] for p in pieces}
    under: dict[str | None, list[dict[str, Any]]] = {}
    for p in pieces:
        parent = p["behind"] if p["behind"] in ids else None
        under.setdefault(parent, []).append(p)
    out: list[tuple[int, dict[str, Any]]] = []
    seen: set[str] = set()

    def walk(parent: str | None, depth: int) -> None:
        for p in under.get(parent, []):
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            out.append((depth, p))
            walk(p["id"], depth + 1)

    walk(None, 0)
    out += [(0, p) for p in pieces if p["id"] not in seen]  # a cycle in the inventory
    return out


# ---------------------------------------------------------------------------------- states
#
# | State       | Holds its stations | Leaves when                                           |
# |-------------|--------------------|-------------------------------------------------------|
# | ready       | no                 | a direct fault (suspect), an inferred one (quarantined)|
# | suspect     | no                 | a job or canary behind it passes (ready); another      |
# |             |                    | direct fault (quarantined)                            |
# | quarantined | yes                | `lab requalify` (or its coming back) passes          |
# | drained     | yes                | `lab undrain`                                         |

OUT = ("quarantined", "drained")  # the states that hold a piece's stations
# A station fault this close to its hub leaving the kernel's list (before or after it) is the
# hub's: the probe went with it. The agent reports a hub's going within a heartbeat or two, and
# a job or canary on a board behind it can fail first (bench, Dec 20 2026: a reflash failed
# 0.01 s after the hub went, and its station was made suspect).
GONE_NEAR_S = 15.0
# the fault of a piece that's gone: a hub's left USB, anything else's stopped answering
GONE_CODE = {"hub": "hub_gone", "hub-port": "hub_gone"}


def gone_how(pid: str) -> str:
    """How ``agent/kind:address`` went, in words."""
    kind = pid.partition("/")[2].partition(":")[0]
    return "left USB" if kind in GONE_CODE else "stopped answering"


STATES = ("ready", "suspect", *OUT)


@dataclass
class PieceState:
    state: str = "ready"
    faults: int = 0  # direct faults since it last worked
    detail: str = ""
    since: str = ""  # when it entered its state
    seen: str | None = None  # the agent's last word on it (a hub's bus address), None: absent

    def as_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "faults": self.faults,
            "detail": self.detail,
            "since": self.since,
        }


@dataclass
class _StationFault:
    """A fault a station was charged with, kept a while in case its hub turns out to have gone."""

    sid: str
    code: str
    at: float
    kind: str  # "job" (health, jobs_seen to forgive) or "canary" (a canary failure to forgive)
    health: float
    jobs_seen: int


@dataclass
class _BenchFault:
    sid: str
    code: str
    at: float
    job_id: str | None
    health: float  # the station's health before it
    jobs_seen: int  # and its job count after it


class EquipmentBook:
    """Each piece's state, its faults, and the stations it holds (decision 0039)."""

    def __init__(
        self,
        pieces: Callable[[], list[dict[str, Any]]],
        root: Path | None = None,
        *,
        min_stations: int = 2,
        window_s: float = 600.0,
        on_change: Callable[[str, str, str, str, list[str]], None] | None = None,
    ):
        self._pieces = pieces
        self.root = root
        self.min_stations = min_stations
        self.window_s = window_s
        # (piece, old, new, detail, its stations): chat, audit
        self.on_change = on_change
        self._lock = threading.RLock()
        self.info: dict[str, PieceState] = {}
        self._bench: list[_BenchFault] = []
        self._direct: dict[str, float] = {}  # hub-port -> when it last had a direct fault
        self._gone_at: dict[str, float] = {}  # piece -> when it was missed
        self._unseen: dict[str, float] = {}  # and how long before that it was last found (s)
        self._station_faults: list[_StationFault] = []
        self._cache: dict[str, dict[str, Any]] | None = None
        # state changes to announce once the lock is released: the callback takes the station
        # book's lock, which asks this book about holds under its own
        self._pending: list[tuple[str, str, str, str, list[str]]] = []
        self._depth = threading.local()
        if root is not None and (root / "state.json").exists():
            with contextlib.suppress(OSError, ValueError):
                for pid, d in json.loads((root / "state.json").read_text(encoding="utf-8")).items():
                    if d.get("state") in STATES:
                        self.info[pid] = PieceState(
                            d["state"],
                            int(d.get("faults", 0)),
                            d.get("detail", ""),
                            d.get("since", ""),
                        )

    @contextlib.contextmanager
    def _changing(self) -> Iterator[None]:
        with self._lock:
            self._depth.n = getattr(self._depth, "n", 0) + 1
            try:
                yield
            finally:
                self._depth.n -= 1
        if getattr(self._depth, "n", 0) == 0:
            with self._lock:
                pending, self._pending = self._pending, []
            for change in pending:
                if self.on_change is not None:
                    with contextlib.suppress(Exception):  # chat and audit: never in the way
                        self.on_change(*change)

    # ---------------------------------------------------------------------- topology
    def pieces(self) -> dict[str, dict[str, Any]]:
        """The lab's pieces as last refreshed: read under the station book's lock, so it takes
        no other (an agent's registration refreshes it, under the daemon's)."""
        cache = self._cache
        return cache if cache is not None else self.refresh()

    def refresh(self) -> dict[str, dict[str, Any]]:
        self._cache = {p["id"]: p for p in self._pieces()}
        return self._cache

    def chain_of(self, sid: str, pieces: dict[str, dict[str, Any]] | None = None) -> list[str]:
        """The pieces a station depends on, nearest first."""
        pieces = pieces if pieces is not None else self.pieces()

        def depth(pid: str) -> int:
            n, cur, seen = 0, pieces[pid].get("behind"), {pid}
            while cur in pieces and cur not in seen:
                seen.add(cur)
                n, cur = n + 1, pieces[cur].get("behind")
            return n

        mine = [pid for pid, p in pieces.items() if sid in p["stations"]]
        return sorted(mine, key=lambda pid: (len(pieces[pid]["stations"]), -depth(pid)))

    def state(self, pid: str) -> PieceState:
        with self._lock:
            return self.info.setdefault(pid, PieceState())

    # ---------------------------------------------------------------------- holding
    def held(self, sid: str) -> str | None:
        """Why the station is held (``behind pi/hub:1-1.2, quarantined``), or None."""
        with self._lock:
            if not any(i.state in OUT for i in self.info.values()):
                return None
        pieces = self.pieces()
        for pid in reversed(self.chain_of(sid, pieces)):  # the farthest first: the real cause
            i = self.info.get(pid)
            if i is not None and i.state in OUT:
                return f"behind {pid}, {i.state}"
        return None

    # ---------------------------------------------------------------------- faults
    def fault(
        self, pid: str, code: str, sid: str | None, job_id: str | None, *, inferred: bool = False
    ) -> str:
        """Charge a fault to a piece; returns the piece it went to (a port's hub, when another
        of its ports had one within the window)."""
        pieces = self.pieces()
        now = time.monotonic()
        with self._changing():
            p = pieces.get(pid)
            if not inferred and p is not None and p["kind"] == "hub-port" and p.get("behind"):
                hub = p["behind"]
                others = [
                    q
                    for q, at in self._direct.items()
                    if q != pid
                    and now - at <= self.window_s
                    and pieces.get(q, {}).get("behind") == hub
                ]
                self._direct[pid] = now
                if others:
                    pid = hub
            i = self.info.setdefault(pid, PieceState())
            where = f" on {sid}" if sid else ""
            if inferred:
                i.faults += 1
                self._set(
                    pid,
                    "quarantined",
                    f"{code}{where} (inferred: several stations behind it)",
                    pieces,
                )
            else:
                i.faults += 1
                new = "quarantined" if i.faults >= 2 or i.state == "suspect" else "suspect"
                if i.state in OUT:
                    new = i.state
                self._set(pid, new, f"{code}{where}", pieces)
            self._event(pid, "fault", code=code, station=sid, job=job_id, inferred=inferred)
            return pid

    def worked(self, sid: str) -> None:
        """A job or canary on the station got through every piece it depends on."""
        with self._lock:
            if not any(i.faults or i.state == "suspect" for i in self.info.values()):
                return
        pieces = self.pieces()
        with self._changing():
            for pid in self.chain_of(sid, pieces):
                i = self.info.get(pid)
                if i is None:
                    continue
                i.faults = 0
                if i.state == "suspect":
                    self._set(pid, "ready", f"worked for {sid}", pieces)

    def bench_fault(
        self, sid: str, code: str, job_id: str | None, health: float, jobs_seen: int
    ) -> tuple[str, list[_BenchFault]] | None:
        """A bench fault on a station: the piece it's inferred to be, with the faults it was
        inferred from, when ``min_stations`` stations behind one piece had the same code within
        the window; else None (the station's own, as before)."""
        if self.min_stations <= 0:
            return None
        now = time.monotonic()
        pieces = self.pieces()
        with self._lock:
            self._bench = [f for f in self._bench if now - f.at <= self.window_s]
            self._bench.append(_BenchFault(sid, code, now, job_id, health, jobs_seen))
            same = [f for f in self._bench if f.code == code]
            for pid in self.chain_of(sid, pieces):
                behind = [f for f in same if f.sid in pieces[pid]["stations"]]
                if len({f.sid for f in behind}) >= max(self.min_stations, 2):
                    self._bench = [f for f in self._bench if f not in behind]
                    return pid, behind
        return None

    # ---------------------------------------------------------------------- operator
    def drain(self, pid: str, detail: str) -> str:
        with self._changing():
            self._set(pid, "drained", detail or "drained", self.pieces())
            return self.info[pid].state

    def undrain(self, pid: str, detail: str) -> str:
        with self._changing():
            i = self.state(pid)
            if i.state == "drained":
                i.faults = 0
                self._set(pid, "ready", detail or "undrained", self.pieces())
            return i.state

    def requalified(self, pid: str, ok: bool, detail: str) -> str:
        with self._changing():
            i = self.state(pid)
            if ok:
                i.faults = 0
                self._set(pid, "ready", detail, self.pieces())
            elif i.state != "drained":
                self._set(pid, "quarantined", detail, self.pieces())
            self._event(pid, "requalify_pass" if ok else "requalify_fail", detail=detail)
            return i.state

    # ---------------------------------------------------------------------- the agent's word
    def observe(self, pieces: list[dict[str, Any]]) -> list[str]:
        """An agent's latest report: a piece that went missing has a direct fault (a hub gone
        from the system's list, a plug that stopped answering); the out-of-service pieces that
        came back (a replug, a power cycle: they're seen anew) are returned, for their check and
        canaries to run."""
        back = []
        gone = []
        with self._lock:
            for p in pieces:
                if "seen" not in p:
                    continue
                i = self.info.setdefault(p["id"], PieceState())
                before, i.seen = i.seen, p.get("seen")
                if before == i.seen or (before is None and i.seen is None):
                    continue
                if before is not None and i.seen is None and i.state not in OUT:
                    gone.append(p["id"])
                elif i.seen is not None and before != i.seen and i.state in ("quarantined",):
                    back.append(p["id"])
                    self._event(p["id"], "seen", seen=i.seen)
        # a hub behind one that went too went with it: only the topmost is at fault (a pulled
        # upstream cable takes every hub below it out of the kernel's list)
        behind = {p["id"]: p.get("behind") for p in pieces}
        kinds = {p["id"]: str(p.get("kind") or "") for p in pieces}
        # a piece looked at now and then went some time before it was missed
        unseen = {p["id"]: min(float(p.get("unseen_s") or 0.0), 120.0) for p in pieces}
        for pid in gone:
            up = behind.get(pid)
            while up is not None and up not in gone:
                up = behind.get(up)
            if up is None:
                self.fault(pid, GONE_CODE.get(kinds.get(pid, ""), "equipment_gone"), None, None)
                with self._lock:
                    self._gone_at[pid] = time.monotonic()
                    self._unseen[pid] = unseen.get(pid, 0.0)
        return back

    # ---------------------------------------------------------------------- a hub that went
    def gone_near(self, sid: str, within: float = GONE_NEAR_S) -> str | None:
        """The piece the station depends on that left the kernel's list in the last
        ``within`` seconds, if any: a fault on the station now is that piece's."""
        now = time.monotonic()
        chain = self.chain_of(sid)
        with self._lock:
            for pid in chain:
                at = self._gone_at.get(pid)
                if at is not None and now - at <= within:
                    return pid
        return None

    def station_fault(
        self, sid: str, code: str, kind: str, health: float = 0.0, jobs_seen: int = 0
    ) -> None:
        """A fault charged to the station itself: kept GONE_NEAR_S, in case a piece it depends
        on turns out to have left the kernel's list at the same time."""
        now = time.monotonic()
        with self._lock:
            self._station_faults = [
                f for f in self._station_faults if now - f.at <= GONE_NEAR_S
            ] + [_StationFault(sid, code, now, kind, health, jobs_seen)]

    def claim_gone(
        self, since: float, within: float = GONE_NEAR_S
    ) -> list[tuple[str, _StationFault]]:
        """Pieces that left the kernel's list after ``since``, each with the station faults
        behind it from the ``within`` seconds before: those were the piece's, not the
        stations'. Each is returned once."""
        pieces = self.pieces()
        out = []
        with self._lock:
            for pid, at in self._gone_at.items():
                if at < since:
                    continue
                behind = set(pieces.get(pid, {}).get("stations") or [])
                for f in list(self._station_faults):
                    early = within + self._unseen.get(pid, 0.0)
                    if f.sid in behind and at - early <= f.at <= at + within:
                        self._station_faults.remove(f)
                        out.append((pid, f))
        return out

    # ---------------------------------------------------------------------- internals
    def _set(self, pid: str, new: str, detail: str, pieces: dict[str, dict[str, Any]]) -> None:
        i = self.info.setdefault(pid, PieceState())
        old = i.state
        i.detail = detail
        if new != old:
            i.state, i.since = new, iso()
            self._event(pid, "state", previous=old, state=new, detail=detail)
            stations = list(pieces.get(pid, {}).get("stations") or [])
            self._pending.append((pid, old, new, detail, stations))
        self._save()

    def _save(self) -> None:
        if self.root is None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        data = {pid: i.as_json() for pid, i in self.info.items() if i.state != "ready" or i.faults}
        tmp = self.root / "state.json.tmp"
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.root / "state.json")

    def _event(self, pid: str, kind: str, **fields: Any) -> None:
        if self.root is None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": iso(),
            "equipment": pid,
            "kind": kind,
            **{k: v for k, v in fields.items() if v is not None},
        }
        with open(self.root / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def events(self, pid: str, limit: int = 50) -> list[dict[str, Any]]:
        return read_events(self.root, pid, limit) if self.root is not None else []


def read_events(root: Path, pid: str, limit: int = 50) -> list[dict[str, Any]]:
    """A piece's history, newest last: faults (by station), state changes, requalifications."""
    out: list[dict[str, Any]] = []
    path = root / "events.jsonl"
    if not path.exists():
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            with contextlib.suppress(ValueError):
                e = json.loads(line)
                if e.get("equipment") == pid:
                    out.append(e)
    return out[-limit:]


def read_states(root: Path) -> dict[str, dict[str, Any]]:
    """Pieces not ``ready``, as the daemon last saved them (for the CLI without a daemon)."""
    with contextlib.suppress(OSError, ValueError):
        return json.loads((root / "state.json").read_text(encoding="utf-8"))
    return {}


def charge(book: EquipmentBook, stations: Any, record: Any, leased: list[Any]) -> bool:
    """A finished attempt's faults, charged to shared equipment (decision 0039): the ones that
    name a piece, the ones on a station whose hub just left the kernel's list, and bench faults
    that several stations behind one piece had within the window (their scope becomes
    ``equipment``, their code stays). An attempt with no station fault got through every piece
    its stations depend on. True if the record changed."""
    changed = False
    faults = [d for d in record.diagnoses if d.kind == "station"]
    gone: set[int] = set()  # faults put down to a hub that went: charged once, as hub_gone
    for st in leased:
        sid = st.qualified_id
        if not faults:
            if record.status in ("passed", "failed"):
                book.worked(sid)
            continue
        for d in faults:
            if id(d) in gone:
                continue
            if d.equipment:
                book.fault(d.equipment, d.code, sid, record.job_id)
            elif d.scope not in ("link", "equipment", "image") and (pid := book.gone_near(sid)):
                # the hub went at the same time: its fault (already charged as hub_gone)
                gone.add(id(d))
                d.equipment, d.scope = pid, "equipment"
                d.message = (
                    f"{d.message}\n(charged to {pid}: it {gone_how(pid)} at the same time)".strip()
                )
                changed = True
            elif d.scope == "bench":
                i = stations.info.get(sid)
                if i is None:
                    continue
                found = book.bench_fault(sid, d.code, record.job_id, i.health, i.jobs_seen + 1)
                if found is None:
                    continue
                pid, behind = found
                others = sorted({f.sid for f in behind} - {sid})
                d.equipment, d.scope = pid, "equipment"
                d.message = (
                    f"{d.message}\n(charged to {pid}: the same fault on {', '.join(others)} "
                    "within the equipment window)"
                ).strip()
                changed = True
                book.fault(pid, d.code, sid, record.job_id, inferred=True)
                for f in behind:
                    if f.sid != sid:
                        stations.forgive(f.sid, f.health, f.jobs_seen, f"{f.code} charged to {pid}")
        own = [
            d for d in faults if not d.equipment and d.scope not in ("link", "equipment", "image")
        ]
        if own and (i := stations.info.get(sid)) is not None:
            # kept a while: if its hub turns out to have gone just now, it's forgiven
            book.station_fault(sid, own[0].code, "job", i.health, i.jobs_seen + 1)
    return changed


# ---------------------------------------------------------------------------------- the daemon
class EquipmentError(Exception):
    """An equipment operation that can't be done (unknown piece, wrong state)."""


def start(dm: Daemon) -> EquipmentBook:
    """The daemon's book, holding stations behind equipment out of service."""
    from hillab.util.timefmt import parse_duration

    h = dm.config.health
    book = EquipmentBook(
        lambda: of_daemon(dm),
        dm.home.root / "equipment",
        min_stations=h.equipment_min_stations,
        window_s=parse_duration(h.equipment_window),
        on_change=lambda pid, old, new, detail, stations: changed(
            dm, pid, old, new, detail, stations
        ),
    )
    book.refresh()
    assert dm.stations is not None
    dm.stations.equipment = book
    dm.stations.held = book.held
    return book


def changed(dm: Daemon, pid: str, old: str, new: str, detail: str, stations: list[str]) -> None:
    from hillab import audit

    if new == "quarantined":
        audit.emit(
            "equipment.quarantined",
            actor=audit.SYSTEM,
            subject=audit.Subject("equipment", pid),
            detail=detail,
            previous=old,
            stations=stations,
        )
    dm.publisher().equipment(pid, new, detail, stations)
    if dm.stations is not None:
        for sid in stations:
            if sid in dm.stations.info:
                dm.stations.note(sid, f"equipment_{new}", f"{pid}: {detail}")


def reported(dm: Daemon, agent: str, pieces: list[dict[str, Any]]) -> None:
    """An agent's registration changed its equipment: refresh, and requalify (in the
    background) any piece out of service that the kernel lists again."""
    book = getattr(dm, "equipment", None)
    if book is None:
        return
    book.refresh()
    since = time.monotonic()
    back = book.observe(lab_pieces({agent: pieces}))
    stations = getattr(dm, "stations", None)
    for pid, f in book.claim_gone(since):
        # a station fault from just before its hub was seen to go: the hub's
        if stations is None:
            continue
        why = f"{f.code} charged to {pid}: it {gone_how(pid)} at the same time"
        if f.kind == "job":
            stations.forgive(f.sid, f.health, f.jobs_seen, why)
        else:
            stations.forgive_canary(f.sid, why)
    for pid in back:
        threading.Thread(
            target=_auto_requalify, args=(dm, pid), name=f"requalify {pid}", daemon=True
        ).start()


def _auto_requalify(dm: Daemon, pid: str) -> None:
    import logging

    log = logging.getLogger("hillab.daemon")
    try:
        res = requalify(dm, pid, why="it came back")
        log.info("equipment %s came back: requalify %s", pid, "passed" if res["ok"] else "failed")
    except Exception as e:  # pragma: no cover - logged, the next replug tries again
        log.error("equipment %s: requalify after it came back failed: %s", pid, e)


def _piece(dm: Daemon, pid: str) -> dict[str, Any]:
    book: EquipmentBook = dm.equipment
    p = book.pieces().get(pid)
    if p is None:
        raise KeyError(f"no equipment {pid!r} (see `hillab lab equipment`)")
    return p


def _check(dm: Daemon, p: dict[str, Any]) -> tuple[bool | None, str]:
    """The piece's own check, on its agent (or here)."""
    from hillab.station.equipment import check, split

    if p.get("declared") != "driver" and not p.get("check"):
        return None, "named in the inventory only, without a check"
    agent, local = split(p["id"])
    if agent == LOCAL:
        assert dm.inventory is not None
        return check(
            [s for s in dm.inventory.stations if s.agent is None], local, dm.inventory.equipment
        )
    st = (
        next(
            (s for s in dm.inventory.stations if s.agent is not None and s.agent.name == agent),
            None,
        )
        if dm.inventory is not None
        else None
    )
    if st is None or st.agent is None:
        return False, f"agent {agent} serves no stations here"
    from hillab.remote.client import AgentClient
    from hillab.station.drivers.base import DriverError

    try:
        r = AgentClient(st.agent).request("POST", "/equipment/check", {"id": local}, timeout=60)
    except DriverError as e:
        return False, f"agent {agent}: {e}"
    ok = r.get("ok")
    return (None if ok is None else bool(ok)), str(r.get("message") or "")


def requalify(dm: Daemon, pid: str, *, principal: Any = None, why: str = "") -> dict[str, Any]:
    """The piece's check, then one canary per port behind it that has a station (decision
    0039, D84); ready if they all pass. Its stations stay held for jobs meanwhile."""
    from hillab import audit
    from hillab.principal import local

    book: EquipmentBook = dm.equipment
    p = _piece(dm, pid)
    if book.state(pid).state == "drained":
        raise EquipmentError(f"{pid} is drained: `hillab lab undrain {pid}` returns it")
    ok, message = _check(dm, p)
    steps: list[dict[str, Any]] = [{"step": "check", "ok": ok, "message": message}]
    if ok is not False:
        steps += _canaries(dm, book, p)
    passed = ok is not False and all(s["ok"] is not False for s in steps)
    detail = "; ".join(f"{s['step']}: {s['message']}" for s in steps if s["ok"] is False)
    state = book.requalified(
        pid,
        passed,
        (why + ": " if why else "") + ("check and canaries passed" if passed else detail),
    )
    audit.emit(
        "equipment.requalified",
        actor=principal or (audit.SYSTEM if why else local()),
        subject=audit.Subject("equipment", pid),
        outcome="ok" if passed else "error",
        state=state,
    )
    return {"equipment": pid, "ok": passed, "state": state, "steps": steps}


def _canaries(dm: Daemon, book: EquipmentBook, p: dict[str, Any]) -> list[dict[str, Any]]:
    """One canary per port (each station's nearest piece) behind ``p``, on a free station
    that has one."""
    assert dm.stations is not None and dm.health is not None and dm.inventory is not None
    pieces = book.pieces()
    picked: dict[str, str] = {}
    for sid in p["stations"]:
        try:
            st = dm.inventory.get(sid)
        except KeyError:
            continue
        if st.canary is None:
            continue
        chain = book.chain_of(sid, pieces)
        picked.setdefault(chain[0] if chain else sid, sid)
    out = []
    for port, sid in sorted(picked.items()):
        if not dm.stations.acquire(
            sid,
            "requalify",
            allow_states={"ready", "suspect", "quarantined"},
            lease=False,
            held_ok=True,
        ):
            out.append({"step": f"canary {sid}", "ok": None, "message": "busy: skipped"})
            continue
        try:
            res = dm.health._canary(sid, "equipment")
            dm.health._report(sid, res)
        finally:
            dm.stations.release(sid)
        out.append({"step": f"canary {sid} ({port})", "ok": res.ok, "message": res.message})
        if not res.ok:
            break
    return out


def drain(
    dm: Daemon, pid: str, *, by: str, reason: str = "", principal: Any = None
) -> dict[str, Any]:
    from hillab import audit
    from hillab.principal import local

    _piece(dm, pid)
    # required, before the change: if it can't be recorded, the piece isn't drained
    audit.emit(
        "equipment.drained",
        actor=principal or local(by),
        subject=audit.Subject("equipment", pid),
        reason=reason,
        by=by,
    )
    state = dm.equipment.drain(pid, f"drained by {by}" + (f": {reason}" if reason else ""))
    return {"equipment": pid, "state": state}


def undrain(dm: Daemon, pid: str, *, by: str, principal: Any = None) -> dict[str, Any]:
    from hillab import audit
    from hillab.principal import local

    _piece(dm, pid)
    if dm.equipment.state(pid).state != "drained":
        raise EquipmentError(f"{pid} is {dm.equipment.state(pid).state}, not drained")
    audit.emit(
        "equipment.returned",
        actor=principal or local(by),
        subject=audit.Subject("equipment", pid),
        by=by,
    )
    return {"equipment": pid, "state": dm.equipment.undrain(pid, f"returned by {by}")}


def status(dm: Daemon) -> list[dict[str, Any]]:
    """Every piece with its state; the CLI shows those not ready."""
    book: EquipmentBook | None = getattr(dm, "equipment", None)
    if book is None:
        return []
    out = []
    for pid, p in sorted(book.pieces().items()):
        i = book.info.get(pid)
        out.append({**p, **(i.as_json() if i else PieceState().as_json())})
    return out


LOCAL_FILE = "local.json"  # under <home>/equipment: the coordinator's own stations' pieces


def read_local(root: Path) -> list[dict[str, Any]]:
    """The pieces of the coordinator's own stations, as an agent's equipment file has them."""
    with contextlib.suppress(OSError, ValueError):
        return json.loads((root / LOCAL_FILE).read_text(encoding="utf-8"))
    return []


def _keep_local(dm: Daemon, pieces: list[dict[str, Any]]) -> None:
    """For the report, which reads files only: written when the pieces change."""
    root = dm.home.root / "equipment"
    if read_local(root) == pieces:
        return
    with contextlib.suppress(OSError):
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / (LOCAL_FILE + ".tmp")
        tmp.write_text(json.dumps(pieces, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(root / LOCAL_FILE)


_LOCAL_EVERY_S = 5.0
_local_at: dict[int, float] = {}
_local_report: weakref.WeakKeyDictionary[Any, list[dict[str, Any]]] = weakref.WeakKeyDictionary()
_local_watch: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


def watch_local(dm: Daemon) -> None:
    """The pieces of stations the coordinator serves itself, as an agent's registration
    reports its own: a hub that goes, a hub that comes back."""
    if getattr(dm, "equipment", None) is None or dm.inventory is None:
        return
    now = time.monotonic()
    if now - _local_at.get(id(dm), 0.0) < _LOCAL_EVERY_S:
        return
    _local_at[id(dm)] = now
    from hillab.station.equipment import Watch

    local = [s for s in dm.inventory.stations if s.agent is None]
    pieces = of_inventory(dm.inventory)
    if not pieces:
        return
    report = _local_watch.setdefault(dm, Watch()).report(local, pieces)
    _local_report[dm] = report
    _keep_local(dm, report)
    reported(dm, LOCAL, report)
