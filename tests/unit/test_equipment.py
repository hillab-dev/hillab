"""Shared equipment's topology (decision 0039, step 1): what drivers and inventories declare,
how agents report it and what the coordinator shows."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab.api.app import create_app
from hillab.cli import app as cli
from hillab.home import Config, Home
from hillab.remote.protocol import PROTOCOL_VERSION
from hillab.sched.daemon import Daemon
from hillab.sched.equipment import lab_pieces, tree
from hillab.station.drivers.uhubctl import UhubctlPower
from hillab.station.equipment import chain, of_inventory, split, topology
from hillab.station.inventory import Inventory, InventoryError

PI = """
schema_version: "1"
lab: my-bench
equipment:
  - id: hub:1-1.2
    name: AmazonBasics 7-port
    behind: plug:192.168.8.215
  - id: strip:desk
    name: power strip
    stations: [c]
stations:
  - id: a
    devices:
      - target: nrf52840dk/nrf52840
        power: {driver: uhubctl, hub: "1-1.2", port: 1}
  - id: b
    devices:
      - target: nrf52840dk/nrf52840
        power: {driver: uhubctl, hub: "1-1.2.4", port: 3}
  - id: c
    equipment: [cable:usb-c-3]
    devices:
      - target: esp32c3_devkitm
