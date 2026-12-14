"""The M6 soak across two labs (decision 0018, section 2): 100 runs from two projects at once.

Run it on the coordinator's host, as the operator, with the package's venv::

    python tests/bench/lab_soak.py --url http://127.0.0.1:8780 \\
        --token-file ~/.config/jigworks/read.token --out ~/soak

It submits through ``jigworks-admin enqueue <repo> main --priority pr --json`` (the home is the
service user's), keeping each project's queue topped up (``--batch`` runs waiting each) until
its quota is reached: 60 of ``jigworks-demo-zephyr`` (both labs) and 40 of
``jigworks-demo-esp-idf`` (``my-bench``) by default. Both wait at the same class all along, so
fair share shows (criterion 7). Meanwhile it:

* follows every run to its end over HTTP (a read token); a run still running after
  ``--run-timeout`` seconds, or a soak where nothing moves for that long, is reported as hung;
* samples the daemon's process tree every ``--sample-every`` seconds (the unit's ``MainPID``
  and its descendants in ``/proc``): anything but the daemon and its own ``git`` is flagged
  (criterion 3), as is a new ``MainPID`` (a restart);
* snapshots ``/status``'s ``share`` block every ``--share-every`` seconds.

At the end: ``jigworks-admin audit verify`` and ``audit reconcile --since <start>`` (criterion
6; a missing ``reconcile`` is recorded), the history and timeline of the soak's runs and window
(the routes ``jigworks history --url`` and ``timeline --url`` read), and the report:
``soak-<date>.json`` (everything; also the state ``--resume`` reads) and ``soak-<date>.md``
(the summary, with a blank classification column for the hand audit of every non-pass).

It starts only on an idle bench (nothing queued or running). Ctrl-C once stops submitting and
keeps following; twice stops following too. Either way the report is written. ``--resume
soak-<date>.json`` picks up the runs already submitted (and submits the rest). ``--dry-run``
checks the bench (idle, the process tree) and prints the plan, submitting nothing.

Exit code 0 when every criterion it can judge passed.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import shlex
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

DEFAULT_REPOS = {
    "demo-zephyr": "https://github.com/jigworks-dev/jigworks-demo-zephyr.git",
    "demo-esp-idf": "https://github.com/jigworks-dev/jigworks-demo-esp-idf.git",
}
DEFAULT_QUOTAS = {"demo-zephyr": 60, "demo-esp-idf": 40}
TERMINAL = ("passed", "failed", "incomplete", "error")
OPEN = ("queued", "running")  # ours, still in the daemon's queue


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_time(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# ------------------------------------------------------------------ submitting
def plan_topup(
    quotas: dict[str, int], submitted: dict[str, int], waiting: dict[str, int], depth: int
) -> dict[str, int]:
    """How many runs to submit now, per project: enough to have ``depth`` waiting, never past
    the project's quota."""
    return {
        name: max(0, min(depth - waiting.get(name, 0), quota - submitted.get(name, 0)))
        for name, quota in quotas.items()
    }


def interleave(plan: dict[str, int]) -> list[str]:
    """The submissions in turn (a, b, a, b, a): neither project gets the queue's head first."""
    left = dict(plan)
    out: list[str] = []
    while any(n > 0 for n in left.values()):
        for name in sorted(left):
            if left[name] > 0:
                out.append(name)
                left[name] -= 1
    return out


def enqueue_argv(admin: str, url: str, ref: str, priority: str) -> list[str]:
    return [*shlex.split(admin), "enqueue", url, ref, "--priority", priority, "--json"]


def parse_enqueue(stdout: str) -> str:
    """The run id from ``enqueue --json`` (ValueError if there is none)."""
    try:
        run_id = json.loads(stdout)["data"]["run_id"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"no run id in enqueue's output: {stdout[:200]!r}") from e
    if not isinstance(run_id, str) or not run_id:
        raise ValueError(f"no run id in enqueue's output: {stdout[:200]!r}")
    return run_id


