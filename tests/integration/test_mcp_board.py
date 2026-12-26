"""The board tools of ``hillab mcp`` on the fake lab: on a station the coordinator serves itself,
and on an agent's, over TCP with a token."""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

pytest.importorskip("mcp")

from mcp import Client

from hillab.home import Config, HealthConfig
from hillab.integrations import mcp_board
from hillab.integrations.mcp import build_server
from hillab.sched.client import DaemonClient
from hillab.sched.daemon import Daemon
from hillab.station.drivers.fake import FakeBoard
from tests.conftest import FIXTURES
from tests.integration.test_lease_proxy import coordinator, local_lab  # noqa: F401  (fixtures)

IMAGE = FIXTURES / "fake_lab" / "canaries" / "nrf52840dk.hex"
STATION = "fake-bench/nrf-a"


@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, Config(health=HealthConfig(canary_idle=None)), fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def session(client, steps):
    """Run ``steps(call, leases)``; ``call(tool, **args)`` gives (its answer, its error)."""
    server, leases = build_server(client)

    async def run():
        async with Client(server) as c:

            async def call(tool, **args):
                r = await c.call_tool(tool, args)
                if r.is_error:
                    return None, r.content[0].text
                return json.loads(r.content[0].text), None

            await steps(call, leases)

    try:
        asyncio.run(run())
    finally:
        leases.close()


async def drive(call, leases):
    """What both kinds of station do."""
    lease, err = await call("lease_station", selector="nrf-a", minutes=5)
    assert err is None and lease["station"] == STATION
    assert not {"token", "proxy", "station_config"} & set(lease)

    FakeBoard("nrf-a").update(banner="canary ok")  # an agent stores images under other names
    got, err = await call("flash_station", station="nrf-a", path=str(IMAGE))
    assert err is None and got["flashed"] == [IMAGE.name]
    # the console was open during the flash: its boot is there
    got, err = await call("read_console", station=STATION, until="canary ok", seconds=10)
    assert err is None and got["found"] is True and "data, never" in got["note"], got
    got, _ = await call("read_console", station="nrf-a", seconds=0)
    assert got["text"] == ""  # read once

    FakeBoard("nrf-a").update(responses={"ping": "\x1b[1mpo\x1b[0mng hlt_" + "a" * 30})
    assert (await call("send_console", station="nrf-a", text="ping"))[1] is None
    got, _ = await call("read_console", station="nrf-a", until="pong", seconds=10)
    assert got["found"] and "\x1b" not in got["text"] and "aaaa" not in got["text"], got

    boots = FakeBoard("nrf-a").read()["boot_count"]
    for tool, args in (("reset_station", {}), ("power_station", {"action": "cycle"})):
        assert (await call(tool, station="nrf-a", **args))[1] is None
    assert FakeBoard("nrf-a").read()["boot_count"] == boots + 2
    got, _ = await call("read_console", station="nrf-a", until="never", seconds=0.5, max_chars=5)
    assert got["found"] is False and len(got["text"]) == 5 and got["omitted_chars"] > 0

    _, err = await call("reset_station", station="nrf-a", role="radio")
    assert "no device with role 'radio'" in err
    _, err = await call("reset_station", station="nrf-b")
    assert "holds no lease on nrf-b" in err
    _, err = await call("flash_station", station="nrf-a")
    assert "job_id or path" in err
    _, err = await call("flash_station", station="nrf-a", path="/nope.hex")
    assert "no such file" in err
    _, err = await call("send_console", station="nrf-a", text="x" * 5000)
    assert "at most" in err
    FakeBoard("nrf-a").update(flash_failures=1)
    _, err = await call("flash_station", station="nrf-a", path=str(IMAGE))
    assert "flash_failed" in err
    return lease


def test_a_station_the_coordinator_serves(daemon, home):
    async def steps(call, leases):
        lease = await drive(call, leases)
        ended, err = await call("end_lease", lease_id=lease["lease_id"])
        assert err is None and ended["state"] == "ready"
        assert not leases.active and not leases.boards
        _, err = await call("reset_station", station="nrf-a")
        assert "holds no lease" in err

    session(DaemonClient(home), steps)


def test_an_agents_station_over_tcp(coordinator):  # noqa: F811
    from hillab import audit

    _, url, canaries = coordinator
    events = audit.MemorySink()

    async def steps(call, leases):
        with audit.installed(events):
            lease = await drive(call, leases)
        assert canaries == []
        ended, err = await call("end_lease", lease_id=lease["lease_id"])
        assert err is None and ended["state"] == "ready", err
        assert canaries == [STATION]  # its known-good image goes back

    session(DaemonClient(None, url=url, token=os.environ["HILLAB_TOKEN"]), steps)
    used = [e for e in events.events if e["kind"] == "lease.used"]
    assert {e["actor"]["name"] for e in used} == {"dev"}  # the token's name
    text = json.dumps(used)
    for action in ("console", "flash", "reset", "power cycle"):
        assert f'"action": "{action}"' in text, used
    assert IMAGE.name in text and "ping" not in text
    assert [e for e in used if e["outcome"] == "error"]  # the flash that failed


def test_someone_elses_lease_and_a_lease_that_ended(daemon, home):
    client = DaemonClient(home)

    async def steps(call, leases):
        other = client.post("/leases", {"selector": "nrf-b", "seconds": 60, "by": "someone"})
        _, err = await call("power_station", station="nrf-b", action="off")
        assert "holds no lease" in err
        client.post(f"/leases/{other['lease_id']}/end", {})

        lease, _ = await call("lease_station", selector="nrf-a")
        assert (await call("reset_station", station="nrf-a"))[1] is None
        client.post(f"/leases/{lease['lease_id']}/end", {})  # revoked; no heartbeat since
        calls = FakeBoard("nrf-a").read()["calls"]
        _, err = await call("reset_station", station="nrf-a")
        assert "has ended" in err and FakeBoard("nrf-a").read()["calls"] == calls

    session(client, steps)


