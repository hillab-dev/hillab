"""``hillab mcp`` (D22): the MCP tools against a running daemon and the fake lab, through the
SDK's own client (in memory, as an MCP host would over stdio)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("mcp")

from mcp import Client

from hillab.home import Config
from hillab.integrations.mcp import build_server
from hillab.sched.client import DaemonClient
from hillab.sched.daemon import Daemon


@pytest.fixture
def daemon(home, fake_lab):
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    yield d
    d.stop()


def data(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def test_mcp_tools(daemon, home, project):
    server, leases = build_server(DaemonClient(home))

    async def session():
        async with Client(server) as c:
            tools = (await c.list_tools()).tools
            names = {t.name for t in tools}
            hints = {t.name: t.annotations.read_only_hint for t in tools if t.annotations}
            assert hints["get_run"] is True and hints["start_run"] is False
            assert names == {
                "status",
                "list_stations",
                "list_runs",
                "get_run",
                "start_run",
                "wait_for_run",
                "explain_job",
                "get_test_record",
                "list_attachments",
                "read_attachment",
                "repro_job",
                "lease_station",
                "end_lease",
                "flash_station",
                "reset_station",
                "power_station",
                "read_console",
                "send_console",
                "test_history",
                "station_timeline",
            }
            assert hints["test_history"] is True and hints["station_timeline"] is True

            # run the smoke test on the fake lab and wait for it
            res = data(
                await c.call_tool(
                    "start_run",
                    {
                        "plan_dir": str(project),
                        "tests": ["smoke"],
                        "kinds": ["hardware"],
                        "wait_seconds": 40,  # inside pytest's 60 s, to see the run if late
                    },
                )
            )
            assert res["done"] and res["run"]["outcome"] == "passed", res
            run_id = res["run"]["run_id"]
            runs = data(await c.call_tool("list_runs", {"limit": 5}))
            assert runs[0]["id"] == run_id
            [job] = [j for j in res["run"]["jobs"] if j["kind"] == "test"]

            rec = data(await c.call_tool("get_test_record", {"job_id": job["job_id"]}))
            assert rec["status"] == "passed" and rec["station_id"]
            why = data(await c.call_tool("explain_job", {"job_id": job["job_id"]}))
            assert why["job"]["status"] == "passed" and "the job passed" in why["notes"]
            bad = await c.call_tool("explain_job", {"job_id": job["job_id"], "attempt": 9})
            assert bad.is_error and "no attempt 9" in bad.content[0].text
            files = data(await c.call_tool("list_attachments", {"job_id": job["job_id"]}))
            console = next(f for f in files["attachments"] if f.endswith("console-dut.log"))
            text = data(
                await c.call_tool(
                    "read_attachment",
                    {"job_id": job["job_id"], "name": console, "max_bytes": 100},
                )
            )
            assert text.startswith("[") and "bytes not shown" in text.splitlines()[0]

            # a lease keeps the scheduler off a station until it ends
            lease = data(
                await c.call_tool("lease_station", {"selector": "board=nrf52840dk", "minutes": 5})
            )
            status = data(await c.call_tool("status", {}))
            assert status["stations"][lease["station"]]["state"] == "leased"
            assert lease["lease_id"] in leases.active
            data(await c.call_tool("end_lease", {"lease_id": lease["lease_id"]}))
            assert lease["lease_id"] not in leases.active
            stations = data(await c.call_tool("list_stations", {}))
            assert {s["id"]: s["state"] for s in stations}[lease["station"]] == "ready"

            # the history and the timeline (decision 0017, section 4)
            hist = data(await c.call_tool("test_history", {"test_id": "smoke", "since": "1h"}))
            (series,) = hist["series"]
            assert series["rows"][0]["run_id"] == run_id and series["summary"]["passed"] == 1
            tl = data(await c.call_tool("station_timeline", {"since": "1h"}))
            lane = next(x for x in tl["lanes"] if x["name"] == rec["station_id"])
            assert lane["attempts"] == 1 and lane["busy_s"] > 0
            assert any(b["state"] == "leased" for b in tl["bands"])  # the lease above
            bad = await c.call_tool("test_history", {"test_id": "nope"})
            assert bad.is_error and "no test" in bad.content[0].text
            # their filters: until, lab, station (and the timeline's project)
            sid = rec["station_id"]
            lab = sid.split("/", 1)[0]
            later = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
            for args in ({"lab": lab}, {"station": sid}, {"until": later}):
                got = data(await c.call_tool("test_history", {"test_id": "smoke", **args}))
                assert got["series"][0]["rows"][0]["run_id"] == run_id, args
            elsewhere = data(
                await c.call_tool("test_history", {"test_id": "smoke", "lab": "nowhere"})
            )
            assert elsewhere["series"] == []
            early = data(await c.call_tool("test_history", {"test_id": "smoke", "until": "2h"}))
            assert early["series"] == [] and early["until"]
            # one case (the fake lab's test records none: no path matches)
            case = data(await c.call_tool("test_history", {"test_id": "smoke", "case": "boot"}))
            assert case["series"] == [] and case["candidates"] == [] and case["case"] == "boot"
            one = data(await c.call_tool("station_timeline", {"since": "1h", "station": sid}))
            assert [x["name"] for x in one["lanes"]] == [sid]
            in_lab = data(await c.call_tool("station_timeline", {"since": "1h", "lab": lab}))
            assert sid in [x["name"] for x in in_lab["lanes"]]
            none = data(await c.call_tool("station_timeline", {"since": "1h", "project": "nobody"}))
            assert none["attempts"] == [] and none["lanes"] == []
            earlier = data(await c.call_tool("station_timeline", {"since": "2h", "until": "1h"}))
            assert earlier["attempts"] == []

            # errors come back as tool errors, with the daemon's message
            bad = await c.call_tool("get_run", {"run_id": "r_nope"})
            assert bad.is_error and "no such run" in bad.content[0].text.lower(), bad.content
            bad = await c.call_tool("start_run", {})
            assert bad.is_error and "plan_dir or repo" in bad.content[0].text

    asyncio.run(session())
    leases.close()


@pytest.mark.plugin("mcp")
def test_mcp_command_without_a_daemon(home):
    from typer.testing import CliRunner

    from hillab.cli import app

    res = CliRunner().invoke(app, ["mcp", "--url", "http://127.0.0.1:9"], env={"HILLAB_TOKEN": ""})
    assert res.exit_code == 2 and "HILLAB_TOKEN" in res.output
