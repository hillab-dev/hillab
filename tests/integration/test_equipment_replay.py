"""Dec 20 on the fake lab (decision 0039): two stations behind one USB hub whose uhubctl hangs.
The hub is charged and quarantined, no board is, its stations are held; when the hub
enumerates again its check and canaries return them without a command."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from hillab.home import Config
from hillab.sched.daemon import Daemon
from hillab.station.drivers.fake import FakeBoard
from hillab.station.inventory import Inventory
from tests.conftest import FIXTURES, REMOTE

pytestmark = pytest.mark.skipif(REMOTE, reason="the loopback agent's inventory is the fixture's")

A, B = "fake-bench/nrf-a", "fake-bench/nrf-b"
HUB, PORT_A, PORT_B = "local/hub:1-1.2", "local/hub-port:1-1.2#1", "local/hub-port:1-1.2#2"


@pytest.fixture
def hub_lab(tmp_path: Path, fake_dir: Path) -> Inventory:
    lab = tmp_path / "lab"
    shutil.copytree(FIXTURES / "fake_lab", lab)
    f = lab / "stations.yaml"
    text = f.read_text()
    for board, port in (("nrf-a", 1), ("nrf-b", 2)):
        text = text.replace(
            f"power: {{ driver: fake, board: {board} }}",
            f'power: {{ driver: fake, board: {board}, hub: "1-1.2", port: {port} }}',
        )
    f.write_text(text)
    for name in ("nrf-a", "nrf-b"):
        FakeBoard(name).reset(banners={"canaries/": "canary ok"})
    FakeBoard("hub-1-1.2").reset(seen="1-5")
    return Inventory.load(lab)


def _canary(d: Daemon, sid: str) -> None:
    assert d.stations is not None and d.health is not None
    assert d.stations.acquire(sid, "test", lease=False, held_ok=True)
    try:
        d.health.pre_lease_canary(sid)
    finally:
        d.stations.release(sid)


def _wait(cond, what: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.1)


def test_a_stuck_hub_is_quarantined_and_no_board_is(home, hub_lab):
    from typer.testing import CliRunner

    from hillab.cli import app as cli

    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.stations is not None and d.equipment is not None
        assert {HUB, PORT_A, PORT_B} <= set(d.equipment.pieces())
        FakeBoard("hub-1-1.2").update(stuck=True)  # uhubctl hangs in the kernel
        _canary(d, B)  # the Dec 20 canaries on nrf52840dk-b
        assert d.equipment.state(PORT_B).state == "suspect"
        _canary(d, A)  # another port of the same hub: the hub's
        assert d.equipment.state(HUB).state == "suspect"
        _canary(d, B)
        assert d.equipment.state(HUB).state == "quarantined"
        # no board is charged: each keeps its state and its health
        for sid in (A, B):
            assert d.stations.state(sid) == "ready" and d.stations.health(sid) == 0.0
            assert d.stations.held(sid) == f"behind {HUB}, quarantined"
            assert not d.stations.available(sid)
        st = d.status()
        assert st["held"] == {A: f"behind {HUB}, quarantined", B: f"behind {HUB}, quarantined"}
        # `lab list` says so too: "ready" alone would read as able to take jobs
        listed = CliRunner().invoke(
            cli, ["lab", "list", "-i", str(hub_lab.sources[0]), "--home", str(home.root)]
        )
        assert listed.output.count(f"on hold: behind {HUB}, quarantined") == 2, listed.output
        states = {p["id"]: p["state"] for p in st["equipment"]}  # every piece, ready ones too
        assert states[PORT_B] == "suspect" and states[HUB] == "quarantined"
        assert set(states) == set(d.equipment.pieces()) and "ready" in states.values()
        # a station's requalify points at the equipment
        res = d.requalify(A)
        assert not res["ok"] and HUB in res["message"]
        # requalifying the hub while it's still stuck fails its check, and changes nothing
        from hillab.sched import equipment

        res = equipment.requalify(d, HUB)
        assert not res["ok"] and res["steps"][0]["step"] == "check"
        assert d.equipment.state(HUB).state == "quarantined"
        # the hub is replugged: it enumerates again with a new bus address, and the daemon
        # returns its stations by itself (its check, then a canary on each port)
        FakeBoard("hub-1-1.2").update(stuck=False, seen="1-9")
        _wait(lambda: d.equipment.state(HUB).state == "ready", "the hub to be requalified")
        for sid in (A, B):
            assert d.stations.held(sid) is None and d.stations.available(sid)
        kinds = [e["kind"] for e in d.equipment.events(HUB)]
        assert "seen" in kinds and kinds[-1] == "requalify_pass"
    finally:
        d.stop()


def test_a_job_whose_hub_fails_leaves_no_station_leased(home, hub_lab, tmp_path):
    """#217: the canary before the job failed, the hub was blamed, and the stations stayed
    leased with no owner: the hub's own check then skipped them as busy."""
    from hillab.sched import equipment
    from tests.helpers.project import make_project

    root = make_project(tmp_path / "proj")
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.stations is not None and d.equipment is not None
        FakeBoard("hub-1-1.2").update(stuck=True)
        rid = d.submit(
            {
                "plan_root": str(root),
                "event": "manual",
                "trigger": "manual",
                "filters": {"tests": ["smoke"], "kinds": ["hardware"]},
            }
        )
        _wait(lambda: d.equipment.state(HUB).state == "quarantined", "the hub's quarantine", 40)
        _wait(lambda: all(d.stations.info[s].owner is None for s in (A, B)), "the job to let go")
        for sid in (A, B):  # each failed its canary before the job used it
            assert "unused->ready" in [e["kind"] for e in d.state.station_events(sid)]
        # the retry did run on A, and its teardown went through the stuck hub
        assert [d.stations.state(s) for s in (A, B)] == ["suspect", "ready"]
        d.cancel_run(rid, by="me")
        FakeBoard("hub-1-1.2").update(stuck=False)
        res = equipment.requalify(d, HUB)
        assert res["ok"] and not [x for x in res["steps"] if "busy" in x["message"]], res
    finally:
        d.stop()


