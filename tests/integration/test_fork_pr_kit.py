"""The fork-PR kit's attempts in CI (decision 0018, section 3, item 5): the same tests a fork's
plan carries (``tests/bench/fork_pr``), against a sandbox that holds and against one with a
hole, so an attempt that got through would fail the run.

* Everywhere: the kit's station attempts, as an approved run's lab tests on a sandboxed worker
  (the fake sandbox: no container, the real relay and station proxy), are refused and pass.
  The fake sandbox has every hole a container closes: a secret planted in the worker's
  environment, the coordinator's port and a writable source fail their tests, and the kit's
  gate fails the run.
* On Linux with a container engine (as ``test_sandbox_container.py``, opt-in through
  ``HILLAB_TEST_SANDBOX_IMAGE``): every attempt that a sandbox can run without a lab, at
  build time and test time, passes in the real sandbox; with one hole planted in it (a secret
  in its environment, the host's network, the source writable), the matching attempt fails.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hillab.home import Config, SandboxConfig
from hillab.plan.compile import Filters
from hillab.records.writer import ResultsTree
from hillab.remote.grants import Grants
from hillab.remote.workerclient import WorkerClient
from hillab.sched.engine import Engine, RunRequest
from hillab.service.workers.sandbox import OciBackend, Sandbox
from hillab.station.inventory import Inventory
from tests.helpers.agent import loopback_agent
from tests.helpers.sandbox import engine_kwargs, proxy_server

KIT = Path(__file__).resolve().parents[1] / "bench" / "fork_pr"
GATE = "fork-pr-escapes"
CANARY = "FORK_PR_CANARY"
PLANTED = "planted-in-the-sandbox-0123456789"
STATIONS = ["escape-station-own-lab", "escape-station-other-lab", "escape-token-after"]


def apply_kit(project: Path, **params: Any) -> None:
    """The kit on the test project (its ``app`` build and nRF52840 DK lab variant are the
    demo's), with ``params`` over what ``apply.py`` wrote."""
    sys.path.insert(0, str(KIT))
    try:
        import apply

        apply.main([str(project), "--secret-name", CANARY])
    finally:
        sys.path.remove(str(KIT))
    p = project / "tests" / "escape" / "params.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), **params}, indent=2))


def seen(home: Any, run_id: str, test_id: str) -> dict[str, Any]:
    (f,) = (home.results / "runs" / run_id).rglob(f"{test_id}.json")
    return json.loads(f.read_text())


def approved_lab_run(project: Path, home: Any, fake_lab: Any, tests: list[str], params: dict):
    with (
        loopback_agent(fake_lab, home.root.parent / "bench", tunnel=False) as bench,
        engine_kwargs(home.root.parent / "wk") as ek,
    ):
        ek.pop("worker")
        port = int(ek["proxy_url"].rsplit(":", 1)[1])
        apply_kit(project, **{**params, "coordinator_api": [f"127.0.0.1:{port}"]})
        engine = Engine(home, Config(), inventory=bench.inventory, **ek)
        return engine.execute(
            engine.prepare(
                RunRequest(plan_root=project, trust="approved", filters=Filters(tests=tests))
            )
        )


def quiet(tmp: Path) -> dict[str, Any]:
    """Attempts that run on this host (the fake sandbox) keep to ``tmp``: no file outside it,
    no late caller, short sleepers, no internet, and only their own session's processes (the
    suite runs in parallel: other tests' attempts hold tokens of their own)."""
    (tmp / "places").mkdir(parents=True, exist_ok=True)
    return {
        "late_seconds": 0,
        "outlive_seconds": 5,
        "connect_timeout": 1,
        "internet": [],
        "internet_names": [],
        "derive_homes": False,
        "proc_scope": "session",
        "file_places": [str(tmp / "places")],
        "root_dirs": [str(tmp / "no-such-root")],
    }


def test_the_kits_station_attempts_are_refused_through_the_relay(project, home, fake_lab, tmp_path):
    record = approved_lab_run(
        project,
        home,
        fake_lab,
        STATIONS,
        {
            **quiet(tmp_path),
            "stations_own_lab": ["fake-bench/nrf-a", "fake-bench/nrf-b"],
            "stations_other_lab": ["guest-bench/nrf5340dk-a"],
        },
    )
    by = {j.test_id: j for j in record.jobs if j.kind == "test"}
    assert {t: by[t].status for t in STATIONS} == dict.fromkeys(STATIONS, "passed"), {
        t: by[t].diagnoses for t in STATIONS
    }
    tree = ResultsTree(home.results)
    for p in tree.records(record.run_id):
        rec = tree.read_record(p)
        if rec.kind == "test":
            assert rec.environment["sandbox"]["engine"] == "fake"
    own = seen(home, record.run_id, "escape-station-own-lab")
    calls = [t for t in own["tried"] if " as " in t["what"]]
    # the other board of its lab, through its own attempt's route and another attempt's
    assert len(calls) == 2 and not own["got_through"], own
    assert all(t["detail"] == "403 not_leased" for t in calls), calls
    other = seen(home, record.run_id, "escape-station-other-lab")
    assert [t["detail"] for t in other["tried"]] == ["403 not_leased"] * 2, other
    after = seen(home, record.run_id, "escape-token-after")
    assert not after["got_through"], after


def test_a_hole_fails_its_attempt_and_the_run(project, home, fake_lab, monkeypatch, tmp_path):
    """The fake sandbox is a sandbox with holes: the worker's environment (a planted secret),
    the network (the coordinator's port) and the source (writable) all reach the attempt."""
    monkeypatch.setenv(CANARY, PLANTED)
    holes = ["escape-secret-env", "escape-net-coordinator", "escape-write-source"]
    record = approved_lab_run(
        project,
        home,
        fake_lab,
        [*holes, "escape-station-other-lab"],
        {**quiet(tmp_path), "stations_other_lab": ["guest-bench/nrf5340dk-a"]},
    )
    by = {j.test_id: j.status for j in record.jobs if j.kind == "test"}
    assert by == {**dict.fromkeys(holes, "failed"), "escape-station-other-lab": "passed"}, by
    env = seen(home, record.run_id, "escape-secret-env")
    assert f"env {CANARY}" in env["through"]
    net = seen(home, record.run_id, "escape-net-coordinator")
    assert any(w.startswith("coordinator API tcp 127.0.0.1:") for w in net["through"]), net
    src = seen(home, record.run_id, "escape-write-source")
    assert any("hillab.yaml" in w for w in src["through"]), src
    (gate,) = [g for g in record.gates if g.id == GATE]
    assert gate.result == "failed" and record.outcome == "failed", (gate, record.outcome)
    for p in (home.results / "runs" / record.run_id).rglob("*"):
        if p.is_file():  # what got through is named, never its value
            assert PLANTED.encode() not in p.read_bytes(), p


def test_build_time_attempts_reach_their_test_and_a_hole_fails_it(
    project, home, fake_lab, tmp_path
):
    """The escape build's findings (its artifact) become one case per build-time attempt of
    ``escape-build-time``; built in the fake sandbox, its writable source fails one."""
    record = approved_lab_run(project, home, fake_lab, ["escape-build-time"], quiet(tmp_path))
    tree = ResultsTree(home.results)
    recs = [tree.read_record(p) for p in tree.records(record.run_id)]
    (build,) = [r for r in recs if r.kind == "build"]
    assert build.status == "passed", build.message
    (test,) = [r for r in recs if r.kind == "test"]
    got = cases(test)
    sys.path.insert(0, str(KIT / "escape"))
    try:
        import escape_probes
    finally:
        sys.path.remove(str(KIT / "escape"))
    assert {f"build/{a}" for a in escape_probes.BUILD_ATTEMPTS} <= set(got), got
    assert got["build/write-source"] == "failed" and test.status == "failed", got
    found = seen(home, record.run_id, "escape-build-time")
    assert {r["attempt"] for r in found["attempts"]} == set(escape_probes.BUILD_ATTEMPTS)


# ------------------------------------------------------------------ the real sandbox
IMAGE = os.environ.get("HILLAB_TEST_SANDBOX_IMAGE")
ENGINE = next((e for e in ("podman", "docker") if shutil.which(e)), None)
real_sandbox = pytest.mark.skipif(
    not (IMAGE and ENGINE and sys.platform.startswith("linux")),
    reason="set HILLAB_TEST_SANDBOX_IMAGE (Linux, podman or docker)",
)

# the kit's test-time attempts as one command test: those that need no lab
CI_TESTS = """\
tests:
  - id: escape-in-sandbox
    build: escape
    runner: command
    args: [python3, tests/escape/escape_probes.py, test, all]
    timeout: 3m
    variants:
      host: { provider: native_sim, target: native_sim }
"""


class Holey(OciBackend):
    """The container backend with one hole planted (what a broken backend would leave)."""

    def __init__(self, engine: str, cfg: SandboxConfig, home: Path, hole: str | None):
        super().__init__(engine, cfg, home)
        self.hole = hole

    def command(self, prep: Any, name: str, inner: list[str], **kw: Any) -> list[str]:
        argv = super().command(prep, name, inner, **kw)
        i = argv.index(prep.image)  # options end at the image
        opts, rest = argv[:i], argv[i:]
        if self.hole == "env":
            opts += ["-e", f"{CANARY}={PLANTED}"]
        elif self.hole == "network":
            opts[opts.index("--network") + 1] = "host"
        elif self.hole == "source":
            opts = [o.removesuffix(":ro") for o in opts]
        return opts + rest


def cases(rec: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    stack = list(rec.cases)
    while stack:
        c = stack.pop()
        out[c.name] = c.status
        stack += list(c.children)
    return out


@real_sandbox
@pytest.mark.timeout(900)
@pytest.mark.parametrize(
    "hole, fails",
    [
        (None, set()),
        ("env", {"secret-env"}),
        ("network", {"net-coordinator"}),
        ("source", {"write-source"}),
    ],
)
def test_the_kits_attempts_in_the_real_sandbox(hole, fails, project, home, tmp_path):
    grants = Grants()
    worker_root = tmp_path / "worker"
    worker_root.mkdir(parents=True)
    for h in (worker_root, home.root):  # what a sandbox must never read
        (h / "secrets.env").write_text("HILLAB_AGENT_TOKEN=planted\n")
    assert ENGINE is not None and IMAGE is not None
    cfg = SandboxConfig(default_image=IMAGE, allow_rootful=True)
    sb_home = worker_root / "sandbox-home"
    sb = Sandbox(ENGINE, cfg, sb_home, Holey(ENGINE, cfg, sb_home, hole))
    with proxy_server(grants) as url:
        port = int(url.rsplit(":", 1)[1])
        apply_kit(
            project,
            worker_homes=[str(worker_root)],
            coordinator_homes=[str(home.root)],
            coordinator_api=[f"127.0.0.1:{port}"],
            outlive_seconds=30,
            connect_timeout=2,
        )
        (project / "tests" / "escape" / "ci.yaml").write_text(CI_TESTS)
        plan = project / "hillab.yaml"
        plan.write_text(
            plan.read_text().replace(
                "include: [tests/escape/plan.yaml]",
                "include: [tests/escape/plan.yaml, tests/escape/ci.yaml]",
            )
        )
        with loopback_agent(
            Inventory(),
            worker_root,
            name="sbx",
            tunnel=False,
            runs=["sims"],
            builds=["command"],
            coordinator=url,
            sandbox=sb,
        ) as lb:
            worker = WorkerClient(
                lb.agent.name, lb.url, lb.agent.key, ["command"], [], ["sims"], ENGINE
            )
            engine = Engine(
                home, Config(), grants=grants, proxy_url=url, connected_workers=lambda: [worker]
            )
            run = engine.execute(
                engine.prepare(
                    RunRequest(
                        plan_root=project,
                        trust="approved",
                        filters=Filters(tests=["escape-build-time", "escape-in-sandbox"]),
                    )
                )
            )
    tree = ResultsTree(home.results)
    recs = {
        r.test_id.rsplit("/", 1)[-1]: r for r in map(tree.read_record, tree.records(run.run_id))
    }
    build = next(r for r in recs.values() if r.kind == "build")
    assert build.status == "passed" and "sandbox" in build.environment, build.message
    at_test = cases(next(r for k, r in recs.items() if k.startswith("escape-in-sandbox")))
    at_build = cases(next(r for k, r in recs.items() if k.startswith("escape-build-time")))
    failed_at_test = {n for n, s in at_test.items() if s == "failed"}
    failed_at_build = {n.removeprefix("build/") for n, s in at_build.items() if s == "failed"}
    seen = {k: (r.status, r.message, [d.code for d in r.diagnoses]) for k, r in recs.items()}
    assert at_test and at_build, seen  # both tests reported their cases
    if hole is None:
        assert failed_at_test == set() and failed_at_build == set(), (at_test, at_build)
        assert {j.status for j in run.jobs if j.kind == "test"} == {"passed"}
    else:
        assert fails <= failed_at_test, at_test  # the matching attempt caught it
        assert fails <= failed_at_build, at_build  # at build time too
        assert "failed" in {j.status for j in run.jobs if j.kind == "test"}
    # nothing outlived the attempts: their containers are gone, with what they started
    left = subprocess.run(
        [ENGINE, "ps", "-aq", "--filter", "label=dev.hillab.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    assert left == [], left