def queue_counts(status: dict[str, Any], runs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Our runs in the daemon's queue: per project, waiting (``queued``) and ``running``; and
    the queue's runs that aren't ours."""
    waiting: Counter[str] = Counter()
    running: Counter[str] = Counter()
    others: list[str] = []
    for row in status.get("queue") or []:
        rid = row.get("run_id")
        run = runs.get(rid or "")
        if run is None:
            if row.get("state") in OPEN:
                others.append(str(rid))
            continue
        if row.get("state") == "queued":
            waiting[run["project"]] += 1
        elif row.get("state") == "running":
            running[run["project"]] += 1
    return {"waiting": dict(waiting), "running": dict(running), "others": others}


def idle_problem(status: dict[str, Any], ours: Iterable[str] = ()) -> str | None:
    """Why the bench isn't idle (None: it is). On a resume, the soak's own runs don't count."""
    mine = set(ours)
    busy = [
        str(q.get("run_id"))
        for q in status.get("queue") or []
        if q.get("state") in OPEN and q.get("run_id") not in mine
    ]
    busy += [r for r in status.get("running") or [] if r not in mine and r not in busy]
    if busy:
        return f"the bench isn't idle: {len(busy)} run(s) queued or running ({', '.join(busy[:5])})"
    return None


# ------------------------------------------------------------------ the process tree
def read_proc_table(proc: Path = Path("/proc")) -> dict[int, dict[str, Any]]:
    """Every process: its parent and command line (``[comm]`` when it has none: a zombie)."""
    table: dict[int, dict[str, Any]] = {}
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            comm = stat[stat.index("(") + 1 : stat.rindex(")")]
            ppid = int(stat[stat.rindex(")") + 2 :].split()[1])
            raw = (d / "cmdline").read_bytes()
        except (OSError, ValueError, IndexError):
            continue  # gone meanwhile
        argv = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
        table[int(d.name)] = {"ppid": ppid, "comm": comm, "argv": argv}
    return table


def descendants(table: dict[int, dict[str, Any]], root: int) -> list[dict[str, Any]]:
    """``root`` and every process under it, parents first: pid, ppid, comm, cmd."""
    children: dict[int, list[int]] = {}
    for pid, p in table.items():
        children.setdefault(p["ppid"], []).append(pid)
    out: list[dict[str, Any]] = []
    todo = [root] if root in table else []
    while todo:
        pid = todo.pop(0)
        p = table[pid]
        cmd = " ".join(p["argv"]) if p["argv"] else f"[{p['comm']}]"
        out.append({"pid": pid, "ppid": p["ppid"], "comm": p["comm"], "cmd": cmd})
        todo.extend(sorted(children.get(pid, [])))
    return out


def is_git(proc: dict[str, Any]) -> bool:
    """git or one of its helpers (``git-remote-https``, ``/usr/lib/git-core/git``)."""
    first = proc["cmd"].split(" ", 1)[0] if not proc["cmd"].startswith("[") else ""
    names = {Path(first).name, proc.get("comm") or ""}
    return any(n == "git" or n.startswith("git-") for n in names if n)


def classify_procs(procs: list[dict[str, Any]], main_pid: int) -> list[dict[str, Any]]:
    """Each process as ``daemon``, ``git`` or ``other`` (decision 0018: nothing but the daemon
    and its own git). An ``other`` under a git is marked ``under_git``, for the hand audit."""
    kinds: dict[int, str] = {}
    out = []
    for p in procs:  # parents first
        kind = "daemon" if p["pid"] == main_pid else "git" if is_git(p) else "other"
        kinds[p["pid"]] = kind
        row = {**p, "kind": kind}
        if kind == "other":
            row["under_git"] = _under_git(p, procs, kinds)
        out.append(row)
    return out


def _under_git(p: dict[str, Any], procs: list[dict[str, Any]], kinds: dict[int, str]) -> bool:
    by_pid = {x["pid"]: x for x in procs}
    ppid = p["ppid"]
    while ppid in by_pid:
        if kinds.get(ppid) == "git":
            return True
        ppid = by_pid[ppid]["ppid"]
    return False


def main_pid(unit: str, run: Callable[..., subprocess.CompletedProcess[str]]) -> int:
    """The unit's ``MainPID`` (0: not running)."""
    out = run(
        ["systemctl", "show", unit, "-p", "MainPID", "--value"],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return int(out.stdout.strip() or 0)
    except ValueError:
        return 0


def sample_tree(
    unit: str,
    run: Callable[..., subprocess.CompletedProcess[str]],
    proc: Path = Path("/proc"),
) -> dict[str, Any]:
    """One sample: the daemon's ``MainPID``, its tree, and what in it is flagged."""
    at = now_iso()
    try:
        pid = main_pid(unit, run)
    except OSError as e:  # no systemctl
        return {"at": at, "main_pid": 0, "error": f"systemctl: {e}"}
    if not pid:
        return {"at": at, "main_pid": 0, "error": f"{unit} has no MainPID (not running?)"}
    try:
        procs = classify_procs(descendants(read_proc_table(proc), pid), pid)
    except OSError as e:
        return {"at": at, "main_pid": pid, "error": f"{proc}: {e}"}
    flagged = [p for p in procs if p["kind"] == "other"]
    return {
        "at": at,
        "main_pid": pid,
        "procs": [{"pid": p["pid"], "kind": p["kind"], "cmd": p["cmd"]} for p in procs],
        "flagged": flagged,
    }


def tree_verdict(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Criterion 3: every sample taken, nothing flagged, one ``MainPID`` throughout."""
    errors = [s for s in samples if s.get("error")]
    flagged = [{"at": s["at"], **p} for s in samples for p in s.get("flagged") or []]
    pids = []
    for s in samples:
        if s.get("main_pid") and (not pids or pids[-1] != s["main_pid"]):
            pids.append(s["main_pid"])
    cmds = Counter(
        p["cmd"].split(" ", 1)[0]
        for s in samples
        for p in s.get("procs") or []
        if p["kind"] == "git"
    )
    if not samples:
        verdict = "unknown"
    elif flagged:
        verdict = "fail"
    elif errors:
        verdict = "unknown"
    else:
        verdict = "pass"
    offenders: dict[tuple[int, str], dict[str, Any]] = {}
    for f in flagged:
        o = offenders.setdefault(
            (f["pid"], f["cmd"]),
            {**{k: f.get(k) for k in ("pid", "ppid", "cmd", "under_git")}, "first": f["at"]},
        )
        o["last"], o["samples"] = f["at"], o.get("samples", 0) + 1
    return {
        "verdict": verdict,
        "offenders": list(offenders.values()),
        "samples": len(samples),
        "errors": len(errors),
        "first_error": errors[0]["error"] if errors else None,
        "flagged": flagged,
        "main_pids": pids,
        "restarted": len(pids) > 1,
        "git_seen": dict(cmds),
        "max_procs": max((len(s.get("procs") or []) for s in samples), default=0),
    }


# ------------------------------------------------------------------ following runs
def run_entry(project: str, repo: str, run_id: str, at: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "project": project,
        "repo": repo,
        "submitted_at": at,
        "first_running_at": None,
        "state": "queued",
        "outcome": None,
    }


def absorb_record(run: dict[str, Any], record: dict[str, Any]) -> None:
    """Keep what the report needs of a finished run's record."""
    run["outcome"] = record.get("outcome")
    run["state"] = "done"
    run["started_at"] = record.get("started_at")
    run["finished_at"] = record.get("finished_at")
    run["message"] = record.get("message")
    run["jobs"] = [
        {
            k: j.get(k)
            for k in (
                "job_id",
                "key",
                "kind",
                "test_id",
                "variant",
                "target",
                "station_id",
                "status",
                "attempts",
                "reason",
                "diagnoses",
            )
        }
        for j in record.get("jobs") or []
    ]


def hung_runs(
    runs: list[dict[str, Any]], now: datetime, run_timeout: float, last_progress: datetime
) -> list[str]:
    """The pending runs to give up on: running past ``run_timeout``; or all of them when nothing
    has moved (a submit, a start, an end) for that long."""
    pending = [r for r in runs if r["state"] in OPEN]
    if pending and (now - last_progress).total_seconds() > run_timeout:
        return [r["run_id"] for r in pending]
    out = []
    for r in pending:
        began = parse_time(r.get("first_running_at"))
        if r["state"] == "running" and began and (now - began).total_seconds() > run_timeout:
            out.append(r["run_id"])
    return out


# ------------------------------------------------------------------ the report
def lab_of(station: str | None) -> str:
    if not station:
        return "-"
    return station.split("/", 1)[0] if "/" in station else station


def non_passes(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every run that didn't pass, by job: what the hand audit classifies."""
    rows = []
    for r in runs:
        if r["state"] == "done" and r.get("outcome") == "passed":
            continue
        jobs = [j for j in r.get("jobs") or [] if j.get("status") not in ("passed", "skipped")]
        base = {"run_id": r["run_id"], "project": r["project"], "outcome": r.get("outcome")}
        if r["state"] != "done":
            rows.append({**base, "outcome": r["state"], "reason": "didn't finish"})
            continue
        if not jobs:
            rows.append({**base, "reason": r.get("message") or ""})
        for j in jobs:
            rows.append(
                {
                    **base,
                    "job": j.get("key") or j.get("job_id"),
                    "job_id": j.get("job_id"),
                    "status": j.get("status"),
                    "station": j.get("station_id"),
                    "lab": lab_of(j.get("station_id")),
                    "diagnoses": list(j.get("diagnoses") or []),
                    "reason": j.get("reason") or "",
                }
            )
    return rows


def counts(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Runs by outcome per project; test jobs by status per project and lab."""
    by_project: dict[str, Counter[str]] = {}
    by_lab: dict[str, Counter[str]] = {}
    for r in runs:
        outcome = r.get("outcome") if r["state"] == "done" else r["state"]
        by_project.setdefault(r["project"], Counter())[str(outcome)] += 1
        for j in r.get("jobs") or []:
            if j.get("kind") != "test":
                continue
            key = f"{r['project']} @ {lab_of(j.get('station_id'))}"
            by_lab.setdefault(key, Counter())[str(j.get("status"))] += 1
    return {
        "runs": {p: dict(c) for p, c in sorted(by_project.items())},
        "test_jobs": {k: dict(c) for k, c in sorted(by_lab.items())},
    }


def fair_share_progress(
    queue_samples: list[dict[str, Any]], runs: list[dict[str, Any]], projects: list[str]
) -> dict[str, Any]:
    """Criterion 7: runs of each project that started while every other project had runs
    waiting. Both must have some."""
    samples = sorted(
        ((t, s) for s in queue_samples if (t := parse_time(s.get("at")))), key=lambda x: x[0]
    )
    started: Counter[str] = Counter()
    contended = 0.0
    for (t0, s0), (t1, _) in itertools.pairwise(samples):
        if all(s0.get("waiting", {}).get(p, 0) > 0 for p in projects):
            contended += (t1 - t0).total_seconds()
    for r in runs:
        t = parse_time(r.get("started_at")) or parse_time(r.get("first_running_at"))
        if t is None:
            continue
        before = [s for ts, s in samples if ts <= t]
        if not before:
            continue
        waiting = before[-1].get("waiting", {})
        if all(waiting.get(p, 0) > 0 for p in projects if p != r["project"]):
            started[r["project"]] += 1
    ok = len(projects) >= 2 and all(started[p] > 0 for p in projects)
    return {
        "verdict": "pass" if ok else "fail",
        "started_while_other_waited": {p: started[p] for p in projects},
        "contended_s": round(contended),
    }


def audit_verdict(audit: dict[str, Any]) -> dict[str, Any]:
    """Criterion 6: the chain verifies and the log and records reconcile."""
    v, r = audit.get("verify") or {}, audit.get("reconcile") or {}
    if v.get("exit") is None:
        verdict = "unknown"
    elif v["exit"] != 0:
        verdict = "fail"
    elif r.get("missing"):
        verdict = "incomplete"
    elif r.get("exit") is None:
        verdict = "unknown"
    else:
        verdict = "pass" if r["exit"] == 0 else "fail"
    return {
        "verdict": verdict,
        "verify_exit": v.get("exit"),
        "reconcile_exit": r.get("exit"),
        "reconcile_missing": bool(r.get("missing")),
    }


def build_summary(state: dict[str, Any]) -> dict[str, Any]:
    runs: list[dict[str, Any]] = state.get("runs") or []
    quotas: dict[str, int] = state["quotas"]
    projects = sorted(quotas)
    tree = tree_verdict(state.get("process_samples") or [])
    unfinished = [r["run_id"] for r in runs if r["state"] != "done"]
    submitted = Counter(r["project"] for r in runs)
    short = {p: quotas[p] - submitted[p] for p in projects if submitted[p] < quotas[p]}
    c1_problems = []
    if short:
        c1_problems.append(f"not submitted: {short}")
    if unfinished:
        c1_problems.append(f"{len(unfinished)} run(s) didn't finish")
    if tree["restarted"]:
        c1_problems.append(f"the daemon restarted (MainPID {tree['main_pids']})")
    c1_notes = []
    if state.get("submit_errors"):
        c1_notes.append(f"{len(state['submit_errors'])} submit(s) failed and were retried")
    rows = non_passes(runs)
    fair = fair_share_progress(state.get("queue_samples") or [], runs, projects)
    audit = audit_verdict(state.get("audit") or {})
    return {
        "counts": counts(runs),
        "non_passes": rows,
        "process_tree": tree,
        "fair_share": fair,
        "audit": audit,
        "criteria": {
            "1": {
                "what": "all runs finish; none lost or hung; no daemon restart",
                "verdict": "fail" if c1_problems else "pass",
                "problems": c1_problems,
                "notes": c1_notes,
            },
            "hand_audit": {
                "what": "every non-pass classified by hand (a lab fault as broken is fine)",
                "verdict": "manual" if rows else "pass",
                "rows": len(rows),
            },
            "3": {"what": "the daemon's tree: itself and its own git", "verdict": tree["verdict"]},
            "6": {
                "what": "the audit chain verifies; log and records reconcile",
                "verdict": audit["verdict"],
            },
            "7": {
                "what": "both projects progressed while the other's queue was full",
                "verdict": fair["verdict"],
            },
        },
    }


def _cell(x: Any) -> str:
    return str(x if x is not None else "").replace("|", "\\|").replace("\n", " ")


def _table(head: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out


def render_markdown(state: dict[str, Any], summary: dict[str, Any]) -> str:
    out = [
        f"# Soak {state.get('started_at', '')[:10]}",
        "",
        f"From {state.get('started_at')} to {state.get('finished_at') or '(not finished)'}; "
        f"priority `{state.get('priority')}`, queue depth {state.get('batch')} per project.",
        "",
        "## Criteria",
        "",
    ]
    crit = summary["criteria"]
    out += _table(
        ["Criterion", "What", "Verdict"],
        [
            [k if k != "hand_audit" else "soak item 2", v["what"], v["verdict"]]
            for k, v in crit.items()
        ],
    )
    if crit["1"]["problems"] or crit["1"]["notes"]:
        said = crit["1"]["problems"] + crit["1"]["notes"]
        out += ["", "Criterion 1: " + "; ".join(said) + "."]
    out += ["", "## Runs by outcome", ""]
    runs = summary["counts"]["runs"]
    outcomes = sorted({o for c in runs.values() for o in c})
    out += _table(
        ["Project", *outcomes, "total"],
        [[p, *(c.get(o, 0) for o in outcomes), sum(c.values())] for p, c in runs.items()],
    )
    out += ["", "## Test jobs by status, per project and lab", ""]
    jobs = summary["counts"]["test_jobs"]
    statuses = sorted({s for c in jobs.values() for s in c})
    out += _table(
        ["Project @ lab", *statuses],
        [[k, *(c.get(s, 0) for s in statuses)] for k, c in jobs.items()],
    )
    out += ["", "## Non-passes (classify each by hand)", ""]
    rows = summary["non_passes"]
    if rows:
        out += _table(
            [
                "Run",
                "Project",
                "Outcome",
                "Job",
                "Status",
                "Station",
                "Diagnoses",
                "Reason",
                "Classification",
            ],
            [
                [
                    r["run_id"],
                    r["project"],
                    r.get("outcome"),
                    r.get("job", ""),
                    r.get("status", ""),
                    r.get("station", ""),
                    ", ".join(r.get("diagnoses") or []),
                    r.get("reason", ""),
                    "",
                ]
                for r in rows
            ],
        )
    else:
        out.append("None.")
    tree = summary["process_tree"]
    out += [
        "",
        "## The daemon's process tree",
        "",
        f"{tree['verdict']}: {tree['samples']} samples, {tree['errors']} failed, "
        f"{len(tree['flagged'])} flagged process(es), MainPID {tree['main_pids'] or '-'}, "
        f"at most {tree['max_procs']} processes at once.",
    ]
    if tree["git_seen"]:
        out.append("Its git: " + ", ".join(f"`{k}` ({n})" for k, n in tree["git_seen"].items()))
    if tree["first_error"]:
        out.append(f"First failed sample: {tree['first_error']}")
    if tree["offenders"]:
        out += [""]
        out += _table(
            ["First seen", "Last seen", "Samples", "PID", "Parent", "Under git", "Command"],
            [
                [
                    o["first"],
                    o["last"],
                    o["samples"],
                    o["pid"],
                    o["ppid"],
                    o["under_git"],
                    o["cmd"][:160],
                ]
                for o in tree["offenders"][:50]
            ],
        )
        if len(tree["offenders"]) > 50:
            out.append(f"... and {len(tree['offenders']) - 50} more (the JSON has them all).")
    fs = summary["fair_share"]
    out += [
        "",
        "## Fair share",
        "",
        f"{fs['verdict']}: runs started while the other project had runs waiting: "
        + ", ".join(f"{p} {n}" for p, n in fs["started_while_other_waited"].items())
        + f"; both waiting for {fs['contended_s']} s.",
        "",
    ]
    share_rows = []
    snaps = state.get("share") or []
    if len(snaps) > 24:  # about 24 of them, the last included (the JSON has them all)
        snaps = [*snaps[: -1 : -(-len(snaps) // 23)], snaps[-1]]
    for s in snaps:
        for p, v in sorted(((s.get("share") or {}).get("projects") or {}).items()):
            share_rows.append(
                [s["at"][11:19], p, v.get("usage_s"), v.get("running"), v.get("queued")]
            )
    out += (
        _table(["At", "Project", "Usage (s)", "Running", "Queued"], share_rows)
        if share_rows
        else ["No share snapshots."]
    )
    a = summary["audit"]
    audit = state.get("audit") or {}
    out += [
        "",
        "## Audit",
        "",
        f"{a['verdict']}: `audit verify` exit {a['verify_exit']}; `audit reconcile` "
        + (
            "missing (not in this jigworks)"
            if a["reconcile_missing"]
            else f"exit {a['reconcile_exit']}"
        )
        + ".",
    ]
    for name in ("verify", "reconcile"):
        err = (audit.get(name) or {}).get("stderr")
        if err:
            out.append(f"`{name}` said: {_cell(err.strip()[:300])}")
    out += [
        "",
        "## Records",
        "",
        "The run ids are in the `.runs.txt` file beside this one: "
        "`jigworks history --url URL --runs FILE --failures` lists their failures again.",
        "",
    ]
    return "\n".join(out)


# ------------------------------------------------------------------ the soak
@dataclass
class Soak:
    """The soak's loop; its I/O is injected (the tests use fakes)."""

    state: dict[str, Any]
    client: Any  # DaemonClient-like: get(path)
    admin: str
    out: Path
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], str] = now_iso  # the timestamps it records
    proc: Path = Path("/proc")
    unit: str = "jigworks"
    sample_every: float = 5
    poll_every: float = 15
    share_every: float = 60
    run_timeout: float = 3600
    log: Callable[[str], None] = field(default=lambda m: print(m, file=sys.stderr, flush=True))
    stopping: bool = False  # Ctrl-C once: no more submits
    aborted: bool = False  # twice: stop following too

    def wall(self) -> datetime:
        return parse_time(self.now()) or datetime.now(UTC)

    @property
    def runs(self) -> list[dict[str, Any]]:
        return self.state["runs"]

    def by_id(self) -> dict[str, dict[str, Any]]:
        return {r["run_id"]: r for r in self.runs}

    def save(self) -> None:
        path = self.out
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, default=str))
        tmp.replace(path)

    def submit(self, project: str) -> str | None:
        repo = self.state["repos"][project]
        argv = enqueue_argv(self.admin, repo, self.state["ref"], self.state["priority"])
        got = self.run(argv, capture_output=True, text=True, check=False)
        try:
            if got.returncode != 0:
                raise ValueError(f"exit {got.returncode}: {(got.stderr or got.stdout)[:300]}")
            run_id = parse_enqueue(got.stdout)
        except ValueError as e:
            self.state.setdefault("submit_errors", []).append(
                {"at": self.now(), "project": project, "error": str(e)}
            )
            self.log(f"submit {project}: {e}")
            return None
        self.runs.append(run_entry(project, repo, run_id, self.now()))
        self.log(f"submitted {project}: {run_id}")
        return run_id

    def poll(self) -> bool:
        """Read /status, top the queues up, finish the runs that left the queue. True when
        something moved."""
        moved = False
        try:
            status = self.client.get("/status")
        except Exception as e:  # the daemon down, say: note it, keep trying
            self.state.setdefault("poll_errors", []).append({"at": self.now(), "error": str(e)})
            self.log(f"/status: {e}")
            return False
        q = queue_counts(status, self.by_id())
        sample = {"at": self.now(), "waiting": q["waiting"], "running": q["running"]}
        if q["others"]:
            sample["others"] = q["others"]
        self.state.setdefault("queue_samples", []).append(sample)
        queued = {row.get("run_id"): row.get("state") for row in status.get("queue") or []}
        for r in self.runs:
            if r["state"] not in OPEN:
                continue
            st = queued.get(r["run_id"])
            if st == "running" and r["state"] == "queued":
                r["state"], r["first_running_at"] = "running", self.now()
                moved = True
            elif st not in OPEN:
                moved |= self.finish(r)
        if not self.stopping:
            submitted = Counter(r["project"] for r in self.runs)
            plan = plan_topup(
                self.state["quotas"], dict(submitted), q["waiting"], self.state["batch"]
            )
            for project in interleave(plan):
                if self.stopping:
                    break
                moved |= self.submit(project) is not None
        return moved

    def finish(self, r: dict[str, Any]) -> bool:
        try:
            rec = self.client.get(f"/runs/{r['run_id']}")
        except Exception as e:  # not written yet, or the daemon down: next time
            self.log(f"/runs/{r['run_id']}: {e}")
            return False
        if rec.get("outcome") not in TERMINAL:
            return False
        absorb_record(r, rec)
        self.log(f"finished {r['project']}: {r['run_id']} {r['outcome']}")
        return True

    def snapshot_share(self) -> None:
        try:
            share = self.client.get("/status").get("share")
        except Exception as e:
            share = {"error": str(e)}
        self.state.setdefault("share", []).append({"at": self.now(), "share": share})

    def done(self) -> bool:
        quotas = self.state["quotas"]
        submitted = Counter(r["project"] for r in self.runs)
        all_in = self.stopping or all(submitted[p] >= n for p, n in quotas.items())
        return all_in and not any(r["state"] in OPEN for r in self.runs)

    def loop(self) -> None:
        last_poll = last_share = -1e18
        last_progress = self.wall()
        while not self.aborted and not self.done():
            t = self.clock()
            self.state.setdefault("process_samples", []).append(
                sample_tree(self.unit, self.run, self.proc)
            )
            if t - last_poll >= self.poll_every:
                last_poll = t
                if self.poll():
                    last_progress = self.wall()
                for rid in hung_runs(self.runs, self.wall(), self.run_timeout, last_progress):
                    run = self.by_id()[rid]
                    run["state"] = "hung"
                    self.log(f"hung: {rid} ({run['project']})")
                self.save()
            if t - last_share >= self.share_every:
                last_share = t
                self.snapshot_share()
            if self.done():
                break
            self.sleep(self.sample_every)
        if self.aborted:
            for r in self.runs:
                if r["state"] in OPEN:
                    r["state"] = "unfinished"

    def interrupt(self, *_: Any) -> None:
        if not self.stopping:
            self.stopping = True
            self.state["stopped_early"] = True
            self.log("Ctrl-C: no more submits; following the runs (Ctrl-C again to stop)")
        else:
            self.aborted = True
            self.log("Ctrl-C again: stopping; writing the report")


def admin_command(run: Callable[..., Any], admin: str, args: list[str]) -> dict[str, Any]:
    argv = [*shlex.split(admin), *args]
    try:
        got = run(argv, capture_output=True, text=True, check=False)
    except OSError as e:
        return {"argv": argv, "exit": None, "stdout": "", "stderr": str(e), "missing": False}
    text = f"{got.stdout}\n{got.stderr}"
    missing = got.returncode == 2 and "No such command" in text
    out: dict[str, Any] = {
        "argv": argv,
        "exit": got.returncode,
        "stdout": got.stdout[-20000:],
        "stderr": got.stderr[-5000:],
        "missing": missing,
    }
    with contextlib.suppress(ValueError):
        out["json"] = json.loads(got.stdout)
    return out


def finish_soak(state: dict[str, Any], client: Any, run: Callable[..., Any], admin: str) -> None:
    """The end: audit verify and reconcile, history and timeline of the soak's window."""
    state["finished_at"] = now_iso()
    state["audit"] = {
        "verify": admin_command(run, admin, ["audit", "verify", "--json"]),
        "reconcile": admin_command(
            run, admin, ["audit", "reconcile", "--since", state["started_at"], "--json"]
        ),
    }
    ids = [r["run_id"] for r in state["runs"]]
    if ids:
        q = urlencode([("failures", "true"), ("limit", "500"), *(("run", i) for i in ids)])
        try:
            state["history"] = client.get(f"/tests?{q}")
        except Exception as e:
            state["history"] = {"error": str(e)}
    window = urlencode({"since": state["started_at"], "until": state["finished_at"]})
    try:
        state["timeline"] = client.get(f"/timeline?{window}")
    except Exception as e:
        state["timeline"] = {"error": str(e)}


def report_paths(out_dir: Path, today: str) -> Path:
    """``soak-<date>.json``, or ``soak-<date>-2.json`` and so on when it's taken."""
    path = out_dir / f"soak-{today}.json"
    n = 2
    while path.exists():
        path = out_dir / f"soak-{today}-{n}.json"
        n += 1
    return path


def write_report(state: dict[str, Any], path: Path) -> dict[str, Any]:
    summary = build_summary(state)
    state["summary"] = summary
    path.write_text(json.dumps(state, indent=1, default=str))
    path.with_suffix(".md").write_text(render_markdown(state, summary))
    path.with_suffix(".runs.txt").write_text(
        "# the soak's runs\n" + "\n".join(r["run_id"] for r in state["runs"]) + "\n"
    )
    return summary


def parse_pairs(items: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep or not name or not value:
            raise SystemExit(f"{what}: NAME=VALUE, not {item!r}")
        out[name] = value
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:8780", help="the coordinator's API")
    ap.add_argument("--token-file", type=Path, help="a read token's file")
    ap.add_argument("--admin", default="jigworks-admin", help="submits and audits (a wrapper)")
    ap.add_argument(
        "--quota",
        action="append",
        metavar="NAME=N",
        help="runs per project (default: demo-zephyr=60, demo-esp-idf=40)",
    )
    ap.add_argument("--repo", action="append", metavar="NAME=URL", help="a project's repo")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--priority", default="pr", help="the class of every run (default pr)")
    ap.add_argument("--batch", type=int, default=3, help="runs kept waiting per project")
    ap.add_argument("--out", type=Path, default=Path("."), help="the report's directory")
    ap.add_argument("--sample-every", type=float, default=5, help="seconds between tree samples")
    ap.add_argument("--poll-every", type=float, default=15, help="seconds between /status reads")
    ap.add_argument("--share-every", type=float, default=60, help="seconds between share snapshots")
    ap.add_argument("--run-timeout", type=float, default=3600, help="seconds before a run is hung")
    ap.add_argument("--unit", default="jigworks", help="the daemon's systemd unit")
    ap.add_argument("--resume", type=Path, help="a soak-<date>.json to carry on with")
    ap.add_argument("--dry-run", action="store_true", help="check the bench; submit nothing")
    args = ap.parse_args(argv)

    from jigworks.sched.client import DaemonClient

    token = args.token_file.expanduser().read_text().strip() if args.token_file else None
    client = DaemonClient(None, url=args.url, token=token)

    if args.resume:
        path = args.resume.expanduser()
        state = json.loads(path.read_text())
        state.pop("summary", None)
        state["resumed"] = [*state.get("resumed", []), now_iso()]
        state.pop("stopped_early", None)
        for r in state["runs"]:
            if r["state"] in ("hung", "unfinished"):
                r["state"] = "queued"  # follow it again; it may have finished meanwhile
    else:
        repos = {**DEFAULT_REPOS, **parse_pairs(args.repo, "--repo")}
        quotas = {k: int(v) for k, v in parse_pairs(args.quota, "--quota").items()}
        quotas = quotas or dict(DEFAULT_QUOTAS)
        unknown = sorted(set(quotas) - set(repos))
        if unknown:
            raise SystemExit(f"no repo for {unknown}: add --repo NAME=URL")
        state = {
            "version": 1,
            "started_at": now_iso(),
            "finished_at": None,
            "url": args.url,
            "ref": args.ref,
            "priority": args.priority,
            "batch": args.batch,
            "quotas": quotas,
            "repos": {k: repos[k] for k in quotas},
            "runs": [],
        }
        path = report_paths(args.out.expanduser(), datetime.now(UTC).strftime("%Y-%m-%d"))

    try:
        status = client.get("/status")
    except Exception as e:
        print(f"can't read {args.url}/status: {e}", file=sys.stderr)
        return 2
    problem = idle_problem(status, (r["run_id"] for r in state["runs"]))
    if problem:
        print(f"{problem}: the soak starts on an idle bench only", file=sys.stderr)
        return 2

    if args.dry_run:
        first = sample_tree(args.unit, subprocess.run)
        print(f"idle: yes; the report would be {path}")
        for name, n in state["quotas"].items():
            argv_ = enqueue_argv(args.admin, state["repos"][name], state["ref"], state["priority"])
            print(f"{name}: {n} runs, {args.batch} waiting at a time: {shlex.join(argv_)}")
        print(f"process tree now: {json.dumps(first)}")
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    soak = Soak(
        state=state,
        client=client,
        admin=args.admin,
        out=path,
        run=subprocess.run,
        unit=args.unit,
        sample_every=args.sample_every,
        poll_every=args.poll_every,
        share_every=args.share_every,
        run_timeout=args.run_timeout,
    )
    signal.signal(signal.SIGINT, soak.interrupt)
    print(f"soak: {path} (Ctrl-C stops submitting; again, stops following)", file=sys.stderr)
    try:
        soak.loop()
    finally:  # Ctrl-C meanwhile only sets the flags: the report is always written
        finish_soak(state, client, subprocess.run, args.admin)
        summary = write_report(state, path)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        print(path.with_suffix(".md").read_text())
    judged = [summary["criteria"][k]["verdict"] for k in ("1", "3", "6", "7")]
    return 0 if all(v == "pass" for v in judged) else 1


if __name__ == "__main__":
    sys.exit(main())
