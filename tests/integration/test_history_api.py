"""History and the timeline over HTTP, the CLI and the fake lab (decision 0017, section 4):
who sees what (tokens and people), the CLI's local and ``--url`` documents, and a lease
reuse's held and restoring bands."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import (
    ApiConfig,
    AuthConfig,
    Config,
    HealthConfig,
    LabConfig,
    ProviderConfig,
    RepoConfig,
)
from hillab.plan.compile import Filters
from hillab.records import history as h
from hillab.records.index import Index
from hillab.records.models import CaseRecord
from hillab.records.writer import ResultsTree
from hillab.sched import holds
from hillab.sched.client import DaemonClient, DaemonError
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.util.timefmt import iso, utcnow
from tests.helpers.access import given
from tests.helpers.ports import free_port
from tests.integration.test_labs import two_labs  # noqa: F401  (a fixture)
from tests.integration.test_lease_reuse import _plan
from tests.unit.test_route_policy import Sessions, person

DEMO = "https://example.com/acme/demo.git"
OTHER = "https://example.com/acme/other.git"  # the same plan (its name is "demo" too)
THIRD = "https://example.com/acme/third.git"  # no runs
HW = Filters(kinds=["hardware"], tests=["smoke"])


def config() -> Config:
    return Config(
        health=HealthConfig(canary_idle=None),
        api=ApiConfig(listen=f"127.0.0.1:{free_port()}"),  # login needs a TCP listener
        auth=AuthConfig(
            public_url="https://hl.example",
            admins=["github:root"],
            providers=[
                ProviderConfig(
                    name="github",
                    kind="github",
                    client_id="x",
                    allow={"orgs": ["acme"]},  # type: ignore[arg-type]
                )
            ],
        ),
        repos=[
            RepoConfig(url=DEMO),
            RepoConfig(url=OTHER),
            RepoConfig(url=THIRD),
        ],
        labs=[
            LabConfig(id="fake-bench", projects=["demo", "other"]),
            LabConfig(id="other-bench", projects=["other"]),
        ],
    )


ACCESS = given(
    {
        "demo": {"viewer": ["github:demo-view"]},
        "other": {"maintainer": ["github:other-max"]},
        "third": {"maintainer": ["github:outsider"]},
    },
    labs={"other-bench": ["github:bench-admin"]},
)


@pytest.fixture
def world(project, home, two_labs):  # noqa: F811
    """demo's run on fake-bench/nrf-a; other's on fake-bench/nrf-a and other-bench/nrf-b (the
    two repos share a plan, and its name); then a person's lease of fake-bench/nrf-a."""
    cfg = config()
    runs = {}
    for name, repo, sid in (
        ("demo", DEMO, "fake-bench/nrf-a"),
        ("other-a", OTHER, "fake-bench/nrf-a"),
        ("other-b", OTHER, "other-bench/nrf-b"),
    ):
        engine = Engine(home, cfg, inventory=two_labs, index=Index(home.index_location))
        rec = engine.execute(
            engine.prepare(RunRequest(plan_root=project, repo=repo, station=sid, filters=HW))
        )
        assert rec.outcome == "passed", [(j.key, j.status, j.reason) for j in rec.jobs]
        runs[name] = rec
    d = Daemon(home, cfg, two_labs, poll=False)
    d.start()
    lease = d.lease_start("fake-bench/nrf-a", by="root", seconds=600)["lease_id"]
    d.lease_end(lease)
    try:
        yield SimpleNamespace(d=d, cfg=cfg, runs=runs, tokens=TokenRegistry(home.tokens))
    finally:
        d.stop()


def hw(rec):
    return next(j for j in rec.jobs if j.kind == "test")


def as_person(world, login: str) -> tuple[TestClient, dict[str, str]]:
    world.d.sessions = Sessions(person(login, world.cfg, ACCESS))
    world.d.sessions.daemon = world.d
    return TestClient(create_app(world.d, tcp=True)), {"Authorization": "Bearer hlsess_x"}


def as_token(world, scopes: list[str], **kw) -> tuple[TestClient, dict[str, str]]:
    _, secret = world.tokens.create(f"t{len(world.tokens.list())}", scopes, **kw)
    return TestClient(create_app(world.d, tcp=True)), {"Authorization": f"Bearer {secret}"}