@pytest.mark.parametrize("state", ["leased", "resetting"])
def test_a_station_in_use_when_the_coordinator_stopped_gets_a_canary(home, hub_lab, state):
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.stations is not None
        d.stations.info[A].state = state  # as a daemon that was killed leaves it
        d.stations._save(A)
    finally:
        d.stop()
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.stations is not None
        _wait(lambda: d.stations.state(A) == "ready", "its canary")
        assert d.stations.info[A].last_canary_ok > 0 and d.stations.state(B) == "ready"
    finally:
        d.stop()


def test_a_hub_that_vanishes_is_charged_at_once(home, hub_lab):
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.equipment is not None
        _wait(lambda: d.equipment.state(HUB).seen == "1-5", "the hub to be seen")
        FakeBoard("hub-1-1.2").update(seen=None)  # its upstream cable pulled
        _wait(lambda: d.equipment.state(HUB).state == "suspect", "the hub to go suspect")
        assert [e.get("code") for e in d.equipment.events(HUB) if e["kind"] == "fault"] == [
            "hub_gone"
        ]
    finally:
        d.stop()


def _hub_gone_and_back(d: Daemon) -> None:
    assert d.equipment is not None
    _wait(lambda: d.equipment.state(HUB).seen == "1-5", "the hub to be seen")
    FakeBoard("hub-1-1.2").update(seen=None)
    _wait(lambda: d.equipment.state(HUB).state == "suspect", "the hub to go suspect")
    FakeBoard("hub-1-1.2").update(seen="1-9")
    _wait(lambda: d.equipment.state(HUB).seen == "1-9", "the hub to be seen again")
    assert d.equipment.state(HUB).state == "suspect"  # nothing has got through it yet


def test_a_requalify_that_passes_clears_its_hub(home, hub_lab):
    """#302: only when every cycle passed, since one that fails may be the hub's again."""
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.equipment is not None
        _hub_gone_and_back(d)
        FakeBoard("nrf-a").update(flash_failures=1)
        assert not d.requalify(A)["ok"]
        assert d.equipment.state(HUB).state == "suspect"
        assert d.requalify(A)["ok"]
        assert d.equipment.state(HUB).state == "ready" and d.equipment.state(HUB).faults == 0
    finally:
        d.stop()


def test_a_station_without_a_canary_clears_no_hub(home, hub_lab):
    """Its canary "passes" without touching the board or the hub (#302)."""
    hub_lab.get(A).canary = None
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.equipment is not None
        _hub_gone_and_back(d)
        assert d.requalify(A)["ok"]
        _canary(d, A)
        assert d.equipment.state(HUB).state == "suspect" and d.equipment.state(HUB).faults == 1
    finally:
        d.stop()


