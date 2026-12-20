"""Decision 0015, section 3: with a daemon, test code reaches its stations through the daemon's
station proxy with an attempt token; never an agent's key, never a station it didn't lease, and
nothing once its attempt has ended."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from hillab.home import Config, HealthConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote import protocol
from hillab.remote.agent import station_json
from hillab.remote.client import AgentClient, split_unix_url, unix_url
from hillab.remote.grants import GrantError, Grants
from hillab.sched.daemon import Daemon
from hillab.sched.engine import RunRequest
from hillab.station.drivers.base import DriverError
from hillab.station.inventory import AgentRef, Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent

# Test code that tries the other station with its own token, and keeps the token for later.
PRYING = """\
import json
import os
from pathlib import Path

from hillab import phase, test
from hillab.remote.client import AgentClient
from hillab.station.drivers.base import DriverError
from hillab.station.inventory import AgentRef


@phase(kind="setup")
def boot(t):
    t.dut.power.cycle()
    t.dut.flash(t.artifact)
    t.dut.console.expect("app ready", timeout="5s")


@phase
def pry(t):
    out = Path(os.environ["PRY_OUT"])
    token = os.environ.get("HILLAB_ATTEMPT_TOKEN")
    mine = t.station.station.agent.url  # .../attempts/<attempt>/stations/<mine>
    other = mine.rsplit("~", 1)[0] + "~" + ("nrf-b" if mine.endswith("nrf-a") else "nrf-a")
    found = {"token": token, "mine": mine, "agent_key_in_env": False}
    try:
        AgentClient(AgentRef(name="x", url=other, key=token)).request(
            "POST", "/leases", {"station": other.rsplit("/", 1)[1].replace("~", "/")}
        )
        found["other"] = "leased"
    except DriverError as e:
        found["other"] = e.code
    out.write_text(json.dumps(found))


test = test("prying", phases=[boot, pry])
"""


@pytest.fixture
def local_lab(fake_lab):
    return Inventory.load(FIXTURES / "fake_lab")


def _registration(lb, inv: Inventory) -> dict:
    return {
        "name": lb.agent.name,
        "url": lb.url,
        "key": lb.agent.key,
        "protocol": protocol.PROTOCOL_VERSION,
        "stations": [station_json(s) for s in inv.stations],
    }


def add_prying_test(project: Path) -> None:
    (project / "tests" / "prying.py").write_text(PRYING)
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "tests:\n",
            "tests:\n"
            "  - id: prying\n"
            "    build: app\n"
            "    entry: tests/prying.py:test\n"
            "    timeout: 60s\n"
            "    retries: 0\n"
            "    variants:\n"
            "      hw: { provider: lab, requires: { board: nrf52840dk } }\n",
            1,
        )
    )


@pytest.mark.plugin("workers")
def test_attempts_reach_only_their_stations_and_only_while_they_run(
    project, home, local_lab, tmp_path, monkeypatch
):
    from hillab.sched.client import DaemonClient

    add_prying_test(project)
    out = tmp_path / "pry.json"
    monkeypatch.setenv("PRY_OUT", str(out))
    with loopback_agent(local_lab, tmp_path / "lb") as lb:
        d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), None, poll=False)
        d.start()
        try:
            d.register_agent(_registration(lb, local_lab))
            client = DaemonClient(home)
            run = client.submit_and_follow(
                RunRequest(
                    plan_root=project, filters=Filters(kinds=["hardware"], tests=["prying"])
                ),
                lambda k, d: None,
            )
            assert run["outcome"] == "passed", run
            found = json.loads(out.read_text())

            # through the daemon's socket, with a token of its own, never the agent's key
            assert split_unix_url(found["mine"]) is not None
            assert found["token"] and found["token"] != lb.agent.key
            # the other station: refused, and the refusal is with the attempt's attachments
            assert found["other"] == "not_leased"
            tree = ResultsTree(home.results)
            (rec,) = [
                r
                for r in (tree.read_record(p) for p in tree.records(run["run_id"]))
                if r.kind == "test"
            ]
            assert any(a.endswith("station-proxy.log") for a in rec.attachments), rec.attachments
            (spec_path,) = (home.results / "runs" / run["run_id"]).rglob("attempt-spec.json")
            spec = json.loads(spec_path.read_text())
            assert spec["station_proxy"] and set(spec["station_defs"]) == {rec.station_id}
            assert lb.agent.key not in json.dumps(spec)  # no agent key in the spec

            # after the attempt, the same token reaches nothing, not even its own station
            mine = AgentClient(AgentRef(name="x", url=found["mine"], key=found["token"]))
            with pytest.raises(DriverError) as e:
                mine.request("POST", "/leases", {"station": rec.station_id})
            assert e.value.code == "lease_revoked"  # 410: the attempt has ended
            assert d.grants.active() == []
            st = client.get("/status")
            assert all(s["state"] == "ready" for s in st["stations"].values())
        finally:
            d.stop()


def test_station_defs_carry_no_agent_key(local_lab):
    inv = local_lab
    st = inv.stations[0]
    st._agent = AgentRef(name="bench1", url="http://127.0.0.1:1", key="s3cret")
    assert "s3cret" not in json.dumps(st.model_dump(mode="json"))


def test_grants_check_token_station_and_expiry():
    g = Grants()
    token = g.grant("j1-1", {"lab/a": object()}, ttl_s=60)
    assert g.check("j1-1", token, "lab/a").id == "j1-1"
    for bad_token, station, status, code in [
        ("nope", "lab/a", 401, "bad_token"),
        (None, "lab/a", 401, "bad_token"),
        (token, "lab/b", 403, "not_leased"),
    ]:
        with pytest.raises(GrantError) as e:
            g.check("j1-1", bad_token, station)
        assert (e.value.status, e.value.code) == (status, code)
    assert "lab/b" in g.check("j1-1", token).log[-1]
    closed = []
    g.check("j1-1", token).on_revoke.append(lambda: closed.append(True))
    g.revoke("j1-1")
    assert closed == [True]
    with pytest.raises(GrantError) as e:
        g.check("j1-1", token, "lab/a")
    assert e.value.status == 410
    short = g.grant("j2-1", {"lab/a": object()}, ttl_s=0.01)
    time.sleep(0.05)
    with pytest.raises(GrantError) as e:
        g.check("j2-1", short, "lab/a")
    assert e.value.code == "attempt_ended"


def test_unix_urls_round_trip(tmp_path):
    url = unix_url(tmp_path / "d.sock", "/attempts/j-1/stations/lab~a")
    assert split_unix_url(url) == (str(tmp_path / "d.sock"), "/attempts/j-1/stations/lab~a")
    assert split_unix_url("http://127.0.0.1:8780") is None


def test_a_console_gone_on_the_stream_is_an_error_the_proxy_saw():
    """A pulled probe or port mid-test comes down the console stream, not as a failed call:
    the proxy notes it, so the sandbox's device_gone stays a station diagnosis."""
    from hillab.remote.proxy import note_console_gone
    from hillab.station.drivers.base import DeviceGone

    grants = Grants()
    token = grants.grant("j1-1", {"lab/nrf-a": object()}, ttl_s=60)
    g = grants.check("j1-1", token)
    note_console_gone(g, json.dumps({"t": "data", "d": 'say "gone"\n', "at": 1.0}))
    note_console_gone(g, 'not json, but mentions "gone"')
    assert g.seen_errors == set()
    note_console_gone(
        g, json.dumps({"t": "gone", "error": protocol.error_json(DeviceGone("rtt: probe gone"))})
    )
    assert g.seen_errors == {"device_gone"}