def seen(client: TestClient, headers: dict[str, str]) -> SimpleNamespace:
    """What a caller gets from the three routes."""
    tests = client.get("/tests", headers=headers)
    hist = client.get("/tests/smoke/history", headers=headers)
    tl = client.get("/timeline", headers=headers)
    assert tests.status_code == 200 and tl.status_code == 200, (tests.text, tl.text)
    t = tl.json()
    return SimpleNamespace(
        tests=tests.json(),
        series={(s["project"], len(s["rows"])) for s in hist.json()["series"]}
        if hist.status_code == 200
        else None,
        history_status=hist.status_code,
        projects=sorted(s["project"] for s in tests.json()["series"]),
        lanes=[lane["name"] for lane in t["lanes"]],
        bars=[(b["lane"], b["status"], b.get("project")) for b in t["attempts"]],
        bands=t["bands"],
    )


@pytest.mark.plugin("auth")
def test_the_socket_and_an_admin_see_everything(world):
    for client, headers in (
        (TestClient(create_app(world.d, tcp=False)), {}),
        as_person(world, "root"),
        as_token(world, ["read"]),  # a token with no lists: as before 0014, everything
    ):
        got = seen(client, headers)
        assert got.projects == ["demo", "other"]
        assert got.series == {("demo", 1), ("other", 2)}
        assert got.tests["runs"]["total"] == 3
        assert set(got.lanes) == {"fake-bench/nrf-a", "other-bench/nrf-b", "builds"}
        assert {(lane, project) for lane, st, project in got.bars if lane != "builds"} == {
            ("fake-bench/nrf-a", "demo"),
            ("fake-bench/nrf-a", "other"),
            ("other-bench/nrf-b", "other"),
        }
        assert "busy" not in {st for _, st, _ in got.bars}
        # the person's lease: a leased band with no attempt in it
        assert any(b["state"] == "leased" and b.get("by") == "root" for b in got.bands)


@pytest.mark.plugin("auth")
def test_a_project_viewer_sees_its_series_and_others_as_busy(world):
    got = seen(*as_person(world, "demo-view"))
    assert got.projects == ["demo"] and got.series == {("demo", 1)}
    assert got.tests["runs"]["total"] == 1
    # its lab's station (fake-bench allows demo), not other-bench's; its own builds only
    assert set(got.lanes) == {"fake-bench/nrf-a", "builds"}
    on_a = [(st, p) for lane, st, p in got.bars if lane == "fake-bench/nrf-a"]
    assert ("passed", "demo") in on_a and ("busy", None) in on_a
    assert {p for lane, _, p in got.bars if lane == "builds"} == {"demo"}
    # a busy bar says nothing but the lane and the times
    tl = as_person(world, "demo-view")
    busy = [
        b for b in tl[0].get("/timeline", headers=tl[1]).json()["attempts"] if b["status"] == "busy"
    ]
    assert busy and all(set(b) == {"lane", "start", "end", "status"} for b in busy)


@pytest.mark.plugin("auth")
@pytest.mark.parametrize("who", ["token", "lab-admin"])
def test_a_lab_restricted_caller_sees_that_labs_lanes_and_jobs(world, who):
    client, headers = (
        as_token(world, ["read"], labs=["other-bench"])
        if who == "token"
        else as_person(world, "bench-admin")
    )
    got = seen(client, headers)
    # of other's two runs, only the job that ran on other-bench/nrf-b
    assert got.series == {("other", 1)} and got.projects == ["other"]
    assert got.lanes == ["other-bench/nrf-b"]
    assert got.bars == [("other-bench/nrf-b", "passed", "other")]
    r = client.get("/tests/smoke/history", headers=headers).json()
    assert r["series"][0]["rows"][0]["job_id"] == hw(world.runs["other-b"]).job_id


@pytest.mark.plugin("auth")
def test_an_outsider_gets_404_and_nothing(world):
    got = seen(*as_person(world, "outsider"))  # maintainer of a project with no runs
    assert (
        got.history_status == 404 and got.tests["series"] == [] and got.tests["runs"]["total"] == 0
    )
    assert got.lanes == [] and got.bars == [] and got.bands == []
    client, headers = as_token(world, ["read"], projects=["third"])
    assert client.get("/tests/smoke/history", headers=headers).status_code == 404
    assert client.get("/tests", headers=headers).json()["series"] == []
    # a token of another project still sees the stations' use, never whose
    bars = client.get("/timeline", headers=headers).json()["attempts"]
    assert bars and {b["status"] for b in bars} == {"busy"}