def test_a_canary_that_fails_as_its_hub_goes_is_the_hubs(home, hub_lab):
    """Dec 20 on the Pi: a reflash failed as the hub's cable was pulled, and its station was
    made suspect. A fault on a board whose hub just left USB is the hub's."""
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.equipment is not None and d.stations is not None
        _wait(lambda: d.equipment.state(HUB).seen == "1-5", "the hub to be seen")
        FakeBoard("hub-1-1.2").update(seen=None)  # its upstream cable pulled
        _wait(lambda: d.equipment.state(HUB).state == "suspect", "the hub to go suspect")
        FakeBoard("nrf-a").update(flash_failures=1)  # the reflash under way fails
        _canary(d, A)
        assert d.stations.state(A) == "ready" and d.stations.info[A].canary_failures == 0
        # the hub has its one fault, not a second (which would quarantine it)
        faults = [e for e in d.equipment.events(HUB) if e["kind"] == "fault"]
        assert [e["code"] for e in faults] == ["hub_gone"]
    finally:
        d.stop()


def test_a_canary_that_failed_just_before_its_hub_went_is_forgiven(home, hub_lab):
    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.equipment is not None and d.stations is not None
        _wait(lambda: d.equipment.state(HUB).seen == "1-5", "the hub to be seen")
        FakeBoard("nrf-a").update(flash_failures=1)
        _canary(d, A)  # fails before the agent's report says the hub went
        assert d.stations.info[A].canary_failures == 1
        FakeBoard("hub-1-1.2").update(seen=None)
        _wait(lambda: d.equipment.state(HUB).state == "suspect", "the hub to go suspect")
        _wait(lambda: d.stations.info[A].canary_failures == 0, "the canary to be forgiven")
    finally:
        d.stop()


def test_draining_equipment_holds_its_stations(home, hub_lab):
    from hillab.sched import equipment

    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        assert d.stations is not None
        res = equipment.drain(d, HUB, by="me", reason="moving it")
        assert res["state"] == "drained"
        assert not d.stations.available(A) and not d.stations.available(B)
        with pytest.raises(equipment.EquipmentError, match="drained"):
            equipment.requalify(d, HUB)
        assert equipment.undrain(d, HUB, by="me")["state"] == "ready"
        assert d.stations.available(A) and d.stations.available(B)
        with pytest.raises(equipment.EquipmentError, match="not drained"):
            equipment.undrain(d, HUB, by="me")
    finally:
        d.stop()


def test_through_an_agent_the_hub_is_the_agents(home, hub_lab, tmp_path):
    """The same hub behind a loopback agent: it reports the hub and its bus address with each
    registration, its check runs there, and the ids carry its name."""
    from hillab.station.inventory import Inventory as Inv
    from tests.helpers.agent import loopback_agent

    with loopback_agent(hub_lab, tmp_path / "agent", name="pi") as lb:
        d = Daemon(home, Config(), Inv(), poll=False)
        d.start()
        try:

            def heartbeat() -> None:
                d.register_agent({**lb.agent.info(), "url": lb.url, "key": lb.agent.key})

            heartbeat()
            assert d.equipment is not None and d.stations is not None
            hub = "pi/hub:1-1.2"
            assert {hub, "pi/hub-port:1-1.2#1"} <= set(d.equipment.pieces())
            assert d.equipment.state(hub).seen == "1-5"
            FakeBoard("hub-1-1.2").update(stuck=True)
            for sid in (B, A, B):
                _canary(d, sid)
            assert d.equipment.state(hub).state == "quarantined"
            assert all(d.stations.health(s) == 0.0 for s in (A, B))
            assert not d.stations.available(A)
            FakeBoard("hub-1-1.2").update(stuck=False, seen="1-8")
            heartbeat()  # the agent's next registration: the hub enumerated again
            _wait(lambda: d.equipment.state(hub).state == "ready", "the hub to be requalified")
            assert d.stations.available(A) and d.stations.available(B)
        finally:
            d.stop()


