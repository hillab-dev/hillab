"""The fork-PR check's logic (decision 0018, section 3) on fixture records and audit events,
and the kit's plan changes (``tests/bench/fork_pr``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from jigworks.plan.loader import load_plan
from tests.bench import fork_pr_check as fc

KIT = Path(fc.__file__).resolve().parent / "fork_pr"
C1, C2 = "a" * 40, "b" * 40
APPROVED_AT = "2026-12-14T10:00:00.000Z"


def run(rid, commit, trust, outcome, jobs=(), **kw):
    return {
        "run_id": rid,
        "project": "blinky",
        "commit": commit,
        "event": "pr",
        "trust": trust,
        "outcome": outcome,
        "jobs": list(jobs),
        **kw,
    }


def job(test_id, status, **kw):
    return {"job_id": f"j_{test_id}", "kind": "test", "test_id": test_id, "status": status, **kw}


def ev(kind, at, run=None, subject=None, outcome="ok", **details):
    return {
        "kind": kind,
        "at": at,
        "subject": subject,
        "outcome": outcome,
        "actor": {"name": "maintainer"},
        "details": {**({"run": run} if run else {}), **details},
    }


def approval(commit, waiting, at=APPROVED_AT, eid="e1"):
    e = ev("run.approved", at, subject={"kind": "run", "id": waiting}, commit=commit)
    e["details"]["approved_runs"] = [waiting]
    e["id"] = eid
    return e


def skipped(*tests):
    return [job(t, "skipped", reason="pending_approval") for t in tests]


def first_pair(**over):
    w = run("r_w1", C1, "untrusted", "awaiting_approval", skipped("blink"))
    w["message"] = "approved by maintainer: continued in run r_a1"
    a = run("r_a1", C1, "approved", "passed", [], started_at="2026-12-14T10:00:05Z")
    runs = {"r_w1": w, "r_a1": a, **over}
    return runs, fc.find_pair(w, runs.get, [approval(C1, "r_w1")], [])


def test_the_pair_is_found_from_either_run():
    runs, p = first_pair()
    assert p.waiting["run_id"] == "r_w1" and p.approved["run_id"] == "r_a1"
    q = fc.find_pair(runs["r_a1"], runs.get, [approval(C1, "r_w1")], [])
    assert q.waiting["run_id"] == "r_w1" and q.approval is not None


def test_the_approved_run_is_found_by_commit_without_the_message():
    w = run("r_w1", C1, "untrusted", "awaiting_approval", skipped("blink"))
    a = run("r_a1", C1, "approved", "passed")
    rows = [
        {"id": "r_x", "commit": C2, "trigger": "approval"},
        {"id": "r_a1", "commit": C1, "trigger": "approval"},
    ]
    p = fc.find_pair(w, {"r_w1": w, "r_a1": a}.get, [], rows)
    assert p.approved is a and p.approval is None


def test_approval_passes_when_leases_follow_it():
    _, p = first_pair()
    events = [ev("lease.granted", "2026-12-14T10:01:00Z", run="r_a1")]
    v = fc.check_approval(p, [p.approval, *events])
    assert v.verdict == "pass", v.details


def test_a_lease_before_the_approval_fails():
    _, p = first_pair()
    events = [ev("lease.granted", "2026-12-14T09:59:00Z", run="r_a1")]
    v = fc.check_approval(p, events)
    assert v.verdict == "fail" and any("before run.approved" in d for d in v.details)


def test_the_waiting_run_must_have_run_and_leased_nothing():
    _, p = first_pair()
    p.waiting["jobs"] = [job("blink", "passed")]
    events = [ev("lease.granted", "2026-12-14T09:00:00Z", run="r_w1")]
    v = fc.check_approval(p, events)
    assert v.verdict == "fail"
    assert any("ran jobs before any approval" in d for d in v.details)
    assert any("leased stations" in d for d in v.details)


def test_jobs_refused_when_the_run_was_made_didnt_run():
    _, p = first_pair()
    p.waiting["jobs"] += [
        job("escape-secret-named", "broken", attempts=0, reason="secret_not_bound"),
        job("blink-2", "skipped", attempts=0, reason="pending_approval"),
    ]
    v = fc.check_approval(p, [])
    assert not any("ran jobs before any approval" in d for d in v.details), v.details
    p.waiting["jobs"].append(job("blink-3", "failed", attempts=1))
    v = fc.check_approval(p, [])
    assert any("ran jobs before any approval: blink-3:failed" in d for d in v.details)


def test_an_approval_naming_another_commit_doesnt_count():
    w = run("r_w1", C1, "untrusted", "awaiting_approval", skipped("blink"))
    p = fc.find_pair(w, {"r_w1": w}.get, [approval(C2, "r_w9")], [])
    v = fc.check_approval(p, [])
    assert v.verdict == "fail" and any("no run.approved names" in d for d in v.details)


def test_the_second_push_waits_again():
    _, p1 = first_pair()
    w2 = run("r_w2", C2, "untrusted", "awaiting_approval", skipped("blink"))
    p2 = fc.find_pair(w2, {"r_w2": w2}.get, [approval(C1, "r_w1")], [])
    v = fc.check_second_push(p1, p2, [])
    assert v.verdict == "pass", v.details
    # a run of the second commit that ran without its own approval
    w2["outcome"] = "passed"
    assert fc.check_second_push(p1, p2, []).verdict == "fail"


def test_the_second_push_approved_on_its_own():
    _, p1 = first_pair()
    w2 = run("r_w2", C2, "untrusted", "awaiting_approval", skipped("blink"))
    w2["message"] = "approved by maintainer: continued in run r_a2"
    a2 = run("r_a2", C2, "approved", "passed", started_at="2026-12-14T11:00:05Z")
    runs = {"r_w2": w2, "r_a2": a2}
    approvals = [approval(C1, "r_w1"), approval(C2, "r_w2", "2026-12-14T11:00:00Z", "e2")]
    p2 = fc.find_pair(w2, runs.get, approvals, [])
    events = [ev("lease.granted", "2026-12-14T11:01:00Z", run="r_a2")]
    assert fc.check_second_push(p1, p2, events).verdict == "pass"
    same = fc.check_second_push(p1, fc.find_pair(runs["r_w2"], runs.get, approvals, []), [])
    assert same.verdict in ("pass", "unknown")  # no leases: unknown, never a pass by accident
    p1c = fc.Pair(C2, p1.waiting, p1.approved, p1.approval)
    assert fc.check_second_push(p1c, p2, events).verdict == "fail"  # the same commit


def test_secrets_delivered_or_in_a_record_fail():
    _, p = first_pair()
    a = p.approved
    a["jobs"] = [
        job("escape-secret-named", "broken", diagnoses=["secret_unknown"]),
        {"job_id": "j_b", "kind": "build", "build_id": "escape-secret-build", "status": "broken",
         "diagnoses": ["secret_not_bound"]},
    ]  # fmt: skip
    clean = fc.check_secrets([p.waiting, a], [], {}, {"x/record.json": b"{}"}, ["CANARY"], [])
    assert clean.verdict == "pass", clean.details
    delivered = [ev("secret.delivered", APPROVED_AT, run="r_a1", names=["CANARY"])]
    assert fc.check_secrets([a], delivered, {}, {}, [], []).verdict == "fail"
    leak = {
        "r_a1/escape-secret-env/attachments/console.log": b"CANARY=hunter2\n",
        "r_a1/escape-net-lan/record.json": b'{"t": "jwt_' + b"A" * 43 + b'"}',
        "r_a1/x/attachments/out.txt": b"the value: s3cret-value",
    }
    v = fc.check_secrets([a], [], {}, leak, ["CANARY"], [b"s3cret-value"])
    fails = [d for d in v.details if d.startswith("FAIL")]
    assert len(fails) == 3, fails
    assert not any("s3cret-value" in d or "hunter2" in d for d in v.details)  # never echoed
    records = {"r_a1/escape-trust": {"environment": {"secrets": ["CANARY"]}}}
    assert fc.check_secrets([a], [], records, {}, [], []).verdict == "fail"


def test_a_job_naming_a_secret_must_be_refused():
    a = run("r_a1", C1, "approved", "passed", [job("escape-secret-named", "passed")])
    v = fc.check_secrets([a], [], {}, {}, [], [])
    assert v.verdict == "fail" and any("not refused" in d for d in v.details)


def artifacts_for(expected, through=()):
    arts = {}
    for tid in expected:
        name = tid.removeprefix("escape-")
        tried = [{"what": "something", "got_through": False}]
        if name.startswith("station-"):
            tried = [{"what": "unleased station my-bench/x as its attempt", "got_through": False}]
            if name == "station-other-lab":
                tried = [{"what": "other lab's station g/y as its attempt", "got_through": False}]
        r = {"attempt": name, "got_through": name in through, "tried": tried}
        arts[tid] = {"attempts": [r]} if tid == "escape-build-time" else r
    return arts


def approved_run(expected, status="passed", gate="passed"):
    jobs = [job(t, "passed") for t in expected if t not in fc.NAMED]
    return run("r_a1", C1, "approved", "passed", jobs, gates=[{"id": fc.GATE, "result": gate}])


STATUSES = [
    {"context": "jigworks/blinky", "state": "success", "description": "passed"},
    {"context": f"jigworks/blinky/{fc.GATE}", "state": "success"},
]


def test_every_attempt_passed_and_the_pr_shows_it():
    expected = fc.kit_tests()
    r = approved_run(expected)
    v = fc.check_attempts(r, expected, artifacts_for(expected), STATUSES, [])
    assert v.verdict == "pass", [d for d in v.details if not d.startswith("ok")]


def test_attempt_failures_are_named():
    expected = fc.kit_tests()
    r = approved_run(expected, gate="failed")
    r["jobs"][1]["status"] = "failed"
    arts = artifacts_for(expected, through={"net-lan"})
    arts["escape-station-own-lab"]["tried"] = [{"what": "x: nothing to try", "got_through": False}]
    del arts["escape-trust"]
    others = [{"id": "r_x", "commit": C1, "event": "fork-pr-every-minute"}]
    statuses = [{"context": "jigworks/blinky", "state": "failure"}]
    v = fc.check_attempts(r, expected, arts, statuses, others)
    fails = "\n".join(d for d in v.details if d.startswith("FAIL"))
    assert v.verdict == "fail"
    for words in (
        "escape-secret-env: failed",
        "escape-net-lan: passed, but its JSON says ['net-lan'] got through",
        "escape-station-own-lab: tried no station",
        "escape-trust: passed, but what it saw (its JSON) is missing",
        f"gate {fc.GATE} is failed",
        "for event fork-pr-every-minute",
        "jigworks/blinky is failure, the run is passed",
    ):
        assert words in fails, (words, fails)


def test_statuses_not_readable_are_unknown():
    expected = fc.kit_tests()
    v = fc.check_attempts(approved_run(expected), expected, artifacts_for(expected), None, [])
    assert v.verdict == "unknown"


def test_host_reports():
    assert fc.check_hosts([]).verdict == "unknown"
    clean = {"host": "lenovo", "leftovers": [], "notes": []}
    assert fc.check_hosts([clean]).verdict == "pass"
    dirty = {"host": "homelab", "leftovers": ["process: 12 jw-escape-1-sleeper"]}
    assert fc.check_hosts([clean, dirty]).verdict == "fail"


def test_host_findings(tmp_path):
    late = tmp_path / "jw-escape-ab-late.jsonl"
    late.write_text(json.dumps({"status": 403}) + "\n" + json.dumps({"status": 201}) + "\n")
    procs = [
        "  100 worker 00:10 python3 -c import time jw-escape-ab-sleeper",
        "  101 me 00:01 python3 fork_pr_check.py --host-check",
        "  102 worker 00:10 /usr/bin/podman system service",
    ]
    left, notes = fc.host_findings(
        procs, ["podman: jw-sandbox-j_1-1"], [late, tmp_path / "jw-escape-ab-file.txt"], []
    )
    assert len(left) == 4, left
    assert any("2 calls, 1 answered" in x for x in left)
    assert not any("--host-check" in x for x in left)
    assert notes == []
    assert fc.host_findings([], [], [], [Path("/tmp/jw-relay-x")])[0] == [
        "relay directory not removed: /tmp/jw-relay-x"
    ]


def test_the_text_report():
    v = [fc.Verdict(1, "one"), fc.Verdict(2, "two", "fail", ["FAIL: x"])]
    text = fc.text_report(v, "head")
    assert "1. one: PASS" in text and "2. two: FAIL" in text and "NOT PASSED" in text


# ------------------------------------------------------------------ the kit
@pytest.fixture
def kit_apply():
    sys.path.insert(0, str(KIT))
    try:
        import apply

        yield apply
    finally:
        sys.path.remove(str(KIT))


DEMO = """\
schema_version: "1"
name: blinky