@pytest.mark.plugin("auth")
def test_runs_filter_by_policy_project_not_plan_name(world):
    client = TestClient(create_app(world.d, tcp=False))
    ids = lambda p: {r["id"] for r in client.get("/runs", params={"project": p}).json()}  # noqa: E731
    assert ids("demo") == {world.runs["demo"].run_id}  # the plan's name is "demo" in all three
    assert ids("other") == {world.runs["other-a"].run_id, world.runs["other-b"].run_id}
    assert ids("nobody") == set()
    client, headers = as_person(world, "demo-view")
    assert client.get("/runs", params={"project": "other"}, headers=headers).json() == []


def test_history_routes_take_filters_and_refuse_bad_windows(world):
    client = TestClient(create_app(world.d, tcp=False))
    r = client.get("/tests/demo~smoke/history", params={"project": "other", "limit": 1})
    assert r.status_code == 200
    (series,) = r.json()["series"]
    assert series["project"] == "other" and series["truncated"] and len(series["rows"]) == 1
    run_b = world.runs["other-b"].run_id
    r = client.get("/tests", params={"run": [run_b], "failures": "true"}).json()
    assert r["runs"] == {"total": 1, "outcomes": {"passed": 1}} and r["failures"] == []
    assert client.get("/tests", params={"since": "soon"}).status_code == 400
    # a soak's list: at most 1000 runs a request
    many = [run_b] + [f"r_{i:026d}" for i in range(1000)]
    for path in ("/tests", "/tests/smoke/history"):
        r = client.get(path, params={"run": many})
        assert r.status_code == 400 and "too many runs" in r.text, path
    r = client.get("/tests", params={"run": many[:1000]}).json()
    assert r["runs"]["total"] == 1
    assert client.get("/timeline", params={"since": "8d"}).status_code == 400
    assert client.get("/tests/nope/history").status_code == 404
    lab = client.get("/timeline", params={"lab": "other-bench"}).json()
    assert [lane["name"] for lane in lab["lanes"]] == ["other-bench/nrf-b"]