"""


def _inv(tmp_path: Path, text: str = PI) -> Inventory:
    f = tmp_path / "lab" / "stations.yaml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return Inventory.load(f.parent)


def test_uhubctl_declares_its_port_and_every_hub_above_it():
    refs = UhubctlPower.equipment({"hub": "1-1.2.4", "port": 3})
    assert [(r.id, r.behind) for r in refs] == [
        ("hub-port:1-1.2.4#3", "hub:1-1.2.4"),
        ("hub:1-1.2.4", "hub-port:1-1.2#4"),
        ("hub-port:1-1.2#4", "hub:1-1.2"),
        ("hub:1-1.2", "hub-port:1-1#2"),
        ("hub-port:1-1#2", "hub:1-1"),
        ("hub:1-1", None),
    ]
    assert UhubctlPower.equipment({}) == []


def test_the_topology_puts_each_station_behind_its_port_and_hubs(tmp_path):
    pieces = {p.id: p for p in of_inventory(_inv(tmp_path))}
    assert pieces["hub-port:1-1.2#1"].stations == ["my-bench/a"]
    assert pieces["hub-port:1-1.2.4#3"].stations == ["my-bench/b"]
    assert pieces["hub:1-1.2"].stations == ["my-bench/a", "my-bench/b"]
    # the inventory names a piece, and puts the hub behind a plug no driver of these sees
    hub = pieces["hub:1-1.2"]
    assert hub.name == "AmazonBasics 7-port" and hub.declared == "driver"
    assert chain(pieces, "hub-port:1-1.2.4#3")[-1] == "plug:192.168.8.215"
    assert pieces["plug:192.168.8.215"].stations == ["my-bench/a", "my-bench/b"]
    assert pieces["plug:192.168.8.215"].declared == "inventory"
    # what no driver can see: a station's own word, or the inventory's list of stations
    assert pieces["cable:usb-c-3"].stations == ["my-bench/c"]
    assert pieces["strip:desk"].stations == ["my-bench/c"]


def test_the_inventory_refuses_a_bad_id_or_an_unknown_station(tmp_path):
    with pytest.raises(InventoryError, match="equipment strip:desk: no station 'my-bench/zz'"):
        _inv(tmp_path, PI.replace("stations: [c]", "stations: [zz]"))
    with pytest.raises(InventoryError, match="id"):
        _inv(tmp_path, PI.replace("id: strip:desk", "id: Power Strip"))


def test_a_hook_that_fails_leaves_the_station_served(monkeypatch, tmp_path):
    def boom(settings: Any) -> list[Any]:
        raise RuntimeError("plug-in bug")

    monkeypatch.setattr(UhubctlPower, "equipment", staticmethod(boom))
    pieces = topology(_inv(tmp_path).stations)
    assert [p.id for p in pieces] == ["cable:usb-c-3"]


def test_lab_wide_ids_and_the_tree():
    pieces = lab_pieces(
        {
            "pi": [
                {
                    "id": "hub:1-1.2",
                    "kind": "hub",
                    "address": "1-1.2",
                    "behind": None,
                    "stations": ["my-bench/a"],
                },
                {
                    "id": "hub-port:1-1.2#1",
                    "kind": "hub-port",
                    "address": "1-1.2#1",
                    "behind": "hub:1-1.2",
                    "stations": ["my-bench/a"],
                },
            ]
        }
    )
    assert [p["id"] for p in pieces] == ["pi/hub-port:1-1.2#1", "pi/hub:1-1.2"]
    assert [(d, p["id"]) for d, p in tree(pieces)] == [
        (0, "pi/hub:1-1.2"),
        (1, "pi/hub-port:1-1.2#1"),
    ]
    assert split("pi/hub-port:1-1.2#1") == ("pi", "hub-port:1-1.2#1")
    with pytest.raises(ValueError):
        split("hub:1-1.2")


STATION = {
    "id": "a",
    "lab": "my-bench",
    "devices": [
        {"target": "nrf52840dk/nrf52840", "power": {"driver": "uhubctl", "hub": "1-1.2", "port": 1}}
    ],
}


def _register(c: TestClient, **kw: Any) -> Any:
    body = {
        "protocol": PROTOCOL_VERSION,
        "name": "pi",
        "url": "http://10.0.0.2:9",
        "key": "k" * 16,
        "stations": [STATION],
        **kw,
    }
    return c.post("/agents/register", json=body)


def test_an_agent_reports_its_equipment_and_speaks_for_its_own_stations_only(tmp_path):
    home = Home.resolve(tmp_path / "home").ensure()
    d = Daemon(home, Config(), None, poll=False)
    d.start()
    try:
        c = TestClient(create_app(d, tcp=False))
        reported = [
            {"id": "hub:1-1.2", "behind": None, "stations": ["my-bench/a", "other-lab/x"]},
            {"id": "hub-port:1-1.2#1", "behind": "hub:1-1.2", "stations": ["my-bench/a"]},
            {"id": "not an id", "stations": ["my-bench/a"]},
            {"id": "hub:9", "behind": "../../etc", "stations": []},
        ]
        assert _register(c, equipment=reported).status_code == 200
        r = c.get("/equipment")
        assert r.status_code == 200, r.text
        assert [(p["id"], p["stations"], p["behind"]) for p in r.json()] == [
            ("pi/hub-port:1-1.2#1", ["my-bench/a"], "pi/hub:1-1.2"),
            ("pi/hub:1-1.2", ["my-bench/a"], None),
        ]
        assert (home.root / "agents" / "pi.equipment.json").exists()
        # the CLI reads what the agent last reported
        out = CliRunner().invoke(
            cli,
            [
                "lab",
                "show",
                "pi/hub:1-1.2",
                "--home",
                str(home.root),
                "-i",
                str(home.root / "agents"),
            ],
        )
        assert out.exit_code == 0, out.output
        assert "holds: pi/hub-port:1-1.2#1" in out.output and "stations: my-bench/a" in out.output
        # an agent from before equipment says nothing: nothing is kept for it
        assert _register(c).status_code == 200
        assert c.get("/equipment").json() == []
    finally:
        d.stop()


def test_bench_faults_on_two_stations_behind_a_hub_are_the_hubs():
    from hillab.records.models import DiagnosisRecord, TestRecord
    from hillab.sched.equipment import EquipmentBook, charge
    from hillab.sched.stations import StationInfo

    pieces = [
        {"id": "pi/hub:1-1.2", "kind": "hub", "behind": None, "stations": ["l/a", "l/b", "l/c"]},
        {
            "id": "pi/hub-port:1-1.2#1",
            "kind": "hub-port",
            "behind": "pi/hub:1-1.2",
            "stations": ["l/a"],
        },
        {
            "id": "pi/hub-port:1-1.2#2",
            "kind": "hub-port",
            "behind": "pi/hub:1-1.2",
            "stations": ["l/b"],
        },
    ]
    changes = []
    book = EquipmentBook(lambda: pieces, on_change=lambda *a: changes.append(a[:3]))

    class Stations:
        info = {
            "l/a": StationInfo(health=0.1, jobs_seen=3),
            "l/b": StationInfo(health=0.0, jobs_seen=5),
        }
        forgiven: list = []

        def forgive(self, sid, health, jobs_seen, detail):
            self.forgiven.append((sid, health, jobs_seen))

    class St:
        def __init__(self, sid):
            self.qualified_id = sid

    def rec(code):
        return TestRecord.model_validate(
            {
                "run_id": "r",
                "job_id": "j",
                "test_id": "t",
                "attempt": 1,
                "status": "broken",
                "started_at": "2026-12-20T00:00:00Z",
                "diagnoses": [DiagnosisRecord(code=code, kind="station").model_dump()],
            }
        )

    stations = Stations()
    first = rec("tool_timeout")
    assert not charge(book, stations, first, [St("l/a")])  # one station: its own
    assert first.diagnoses[0].scope == "bench"
    other = rec("flash_failed")  # another code on the other: not the same fault
    assert not charge(book, stations, rec("console_open_failed"), [St("l/b")])
    second = rec("tool_timeout")
    assert charge(book, stations, second, [St("l/b")])
    d = second.diagnoses[0]
    assert (d.code, d.scope, d.equipment) == ("tool_timeout", "equipment", "pi/hub:1-1.2")
    assert "the same fault on l/a" in d.message
    assert book.state("pi/hub:1-1.2").state == "quarantined"
    assert changes == [("pi/hub:1-1.2", "ready", "quarantined")]
    assert stations.forgiven == [("l/a", 0.1, 4)]  # l/a's earlier fault isn't held against it
    assert book.held("l/c") == "behind pi/hub:1-1.2, quarantined"
    assert other.diagnoses[0].equipment is None
    # min_stations 0 turns inference off
    off = EquipmentBook(lambda: pieces, min_stations=0)
    for sid in ("l/a", "l/b"):
        assert not charge(off, stations, rec("tool_timeout"), [St(sid)])


def test_a_record_names_its_equipment():
    from hillab.records.models import DiagnosisRecord
    from hillab.station.drivers.base import DriverError
    from hillab.testkit.diagnosers import diagnose_exception

    d = diagnose_exception(
        DriverError("uhubctl hung", code="hub_stuck", equipment="hub-port:1-1.2#2"),
        "setup",
        "setup",
        False,
    )
    assert (d.code, d.kind, d.scope, d.equipment) == (
        "hub_stuck",
        "station",
        "equipment",
        "local/hub-port:1-1.2#2",
    )
    assert DiagnosisRecord(code="hub_stuck", kind="station").scope == "bench"  # no piece named
    assert DiagnosisRecord(code="x", kind="code", equipment="pi/hub:1").equipment is None


def test_an_agents_error_names_its_equipment_with_the_agent():
    from hillab.remote.protocol import error_json, raise_error
    from hillab.station.drivers.base import DriverError

    wire = error_json(DriverError("hung", code="hub_stuck", equipment="hub:1-1.2"))
    assert wire["equipment"] == "hub:1-1.2"
    with pytest.raises(DriverError) as e:
        raise_error(wire, "pi")
    assert e.value.equipment == "pi/hub:1-1.2"
    with pytest.raises(DriverError) as e:  # through the station proxy: named once
        raise_error({**wire, "equipment": "pi/hub:1-1.2"}, "pi")
    assert e.value.equipment == "pi/hub:1-1.2"


def test_uhubctl_charges_the_port_or_the_hub_that_vanished(tmp_path):
    from hillab.station.drivers.base import DriverError, ExecResult

    sysfs = tmp_path / "sys"
    (sysfs / "1-1").mkdir(parents=True)

    def hung(argv, timeout):
        raise DriverError("uhubctl timed out after 20s", code="tool_timeout")

    def missing(argv, timeout):
        return ExecResult(1, "No compatible devices detected at location 1-1.2.4!")

    p = UhubctlPower("1-1.2.4", 3, exec_=hung, sysfs_root=sysfs, off_time=0)
    with pytest.raises(DriverError) as e:
        p.off()
    # 1-1.2 and 1-1.2.4 are both gone: the topmost is at fault (its cable was pulled)
    assert (e.value.code, e.value.equipment) == ("hub_stuck", "hub:1-1.2")
    (sysfs / "1-1.2" / "1-1.2.4").mkdir(parents=True)
    (sysfs / "1-1.2.4").mkdir()
    p = UhubctlPower("1-1.2.4", 3, exec_=missing, sysfs_root=sysfs, off_time=0)
    with pytest.raises(DriverError) as e:
        p.off()
    assert (e.value.code, e.value.equipment) == ("hub_failed", "hub:1-1.2.4")
    p = UhubctlPower("1-1.2.4", 3, exec_=hung, sysfs_root=sysfs, off_time=0)
    with pytest.raises(DriverError) as e:
        p.off()
    assert e.value.equipment == "hub-port:1-1.2.4#3"


def test_lab_check_warns_when_a_board_type_sits_behind_one_piece():
    from types import SimpleNamespace

    from hillab.station.equipment import Piece, one_point

    def st(sid, board):
        return SimpleNamespace(qualified_id=sid, labels={"board": board})

    stations = [
        st("l/a", "nrf"),
        st("l/b", "nrf"),
        st("l/c", "mcx"),
        st("l/d", "esp"),
        st("l/e", "esp"),
    ]
    pieces = [
        Piece("local/hub:1-1", "hub", "1-1", stations=["l/a", "l/b", "l/c", "l/d"]),
        Piece(
            "local/hub-port:1-1#2",
            "hub-port",
            "1-1#2",
            behind="local/hub:1-1",
            stations=["l/a", "l/b", "l/c"],
        ),
        Piece(
            "local/hub:1-1.2",
            "hub",
            "1-1.2",
            behind="local/hub-port:1-1#2",
            stations=["l/a", "l/b", "l/c"],
        ),
    ]
    # both nRF boards behind hub 1-1.2 (named, not the port that feeds it); the ESP boards
    # aren't all behind anything; one MCX board is no board type to lose
    assert one_point(stations, pieces) == [
        "every nrf station (2) is behind local/hub:1-1.2: one fault there takes them all out; "
        "move one behind other equipment"
    ]


def test_a_pulled_cable_is_charged_to_the_topmost_hub_that_went(tmp_path):
    from hillab.sched.equipment import EquipmentBook

    def report(top, below):
        return [
            {
                "id": "pi/hub:1-1",
                "kind": "hub",
                "behind": None,
                "seen": "1-2",
                "stations": ["l/a", "l/b"],
            },
            {
                "id": "pi/hub-port:1-1#2",
                "kind": "hub-port",
                "behind": "pi/hub:1-1",
                "stations": ["l/a", "l/b"],
            },
            {
                "id": "pi/hub:1-1.2",
                "kind": "hub",
                "behind": "pi/hub-port:1-1#2",
                "seen": top,
                "stations": ["l/a", "l/b"],
            },
            {
                "id": "pi/hub-port:1-1.2#4",
                "kind": "hub-port",
                "behind": "pi/hub:1-1.2",
                "stations": ["l/b"],
            },
            {
                "id": "pi/hub:1-1.2.4",
                "kind": "hub",
                "behind": "pi/hub-port:1-1.2#4",
                "seen": below,
                "stations": ["l/b"],
            },
        ]

    pieces = report("1-25", "1-29")
    book = EquipmentBook(lambda: pieces, tmp_path)
    assert book.observe(report("1-25", "1-29")) == []
    book.observe(report(None, None))  # the cable into hub 1-1.2 pulled: both hubs vanish
    assert book.state("pi/hub:1-1.2").state == "suspect"
    assert book.state("pi/hub:1-1.2.4").state == "ready"  # it went with its parent
    assert [e["code"] for e in book.events("pi/hub:1-1.2") if e["kind"] == "fault"] == ["hub_gone"]
    assert not [e for e in book.events("pi/hub:1-1.2.4") if e["kind"] == "fault"]
    # a hub that goes by itself is still charged
    book.observe(report("1-26", "1-30"))
    book.observe(report("1-26", None))
    assert book.state("pi/hub:1-1.2.4").state == "suspect"


def test_a_station_fault_near_its_hub_going_is_the_hubs(tmp_path):
    from hillab.sched.equipment import EquipmentBook

    def report(seen):
        return [
            {
                "id": "pi/hub:1-1.2",
                "kind": "hub",
                "behind": None,
                "seen": seen,
                "stations": ["l/a", "l/b"],
            },
            {"id": "pi/hub:2-1", "kind": "hub", "behind": None, "seen": "2-1", "stations": ["l/c"]},
        ]

    pieces = report("1-25")
    book = EquipmentBook(lambda: pieces, tmp_path)
    book.observe(report("1-25"))
    book.station_fault("l/a", "flash_failed", "canary")  # before the hub is seen to go
    book.station_fault("l/c", "flash_failed", "canary")  # another hub's station
    since = time.monotonic()
    book.observe(report(None))
    assert book.gone_near("l/b") == "pi/hub:1-1.2" and book.gone_near("l/c") is None
    claimed = book.claim_gone(since)
    assert [(pid, f.sid) for pid, f in claimed] == [("pi/hub:1-1.2", "l/a")]
    assert book.claim_gone(since) == []  # each once
    assert book.gone_near("l/a", within=0.0) is None  # outside the window


def test_a_hub_port_is_seen_as_its_hub_and_comes_back_with_it(tmp_path):
    """Issue #67: a port quarantined for a stuck hub returns by itself when the hub is replugged."""
    from hillab.sched.equipment import EquipmentBook

    sysfs = tmp_path / "sys"
    (sysfs / "1-1.2").mkdir(parents=True)
    (sysfs / "1-1.2" / "busnum").write_text("1\n")
    (sysfs / "1-1.2" / "devnum").write_text("25\n")
    seen = UhubctlPower.equipment_seen
    assert seen("hub-port:1-1.2#4", sysfs_root=sysfs) == seen("hub:1-1.2", sysfs_root=sysfs)
    assert seen("hub-port:1-1.2#4", sysfs_root=sysfs) == "1-25"
    assert seen("hub-port:1-1.3#1", sysfs_root=sysfs) is None  # its hub isn't there
    assert seen("hub-port:1-1.2#4", sysfs_root=tmp_path / "no-sysfs") == ""

    def report(addr):
        return [
            {
                "id": "pi/hub:1-1.2",
                "kind": "hub",
                "behind": None,
                "seen": addr,
                "stations": ["l/a"],
            },
            {
                "id": "pi/hub-port:1-1.2#4",
                "kind": "hub-port",
                "behind": "pi/hub:1-1.2",
                "seen": addr,
                "stations": ["l/a"],
            },
        ]

    pieces = report("1-25")
    book = EquipmentBook(lambda: pieces, tmp_path / "book")
    book.observe(report("1-25"))
    for _ in range(2):  # uhubctl stuck on the port twice
        book.fault("pi/hub-port:1-1.2#4", "hub_stuck", "l/a", None)
    assert book.state("pi/hub-port:1-1.2#4").state == "quarantined"
    book.observe(report(None))  # unplugged: only the hub is charged
    assert not [
        e
        for e in book.events("pi/hub-port:1-1.2#4")
        if e["kind"] == "fault" and e["code"] == "hub_gone"
    ]
    assert book.observe(report("1-31")) == ["pi/hub-port:1-1.2#4"]  # replugged: requalify it
