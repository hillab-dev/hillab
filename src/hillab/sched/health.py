"""Station health: canaries, quarantine notifications and requalification.

* **Before a lease:** a station idle longer than ``health.canary_idle`` runs its canary first.
* **Suspect stations:** a background canary runs as soon as the station is free; pass -> ready,
  fail -> quarantined.
* **Quarantine:** two consecutive canary failures or a station-diagnosis rate above the threshold.
  The lab maintainer is notified (station event, plus ``health.notify_command`` if set).
* **Requalification:** repeated power-cycle + canary cycles that must all pass.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hillab.home import HealthConfig, Home
from hillab.records.models import LINK_CODES
from hillab.sched.stations import StationBook
from hillab.station.canary import CanaryResult, run_canary
from hillab.station.inventory import Inventory
from hillab.util.timefmt import parse_duration

log = logging.getLogger("hillab.health")

CANARY_OWNER = "canary"

# A canary that failed on these says nothing about the board: its agent was unreachable, or
# stopped (a restart's SIGTERM kills the flash tool mid-write). Not counted against the station;
# it runs again once the agent is back. Bench finding: an upgrade restart mid-canary quarantined
# a healthy FRDM-IMX93 (Dec 13 2026), and a protocol cutover three nRF boards (Dec 15).
# (LINK_CODES, from records.models: one list for health and the station book, decision 0024)
# Nor do these: the station was busy on its agent (a lease from before an outage, still ending);
# or its flash or power tool was stopped by a signal HIL Lab didn't send (tool_killed: SIGTERM,
# SIGINT, SIGHUP or SIGKILL from outside, never HIL Lab's own timeout, which is tool_timeout).
# On an agent, that is agent_stopping once the stop is seen: systemd's SIGTERM reaches the tool
# before the agent's handler runs (bench, Dec 21 2026). Without a stop it was a hand-sent kill
# or the OOM killer: the host's doing, not the board's, so the canary runs again instead. A job
# that hits it still counts it as a bench fault (it isn't in LINK_CODES).
NO_VERDICT = LINK_CODES | {"station_busy", "tool_killed"}
ANNOUNCED = ("quarantined", "suspect", "drained")  # station states the chat rooms can be told of
LINK_RETRY_S = 30.0  # a suspect station's next background canary after one the link failed
# A canary that found no board (its cable pulled, its port gone) says nothing about the board
# either. The station is suspect, so it gets no jobs, and its canary runs again until the board
# is back. Bench finding: a cable pulled mid-test quarantined an nRF54L15 DK, whose teardown
# canary ran with the cable still out (Dec 19 2026).
DEVICE_CODES = frozenset({"device_gone"})


@dataclass
class RequalifyResult:
    ok: bool
    cycles: list[CanaryResult]
    kept: list[str] = field(default_factory=list)  # others' drains: no canary ran, still drained


class HealthKeeper:
    def __init__(
        self,
        book: StationBook,
        inventory: Inventory | None,
        home: Home,
        config: HealthConfig,
        on_station: Callable[[str, str, str], None] | None = None,
        reachable: Callable[[str], bool] | None = None,
        board_missing: Callable[[str], bool] | None = None,
    ):
        # (station, state, detail) when a station becomes one of ANNOUNCED: the chat rooms
        self.on_station = on_station
        # False for a station whose agent is lost: no canary until it's back (a canary would
        # fail on the network, not the board, and quarantine it).
        self.reachable = reachable or (lambda sid: True)
        # True while the station's board is off USB (health.board_check): its canary waits
        # for the board rather than find nothing
        self.board_missing = board_missing or (lambda sid: False)
        self.book = book
        self.inventory = inventory
        self.home = home
        self.config = config
        self.idle_s = None if config.canary_idle is None else parse_duration(config.canary_idle)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # station -> monotonic time before which no background canary runs (the link failed)
        self._link_wait: dict[str, float] = {}
        book.on_state_change = self._on_change

    # ------------------------------------------------------------------ background
    def start(self) -> HealthKeeper:
        if self._thread is None and self.inventory is not None:
            self._thread = threading.Thread(target=self._loop, name="health", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=60)

    def _loop(self) -> None:
        while not self._stop.wait(0.2):
            for sid, info in list(self.book.info.items()):
                if (
                    info.state == "suspect"
                    and info.owner is None
                    and self.reachable(sid)
                    and time.monotonic() >= self._link_wait.get(sid, 0.0)
                    and self.book.held(sid) is None  # behind equipment out of service
                    and not self.board_missing(sid)
                ):
                    self.background_canary(sid)

    def background_canary(self, sid: str) -> CanaryResult | None:
        if not self.book.acquire(sid, CANARY_OWNER, allow_states={"suspect"}, lease=False):
            return None
        try:
            res = self._canary(sid, "suspect")
            self._report(sid, res)
            return res
        finally:
            self.book.release(sid)

    # ------------------------------------------------------------------ before a lease
    def needs_canary(self, sid: str) -> bool:
        assert self.inventory is not None
        st = self.inventory.get(sid)
        if st.canary is None or self.idle_s is None:
            return False
        i = self.book.info[sid]
        last = max(i.last_used, i.last_canary)
        return time.time() - last > self.idle_s

    def pre_lease_canary(self, sid: str) -> CanaryResult:
        """Run the canary on a station the caller already owns."""
        res = self._canary(sid, "idle")
        self._report(sid, res)
        return res

    def teardown_reflash(self, sid: str, why: str = "teardown") -> CanaryResult:
        """After a job or lease: put the station's canary back on the board, so the next job
        starts from known firmware (and the station proves it still works). Caller owns it."""
        res = self._canary(sid, why)
        self._report(sid, res)
        return res

    # ------------------------------------------------------------------ requalify
    def requalify(
        self, sid: str, cycles: int | None = None, drained_for: str | None = None
    ) -> RequalifyResult:
        """Every cycle must pass; the station returns to ``ready`` only then. Caller owns the station.

        It ends every drain request made before it began; one made meanwhile keeps the station
        drained. ``drained_for``: it ends only those with this reason, and if there are others
        it runs no canary, since somebody may be working on the board."""
        drains = list(self.book.info[sid].drains)
        if drained_for is not None:
            own = [d for d in drains if d.partition(": ")[2] == drained_for]
            others = [d for d in drains if d not in own]
            if others or (not own and self.book.state(sid) == "drained"):
                self.book.end_drains(sid, own)
                return RequalifyResult(True, [], kept=others or ["drained for another reason"])
        n = cycles or self.config.requalify_cycles
        results = []
        for k in range(n):
            res = self._canary(sid, f"requalify-{k + 1}")
            results.append(res)
            if not res.ok:
                break
        ok = bool(results) and len(results) == n and all(r.ok for r in results)
        if not ok and results and results[-1].code in NO_VERDICT | DEVICE_CODES:
            return RequalifyResult(False, results)  # the link or cable, not the board: no verdict
        if ok:
            self._worked(sid)
            self.book.end_drains(sid, drains)
            self.book.set_state(sid, "requalify_pass", f"{n} canary cycles passed")
        else:
            self.book.set_state(
                sid, "requalify_fail", results[-1].message if results else "no cycles ran"
            )
        return RequalifyResult(ok, results)

    # ------------------------------------------------------------------ internals
    def link_down(self, sid: str) -> bool:
        """The station's last canary failed on its agent's link, not its board: a job
        shouldn't wait for it (it isn't counted against the station either)."""
        return time.monotonic() < self._link_wait.get(sid, 0.0)

    def _worked(self, sid: str) -> None:
        """The station's canary passed, so it got through the equipment in front of it. A station
        without one passes too, but that says nothing about its hub."""
        equipment = self.book.equipment
        if equipment is None or self.inventory is None:
            return
        if self.inventory.get(sid).canary is not None:
            equipment.worked(sid)

    def _report(self, sid: str, res: CanaryResult) -> None:
        equipment = self.book.equipment
        if not res.ok and res.equipment and equipment is not None:
            # shared equipment's fault (decision 0039), not the board's: no verdict on it
            from hillab.station.equipment import qualify

            named = res.equipment if "/" in res.equipment else qualify(None, res.equipment)
            pid = equipment.fault(named, res.code or "canary_failed", sid, None)
            log.warning("canary %s: charged to %s (%s): %s", sid, pid, res.code, res.message)
            self._link_wait[sid] = time.monotonic() + LINK_RETRY_S
            return
        if res.ok:
            self._worked(sid)
        pid = None
        if not res.ok and res.code not in NO_VERDICT and equipment is not None:
            pid = equipment.gone_near(sid)
        if pid is not None:
            # its hub or plug went at the same time: that one's (charged as hub_gone or
            # equipment_gone)
            from hillab.sched.equipment import gone_how

            log.warning(
                "canary %s: charged to %s (it %s): %s", sid, pid, gone_how(pid), res.message
            )
            self._link_wait[sid] = time.monotonic() + LINK_RETRY_S
            self.book.note(sid, "forgiven", f"canary charged to {pid}: it {gone_how(pid)}")
            return
        if not res.ok and res.code in NO_VERDICT:
            log.warning("canary %s: not counted (%s): %s", sid, res.code, res.message)
            self._link_wait[sid] = time.monotonic() + LINK_RETRY_S
            return
        if not res.ok and res.code in DEVICE_CODES:
            log.warning("canary %s: no board (%s): %s", sid, res.code, res.message)
            self._link_wait[sid] = time.monotonic() + LINK_RETRY_S
            self.book.report_device_gone(sid, res.message)
            return
        self._link_wait.pop(sid, None)
        self.book.report_canary(sid, res.ok, res.message)
        if not res.ok and equipment is not None:
            equipment.station_fault(sid, res.code or "canary_failed", "canary")

    def _canary(self, sid: str, why: str) -> CanaryResult:
        assert self.inventory is not None
        st = self.inventory.get(sid)
        workdir = self.home.work / "canary" / sid.replace("/", "__") / f"{int(time.time())}-{why}"
        res = run_canary(st, workdir)
        log.info("canary %s (%s): %s", sid, why, "ok" if res.ok else res.message)
        try:
            # station teardown after a canary, as after any lease
            from hillab.sched.executor import station_teardown

            station_teardown(st, workdir)
        except Exception:  # pragma: no cover - teardown issues show up in the next canary
            pass
        return res

    def _on_change(self, sid: str, old: str, new: str, detail: str) -> None:
        if new == old or new not in ANNOUNCED:
            return
        if new == "quarantined":
            self.notify(sid, "quarantined", detail)
        if self.on_station is not None:
            try:
                self.on_station(sid, new, detail)
            except Exception as e:  # chat is best effort
                log.error("%s notification failed: %s", new, e)

    def notify(self, sid: str, event: str, detail: str) -> None:
        log.warning("station %s %s: %s", sid, event, detail)
        cmd = self.config.notify_command
        if not cmd:
            return
        env = {
            **os.environ,
            "HILLAB_STATION": sid,
            "HILLAB_EVENT": event,
            "HILLAB_DETAIL": detail,
        }
        try:
            subprocess.run(
                cmd,
                shell=True,
                env=env,
                timeout=parse_duration(self.config.notify_timeout),
                check=False,
                cwd=Path(self.home.root),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            log.error("notify_command failed: %s", e)
