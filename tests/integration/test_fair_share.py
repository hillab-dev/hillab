"""Fair share in the daemon (decision 0017, section 1): two projects' nightlies on the fake
lab, admission and stations shared; usage seeded again after a restart; ``/status``'s share,
filtered for a restricted token."""

from __future__ import annotations

import shutil
from typing import Any

import pytest
from fastapi.testclient import TestClient

from jigworks.api.app import create_app
from jigworks.api.tokens import TokenRegistry
from jigworks.home import Config, HealthConfig, RepoConfig
from jigworks.records.writer import ResultsTree
from jigworks.sched.daemon import Daemon
from tests.integration.test_daemon import wait_for
from tests.integration.test_run import records

A, B = "https://example.com/acme/a.git", "https://example.com/acme/b.git"
DONE = ("passed", "failed", "incomplete", "error")


def _config() -> Config:
    return Config(
        health=HealthConfig(canary_idle=None),
        repos=[RepoConfig(url=A, name="a"), RepoConfig(url=B, name="b")],
    )


def _body(project, repo: str, n: int) -> dict[str, Any]:
    # each run its own copy of the plan whose build differs a little: identical builds that
    # finish at once trip over each other in the build cache (build/runner.py's rename)
    copy = project.parent / f"{project.name}-{repo[-5]}{n}"
    shutil.copytree(project, copy, symlinks=True)
    fake = copy / "fake_build.py"
    unique = str(n + (4 if repo == B else 0))
    fake.write_text(
        fake.read_text().replace('"FAKE_ROM_EXTRA", "0"', f'"FAKE_ROM_EXTRA", "{unique}"')
    )
    return {
        "plan_root": str(copy),
        "repo": repo,
        "priority": "nightly",
        "filters": {"kinds": ["hardware"], "tests": ["smoke"]},
        "station": "fake-bench/nrf-a",  # one board: the runs' jobs contend for it
    }


def _hw_start(home, run_id: str) -> str:
    return min(r.started_at for r in records(home, run_id) if r.station_id)


@pytest.mark.plugin("fairshare")
def test_two_projects_share_run_slots_and_stations(home, fake_lab, project):
    d = Daemon(home, _config(), fake_lab, max_runs=2, poll=False)
    d.start()
    try:
        assert d.index is not None
        claimed: list[str] = []
        claim = d.state.claim_next

        def logged(rank=None):
            got = claim(rank=rank)
            if got is not None:
                claimed.append(got[0])
            return got

        d.state.claim_next = logged  # type: ignore[method-assign]
        runs_a = [d.submit(_body(project, A, i)) for i in range(4)]
        wait_for(lambda: len(claimed) >= 2)  # a's first two take both run slots
        runs_b = [d.submit(_body(project, B, i)) for i in range(4)]
        tree = ResultsTree(home.results)
        out = {
            r: wait_for(lambda r=r: (x := tree.read_run(r)).outcome in DONE and x, timeout=240)
            for r in runs_a + runs_b
        }
        bad = [
            (o.outcome, o.message, [(j.key, j.status, j.reason) for j in o.jobs])
            for o in out.values()
            if o.outcome != "passed"
        ]
        assert not bad, bad
        # b's first run is claimed 3rd (not 5th, after all of a's): a already had 2 running
        assert claimed.index(runs_b[0]) == 2, claimed
        # and its stations: before a's last hardware attempt starts, two of b's have
        last_a = max(_hw_start(home, r) for r in runs_a)
        assert sum(_hw_start(home, r) < last_a for r in runs_b) >= 2

        share = d.status()["share"]
        assert {"a", "b"} <= set(share["projects"])
        assert share["projects"]["a"]["usage_s"] > 0 and share["projects"]["b"]["usage_s"] > 0
        assert share["projects"]["a"]["labs"] and share["projects"]["a"]["weight"] == 1
        assert all(q["project"] for q in d.status()["queue"])

        # `jigworks status` prints the share table
        from typer.testing import CliRunner

        from jigworks.cli import app as cli

        out_cli = CliRunner().invoke(cli, ["status", "--home", str(home.root)]).output
        assert "share (half-life 1h" in out_cli, out_cli
        assert any(line.split()[:3] == ["a", "weight", "1"] for line in out_cli.splitlines())

        # a token for project a sees a's share only
        _, secret = TokenRegistry(home.tokens).create("a-reader", ["read"], projects=["a"])
        client = TestClient(create_app(d, tcp=True))
        st = client.get("/status", headers={"Authorization": f"Bearer {secret}"}).json()
        assert set(st["share"]["projects"]) == {"a"}
        assert st["share"]["half_life_s"] == 3600
    finally:
        d.stop()

    # a restart seeds the usage from the index's attempts: both projects used the lab
    d = Daemon(home, _config(), fake_lab, max_runs=2, poll=False)
    d.start()
    try:
        assert d.stations is not None and d.stations.fair is not None
        fair = d.stations.fair
        labs = {d.stations.lab_of(sid) for sid in d.stations.info}
        assert sum(fair.usage(lab, "a") for lab in labs) > 0
        assert sum(fair.usage(lab, "b") for lab in labs) > 0
    finally:
        d.stop()


@pytest.mark.plugin("fairshare")
def test_a_lab_restricted_token_sees_usage_on_its_labs_only(home, fake_lab, monkeypatch):
    """``/status``'s share: of a project it sees, the usage on the labs it sees, and the total
    of those (as the stations list)."""
    d = Daemon(home, _config(), fake_lab, poll=False)
    d.start()
    try:
        real = d.status

        def status() -> dict[str, Any]:
            st = real()
            st["share"]["projects"] = {
                "a": {
                    "weight": 1.0,
                    "usage_s": 30.0,
                    "labs": {"fake-bench": 10.0, "other-lab": 20.0},
                    "running": 0,
                    "queued": 0,
                }
            }
            return st

        monkeypatch.setattr(d, "status", status)
        store = TokenRegistry(home.tokens)
        _, mine = store.create("bench-a", ["read"], labs=["fake-bench"], projects=["a"])
        _, everywhere = store.create("a-reader", ["read"], projects=["a"])
        client = TestClient(create_app(d, tcp=True))

        def share(secret: str) -> dict[str, Any]:
            st = client.get("/status", headers={"Authorization": f"Bearer {secret}"}).json()
            return st["share"]["projects"]["a"]

        a = share(mine)
        assert a["labs"] == {"fake-bench": 10.0} and a["usage_s"] == 10.0
        assert set(st_labs := share(everywhere)["labs"]) == {"fake-bench", "other-lab"}, st_labs
        assert share(everywhere)["usage_s"] == 30.0
    finally:
        d.stop()