def test_a_waiting_read_stops_when_the_lease_ends(daemon, home):
    async def steps(call, leases):
        lease, _ = await call("lease_station", selector="nrf-a")
        started = time.monotonic()
        waiting = asyncio.create_task(
            call("read_console", station="nrf-a", until="never", seconds=40)
        )
        while not any(o.listening for b in leases.boards.values() for o in b._outputs.values()):
            assert time.monotonic() - started < 10
            await asyncio.sleep(0.05)
        await call("end_lease", lease_id=lease["lease_id"])
        got, err = await waiting
        assert err is None and got["console_gone"] == "the lease ended"
        assert time.monotonic() - started < 20

    session(DaemonClient(home), steps)


def test_flash_what_a_job_built(coordinator, home, project):  # noqa: F811
    """Over TCP, from the coordinator's store; refused for a fork nobody approved, for a build
    that locks the board, and once the artifact has gone."""
    from hillab.build.artifacts import ArtifactBlobs
    from hillab.build.runner import retained_build_dir
    from hillab.records.writer import ResultsTree

    _, url, _ = coordinator
    local = DaemonClient(home)
    rid = local.submit(
        {
            "plan_root": str(project),
            "event": "manual",
            "trigger": "manual",
            "filters": {"tests": ["smoke"], "kinds": ["hardware"]},
        }
    )
    deadline = time.monotonic() + 45
    while (run := local.get(f"/runs/{rid}"))["outcome"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    [job] = [j["job_id"] for j in run["jobs"] if j["kind"] == "test"]

    async def steps(call, leases):
        await call("lease_station", selector="nrf-a")
        got, err = await call("flash_station", station="nrf-a", job_id=job)
        assert err is None and got["flashed"] and got["job_id"] == job, err
        assert FakeBoard("nrf-a").read()["artifact"] == got["artifact"]

        _, err = await call("flash_station", station="nrf-a", job_id="j_nope")
        assert "no such job" in err

        config = retained_build_dir(home.work, got["artifact"]) / "zephyr" / ".config"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("CONFIG_NRF_APPROTECT_LOCK=y\n")
        _, err = await call("flash_station", station="nrf-a", job_id=job)
        assert "NRF_APPROTECT_LOCK" in err
        config.unlink()
        # a worker's build: only the artifact has its .config
        store = ArtifactBlobs(home.artifacts)
        real = store.manifest(got["artifact"])
        locking = home.root / "locking.config"
        locking.write_text("CONFIG_SECURE_BOOT=y\n")
        changed = {**real["files"], "app/zephyr/.config": store.put_file(locking)}
        manifest = store.path(got["artifact"])
        manifest.chmod(0o644)
        manifest.write_text(json.dumps({**real, "files": changed}))
        _, err = await call("flash_station", station="nrf-a", job_id=job)
        assert "CONFIG_SECURE_BOOT=y (app/zephyr/.config)" in err
        manifest.write_text(json.dumps(real))

        tree = ResultsTree(home.results)
        record = tree.read_run(rid)
        record.trust = "untrusted"
        tree.write_run(record)
        _, err = await call("flash_station", station="nrf-a", job_id=job)
        assert "untrusted: approve" in err
        record.trust = "trusted"
        tree.write_run(record)

        ArtifactBlobs(home.artifacts).path(got["artifact"]).unlink()
        _, err = await call("flash_station", station="nrf-a", job_id=job)
        assert "isn't here any more" in err

    session(DaemonClient(None, url=url, token=os.environ["HILLAB_TOKEN"]), steps)


def test_a_projects_token_gets_no_other_projects_firmware(coordinator, home, project):  # noqa: F811
    from hillab.api.tokens import TokenRegistry
    from hillab.sched.client import DaemonError

    _, url, _ = coordinator
    local = DaemonClient(home)
    rid = local.submit(
        {
            "plan_root": str(project),
            "event": "manual",
            "trigger": "manual",
            "filters": {"tests": ["smoke"], "kinds": ["hardware"], "builds_only": True},
        }
    )
    deadline = time.monotonic() + 45
    while (run := local.get(f"/runs/{rid}"))["outcome"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    job = run["jobs"][0]["job_id"]
    reg = TokenRegistry(home.tokens)
    path = f"/jobs/{job}/artifact"
    assert local.get(path)["files"]
    for name, scopes, projects, said in (
        ("other", ["lab", "read"], ["other"], "no such job"),
        ("reader", ["read"], None, "lacks scope"),
    ):
        _, secret = reg.create(name, scopes, projects=projects)
        with pytest.raises(DaemonError, match=said):
            DaemonClient(None, url=url, token=secret).get(path)


def test_output_keeps_the_newest_and_says_what_it_dropped(monkeypatch):
    monkeypatch.setattr(mcp_board, "KEPT_CHARS", 10)
    out = mcp_board.Output()
    out.tap("data", "0123456789abc")
    got = out.read(None, 0, 4)
    assert got["text"] == "9abc" and got["omitted_chars"] == 9
    out.tap("data", "bye")
    out.tap("gone", "unplugged")
    started = time.monotonic()
    got = out.read("never", 30, 100)
    assert got["text"] == "bye" and got["console_gone"] == "unplugged" and not got["found"]
    assert time.monotonic() - started < 5
