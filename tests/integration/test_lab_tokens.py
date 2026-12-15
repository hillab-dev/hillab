"""Tokens restricted to labs and projects (decision 0014): what they may change and see."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from jigworks.api.app import create_app
from jigworks.api.tokens import TokenRegistry
from jigworks.home import Config, HealthConfig, RepoConfig
from jigworks.plan.compile import Filters
from jigworks.records.index import Index
from jigworks.sched.daemon import Daemon
from jigworks.sched.engine import Engine, RunRequest
from tests.integration.test_labs import two_labs  # noqa: F401  (a fixture)

REPO = "https://example.com/acme/demo.git"
HW = Filters(kinds=["hardware"], tests=["smoke"])


def _config() -> Config:
    return Config(health=HealthConfig(canary_idle=None), repos=[RepoConfig(url=REPO)])


@pytest.fixture
def runs(project, home, two_labs):  # noqa: F811
    """Two runs of project `demo`: one on other-bench's board, one on fake-bench's."""
    out = {}
    for sid in ("other-bench/nrf-b", "fake-bench/nrf-a"):
        engine = Engine(home, _config(), inventory=two_labs, index=Index(home.index_location))
        rec = engine.execute(
            engine.prepare(RunRequest(plan_root=project, repo=REPO, station=sid, filters=HW))
        )
        assert rec.outcome == "passed", [(j.key, j.status, j.reason) for j in rec.jobs]
        out[sid.split("/")[0]] = rec
    return out


@pytest.fixture
def api(home, two_labs, runs):  # noqa: F811
    d = Daemon(home, _config(), two_labs, poll=False)
    d.start()
    yield TestClient(create_app(d, tcp=True)), TokenRegistry(home.tokens)
    d.stop()


def h(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def _jobs(rec):
    hw = next(j for j in rec.jobs if j.kind == "test")
    build = next(j for j in rec.jobs if j.kind == "build")
    return hw, build


def test_a_lab_admin_changes_its_own_labs_stations_only(api):
    client, tokens = api
    _, admin = tokens.create("other-admin", ["lab"], labs=["other-bench"])
    ok = client.post("/stations/other-bench~nrf-b/drain", json={"reason": "x"}, headers=h(admin))
    assert ok.status_code == 200, ok.text
    assert (
        client.post("/stations/other-bench~nrf-b/undrain", json={}, headers=h(admin)).status_code
        == 200
    )
    for verb, body in (("drain", {"reason": "x"}), ("undrain", {}), ("requalify", None)):
        r = client.post(f"/stations/fake-bench~nrf-a/{verb}", json=body, headers=h(admin))
        assert r.status_code == 403 and "lab 'fake-bench'" in r.json()["error"], (verb, r.text)

    # a lease by labels takes its own lab's board, never the other's
    r = client.post(
        "/leases", json={"selector": "board=nrf52840dk", "seconds": 60}, headers=h(admin)
    )
    assert r.status_code == 201 and r.json()["station"] == "other-bench/nrf-b", r.text
    mine = r.json()["lease_id"]
    r = client.post(
        "/leases", json={"selector": "fake-bench/nrf-a", "seconds": 60}, headers=h(admin)
    )
    assert r.status_code == 409 and "in lab(s) other-bench" in r.json()["error"]

    # someone else's lease on the other lab: it can't keep it alive or end it
    _, root = tokens.create("root", ["lab"])
    theirs = client.post(
        "/leases", json={"selector": "fake-bench/nrf-a", "seconds": 60}, headers=h(root)
    ).json()["lease_id"]
    assert client.post(f"/leases/{theirs}/heartbeat", headers=h(admin)).status_code == 403
    assert client.post(f"/leases/{theirs}/end", headers=h(admin)).status_code == 403
    for lid, who in ((mine, admin), (theirs, root)):
        assert client.post(f"/leases/{lid}/end", headers=h(who)).status_code == 200


def test_a_lab_admin_sees_its_stations_and_the_jobs_that_ran_on_them(api, runs):
    client, tokens = api
    _, admin = tokens.create("other-admin", ["read", "lab"], labs=["other-bench"])
    mine_hw, mine_build = _jobs(runs["other-bench"])
    theirs_hw, _ = _jobs(runs["fake-bench"])

    assert [s["id"] for s in client.get("/stations", headers=h(admin)).json()] == [
        "other-bench/nrf-b"
    ]
    st = client.get("/status", headers=h(admin)).json()
    assert list(st["stations"]) == ["other-bench/nrf-b"]
    assert client.get("/stations/fake-bench~nrf-a/events", headers=h(admin)).status_code == 404

    # runs: the one that used its board, with only that job (and no gates)
    listed = [r["id"] for r in client.get("/runs", headers=h(admin)).json()]
    assert listed == [runs["other-bench"].run_id]
    run = client.get(f"/runs/{runs['other-bench'].run_id}", headers=h(admin)).json()
    assert [j["job_id"] for j in run["jobs"]] == [mine_hw.job_id] and run["gates"] == []
    jobs = client.get(f"/runs/{runs['other-bench'].run_id}/jobs", headers=h(admin)).json()
    assert [j["id"] for j in jobs] == [mine_hw.job_id]
    assert client.get(f"/runs/{runs['fake-bench'].run_id}", headers=h(admin)).status_code == 404
    events = client.get(f"/runs/{runs['other-bench'].run_id}/events?wait=0", headers=h(admin))
    assert events.status_code == 404  # the whole run's events: the project's to see

    # its board's job, consoles included; not the build, nor the other lab's job
    files = client.get(f"/jobs/{mine_hw.job_id}/attachments", headers=h(admin)).json()
    console = next(f for f in files["attachments"] if "console" in f)
    got = client.get(f"/jobs/{mine_hw.job_id}/attachments/{console}", headers=h(admin))
    assert got.status_code == 200
    assert client.get(f"/jobs/{mine_hw.job_id}/record", headers=h(admin)).status_code == 200
    for jid in (mine_build.job_id, theirs_hw.job_id):
        assert client.get(f"/jobs/{jid}", headers=h(admin)).status_code == 404
        assert client.get(f"/jobs/{jid}/attachments", headers=h(admin)).status_code == 404

    # a project token sees both runs whole; another project's, neither
    _, dev = tokens.create("demo-dev", ["read"], projects=["demo"])
    assert len(client.get("/runs", headers=h(dev)).json()) == 2
    run = client.get(f"/runs/{runs['fake-bench'].run_id}", headers=h(dev)).json()
    assert len(run["jobs"]) == 2
    _, other = tokens.create("other-dev", ["read"], projects=["other"])
    assert client.get("/runs", headers=h(other)).json() == []
    assert client.get(f"/jobs/{theirs_hw.job_id}", headers=h(other)).status_code == 404
    # an unrestricted token: everything, as before
    _, reader = tokens.create("dashboard", ["read"])
    assert len(client.get("/stations", headers=h(reader)).json()) == 2


def test_runs_overrides_and_repro_follow_the_project(api, runs):
    client, tokens = api
    _, lab_only = tokens.create("lab-only", ["submit", "lab"], labs=["other-bench"])
    _, other = tokens.create("other-ci", ["submit", "lab"], projects=["other"])
    _, demo = tokens.create("demo-ci", ["submit", "lab"], projects=["demo"])
    for t in (lab_only, other):
        r = client.post("/runs", json={"repo": REPO}, headers=h(t))
        assert r.status_code == 403 and "project 'demo'" in r.json()["error"], r.text
    assert client.post("/runs", json={"repo": REPO}, headers=h(demo)).status_code == 201

    rid = runs["other-bench"].run_id
    body = {"reason": "lab trouble"}
    for t in (lab_only, other):
        assert client.post(f"/runs/{rid}/override", json=body, headers=h(t)).status_code == 403
    assert client.post(f"/runs/{rid}/override", json=body, headers=h(demo)).status_code != 403

    # repro: the lab's admin may, of a job on its board, on its board only
    hw, _ = _jobs(runs["other-bench"])
    theirs_hw, _ = _jobs(runs["fake-bench"])
    r = client.post(f"/jobs/{hw.job_id}/repro", json={"any_station": True}, headers=h(lab_only))
    assert r.status_code == 403
    r = client.post(
        f"/jobs/{hw.job_id}/repro", json={"station": "fake-bench/nrf-a"}, headers=h(lab_only)
    )
    assert r.status_code == 403
    r = client.post(f"/jobs/{theirs_hw.job_id}/repro", json={}, headers=h(lab_only))
    assert r.status_code == 403
    assert client.post(f"/jobs/{hw.job_id}/repro", json={}, headers=h(lab_only)).status_code != 403


def test_an_agent_token_registers_stations_in_its_labs_only(api):
    client, tokens = api
    _, agent = tokens.create("guest-agent", ["agent"], labs=["guest-bench"])
    body = {
        "name": "guest",
        "url": "http://127.0.0.1:9",
        "key": "k" * 16,
        "stations": [
            {
                "id": "x",
                "lab": "fake-bench",
                "devices": [
                    {"target": "nrf52840dk/nrf52840", "flash": {"driver": "fake", "board": "x"}}
                ],
            }
        ],
    }
    r = client.post("/agents/register", json=body, headers=h(agent))
    assert r.status_code == 403 and "lab 'fake-bench'" in r.json()["error"]
    body["stations"][0]["lab"] = "guest-bench"
    r = client.post("/agents/register", json=body, headers=h(agent))
    assert r.status_code != 403, r.text


def test_an_admin_token_cant_be_restricted(home):
    with pytest.raises(ValueError, match="admin"):
        TokenRegistry(home.tokens).create("x", ["admin"], labs=["a"])
