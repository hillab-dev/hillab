"""Trust levels and per-commit approval (D17): fork PRs wait, maintainers approve one commit."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hillab.home import ApiConfig, Config, ForgeConfig, RepoConfig, TrustConfig
from hillab.plan.compile import Filters
from hillab.records.index import Index
from hillab.records.writer import ResultsTree
from hillab.remote import protocol
from hillab.remote.agent import station_json
from hillab.sched.approvals import ApprovalError
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine, RunRequest
from hillab.sched.state import SchedState
from hillab.station.drivers.fake import FakeBoard
from hillab.util.env import run_env
from tests.helpers.agent import loopback_agent
from tests.helpers.ports import free_port
from tests.helpers.replay import Replay
from tests.helpers.sandbox import (
    engine_kwargs,
    register_worker,
    sandboxed_worker,
    stub_engine,
)

GIT = ["-c", "user.email=t@example.com", "-c", "user.name=t"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def flashes(board: str) -> int:
    return sum(1 for a in FakeBoard(board).read().get("log", []) if a.startswith("flash"))


def wait_for(pred, timeout=60):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError("timed out")


# ------------------------------------------------------------------ engine
def run(project, home, fake_lab, trust, cfg=None, **kw):
    """Untrusted code runs only on a sandboxed worker (decision 0015): the engine gets one."""
    if trust == "trusted":
        engine = Engine(home, cfg or Config(), inventory=fake_lab)
        return engine.execute(engine.prepare(RunRequest(plan_root=project, trust=trust, **kw)))
    with engine_kwargs(home.root.parent / f"wk-{trust}") as ek:
        ek.pop("worker")
        engine = Engine(home, cfg or Config(), inventory=fake_lab, **ek)
        p = engine.prepare(RunRequest(plan_root=project, trust=trust, **kw))
        return engine.execute(p)


def test_untrusted_build_mode_holds_only_hardware_jobs(project, home, fake_lab):
    cfg = Config(trust=TrustConfig(untrusted="build"))
    record = run(project, home, fake_lab, "untrusted", cfg)
    by = {(j.test_id, j.variant): j for j in record.jobs if j.kind == "test"}
    hw = by[("smoke", "hw")]
    assert hw.status == "skipped" and hw.reason == "pending_approval"
    assert by[("smoke", "emu")].status == "passed"
    assert by[("unit", "host")].status == "passed"
    assert record.outcome == "awaiting_approval" and record.trust == "untrusted"
    tree = ResultsTree(home.results)
    for r in (tree.read_record(p) for p in tree.records(record.run_id)):
        if r.kind == "test" and r.status == "passed":  # in the sandbox, on the worker
            assert r.environment.get("sandbox", {}).get("engine") == "fake", r.environment
        if r.kind == "build":  # built in a sandbox on the worker too, never here
            assert r.status == "passed" and r.environment.get("agent") == "sbx", r.environment
            assert "sandbox" in r.environment, r.environment
    assert not (home.work / "builds").exists() or not any((home.work / "builds").iterdir())
    assert flashes("nrf-a") == flashes("nrf-b") == 0  # no board touched


def test_untrusted_wait_mode_runs_nothing(project, home, fake_lab):
    record = run(project, home, fake_lab, "untrusted")  # the default: wait
    assert {(j.status, j.reason) for j in record.jobs} == {("skipped", "pending_approval")}
    assert record.outcome == "awaiting_approval"
    assert not (home.work / "builds").exists() or not any((home.work / "builds").iterdir())


def test_approved_runs_hardware(project, home, fake_lab):
    # an untrusted run's boards are reached from a worker: they must be behind an agent
    with loopback_agent(fake_lab, home.root.parent / "bench", tunnel=False) as bench:
        record = run(
            project, home, bench.inventory, "approved", filters=Filters(kinds=["hardware"])
        )
    assert record.outcome == "passed"
    assert [j.status for j in record.jobs if j.kind == "test"] == ["passed"]
    tree = ResultsTree(home.results)
    (rec,) = [
        r for r in (tree.read_record(p) for p in tree.records(record.run_id)) if r.kind == "test"
    ]
    assert rec.environment["sandbox"]["engine"] == "fake"  # through the relay, no token in it


def test_untrusted_tests_never_run_on_the_coordinator(project, home, fake_lab):
    """No sandboxed worker: an approved run's builds and tests wait for one, then are
    unschedulable."""
    from hillab.home import ExecutionConfig

    engine = Engine(home, Config(execution=ExecutionConfig(wait="1s")), inventory=fake_lab)
    p = engine.prepare(
        RunRequest(plan_root=project, trust="approved", filters=Filters(kinds=["hardware"]))
    )
    record = engine.execute(p)
    (build,) = [j for j in record.jobs if j.kind == "build"]
    assert (build.status, build.reason) == ("broken", "unschedulable")  # nor its build
    assert "no_worker" in build.diagnoses
    (job,) = [j for j in record.jobs if j.kind == "test"]
    assert (job.status, job.reason) == ("skipped", "build_failed")
    assert flashes("nrf-a") == flashes("nrf-b") == 0


def test_a_failure_still_fails_an_untrusted_run(project, home, fake_lab, monkeypatch):
    monkeypatch.setenv("FAKE_UNIT_FAIL", "1")
    cfg = Config(trust=TrustConfig(untrusted="build", env_allow=["FAKE_*"]))
    assert run(project, home, fake_lab, "untrusted", cfg).outcome == "failed"


# ------------------------------------------------------------------ environment
def test_daemon_secrets_never_reach_tests(project, home, fake_lab, monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "secret")
    monkeypatch.setenv("SOME_PERSONAL_TOKEN", "mine")
    # writes JUnit (passes) only if the forge token is absent from its environment
    (project / "probe.py").write_text(
        "import os, sys, pathlib\n"
        "if 'GH_TOKEN_TEST' in os.environ: sys.exit(1)\n"
        "pathlib.Path(os.environ['HILLAB_OUT'], 'j.xml').write_text("
        '\'<testsuite name="p"><testcase name="clean"/></testsuite>\')\n'
    )
    plan = project / "hillab.yaml"
    plan.write_text(
        plan.read_text().replace(
            "  - id: smoke\n",
            "  - id: probe\n    runner: command\n"
            f"    args: [{sys.executable!r}, probe.py]\n"
            "    variants:\n      host: { provider: native_sim, target: native_sim }\n"
            "  - id: smoke\n",
            1,
        )
    )
    cfg = Config(
        repos=[
            RepoConfig(
                url="https://github.com/acme/fw.git", forge=ForgeConfig(token="env:GH_TOKEN_TEST")
            )
        ]
    )
    record = run(project, home, fake_lab, "trusted", cfg, filters=Filters(tests=["probe"]))
    assert record.outcome == "passed", [j.reason for j in record.jobs]

    trusted = run_env(cfg, trusted=True)
    assert "GH_TOKEN_TEST" not in trusted and trusted["SOME_PERSONAL_TOKEN"] == "mine"
    untrusted = run_env(cfg, trusted=False)
    assert "SOME_PERSONAL_TOKEN" not in untrusted and untrusted["PATH"] == os.environ["PATH"]
    assert untrusted["HILLAB_FAKE_DIR"]  # HIL Lab' own settings stay
    monkeypatch.setenv("SOME_SETTING", "x")
    cfg.trust.env_allow = ["SOME_*"]
    allowed = run_env(cfg, trusted=False)
    assert allowed["SOME_SETTING"] == "x"
    assert "SOME_PERSONAL_TOKEN" not in allowed  # secret-like names never pass


# ------------------------------------------------------------------ fork PRs end to end
FORK_PLAN_EVENTS = (
    "events:\n  push:\n    branches: [main]\n    run: [unit]\n  pr:\n    run: [unit, smoke:hw]\n"
)


@pytest.fixture
def fork_pr(project: Path, tmp_path: Path):
    """The project as a repo with main, plus a fork PR head (refs/pull/7/head) on no branch."""
    plan = project / "hillab.yaml"
    plan.write_text(plan.read_text() + FORK_PLAN_EVENTS)
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    return project


def pr_head(project: Path, n: int, text: str) -> str:
    git(project, "checkout", "-q", "-b", f"tmp-{n}-{text}")
    (project / "CHANGE").write_text(text)
    git(project, "add", "-A")
    git(project, "commit", "-qm", text)
    sha = git(project, "rev-parse", "HEAD")
    git(project, "checkout", "-q", "main")
    git(project, "branch", "-q", "-D", f"tmp-{n}-{text}")
    git(project, "update-ref", f"refs/pull/{n}/head", sha)
    return sha


def github(comments: list, head: dict) -> Replay:
    return (
        Replay()
        .on("GET", r"/pulls/7$", 200, head)
        .on("GET", r"/collaborators/maint/permission$", 200, {"permission": "write"})
        .on("GET", r"/collaborators/mallory/permission$", 200, {"permission": "read"})
        .on("GET", r"/issues/7/comments", 200, comments)
        .on("POST", r"/issues/7/comments$", 201, {"id": 900})
        .on("POST", r"/statuses/", 201, {})
    )


def pull(sha: str) -> dict:
    return {
        "number": 7,
        "state": "open",
        "user": {"login": "mallory", "id": 66},
        "head": {"sha": sha, "repo": {"full_name": "mallory/fw"}},
        "base": {"ref": "main", "repo": {"full_name": "acme/fw"}},
        "html_url": "https://github.com/acme/fw/pull/7",
    }


@pytest.mark.plugin("publish")
def test_fork_pr_waits_then_runs_on_a_maintainers_comment(home, fake_lab, fork_pr, monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "tok")
    repo = RepoConfig(
        url=str(fork_pr),
        poll_interval="1s",
        pull_requests=True,
        forge=ForgeConfig(
            kind="github",
            api="https://api.github.test",
            project="acme/fw",
            token="env:GH_TOKEN_TEST",
        ),
    )
    comments: list = []
    head = pull("")
    http = github(comments, head)
    port = free_port()
    d = Daemon(
        home, Config(repos=[repo], api=ApiConfig(listen=f"127.0.0.1:{port}")), None, poll=True
    )
    d.publish_http = http
    d.start()
    tree = ResultsTree(home.results)
    idx = Index(home.index_location)
    stack = contextlib.ExitStack()
    # the approved run's tests run on a sandboxed worker, never in the daemon (decision 0015)
    stack.enter_context(stub_engine(home.root.parent / "stub"))
    worker = stack.enter_context(
        sandboxed_worker(home.root.parent / "sbx", f"http://127.0.0.1:{port}")
    )
    register_worker(d, worker)
    # its boards behind an agent: an approved run's tests reach them from the worker
    bench = stack.enter_context(loopback_agent(fake_lab, home.root.parent / "bench", tunnel=False))
    d.register_agent(
        {
            "name": bench.agent.name,
            "url": bench.url,
            "key": bench.agent.key,
            "protocol": protocol.PROTOCOL_VERSION,
            "stations": [station_json(s) for s in fake_lab.stations],
        }
    )
    try:
        wait_for(lambda: SchedState(idx).poll_seen(str(fork_pr)))  # first poll: record refs only
        sha = pr_head(fork_pr, 7, "evil")
        head["head"]["sha"] = sha
        rows = wait_for(lambda: idx.awaiting_approval())
        waited = tree.read_run(rows[0]["id"])
        assert (waited.trust, waited.pr, waited.author, waited.event) == (
            "untrusted",
            7,
            "mallory",
            "pr",
        )
        assert flashes("nrf-a") == flashes("nrf-b") == 0
        # the run is indexed as waiting a moment before its comment is posted
        sent = wait_for(lambda: http.sent("POST", r"/issues/7/comments$"))
        [body] = [c.body["body"] for c in sent]
        assert f"/hillab approve {sha[:10]}" in body
        statuses = wait_for(
            lambda: (
                (d := {c.body["context"]: c.body for c in http.sent("POST", r"/statuses/")}).get(
                    "hillab/demo"
                )
                and d
            )
        )
        assert statuses["hillab/demo"]["state"] == "pending"
        assert "wait for approval" in statuses["hillab/demo"]["description"]

        # The PR author can't approve their own commit; a comment for another commit is ignored.
        comments.append(
            {
                "id": 1,
                "user": {"login": "mallory", "id": 66},
                "body": f"/hillab approve {sha[:8]}",
            }
        )
        comments.append(
            {"id": 2, "user": {"login": "maint", "id": 5}, "body": "/hillab approve 0000000"}
        )
        time.sleep(2.5)
        assert not any(
            r.get("trigger") == "approval" for r in idx.find_runs(project="demo", completed=False)
        )

        comments.append(
            {
                "id": 3,
                "user": {"login": "maint", "id": 5},
                "body": f"LGTM\n/hillab approve {sha[:8]}",
            }
        )
        approved = wait_for(
            lambda: next(
                (
                    r
                    for r in idx.find_runs(project="demo", completed=False)
                    if r["trigger"] == "approval"
                    and r["outcome"] in ("passed", "failed", "incomplete")
                ),
                None,
            ),
            timeout=90,
        )
        run = tree.read_run(approved["id"])
        assert run.trust == "approved" and run.approval and run.approval["by"] == "maint"
        assert run.outcome == "passed", [(j.key, j.status, j.reason) for j in run.jobs]
        assert any(j.variant_kind == "hardware" and j.status == "passed" for j in run.jobs)
        assert "continued in run" in (tree.read_run(waited.run_id).message or "")
        with pytest.raises(ApprovalError, match=r"no run is waiting|already approved"):
            d.approve(sha, by="someone")

        # A new push to the PR is untrusted again.
        sha2 = pr_head(fork_pr, 7, "evil2")
        head["head"]["sha"] = sha2
        wait_for(lambda: idx.awaiting_approval(sha2[:10]))
    finally:
        d.stop()
        stack.close()


@pytest.mark.plugin("publish")
def test_a_closed_prs_run_ends_and_reopening_waits_for_a_new_commit(
    home, fake_lab, fork_pr, monkeypatch
):
    monkeypatch.setenv("GH_TOKEN_TEST", "tok")
    repo = RepoConfig(
        url=str(fork_pr),
        poll_interval="1s",
        pull_requests=True,
        forge=ForgeConfig(
            kind="github",
            api="https://api.github.test",
            project="acme/fw",
            token="env:GH_TOKEN_TEST",
        ),
    )
    head = pull("")
    http = github([], head)
    d = Daemon(home, Config(repos=[repo]), fake_lab, poll=True)
    d.publish_http = http
    d.start()
    tree = ResultsTree(home.results)
    idx = Index(home.index_location)

    def polled(times: int = 2) -> None:
        for _ in range(times):  # a whole poll starts and ends in between
            d.poll_now(str(fork_pr))
            wait_for(lambda: d._next_poll[str(fork_pr)] > 0)
        time.sleep(1.5)

    try:
        wait_for(lambda: SchedState(idx).poll_seen(str(fork_pr)))
        sha = pr_head(fork_pr, 7, "one")
        head["head"]["sha"] = sha
        [row] = wait_for(lambda: idx.awaiting_approval())

        head["state"] = "closed"
        wait_for(lambda: tree.read_run(row["id"]).outcome == "incomplete")
        assert "pull request was closed" in (tree.read_run(row["id"]).message or "")
        polled()
        asked = len(http.sent("GET", r"/(pulls|issues)/7"))
        polled()
        assert len(http.sent("GET", r"/(pulls|issues)/7")) == asked  # not polled any more

        head["state"] = "open"  # reopened: the same commit starts nothing
        polled()
        assert not idx.awaiting_approval()
        sha2 = pr_head(fork_pr, 7, "two")
        head["head"]["sha"] = sha2
        [again] = wait_for(lambda: idx.awaiting_approval())
        assert again["commit"] == sha2
    finally:
        d.stop()


def test_pr_from_a_branch_in_the_repo_is_trusted(home, fake_lab, fork_pr, monkeypatch):
    from hillab.integrations.forge import GitHub
    from hillab.integrations.trust import decide_pr

    head = pull("abc")
    head["head"]["repo"]["full_name"] = "acme/fw"
    forge = GitHub("https://api.github.test", "acme/fw", "tok", github([], head))
    d = decide_pr(forge, 7, "abc", None)
    assert (d.run, d.trust) == (True, "trusted")
    head["head"]["repo"]["full_name"] = "mallory/fw"
    assert decide_pr(forge, 7, "abc", None).trust == "untrusted"
    head["user"]["login"] = "maint"  # a maintainer's fork PR
    assert decide_pr(forge, 7, "abc", None).trust == "trusted"
    assert decide_pr(forge, 7, "abc", ["release/*"]).run is False  # base not in events.pr.branches
    assert decide_pr(forge, 7, "moved", None).run is False  # stale head
    assert decide_pr(None, 7, "abc", None).trust == "untrusted"  # no forge: can't check


def test_a_submitted_pr_head_is_not_trusted(home, fake_lab, fork_pr):
    """A submit token naming a fork commit gets an untrusted run, not a trusted one."""
    sha = pr_head(fork_pr, 9, "sneaky")
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    try:
        rid = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        tree = ResultsTree(home.results)
        run = wait_for(lambda: (r := tree.read_run(rid)).outcome not in ("queued", "running") and r)
        assert run.trust == "untrusted" and run.outcome == "awaiting_approval"
    finally:
        d.stop()


@pytest.mark.plugin("publish")
def test_an_approved_commit_submitted_again_runs_approved(home, fake_lab, fork_pr):
    """A second run of an approved commit runs as approved, as the PR poller's do: it must not
    wait for an approval that can't be given twice. (Its jobs need a sandboxed worker, which
    this daemon hasn't: the trust decision is what's checked.)"""
    sha = pr_head(fork_pr, 9, "approved-once")
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    tree = ResultsTree(home.results)
    try:
        first = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        wait_for(lambda: tree.read_run(first).outcome == "awaiting_approval")
        d.approve(sha, by="maint")

        again = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        run = wait_for(lambda: (r := tree.read_run(again)).outcome == "running" and r)
        assert run.trust == "approved" and run.approval and run.approval["by"] == "maint"
        with pytest.raises(ApprovalError, match="no run is waiting"):
            d.approve(sha, by="maint")  # nothing waits: the continued run isn't approved twice
    finally:
        d.stop()


@pytest.mark.plugin("publish")
def test_approving_an_approved_commit_continues_its_waiting_runs(home, fake_lab, fork_pr):
    """A run left waiting on a commit approved meanwhile isn't stuck: approve continues it on
    the first approval, which isn't recorded twice."""
    from hillab.sched.approvals import ApprovalLog

    sha = pr_head(fork_pr, 9, "waits")
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    tree = ResultsTree(home.results)
    try:
        rid = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        wait_for(lambda: tree.read_run(rid).outcome == "awaiting_approval")
        log = ApprovalLog(home.approvals)
        log.add(str(fork_pr), sha, by="maint", via="cli", pr=None)
        before = log.load()

        cont = d.approve(sha, by="other")["run_id"]
        run = wait_for(lambda: (r := tree.read_run(cont)).outcome == "running" and r)
        assert run.trust == "approved" and run.approval and run.approval["by"] == "maint"
        assert "continued in run" in (tree.read_run(rid).message or "")
        assert log.load() == before
    finally:
        d.stop()