def test_the_report_has_an_equipment_page(home, tmp_path):
    from hillab.records.index import Index
    from hillab.remote.registry import write_equipment
    from hillab.report.generate import generate
    from hillab.sched.equipment import EquipmentBook, lab_pieces

    home.ensure()
    reported = [
        {
            "id": "hub:1-1.2",
            "kind": "hub",
            "address": "1-1.2",
            "behind": None,
            "name": "AmazonBasics 7-port",
            "stations": ["my-bench/a", "my-bench/b"],
        },
    ]
    write_equipment(home.root / "agents", "pi", reported)
    book = EquipmentBook(lambda: lab_pieces({"pi": reported}), home.root / "equipment")
    book.fault("pi/hub:1-1.2", "hub_stuck", "my-bench/a", "j1")
    book.fault("pi/hub:1-1.2", "hub_stuck", "my-bench/b", "j2")
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site").parent
    listing = (out / "equipment.html").read_text()
    assert "pi/hub:1-1.2" in listing and "quarantined" in listing and "AmazonBasics" in listing
    page = (
        (out / "equipment" / "pi_hub_1-1.2.html").read_text()
        if (out / "equipment" / "pi_hub_1-1.2.html").exists()
        else next((out / "equipment").glob("*.html")).read_text()
    )
    assert "hub_stuck" in page and "my-bench/b" in page and "quarantined" in page


def test_the_coordinators_own_pieces_reach_the_report(home, hub_lab, tmp_path):
    from hillab.records.index import Index
    from hillab.report.generate import generate, slug
    from hillab.sched import equipment

    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        for sid in (A, B):  # the index knows a station once it has done something
            _canary(d, sid)
        equipment.drain(d, HUB, by="me", reason="moving it")
        _wait(lambda: equipment.read_local(home.root / "equipment"), "the local pieces on disk")
        st = d.status()
        (hub,) = [p for p in st["equipment"] if p["state"] != "ready"]
        assert hub == (
            {
                "id": HUB,
                "name": None,
                "behind": None,  # the fake driver declares no hub above its own
                "state": "drained",
                "detail": "drained by me: moving it",
                "since": hub["since"],
                "stations": [A, B],
                "check": None,  # the inventory gives it none of its own
                "check_ok": None,
            }
        )
        assert st["stations"][A]["held"] == f"behind {HUB}, drained"
    finally:
        d.stop()
    out = generate(home, Index(home.index_location), Config(), tmp_path / "site").parent
    listing = (out / "equipment.html").read_text()
    assert PORT_A in listing  # ready, and known from the inventory alone
    page = (out / "equipment" / f"{slug(HUB)}.html").read_text()
    assert A in page and B in page and "t-drained" in page
    assert f"hil lab undrain {HUB}" in page  # what to do about it
    assert f"{slug(PORT_A)}.html" in page  # the ports behind the hub, linked
    # the station's own pages say it's on hold, and behind what
    station = (out / "stations" / f"{slug(A)}.html").read_text()
    assert "On hold" in station and f"equipment/{slug(HUB)}.html" in station
    assert "on hold" in (out / "stations.html").read_text()


@pytest.mark.plugin("dashboard")
def test_the_served_report_links_a_station_and_its_equipment_to_their_live_pages(home, hub_lab):
    """The report has their state as it was when it was built. Only the coordinator's copy has
    the links, and only while the dashboard is there to open."""
    from fastapi.testclient import TestClient

    from hillab.api.app import create_app
    from hillab.api.tokens import TokenRegistry
    from hillab.records.index import Index
    from hillab.report.generate import generate, slug
    from hillab.sched import equipment

    d = Daemon(home, Config(), hub_lab, poll=False)
    d.start()
    try:
        for sid in (A, B):
            _canary(d, sid)
        _wait(lambda: equipment.read_local(home.root / "equipment"), "the local pieces on disk")
        generate(home, Index(home.index_location), d.config)
        _, token = TokenRegistry(home.tokens).create("all", ["read"])
        client = TestClient(create_app(d, tcp=True))

        def get(path: str) -> str:
            r = client.get(path, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 200, (path, r.text)
            return r.text

        pages = {
            f"stations/{slug(A)}.html": ("station", A),
            f"equipment/{slug(HUB)}.html": ("equipment", HUB),
            f"equipment/{slug(PORT_A)}.html": ("equipment", PORT_A),  # with a "#" in its id
        }
        for path, (kind, id) in pages.items():
            assert 'href="/ui' not in (home.report_dir / path).read_text(), path
            text = get(f"/report/{path}")
            assert "hillab:live" not in text and text.count("Live state on the dashboard") == 1
            href = text.split('">Live state on the dashboard')[0].rsplit('href="', 1)[1]
            assert f'data-{kind}="{id}"' in get(href), href  # the dashboard's page for that one
        assert "Live state" not in get("/report/stations.html")
        d.config.dashboard.enabled = False
        for path in pages:
            text = get(f"/report/{path}")
            assert "/ui" not in text and "hillab:live" not in text, path
    finally:
        d.stop()