def test_cli_json_is_the_same_locally_and_over_the_api(world, home, monkeypatch):
    _, secret = world.tokens.create("admin", ["admin"])
    api = TestClient(create_app(world.d, tcp=True))

    def get(self, path, timeout=60):
        r = api.get(path, headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code >= 400:
            raise DaemonError(r.json().get("error"))
        return r.json()

    monkeypatch.setattr(DaemonClient, "get", get)
    monkeypatch.setenv("HILLAB_TOKEN", secret)
    runner = CliRunner()
    now = utcnow()
    window = ["--since", iso(now - timedelta(hours=1)), "--until", iso(now + timedelta(minutes=5))]
    runs = home.root.parent / "soak-runs.txt"
    runs.write_text("# a soak\n" + "\n".join(r.run_id for r in world.runs.values()) + "\n")
    for args in (
        ["history", *window],
        ["history", *window, "--failures", "--runs", str(runs)],
        ["history", "smoke", *window, "--project", "other"],
        ["history", "demo/smoke", *window, "--limit", "1"],
        ["timeline", *window],
        ["timeline", *window, "--lab", "fake-bench"],
    ):
        local = runner.invoke(cli, [*args, "--json", "--home", str(home.root)])
        remote = runner.invoke(cli, [*args, "--json", "--url", "http://127.0.0.1:8780"])
        assert local.exit_code == 0 and remote.exit_code == 0, (args, local.output, remote.output)
        a, b = json.loads(local.stdout), json.loads(remote.stdout)
        assert a == b, args
        assert a["data"].get("series") or a["data"].get("lanes"), args
        # and the human output runs
        text = runner.invoke(cli, [*args, "--home", str(home.root)])
        assert text.exit_code == 0, text.output
    # a soak list past 1000 runs goes to the coordinator's own index, not over --url
    big = home.root.parent / "big-soak.txt"
    big.write_text(
        "\n".join([*(r.run_id for r in world.runs.values()), *(f"r_{i:026d}" for i in range(1000))])
        + "\n"
    )
    refused = runner.invoke(cli, ["history", "--runs", str(big), "--url", "http://127.0.0.1:8780"])
    assert refused.exit_code == 2 and "on the coordinator" in refused.output
    local = runner.invoke(cli, ["history", "--runs", str(big), "--json", "--home", str(home.root)])
    assert local.exit_code == 0 and json.loads(local.stdout)["data"]["runs"]["total"] == 3
    missing = runner.invoke(cli, ["history", "nope", "--home", str(home.root)])
    assert missing.exit_code == 1 and "no test nope" in missing.output
    missing = runner.invoke(cli, ["history", "nope", "--url", "http://127.0.0.1:8780"])
    assert missing.exit_code == 1 and "no test nope" in missing.output


# ------------------------------------------------------------------ one case
BOOT = "tests/test_boot.py/test_boot"


def add_cases(world) -> None:
    """Cases in each run's smoke record (the fake lab's test records none): the boot test
    fails in other's run on nrf-b."""
    results = ResultsTree(world.d.home.results)
    for name, rec in world.runs.items():
        job = hw(rec)
        path = results.attempt_dir(rec.run_id, job.job_id, job.attempts) / "record.json"
        record = results.read_record(path)
        status = "failed" if name == "other-b" else "passed"
        record.cases = [
            CaseRecord(
                name="tests",
                children=[
                    CaseRecord(
                        name="test_boot.py",
                        children=[CaseRecord(name="test_boot", status=status, duration_ms=7)],
                    )
                ],
            )
        ]
        results.write_record(record)


@pytest.mark.plugin("auth")
def test_one_case_over_the_api_with_the_callers_view(world):
    add_cases(world)
    client = TestClient(create_app(world.d, tcp=False))
    got = client.get("/tests/smoke/history", params={"case": "test_boot"}).json()
    assert got["case"] == BOOT and "candidates" not in got
    by = {s["project"]: s for s in got["series"]}
    assert {p: [r["status"] for r in s["rows"]] for p, s in by.items()} == {
        "demo": ["passed"],
        "other": ["failed", "passed"],
    }
    assert by["other"]["summary"]["pass_rate"] == 0.5 and by["other"]["absent"] == 0
    assert "values" not in by["other"]["rows"][0]
    nope = client.get("/tests/smoke/history", params={"case": "nope"}).json()
    assert nope["series"] == [] and nope["candidates"] == []
    assert client.get("/tests/nope/history", params={"case": BOOT}).status_code == 404
    # what the caller sees: the lab-restricted token, other's nrf-b job only
    client, headers = as_token(world, ["read"], labs=["other-bench"])
    r = client.get("/tests/smoke/history", params={"case": BOOT}, headers=headers).json()
    assert [(s["project"], [x["job_id"] for x in s["rows"]]) for s in r["series"]] == [
        ("other", [hw(world.runs["other-b"]).job_id])
    ]
    client, headers = as_person(world, "outsider")
    r = client.get("/tests/smoke/history", params={"case": BOOT}, headers=headers)
    assert r.status_code == 404


def test_one_case_in_the_cli_locally_and_over_the_api(world, home, monkeypatch):
    add_cases(world)
    _, secret = world.tokens.create("admin", ["admin"])
    api = TestClient(create_app(world.d, tcp=True))

    def get(self, path, timeout=60):
        r = api.get(path, headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code >= 400:
            raise DaemonError(r.json().get("error"))
        return r.json()

    monkeypatch.setattr(DaemonClient, "get", get)
    monkeypatch.setenv("HILLAB_TOKEN", secret)
    runner = CliRunner()
    for args in (
        ["history", "smoke", "--case", "test_boot"],
        ["history", "smoke", "--case", BOOT, "--project", "other", "--limit", "1"],
        ["history", "smoke", "--case", "nope"],
    ):
        local = runner.invoke(cli, [*args, "--json", "--home", str(home.root)])
        remote = runner.invoke(cli, [*args, "--json", "--url", "http://127.0.0.1:8780"])
        assert local.exit_code == 0 and remote.exit_code == 0, (args, local.output, remote.output)
        assert json.loads(local.stdout) == json.loads(remote.stdout), args
        text = runner.invoke(cli, [*args, "--home", str(home.root)])
        assert text.exit_code == 0, text.output
    text = runner.invoke(cli, ["history", "smoke", "--case", "test_boot", "--home", str(home.root)])
    assert BOOT in text.output and "pass rate 50%" in text.output
    text = runner.invoke(cli, ["history", "smoke", "--case", "nope", "--home", str(home.root)])
    assert "no case matches 'nope'" in text.output
    wrong = runner.invoke(cli, ["history", "--case", BOOT, "--home", str(home.root)])
    assert wrong.exit_code == 2 and "go with a TEST" in wrong.output


# ------------------------------------------------------------------ lease reuse on the fake lab
@pytest.mark.parametrize("hold_ends", [False, True])
def test_a_lease_reuse_shows_as_held_then_restoring(
    project, home, fake_lab, monkeypatch, hold_ends
):
    """Two jobs of one run share a lease on a "Linux" station (the fake lab's boards, with the
    engine told they write whole images): the station is held between them. When the hold
    ends instead of being taken (no follower soon enough), the known-good image is written
    back: a restoring band."""
    monkeypatch.setattr(holds, "writes_images", lambda station: True)
    if hold_ends:
        monkeypatch.setattr(holds, "HOLD_WAIT_S", 0.0)
    _plan(project)
    index = Index(home.index_location)
    engine = Engine(
        home, Config(health=HealthConfig(canary_idle=None)), inventory=fake_lab, index=index
    )
    rec = engine.execute(
        engine.prepare(
            RunRequest(plan_root=project, filters=Filters(kinds=["hardware"]), station="nrf-a")
        )
    )
    assert rec.outcome == "passed", [(j.key, j.status, j.reason) for j in rec.jobs]
    tl = h.timeline_data(index, h.Window(since="1h"), config=engine.config)
    sid = "fake-bench/nrf-a"
    bands = [b for b in tl["bands"] if b["lane"] == sid]
    bars = [b for b in tl["attempts"] if b["lane"] == sid]
    assert len(bars) == 2
    (held,) = [b for b in bands if b["state"] == "held"]
    first, second = sorted(bars, key=lambda b: b["start"])
    assert first["end"] <= held["start"] and held["end"] <= second["start"]
    restoring = [b for b in bands if b["state"] == "restoring"]
    # the known-good image after the last job, on the ordinary path (restore → known_good)
    assert restoring[-1]["start"] >= second["end"]
    if hold_ends:
        assert len(restoring) == 2
        assert restoring[0]["start"] == held["end"] and restoring[0]["end"] <= second["start"]
    else:
        assert len(restoring) == 1  # none between the jobs: the lease was handed on
        # the lease was reused: the next lease begins where the hold ends
        nxt = next(b for b in bands if b["state"] == "leased" and b["start"] >= held["end"])
        assert nxt["start"] == held["end"]
    (lane,) = [x for x in tl["lanes"] if x["name"] == sid]
    assert lane["held_s"] > 0 and lane["busy_s"] > 0
    # a rebuilt index gives the same timeline: the hold events are in history.jsonl
    # (the file's and the index's times of one event may differ by a millisecond; under load a
    # reset of a few milliseconds may be a band in one and none in the other)
    rebuilt = Index.rebuild(home.root / "rebuilt.db", home.results)
    again = h.timeline_data(
        rebuilt, h.Window(since=tl["since"], until=tl["until"]), config=engine.config
    )

    def lasting(bs):  # the hold's bands; short resets may land either side of any cut-off
        return [b for b in bs if b["state"] in ("held", "restoring")]

    redone = lasting([b for b in again["bands"] if b["lane"] == sid])
    kept = lasting(bands)
    assert [b["state"] for b in redone] == [b["state"] for b in kept]
    for a, b in zip(kept, redone, strict=True):
        for k in ("start", "end"):
            gap = abs((h.parse_time(a[k]) - h.parse_time(b[k])).total_seconds())
            assert gap < 0.05, (a, b)


def test_explain_follows_the_jobs_visibility(world):
    """A project's token gets its jobs explained; another project's are as if absent."""
    mine, other = hw(world.runs["demo"]).job_id, hw(world.runs["other-b"]).job_id
    client, headers = as_token(world, ["read"], projects=["demo"])
    got = client.get(f"/jobs/{mine}/explain", headers=headers)
    assert got.status_code == 200 and got.json()["job"]["project"] == "demo"
    assert client.get(f"/jobs/{other}/explain", headers=headers).status_code == 404
    assert client.get(f"/jobs/{mine}/explain?lines=0", headers=headers).status_code == 422
