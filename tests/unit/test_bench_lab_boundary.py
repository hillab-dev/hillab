"""tests/bench/lab_boundary.py (decision 0018, section 1): refusals and listeners."""

from __future__ import annotations

import subprocess

import pytest

from tests.bench import lab_boundary as lb


@pytest.mark.parametrize(
    ("expect", "status", "body", "ok"),
    [
        ("refused", 403, {"error": "token 'g' may not act on lab 'my-bench'"}, True),
        ("refused", 404, {"error": "no such job"}, True),
        ("refused", 409, {"error": "no station matches"}, True),
        ("refused", 200, {"ok": True}, False),
        ("refused", 500, "boom", False),
        ("allowed", 200, [], True),
        ("allowed", 403, {}, False),
        ("hidden", 200, [{"id": "guest-bench/a"}], True),
        ("hidden", 200, [{"id": "my-bench/b"}], False),
        ("hidden", 401, {}, False),
    ],
)
def test_evaluate(expect, status, body, ok):
    assert lb.evaluate(expect, status, body, "my-bench")[0] is ok


def test_foreign_stations_finds_the_other_lab_anywhere_in_a_listing():
    status = {
        "stations": {"guest-bench/nrf53": {}, "my-bench/nrf52": {}},
        "leases": [{"station_id": "my-bench/esp-a"}],
        "agents": {"pi": {"stations": ["my-bench/esp-b"]}},
        "share": {"projects": {"demo": {"labs": {"my-bench": 3.0}}}},
        "queue": [{"run_id": "r1", "request": '{"station": "my-bench/x"}'}],
    }
    got = lb.foreign_stations(status, "my-bench")
    assert got == {"my-bench/nrf52", "my-bench/esp-a", "my-bench/esp-b"}
    assert lb.foreign_stations(status, "other") == set()


def test_stations_of_and_pick_console():
    body = [{"id": "a/x"}, {"id": "b/y"}, {"id": "a/w"}, "junk"]
    assert lb.stations_of(body, "a") == ["a/w", "a/x"]
    assert lb.stations_of({"error": "x"}, "a") == []
    assert lb.pick_console(["artifact.hex", "console-dut.log", "x.log"]) == "console-dut.log"
    assert lb.pick_console(["artifact.hex", "x.log"]) == "x.log"
    assert lb.pick_console(["artifact.hex"]) is None


SS = """\
State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      4096   127.0.0.1:8781      0.0.0.0:*     users:(("jigworks",pid=900,fd=7))
LISTEN 0      128    0.0.0.0:22          0.0.0.0:*     users:(("sshd",pid=600,fd=3))
LISTEN 0      4096   127.0.0.53%lo:53    0.0.0.0:*     users:(("systemd-resolve",pid=500,fd=14))
LISTEN 0      4096   [::1]:8782          [::]:*        users:(("python3",pid=901,fd=9))
LISTEN 0      128    [::]:22             [::]:*        users:(("sshd",pid=600,fd=4))
LISTEN 0      5      *:9000              *:*
"""


def test_parse_ss():
    got = lb.parse_ss(SS)
    assert [(x["address"], x["port"]) for x in got] == [
        ("127.0.0.1", "8781"),
        ("0.0.0.0", "22"),
        ("127.0.0.53", "53"),
        ("::1", "8782"),
        ("::", "22"),
        ("*", "9000"),
    ]
    assert got[0]["procs"] == [{"name": "jigworks", "pid": 900}] and got[5]["procs"] == []
    assert lb.parse_ss("tcp LISTEN 0 5 127.0.0.1:1 0.0.0.0:*")[0]["port"] == "1"


def test_is_loopback():
    assert lb.is_loopback("127.0.0.1") and lb.is_loopback("::1") and lb.is_loopback("localhost")
    assert not lb.is_loopback("0.0.0.0") and not lb.is_loopback("::")
    assert not lb.is_loopback("*") and not lb.is_loopback("192.168.1.5")


CMDS = {
    900: "/opt/jigworks/bin/python /opt/jigworks/bin/jigworks agent",
    901: "/home/me/.venv/bin/python3 -m jigworks agent --lab guest-bench",
    600: "sshd: /usr/sbin/sshd -D",
}


def test_listeners_on_loopback_pass_and_others_are_listed():
    lines = SS.splitlines()
    v = lb.listeners_verdict(lb.parse_ss("\n".join(lines[:6])), lambda pid: CMDS.get(pid, ""))
    assert v["verdict"] == "pass"
    owners = [(r["local"], r["owner"]) for r in v["listeners"]]
    assert owners == [
        ("127.0.0.1:8781", "jigworks"),
        ("0.0.0.0:22", "other"),
        ("127.0.0.53%lo:53", "other"),
        ("[::1]:8782", "jigworks"),
        ("[::]:22", "other"),
    ]
    # a process not shown (not root) off loopback: can't tell
    v = lb.listeners_verdict(lb.parse_ss(SS), lambda pid: CMDS.get(pid, ""))
    assert v["verdict"] == "inconclusive" and v["unknown"][0]["port"] == "9000"


def test_a_jigworks_listener_off_loopback_fails():
    text = 'LISTEN 0 5 0.0.0.0:8781 0.0.0.0:* users:(("python3",pid=901,fd=9))'
    v = lb.listeners_verdict(lb.parse_ss(text), lambda pid: CMDS.get(pid, ""))
    assert v["verdict"] == "fail" and v["exposed"][0]["port"] == "8781"


def test_listeners_runs_ss():
    def run(argv, **_):
        assert argv == ["sudo", "ss", "-ltnp"]
        return subprocess.CompletedProcess(argv, 0, SS.splitlines()[1] + "\n", "")

    got = lb.listeners("sudo ss -ltnp", run)
    assert got["verdict"] == "pass" and got["listeners"][0]["owner"] == "jigworks"

    def fails(argv, **_):
        return subprocess.CompletedProcess(argv, 1, "", "ss: not found")

    assert lb.listeners("ss -ltnp", fails)["verdict"] == "inconclusive"


def test_a_change_that_went_through_is_undone_with_the_owners_token():
    calls = []

    def call(token, method, path, body):
        calls.append((token, method, path))
        return 200, {}

    r = {"check": "drain", "ok": False, "status": 200}
    lb.undo(call, "theirs", r, "my-bench/nrf52")
    assert calls == [("theirs", "POST", "/stations/my-bench~nrf52/undrain")]
    assert "undrained" in r["undone"]
    r = {"check": "lease", "ok": False, "status": 201, "lease_id": "L1"}
    lb.undo(call, "theirs", r, "my-bench/nrf52")
    assert calls[-1] == ("theirs", "POST", "/leases/L1/end")
    calls.clear()
    lb.undo(call, "theirs", {"check": "drain", "ok": True, "status": 403}, "x/y")
    assert calls == []


def test_render():
    report = {
        "at": "now",
        "ok": False,
        "url": "http://127.0.0.1:8780",
        "boundary_verdict": "fail",
        "boundary": [
            {"lab": "a", "check": "drain", "request": "POST /x", "ok": True, "note": "refused"},
            {"lab": "a", "check": "job", "ok": False, "note": "NOT refused", "undone": "u"},
            {"lab": "b", "check": "own job", "ok": True, "skipped": True, "note": "none"},
        ],
    }
    text = lb.render(report)
    assert "FAIL a" in text and "skip b" in text and "Result: FAIL" in text
