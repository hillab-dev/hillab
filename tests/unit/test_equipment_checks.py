"""An inventory's own checks of shared equipment no driver can see (issue #66)."""

from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.cli import app as cli
from hillab.home import Config, Home
from hillab.sched.agents import _equipment
from hillab.sched.daemon import Daemon
from hillab.station import checks, equipment
from hillab.station.drivers import uhubctl
from hillab.station.drivers.base import DriverError, ExecResult
from hillab.station.equipment import of_inventory
from hillab.station.inventory import EquipmentCheck, Inventory, InventoryError

STRIP = "local/strip:desk"


def _lab(tmp_path: Path, check: str) -> Path:
    lab = tmp_path / "lab"
    lab.mkdir(exist_ok=True)
    (lab / "stations.yaml").write_text(
        f"""\
lab: l
equipment:
  - id: strip:desk
    stations: [a]
    check: {check}
stations:
  - id: a
    devices: [{{ target: esp32c3_devkitm }}]
""",
        encoding="utf-8",
    )
    return lab


@pytest.mark.parametrize(
    ("check", "problem"),
    [
        ("{}", "exactly one"),
        ("{ ping: 10.0.0.1, usb: '1-1' }", "exactly one"),
        ("{ every: 1m }", "exactly one"),
        ("{ ping: '-f' }", "pattern"),  # an option, not a host
        ("{ tcp: 10.0.0.1 }", "pattern"),
        ("{ usb: 'hub 4' }", "pattern"),
        ("{ command: './check.sh now' }", "list"),
        ("{ command: [] }", "at least 1"),
        ("{ ping: 10.0.0.1, every: 1s }", "at least 5s"),
    ],
)
def test_a_check_that_cant_be_run_is_refused(tmp_path, check, problem):
    with pytest.raises(InventoryError, match=problem):
        Inventory.load(_lab(tmp_path, check))