def test_an_untrusted_only_worker_never_gets_trusted_work(project, home, fake_lab):
    """``--untrusted-only``: trusted runs keep running where they did, whatever it offers."""
    from hillab.remote.workerclient import WorkerClient

    worker = WorkerClient(
        "sbx", "http://127.0.0.1:9", "k", ["command"], [], ["tests", "sims"], "podman", True
    )
    engine = Engine(home, Config(), inventory=fake_lab, connected_workers=lambda: [worker])
    record = engine.execute(engine.prepare(RunRequest(plan_root=project, trust="trusted")))
    assert record.outcome == "passed", [(j.key, j.status, j.reason) for j in record.jobs]
    tree = ResultsTree(home.results)
    for r in (tree.read_record(p) for p in tree.records(record.run_id)):
        assert "agent" not in r.environment and "worker" not in r.environment, r.environment


def test_a_run_being_set_up_when_the_daemon_stops_runs_after_the_restart(
    home, fake_lab, fork_pr, monkeypatch
):
    """The stop used to miss it, and waited up to a minute for it."""
    from hillab.git.mirror import Mirror

    sha = pr_head(fork_pr, 9, "restart")
    d = Daemon(home, Config(), fake_lab, poll=False)
    setting_up = threading.Event()
    checkout = Mirror.checkout

    def held(self, *args, **kw):
        setting_up.set()
        assert d.stop_event.wait(30)
        return checkout(self, *args, **kw)

    with monkeypatch.context() as m:
        m.setattr(Mirror, "checkout", held)
        d.start()
        rid = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        assert setting_up.wait(30)
        t0 = time.monotonic()
        d.stop()
        assert time.monotonic() - t0 < 20
    tree = ResultsTree(home.results)
    assert tree.read_run(rid).outcome == "queued"

    again = Daemon(home, Config(), fake_lab, poll=False)
    again.start()
    try:
        wait_for(lambda: tree.read_run(rid).outcome == "awaiting_approval", timeout=40)
    finally:
        again.stop()


