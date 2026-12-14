"""tests/bench/lab_soak.py (decision 0018, section 2): its logic, with a fake daemon and bench."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.bench import lab_soak as ls

T0 = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def at(s: float) -> str:
    return (T0 + timedelta(seconds=s)).isoformat()


# ------------------------------------------------------------------ submitting
def test_topup_keeps_each_queue_at_depth_and_stops_at_the_quota():
    quotas = {"z": 60, "e": 40}
    assert ls.plan_topup(quotas, {}, {}, 3) == {"z": 3, "e": 3}
    assert ls.plan_topup(quotas, {"z": 10, "e": 10}, {"z": 1, "e": 3}, 3) == {"z": 2, "e": 0}
    assert ls.plan_topup(quotas, {"z": 59, "e": 40}, {"z": 0, "e": 0}, 3) == {"z": 1, "e": 0}
    assert ls.plan_topup(quotas, {"z": 10}, {"z": 5}, 3) == {"z": 0, "e": 3}  # never negative


def test_submissions_alternate_between_projects():
    assert ls.interleave({"z": 3, "e": 1}) == ["e", "z", "z", "z"]
    assert ls.interleave({"z": 2, "e": 2}) == ["e", "z", "e", "z"]
    assert ls.interleave({"z": 0, "e": 0}) == []


def test_enqueue_goes_through_the_admin_wrapper():
    argv = ls.enqueue_argv("sudo -u jigworks jw", "https://x/r.git", "main", "pr")
    assert argv == [
        *("sudo", "-u", "jigworks", "jw", "enqueue", "https://x/r.git", "main"),
        *("--priority", "pr", "--json"),
    ]
    out = json.dumps({"schema": "jigworks.cli.enqueue/1", "ok": True, "data": {"run_id": "r1"}})
    assert ls.parse_enqueue(out) == "r1"
    for bad in ("", "not json", '{"data": {}}', '{"data": {"run_id": ""}}'):
        with pytest.raises(ValueError):
            ls.parse_enqueue(bad)


def test_idle_check_ignores_the_soaks_own_runs_on_a_resume():
    status = {"queue": [{"run_id": "a", "state": "queued"}], "running": []}
    assert "1 run(s)" in (ls.idle_problem(status) or "")
    assert ls.idle_problem(status, ["a"]) is None
    assert ls.idle_problem({"queue": [], "running": ["b"]}) is not None
    assert ls.idle_problem({"queue": [{"run_id": "c", "state": "done"}], "running": []}) is None


def test_queue_counts_are_ours_by_project():
    runs = {"a": {"project": "z"}, "b": {"project": "z"}, "c": {"project": "e"}}
    status = {
        "queue": [
            {"run_id": "a", "state": "queued"},
            {"run_id": "b", "state": "running"},
            {"run_id": "c", "state": "queued"},
            {"run_id": "x", "state": "queued"},
        ]
    }
    assert ls.queue_counts(status, runs) == {
        "waiting": {"z": 1, "e": 1},
        "running": {"z": 1},
        "others": ["x"],
    }


# ------------------------------------------------------------------ the process tree
def fake_proc(root: Path, procs: dict[int, tuple[int, str, list[str]]]) -> Path:
    for pid, (ppid, comm, argv) in procs.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0 -1\n")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + (b"\0" if argv else b""))
    (root / "self").mkdir()  # not a pid: skipped
    return root


def test_the_tree_is_the_daemon_and_everything_under_it(tmp_path):
    proc = fake_proc(
        tmp_path / "proc",
        {
            1: (0, "systemd", ["/sbin/init"]),
            100: (1, "jigworks", ["/opt/jigworks/bin/python", "/opt/jigworks/bin/jigworks"]),
            101: (100, "git", ["git", "fetch", "origin"]),
            102: (101, "git-remote-http", ["/usr/lib/git-core/git-remote-https", "origin"]),
            103: (100, "sh", ["sh", "-c", "west build"]),
            104: (101, "sh", ["sh", "-c", "credential helper"]),
            105: (100, "flash) (x", []),  # a zombie, with a paren in its name
            200: (1, "sshd", ["sshd"]),
        },
    )
    tree = ls.descendants(ls.read_proc_table(proc), 100)
    assert [p["pid"] for p in tree] == [100, 101, 103, 105, 102, 104]
    assert tree[3]["cmd"] == "[flash) (x]"
    kinds = {p["pid"]: (p["kind"], p.get("under_git")) for p in ls.classify_procs(tree, 100)}
    assert kinds == {
        100: ("daemon", None),
        101: ("git", None),
        102: ("git", None),
        103: ("other", False),
        104: ("other", True),
        105: ("other", False),
    }


def systemctl(pid: int):
    def run(argv, **_):
        assert argv[:2] == ["systemctl", "show"]
        return subprocess.CompletedProcess(argv, 0, f"{pid}\n", "")

    return run


def test_a_sample_flags_what_isnt_the_daemon_or_its_git(tmp_path):
    proc = fake_proc(
        tmp_path / "proc",
        {
            100: (1, "jigworks", ["jigworks", "daemon"]),
            101: (100, "git", ["git", "clone"]),
            102: (100, "west", ["west", "build"]),
        },
    )
    s = ls.sample_tree("jigworks", systemctl(100), proc)
    assert s["main_pid"] == 100 and [p["kind"] for p in s["procs"]] == ["daemon", "git", "other"]
    assert [f["cmd"] for f in s["flagged"]] == ["west build"]
    assert "not running" in ls.sample_tree("jigworks", systemctl(0), proc)["error"]

    def missing(argv, **_):
        raise FileNotFoundError("systemctl")

    assert "systemctl" in ls.sample_tree("jigworks", missing, proc)["error"]


def test_tree_verdict():
    clean = {"at": at(0), "main_pid": 7, "procs": [{"pid": 7, "kind": "daemon", "cmd": "jw"}]}
    with_git = {**clean, "procs": [*clean["procs"], {"pid": 8, "kind": "git", "cmd": "git x"}]}
    v = ls.tree_verdict([clean, with_git])
    assert (v["verdict"], v["restarted"], v["git_seen"]) == ("pass", False, {"git": 1})
    assert ls.tree_verdict([])["verdict"] == "unknown"
    assert ls.tree_verdict([clean, {"at": at(5), "error": "x"}])["verdict"] == "unknown"
    bad = {**clean, "flagged": [{"pid": 9, "ppid": 7, "cmd": "sh", "kind": "other"}]}
    assert ls.tree_verdict([clean, bad])["verdict"] == "fail"
    v = ls.tree_verdict([clean, {**clean, "main_pid": 8}, {**clean, "main_pid": 8}])
    assert v["restarted"] and v["main_pids"] == [7, 8]


# ------------------------------------------------------------------ following, the report
def test_hung_runs():
    runs = [
        {"run_id": "a", "state": "running", "first_running_at": at(0)},
        {"run_id": "b", "state": "running", "first_running_at": at(500)},
        {"run_id": "c", "state": "queued", "first_running_at": None},
        {"run_id": "d", "state": "done"},
    ]
    now = T0 + timedelta(seconds=700)
    assert ls.hung_runs(runs, now, 600, last_progress=now) == ["a"]
    # nothing moved for the timeout: every pending run
    assert ls.hung_runs(runs, now, 600, last_progress=T0 - timedelta(1)) == ["a", "b", "c"]


def record(outcome: str, jobs: list[dict[str, Any]], started: float = 0) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "started_at": at(started),
        "finished_at": at(started + 60),
        "jobs": jobs,
        "message": None,
    }


def job(key: str, status: str, station: str | None = None, **kw: Any) -> dict[str, Any]:
    return {
        "job_id": f"j-{key}",
        "key": key,
        "kind": "build" if key.startswith("build") else "test",
        "station_id": station,
        "status": status,
        **kw,
    }


def done(project: str, run_id: str, rec: dict[str, Any]) -> dict[str, Any]:
    r = ls.run_entry(project, "url", run_id, at(0))
    ls.absorb_record(r, rec)
    return r


def test_non_passes_and_counts():
    runs = [
        done("z", "r1", record("passed", [job("t:blink:a", "passed", "my-bench/nrf-a")])),
        done(
            "z",
            "r2",
            record(
                "incomplete",
                [
                    job("t:blink:a", "passed", "my-bench/nrf-a"),
                    job(
                        "t:blink:b",
                        "broken",
                        "guest-bench/nrf53",
                        diagnoses=["probe_lost"],
                        reason="station",
                    ),
                ],
            ),
        ),
        done("e", "r3", {**record("error", []), "message": "clone failed"}),
        {**ls.run_entry("e", "url", "r4", at(0)), "state": "hung"},
    ]
    rows = ls.non_passes(runs)
    assert [(r["run_id"], r.get("job"), r.get("lab")) for r in rows] == [
        ("r2", "t:blink:b", "guest-bench"),
        ("r3", None, None),
        ("r4", None, None),
    ]
    assert rows[0]["diagnoses"] == ["probe_lost"] and rows[1]["reason"] == "clone failed"
    assert rows[2]["outcome"] == "hung"
    c = ls.counts(runs)
    assert c["runs"] == {"e": {"error": 1, "hung": 1}, "z": {"passed": 1, "incomplete": 1}}
    assert c["test_jobs"] == {
        "z @ guest-bench": {"broken": 1},
        "z @ my-bench": {"passed": 2},
    }


def test_fair_share_needs_both_projects_to_start_while_the_other_waits():
    samples = [
        {"at": at(0), "waiting": {"z": 3, "e": 3}},
        {"at": at(100), "waiting": {"z": 3, "e": 3}},
        {"at": at(200), "waiting": {"z": 3}},
    ]
    z = done("z", "a", record("passed", [], started=50))
    e = done("e", "b", record("passed", [], started=150))
    late = done("z", "c", record("passed", [], started=250))  # e had none waiting
    v = ls.fair_share_progress(samples, [z, e, late], ["e", "z"])
    assert v == {
        "verdict": "pass",
        "started_while_other_waited": {"e": 1, "z": 1},
        "contended_s": 200,
    }
    assert ls.fair_share_progress(samples, [z, late], ["e", "z"])["verdict"] == "fail"


@pytest.mark.parametrize(
    ("audit", "verdict"),
    [
        ({}, "unknown"),
        ({"verify": {"exit": 1}, "reconcile": {"exit": 0}}, "fail"),
        ({"verify": {"exit": 0}, "reconcile": {"exit": 2, "missing": True}}, "incomplete"),
        ({"verify": {"exit": 0}, "reconcile": {"exit": 1}}, "fail"),
        ({"verify": {"exit": 0}, "reconcile": {"exit": 0}}, "pass"),
    ],
)
def test_audit_verdict(audit, verdict):
    assert ls.audit_verdict(audit)["verdict"] == verdict


def test_admin_command_notes_a_missing_command():
    def run(argv, **_):
        return subprocess.CompletedProcess(argv, 2, "", "Error: No such command 'reconcile'.")

    got = ls.admin_command(run, "jigworks-admin", ["audit", "reconcile", "--json"])
    assert got["missing"] and got["exit"] == 2 and got["argv"][0] == "jigworks-admin"

    def ok(argv, **_):
        return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")

    got = ls.admin_command(ok, "jigworks-admin", ["audit", "verify", "--json"])
    assert not got["missing"] and got["json"] == {"ok": True}


# ------------------------------------------------------------------ the loop, faked
class FakeBench:
    """A daemon that runs one run at a time, oldest first, each over two polls; and the admin
    wrapper's enqueue and audit."""

    def __init__(self, fail: set[int] | None = None):
        self.t = 0
        self.queue: list[dict[str, Any]] = []  # run_id, state, polls
        self.records: dict[str, dict[str, Any]] = {}
        self.n = 0
        self.fail = fail or set()
        self.calls: list[list[str]] = []

    def now(self) -> str:  # a second per call: the order of things is the order of calls
        self.t += 1
        return at(self.t)

    # the admin wrapper, systemctl
    def run(self, argv, **_):
        self.calls.append(argv)
        if argv[:2] == ["systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, "4242\n", "")
        if "enqueue" in argv:
            self.n += 1
            rid = f"run{self.n}"
            self.queue.append({"run_id": rid, "state": "queued", "polls": 0, "n": self.n})
            data = {"data": {"run_id": rid}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(data), "")
        if "reconcile" in argv:
            return subprocess.CompletedProcess(argv, 2, "", "No such command 'reconcile'.")
        return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")

    # the API
    def get(self, path: str):
        if path == "/status":
            self.tick()
            q = [{"run_id": r["run_id"], "state": r["state"]} for r in self.queue]
            return {"queue": q, "running": [], "share": {"projects": {}}}
        if path.startswith("/runs/"):
            rid = path.split("/")[2]
            if rid not in self.records:
                return {"outcome": "running"}
            return self.records[rid]
        if path.startswith(("/tests?", "/timeline?")):
            return {"path": path}
        raise AssertionError(path)

    def tick(self):
        if self.queue and self.queue[0]["state"] == "queued":
            self.queue[0].update(state="running", started_at=self.now())
        elif self.queue:
            head = self.queue.pop(0)
            outcome = "incomplete" if head["n"] in self.fail else "passed"
            status = "broken" if outcome == "incomplete" else "passed"
            self.records[head["run_id"]] = {
                "outcome": outcome,
                "started_at": head["started_at"],
                "finished_at": self.now(),
                "jobs": [job("t:x", status, "my-bench/nrf-a", diagnoses=["probe_lost"])],
            }
            if self.queue:
                self.queue[0].update(state="running", started_at=self.now())


def soak_state(quotas: dict[str, int]) -> dict[str, Any]:
    return {
        "started_at": ls.now_iso(),
        "ref": "main",
        "priority": "pr",
        "batch": 2,
        "quotas": quotas,
        "repos": {k: f"https://x/{k}.git" for k in quotas},
        "runs": [],
    }


def make_soak(bench: FakeBench, state: dict[str, Any], tmp_path: Path, proc: Path) -> ls.Soak:
    return ls.Soak(
        state=state,
        client=bench,
        admin="jigworks-admin",
        out=tmp_path / "soak-x.json",
        run=bench.run,
        clock=lambda: 0.0,  # every tick polls (the thresholds are 0)
        sleep=lambda _: None,
        proc=proc,
        sample_every=0,
        poll_every=0,
        share_every=0,
        log=lambda _: None,
        now=bench.now,
    )


def test_the_loop_submits_follows_and_reports(tmp_path):
    proc = fake_proc(tmp_path / "proc", {4242: (1, "jigworks", ["jigworks", "daemon"])})
    bench = FakeBench(fail={3})
    state = soak_state({"z": 4, "e": 3})
    soak = make_soak(bench, state, tmp_path, proc)
    soak.loop()
    assert [r["state"] for r in state["runs"]] == ["done"] * 7
    enq = [c for c in bench.calls if "enqueue" in c]
    assert len(enq) == 7 and all(c[-3:] == ["--priority", "pr", "--json"] for c in enq)
    assert json.loads((tmp_path / "soak-x.json").read_text())["runs"]  # saved as it went

    ls.finish_soak(state, bench, bench.run, "jigworks-admin")
    assert state["audit"]["reconcile"]["missing"]
    assert "run=run1" in state["history"]["path"] and "failures=true" in state["history"]["path"]
    summary = ls.write_report(state, tmp_path / "soak-x.json")
    crit = summary["criteria"]
    assert crit["1"]["verdict"] == "pass"
    assert crit["3"]["verdict"] == "pass"
    assert crit["6"]["verdict"] == "incomplete"
    assert crit["7"]["verdict"] == "pass", summary["fair_share"]
    assert crit["hand_audit"] == {
        "what": crit["hand_audit"]["what"],
        "verdict": "manual",
        "rows": 1,
    }
    md = (tmp_path / "soak-x.md").read_text()
    assert "| run3 |" in md and "probe_lost" in md and "Classification" in md
    assert "missing" in md
    assert (tmp_path / "soak-x.runs.txt").read_text().split()[-1] == "run7"


def test_ctrl_c_stops_submitting_and_resume_carries_on(tmp_path):
    proc = fake_proc(tmp_path / "proc", {4242: (1, "jigworks", ["jigworks", "daemon"])})
    bench = FakeBench()
    state = soak_state({"z": 5, "e": 5})
    soak = make_soak(bench, state, tmp_path, proc)
    soak.poll()  # the first batch: 2 each
    soak.interrupt()
    soak.loop()
    assert len(state["runs"]) == 4 and all(r["state"] == "done" for r in state["runs"])
    assert state["stopped_early"]
    assert ls.build_summary(state)["criteria"]["1"]["verdict"] == "fail"  # 6 not submitted

    # --resume: the same state, its runs not submitted again
    state.pop("stopped_early")
    again = make_soak(bench, state, tmp_path, proc)
    again.loop()
    assert len(state["runs"]) == 10 and all(r["state"] == "done" for r in state["runs"])
    assert len({r["run_id"] for r in state["runs"]}) == 10


def test_ctrl_c_twice_leaves_the_rest_unfinished(tmp_path):
    proc = fake_proc(tmp_path / "proc", {4242: (1, "jigworks", ["jigworks", "daemon"])})
    bench = FakeBench()
    state = soak_state({"z": 2, "e": 2})
    soak = make_soak(bench, state, tmp_path, proc)
    soak.poll()
    soak.interrupt()
    soak.interrupt()
    soak.loop()
    assert {r["state"] for r in state["runs"]} == {"unfinished"}
    assert ls.build_summary(state)["criteria"]["1"]["verdict"] == "fail"


def test_a_submit_error_is_recorded_not_fatal(tmp_path):
    proc = fake_proc(tmp_path / "proc", {4242: (1, "jigworks", ["jigworks", "daemon"])})
    bench = FakeBench()
    real = bench.run

    def run(argv, **kw):
        if "enqueue" in argv and bench.n == 0 and not getattr(run, "failed", False):
            run.failed = True  # type: ignore[attr-defined]
            return subprocess.CompletedProcess(argv, 1, "", "sudo: a password is required")
        return real(argv, **kw)

    state = soak_state({"z": 1, "e": 1})
    soak = make_soak(bench, state, tmp_path, proc)
    soak.run = run
    soak.loop()
    assert "password" in state["submit_errors"][0]["error"]
    assert len(state["runs"]) == 2  # the next poll submitted it again
    c1 = ls.build_summary(state)["criteria"]["1"]
    assert c1["verdict"] == "pass" and "retried" in c1["notes"][0]


def test_report_paths_dont_clobber(tmp_path):
    first = ls.report_paths(tmp_path, "2026-12-14")
    assert first.name == "soak-2026-12-14.json"
    first.write_text("{}")
    assert ls.report_paths(tmp_path, "2026-12-14").name == "soak-2026-12-14-2.json"


@pytest.fixture
def fake_main(monkeypatch, tmp_path):
    """main() with the fake bench behind DaemonClient and subprocess.run."""
    import jigworks.sched.client as client_mod

    bench = FakeBench()
    seen: dict[str, Any] = {}

    def client(home, url=None, token=None):
        seen.update(url=url, token=token)
        return bench

    monkeypatch.setattr(client_mod, "DaemonClient", client)
    monkeypatch.setattr(ls.subprocess, "run", bench.run)
    token = tmp_path / "read.token"
    token.write_text("jwt_secret\n")
    fast = ["--sample-every", "0", "--poll-every", "0", "--share-every", "0"]
    base = ["--token-file", str(token), "--out", str(tmp_path / "out"), *fast]
    return bench, seen, base


def test_main_runs_a_soak_and_writes_the_report(fake_main, tmp_path, capsys):
    bench, seen, base = fake_main
    code = ls.main([*base, "--quota", "demo-zephyr=2", "--quota", "demo-esp-idf=1"])
    assert seen["token"] == "jwt_secret"
    (path,) = (tmp_path / "out").glob("soak-*.json")
    state = json.loads(path.read_text())
    assert len(state["runs"]) == 3 and state["summary"]["criteria"]["1"]["verdict"] == "pass"
    assert code == 1  # reconcile is missing (criterion 6 incomplete)
    assert "## Non-passes" in path.with_suffix(".md").read_text()
    assert "## Criteria" in capsys.readouterr().out

    # --resume of a finished soak submits nothing more
    before = len([c for c in bench.calls if "enqueue" in c])
    ls.main([*base, "--resume", str(path)])
    assert len([c for c in bench.calls if "enqueue" in c]) == before
    assert json.loads(path.read_text())["resumed"]


def test_main_refuses_a_busy_bench_and_dry_run_submits_nothing(fake_main, capsys):
    bench, _, base = fake_main
    bench.queue.append({"run_id": "theirs", "state": "queued", "polls": 0, "n": 0})
    bench.tick = lambda: None  # type: ignore[method-assign]
    assert ls.main(base) == 2
    assert "isn't idle" in capsys.readouterr().err
    bench.queue.clear()
    assert ls.main([*base, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "demo-zephyr: 60 runs" in out and "--priority pr --json" in out
    assert not [c for c in bench.calls if "enqueue" in c]


def test_main_needs_a_repo_for_each_quota(fake_main):
    _, _, base = fake_main
    with pytest.raises(SystemExit, match="no repo"):
        ls.main([*base, "--quota", "other=3"])