def test_tcp_and_usb(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as srv:
        port = srv.getsockname()[1]
        assert checks.run(EquipmentCheck(tcp=f"127.0.0.1:{port}"))[::2] == (True, "up")
    ok, message, token = checks.run(EquipmentCheck(tcp=f"127.0.0.1:{port}"))
    assert (ok, token) == (False, None) and "doesn't accept" in message

    for seen, want in (("1-7", (True, "1-7")), (None, (False, None)), ("", (None, None))):
        monkeypatch.setattr(uhubctl, "hub_seen", lambda hub, root, seen=seen: seen)
        assert checks.run(EquipmentCheck(usb="1-1.4"))[::2] == want


@pytest.mark.parametrize(
    ("platform", "code", "output", "want"),
    [
        ("linux", 0, "1 received", True),
        ("linux", 1, "0 received", False),
        ("linux", 2, "ping: socket: Operation not permitted", None),
        ("darwin", 0, "1 packets received", True),
        ("win32", 0, "Reply from 10.0.0.5: bytes=32 time=1ms TTL=64", True),
        ("win32", 0, "Reply from 10.0.0.1: Destination host unreachable.", False),
    ],
)
def test_ping_on_each_system(monkeypatch, platform, code, output, want):
    asked = []

    def exec_(argv, timeout):
        asked.append(argv)
        return ExecResult(code, output)

    monkeypatch.setattr(checks.sys, "platform", platform)
    monkeypatch.setattr(checks, "default_exec", exec_)
    assert checks.run(EquipmentCheck(ping="10.0.0.5"))[0] is want
    assert asked[0][-1] == "10.0.0.5" and asked[0][1] == ("-n" if platform == "win32" else "-c")


def test_no_ping_here_says_nothing_of_the_piece(monkeypatch):
    def exec_(argv, timeout):
        raise DriverError("ping not found on PATH", code="tool_missing")

    monkeypatch.setattr(checks, "default_exec", exec_)
    assert checks.run(EquipmentCheck(ping="10.0.0.5")) == (None, "ping isn't installed here", None)


def test_a_commands_status_decides_and_its_words_stay_here(monkeypatch):
    def run(code: str):
        return checks.run(EquipmentCheck(command=[sys.executable, "-c", code, "s3cret-arg"]))

    assert run("pass") == (True, "its command passed", "up")
    ok, message, _ = run("print('outlet 2 is off'); raise SystemExit(3)")
    assert ok is False and message == "its command exited 3: outlet 2 is off"
    monkeypatch.setattr(checks, "LIMIT_S", 0.5)
    ok, message, _ = run("import time; time.sleep(30)")
    assert ok is False and message == "its command took longer than 0.5 s"
    assert checks.run(EquipmentCheck(command=["no-such-check"]))[1] == "its command wasn't found"


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script")
def test_a_relative_command_starts_at_the_inventorys_folder(tmp_path, monkeypatch):
    lab = _lab(tmp_path, "{ command: [./check.sh, desk] }")
    (lab / "check.sh").write_text('#!/bin/sh\n[ "$1" = desk ]\n')
    monkeypatch.chdir(tmp_path)
    inv = Inventory.load(lab)
    assert "can't be run" in equipment.check([], "strip:desk", inv.equipment)[1]  # not executable
    (lab / "check.sh").chmod(0o755)
    assert equipment.check([], "strip:desk", inv.equipment) == (True, "its command passed")


def test_what_a_check_runs_isnt_reported(tmp_path):
    inv = Inventory.load(_lab(tmp_path, "{ command: [./check.sh, s3cret-arg] }"))
    (piece,) = [p.as_json() for p in of_inventory(inv)]
    assert piece["check"] == "command" and "s3cret" not in json.dumps(piece)
    # through the coordinator's door: its kind, and nothing it doesn't know
    (kept,) = _equipment([piece], {"l/a"})
    assert kept["check"] == "command"
    (kept,) = _equipment([{**piece, "check": {"command": ["x"]}}], {"l/a"})
    assert "check" not in kept
    # an older agent says nothing of a check
    (kept,) = _equipment([{k: v for k, v in piece.items() if k != "check"}], {"l/a"})
    assert "check" not in kept


def test_a_strip_that_fails_twice_holds_its_boards_until_it_works(tmp_path, monkeypatch):
    """Fault, quarantine, repair, return, in the daemon, on the coordinator's own stations."""
    from hillab.sched import equipment as sched_equipment

    monkeypatch.setattr(equipment, "LOOK_AGAIN_S", 0.05)
    monkeypatch.setattr(equipment, "_every", lambda piece: 0.05)
    monkeypatch.setattr(sched_equipment, "_LOCAL_EVERY_S", 0.05)
    works = tmp_path / "works"
    works.touch()
    code = f"import os,sys; sys.exit(not os.path.exists({str(works)!r}))"
    lab = _lab(tmp_path, json.dumps({"command": [sys.executable, "-c", code]}))
    home = Home(tmp_path / "home")
    d = Daemon(home, Config(), Inventory.load(lab), poll=False)
    d.start()
    try:
        assert d.equipment is not None and d.stations is not None

        def until(what, why: str) -> None:
            end = time.monotonic() + 30
            while not what():
                assert time.monotonic() < end, (why, d.equipment.events(STRIP))
                sched_equipment.watch_local(d)
                time.sleep(0.05)

        def row() -> dict:
            return next(p for p in sched_equipment.status(d) if p["id"] == STRIP)

        until(lambda: row()["check_ok"] is True, "the check to pass")
        works.unlink()
        until(lambda: row()["state"] == "suspect", "the first fault")
        assert row()["check_ok"] is False and d.stations.available("l/a")
        (told,) = d.status()["equipment"]  # what the dashboard draws
        assert (told["check"], told["check_ok"]) == ("command", False)
        works.touch()
        until(lambda: row()["check_ok"] is True, "the strip to work again")
        assert row()["state"] == "suspect"  # no job has got through it yet
        works.unlink()
        until(lambda: row()["state"] == "quarantined", "the second fault")
        assert not d.stations.available("l/a")
        res = sched_equipment.requalify(d, STRIP)  # by hand, too early
        assert not res["ok"] and "exited 1" in res["steps"][0]["message"]
        works.touch()
        until(lambda: row()["state"] == "ready", "the strip to be returned")
        assert d.stations.available("l/a")
        codes = [e["code"] for e in d.equipment.events(STRIP) if e["kind"] == "fault"]
        assert codes == ["equipment_gone"] * 2
        shown = CliRunner().invoke(
            cli, ["lab", "equipment", "-i", str(lab), "--home", str(home.root)]
        )
        assert "strip:desk" in shown.output and "command check passes" in shown.output
        assert "sys.exit" not in shown.output
    finally:
        d.stop()


def test_lab_check_runs_them(tmp_path):
    lab = _lab(tmp_path, '{ tcp: "127.0.0.1:1" }')
    args = ["lab", "check", "-i", str(lab), "--home", str(tmp_path / "home"), "--no-canary"]
    res = CliRunner().invoke(cli, args)
    assert res.exit_code == 1 and "[!!] equipment strip:desk: 127.0.0.1:1 doesn't" in res.output


def test_a_piece_without_a_check_is_as_before(tmp_path):
    lab = _lab(tmp_path, "null")
    inv = Inventory.load(lab)
    assert equipment.check(inv.stations, "strip:desk", inv.equipment)[0] is None
    assert equipment.seen(inv.stations, of_inventory(inv)) == {}