@pytest.mark.parametrize("action", ["approve", "cancel"])
def test_a_run_acted_on_the_moment_it_waits(home, fake_lab, fork_pr, monkeypatch, action):
    """A run's file says it waits a moment before the index does. An approval then used to find
    nothing waiting, and a cancelled run went back to waiting in the index."""
    from hillab.records.index import Index

    indexing = threading.Event()
    upsert = Index.upsert_run

    def slowly(self, run):
        if run.outcome == "awaiting_approval":
            indexing.set()
            time.sleep(0.5)
        upsert(self, run)

    monkeypatch.setattr(Index, "upsert_run", slowly)
    sha = pr_head(fork_pr, 9, action)
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    try:
        rid = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        assert indexing.wait(60)
        assert ResultsTree(home.results).read_run(rid).outcome == "awaiting_approval"
        if action == "approve":
            assert d.approve(sha, by="maint")["approved_runs"] == [rid]
        else:
            assert d.cancel_run(rid, by="maint") == "dequeued"
            time.sleep(1)  # past the engine's own write
            assert d.index is not None and not d.index.awaiting_approval(sha)
    finally:
        d.stop()


@pytest.mark.plugin("publish")
def test_cancelling_a_run_held_for_approval_ends_it(home, fake_lab, fork_pr):
    """A held run is in no queue and has no engine: cancel ends it, and approving the commit
    afterwards finds nothing waiting."""
    sha = pr_head(fork_pr, 9, "cancel-me")
    d = Daemon(home, Config(), fake_lab, poll=False)
    d.start()
    tree = ResultsTree(home.results)
    try:
        rid = d.submit({"repo": str(fork_pr), "commit": sha, "event": "pr", "trigger": "api"})
        wait_for(lambda: tree.read_run(rid).outcome == "awaiting_approval")
        assert d.cancel_run(rid, by="maint") == "dequeued"
        run = tree.read_run(rid)
        assert run.outcome == "incomplete" and "while awaiting approval" in (run.message or "")
        assert d.index is not None and not d.index.awaiting_approval(sha[:10])
        with pytest.raises(ApprovalError, match="no run is waiting"):
            d.approve(sha, by="maint")
    finally:
        d.stop()
