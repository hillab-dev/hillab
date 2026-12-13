"""Decision 0015, section 4: the sandbox's container command, its relay, and its records."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from jigworks.home import SandboxConfig
from jigworks.records.models import DiagnosisRecord, TestRecord
from jigworks.remote.relay import relay_app
from jigworks.remote.sandbox import INSIDE_SOCKET_DIR, Prepared, Sandbox, own_wheel
from jigworks.sched.engine import Engine


def _prep(maps_user: bool = False) -> Prepared:
    engine = SimpleNamespace(cli="/usr/bin/podman", name="podman", maps_user=maps_user)
    return Prepared(engine, "sha256:abc", "ghcr.io/x/zephyr:1")  # type: ignore[arg-type]


def test_the_sandbox_has_no_network_capabilities_or_writable_root(tmp_path):
    sb = Sandbox("podman", SandboxConfig(cpus=2, memory="4g", pids=256), tmp_path)
    argv = sb.argv(
        _prep(),
        "jw-sandbox-j-1",
        ["python3", "-m", "jigworks.sched.attempt", "/w/spec.json"],
        rw=[tmp_path / "attempt"],
        ro=[tmp_path / "src", tmp_path / "attempt"],
        socket_dir=tmp_path / "relay",
        env={"X": "1"},
        labels={"attempt": "j-1"},
    )
    joined = " ".join(argv)
    for flag in (
        "--network none",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--read-only",
        "--pids-limit 256",
        "--memory 4g",
        "--cpus 2",
        f"{(tmp_path / 'relay').resolve()}:{INSIDE_SOCKET_DIR}",
        f"{(tmp_path / 'src').resolve()}:{(tmp_path / 'src').resolve()}:ro",
    ):
        assert flag in joined, flag
    # writable only where it must be: its attempt dir wins over a read-only mount of it
    assert f"{(tmp_path / 'attempt').resolve()}:{(tmp_path / 'attempt').resolve()}:ro" not in joined
    assert "NET_ADMIN" not in joined and "--privileged" not in joined
    assert argv[-4:] == ["python3", "-m", "jigworks.sched.attempt", "/w/spec.json"]
    assert "HOME=/tmp/home" in argv and "X=1" in argv
    # nothing of the worker's: no home, no token
    assert not any("TOKEN" in a for a in argv)


def test_an_ip_medium_gets_net_admin_in_its_own_namespace_only(tmp_path):
    sb = Sandbox("podman", SandboxConfig(), tmp_path)
    argv = sb.argv(
        _prep(), "n", ["true"], rw=[], ro=[], socket_dir=None, env={}, labels={}, network_admin=True
    )
    assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
    assert "NET_ADMIN" in argv


def test_the_relay_forwards_only_its_attempts_routes():
    seen: list[str] = []
    client = TestClient(relay_app("http://127.0.0.1:9", "j1-1", "secret-token"))
    for path in (
        "/attempts/j2-1/stations/lab~a/leases",  # another attempt's
        "/runs",  # the API
        "/attempts/j1-1/../j2-1/stations/lab~a/leases",
        "/agents/register",
    ):
        r = client.post(path, json={})
        seen.append(path)
        assert r.status_code == 403, (path, r.status_code)
        assert r.json()["error"]["code"] == "not_leased"
    # its own route goes to the coordinator (unreachable here: a station-kind 502)
    r = client.post("/attempts/j1-1/stations/lab~a/leases", json={"station": "lab/a"})
    assert r.status_code == 502 and r.json()["error"]["type"] == "AgentUnreachable"
    assert "secret-token" not in r.text


def test_a_sandboxed_record_cant_blame_a_station_the_proxy_never_saw_fail():
    p = SimpleNamespace(run=SimpleNamespace(run_id="r_real"))
    js = SimpleNamespace(job_id="j_real")
    rec = TestRecord(
        test_id="demo/t",
        job_id="j_forged",
        attempt=9,
        run_id="r_forged",
        status="broken",
        started_at="2026-12-12T00:00:00Z",
        diagnoses=[
            DiagnosisRecord(code="device_gone", kind="station", message="the board vanished"),
            DiagnosisRecord(code="agent_unreachable", kind="station", message="lost"),
        ],
    )
    Engine._as_data(p, js, 2, rec, seen={"agent_unreachable"})  # type: ignore[arg-type]
    assert (rec.run_id, rec.job_id, rec.attempt) == ("r_real", "j_real", 2)
    kinds = {d.code: d.kind for d in rec.diagnoses}
    assert kinds == {"device_gone": "test", "agent_unreachable": "station"}


def test_the_sandbox_gets_this_jigworks_as_a_wheel(tmp_path: Path):
    import jigworks

    w = own_wheel(tmp_path)
    assert w.name.endswith("-py3-none-any.whl")
    names = zipfile.ZipFile(w).namelist()
    assert "jigworks/sched/attempt.py" in names
    assert any(n.endswith(".dist-info/METADATA") for n in names)
    assert any(n.endswith(".dist-info/RECORD") for n in names)
    assert not any("__pycache__" in n for n in names)
    pkg = Path(next(iter(jigworks.__path__)))
    assert (
        zipfile.ZipFile(w).read("jigworks/sched/attempt.py")
        == (pkg / "sched" / "attempt.py").read_bytes()
    )
    assert own_wheel(tmp_path).read_bytes() == w.read_bytes()  # the same package, the same wheel
