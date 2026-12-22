"""The lab graph's grouping of stations by the equipment they share (app.js's ``wiring``)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

APP = Path(__file__).parents[2] / "src/hillab/integrations/dashboard/static/app.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def piece(pid: str, behind: str | None, stations: str, state: str = "ready") -> dict[str, Any]:
    return {"id": pid, "behind": behind, "stations": stations.split(), "state": state}


def wiring(ids: str, pieces: list[dict[str, Any]]) -> dict[str, Any]:
    script = APP.read_text(encoding="utf-8")
    start = script.index("function wiring(")
    source = script[start : script.index("\n}", start) + 2]
    call = f"""
      const names = (ps) => ps.map((p) => p.id).join(" ");
      const flat = (g) => [...g.stations, ...g.groups.map((x) => [names(x.pieces), ...flat(x)])];
      const w = wiring({json.dumps(ids.split())}, {json.dumps(pieces)});
      const own = Object.fromEntries(Object.entries(w.own).map(([s, ps]) => [s, names(ps)]));
      console.log(JSON.stringify({{ tree: flat(w), own, loose: names(w.loose) }}));"""
    out = subprocess.run(
        ["node", "-e", source + call], capture_output=True, text=True, check=True, timeout=30
    )
    return json.loads(out.stdout)


PI = [  # the reference bench: two hubs in one case, behind the Pi's own
    piece("hub:1-1", None, "a b c d"),
    piece("port:1-1#2", "hub:1-1", "a b c d"),
    piece("hub:1-1.2", "port:1-1#2", "a b c d"),
    piece("port:1-1.2#1", "hub:1-1.2", "a"),
    piece("port:1-1.2#4", "hub:1-1.2", "c d"),
    piece("hub:1-1.2.4", "port:1-1.2#4", "c d"),
    piece("port:1-1.2.4#1", "hub:1-1.2.4", "c"),
]


TOP = "hub:1-1 port:1-1#2 hub:1-1.2"
NESTED = "port:1-1.2#4 hub:1-1.2.4"


def test_every_piece_is_shown_once_in_the_order_it_is_wired() -> None:
    got = wiring("a b c d e", PI)
    assert got["tree"] == ["e", [TOP, "a", "b", [NESTED, "c", "d"]]]
    assert got["own"] == {"a": "port:1-1.2#1", "c": "port:1-1.2.4#1"}
    assert got["loose"] == ""


def test_a_filter_leaves_the_frames_of_the_stations_it_shows() -> None:
    assert wiring("c", PI)["tree"] == [[TOP, [NESTED, "c"]]]


def test_a_plug_with_one_station_is_under_it() -> None:
    got = wiring("a b", [piece("plug:x", None, "a"), piece("hub:1", None, "a")])
    assert got == {"tree": ["a", "b"], "own": {"a": "hub:1 plug:x"}, "loose": ""}


def test_a_plug_across_two_hubs_and_one_with_no_station_are_listed() -> None:
    pieces = [
        piece("hub:1", None, "a b"),
        piece("hub:2", None, "c d"),
        piece("plug:x", None, "b c"),
        piece("switch:lab", None, ""),
    ]
    got = wiring("a b c d", pieces)
    assert got["tree"] == [["hub:1", "a", "b"], ["hub:2", "c", "d"]]
    assert got["loose"] == "switch:lab plug:x"


def test_every_station_is_drawn_once_and_none_needs_equipment() -> None:
    assert wiring("a b", [])["tree"] == ["a", "b"]
    loop = [piece("p", "q", "a b"), piece("q", "p", "a b")]  # never seen; must not hang
    assert wiring("a b", loop)["tree"][0][1:] == ["a", "b"]