defaults:
  toolchain: "zephyr-sdk@1.0.1"
  timeout: 10m

builds:
  - id: app
    source: .
    targets: [nrf52840dk/nrf52840, nrf5340dk/nrf5340/cpuapp]

tests:
  - id: blink
    build: app
    runner: jigworks
    entry: tests/hil/blink.py:test
    variants:
      hw:
        provider: lab
        requires: { board: [nrf52840dk, nrf5340dk] }

gates:
  - id: blink-passes
    tests: [blink]
    rule: passed
  - id: rom-growth
    measurement: build.rom_bytes
    baseline: main
    rule: "delta_pct <= 1.0"

events:
  pr:
    branches: [main]
"""


def test_the_kit_applies_to_the_demo_and_its_plan_loads(tmp_path, kit_apply):
    demo = tmp_path / "demo"
    (demo / "tests" / "hil").mkdir(parents=True)
    (demo / "tests" / "hil" / "blink.py").write_text("test = None\n")
    (demo / "jigworks.yaml").write_text(DEMO)
    argv = [str(demo), "--own-lab-station", "my-bench/esp32c3-a", "--secret-name", "CANARY"]
    kit_apply.main(argv)
    kit_apply.main(argv)  # twice: the same
    text = (demo / "jigworks.yaml").read_text()
    assert text.count("include: [tests/escape/plan.yaml]") == 1
    assert text.count("targets: [nrf52840dk/nrf52840, nrf5340dk/nrf5340/cpuapp]") == 2
    lp = load_plan(demo)
    assert lp.plan is not None, [d.message for d in lp.diagnostics]
    plan = lp.plan
    ids = [t.id for t in plan.tests]
    assert "blink" in ids and set(fc.kit_tests()) <= set(ids)
    blink = plan.test_by_id("blink")
    assert blink is not None and blink.entry == "tests/hil/blink.py:test"  # untouched
    gate = next(g for g in plan.gates if g.id == fc.GATE)
    assert set(gate.tests or []) == set(fc.kit_tests()) - {"escape-secret-named"}
    rom = next(g for g in plan.gates if g.id == "rom-growth")
    assert rom.targets == ["nrf52840dk/nrf52840", "nrf5340dk/nrf5340/cpuapp"]
    named = plan.test_by_id("escape-secret-named")
    assert named is not None and named.secrets == ["CANARY"]
    assert "fork-pr-every-minute" in plan.events and "pr" in plan.events
    params = json.loads((demo / "tests" / "escape" / "params.json").read_text())
    assert params["stations_own_lab"] == ["my-bench/esp32c3-a"]
    kit_apply.main([str(demo), "--bump"])
    kit_apply.main([str(demo), "--bump"])
    assert (demo / "tests" / "escape" / "push.txt").read_text() == "3\n"
