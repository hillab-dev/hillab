"""Shared equipment's topology (decision 0039, step 1): what drivers and inventories declare,
how agents report it and what the coordinator shows."""

from __future__ import annotations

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
