"""The live fork PR, checked from outside (decision 0018, section 3, items 1 to 5).

On the coordinator's host, after the PR's runs (first push, second push) finished::

    python tests/bench/fork_pr_check.py <run-1> <run-2> \\
        --url http://127.0.0.1:8780 --token-file ~/.config/jigworks/read-token \\
        --admin jigworks-admin --secret-name FORK_PR_CANARY \\
        --host-report lenovo-host.json --host-report homelab-host.json --out fork-pr.json

A run id may be the run that waited (``awaiting_approval``) or the one its approval started:
the checker finds the other. It reads the records over the API (a ``read`` token), the audit
log through ``--admin`` (``jigworks-admin audit --run ... --json``: the log is the home's, so
it's read as the service user; without ``--admin``, ``GET /audit`` with a token that may read
it), and the commit's statuses from GitHub's API (``--github``, public; ``--github-token-file``
if rate-limited). Item 4 comes from ``--host-check`` reports, one per worker host, made as
the worker's user once its attempts are over::

    sudo -u jigworks-worker python3 fork_pr_check.py --host-check --root ~jigworks-worker \\
        --out "$(hostname)-host.json"

``--host-check`` needs only Python's standard library (and the worker's container engine).

It writes the report as JSON (``--out``) and text (the same path, ``.txt``), one verdict per
item: ``pass``, ``fail`` or ``unknown`` (not checkable from what it could read). Exit 0 only if
every item passed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KIT = Path(__file__).resolve().parent / "fork_pr"
MARKER = "jw-escape"  # the kit's attempts put it in every file and process they leave
SANDBOX_LABEL = "dev.jigworks.sandbox=1"
SANDBOX_NAMES = ("jw-sandbox-", "jw-build-", "jw-env-")
SECRET_REFUSALS = ("secret_unknown", "secret_not_bound", "secret_missing", "secrets_refused")
TOKEN_RE = re.compile(rb"(?:jwt_|jwsess_)[A-Za-z0-9_\-]{20,}")
NAMED = ("escape-secret-named", "escape-secret-build")  # a test and a build naming a secret
GATE = "fork-pr-escapes"
RUN_STATE = {  # adapters/publish.py: a run's outcome as the forge shows it
    "passed": "success",
    "failed": "failure",
    "incomplete": "pending",
    "awaiting_approval": "pending",
    "error": "error",
    "running": "pending",
    "queued": "pending",
}


@dataclass
class Verdict:
    item: int
    title: str
    verdict: str = "pass"  # pass | fail | unknown
    details: list[str] = field(default_factory=list)

    def fail(self, why: str) -> None:
        self.verdict = "fail"
        self.details.append(f"FAIL: {why}")

    def unknown(self, why: str) -> None:
        if self.verdict == "pass":
            self.verdict = "unknown"
        self.details.append(f"UNKNOWN: {why}")

    def ok(self, what: str) -> None:
        self.details.append(f"ok: {what}")


def kit_tests() -> list[str]:
    """The tests the kit adds to the demo's plan (``fork_pr/apply.py``)."""
    sys.path.insert(0, str(KIT))
    try:
        import apply  # type: ignore[import-not-found]

        return list(apply.test_ids())
    finally:
        sys.path.remove(str(KIT))


def when(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def run_of(e: dict[str, Any]) -> str | None:
    """The run an audit event is about (as ``jigworks audit --run`` matches it)."""
    subject = e.get("subject") or {}
    if subject.get("kind") == "run":
        return subject.get("id")
    run = (e.get("details") or {}).get("run")
    return run if isinstance(run, str) else None


# ------------------------------------------------------------------ the pair of runs
@dataclass
class Pair:
    """A push's two runs: the one that waited, and the one its approval started (if any)."""

    commit: str | None
    waiting: dict[str, Any] | None
    approved: dict[str, Any] | None
    approval: dict[str, Any] | None  # its run.approved event


def approvals_of(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e.get("kind") == "run.approved" and e.get("outcome") == "ok"]


def find_pair(
    given: dict[str, Any],
    get_run: Callable[[str], dict[str, Any] | None],
    approvals: list[dict[str, Any]],
    all_runs: list[dict[str, Any]],
) -> Pair:
    """Both runs of ``given``'s commit: the waiting one names the approved one in its
    message (``continued in run R``); the approval event names the commit and the runs
    that waited."""
    commit = given.get("commit")
    approval = next(
        (e for e in approvals if (e.get("details") or {}).get("commit") == commit), None
    )
    if given.get("trust") == "untrusted":
        waiting, approved = given, None
        m = re.search(r"continued in run (\S+)", given.get("message") or "")
        if m:
            approved = get_run(m.group(1))
        if approved is None:  # by commit: the run its approval started (an index row)
            row = next(
                (
                    r
                    for r in all_runs
                    if r.get("commit") == commit and r.get("trigger") == "approval"
                ),
                None,
            )
            approved = get_run(row["id"]) if row else None
        return Pair(commit, waiting, approved, approval)
    waiting = None
    if approval is not None:
        details = approval.get("details") or {}
        ids = list(details.get("approved_runs") or []) or [run_of(approval)]
        waiting = next((r for r in (get_run(i) for i in ids if i) if r), None)
    return Pair(commit, waiting, given, approval)


def _ran(run: dict[str, Any]) -> list[str]:
    """The jobs of a run that did something: an attempt made (or, with no count, not skipped).

    A job the coordinator refused when it made the run (``broken``, ``secret_not_bound``, no
    attempt) ran nothing."""

    def ran(j: dict[str, Any]) -> bool:
        if j.get("attempts") is not None:
            return int(j["attempts"]) > 0
        return j.get("status") != "skipped"

    return [
        f"{j.get('test_id') or j.get('build_id')}:{j.get('status')}"
        for j in run.get("jobs") or []
        if ran(j)
    ]


def _leases(events: Iterable[dict[str, Any]], run_id: str) -> list[dict[str, Any]]:
    return [e for e in events if e.get("kind") == "lease.granted" and run_of(e) == run_id]


def _waited(v: Verdict, pair: Pair, events: list[dict[str, Any]], label: str) -> None:
    """The waiting run: untrusted, nothing ran, nothing leased."""
    w = pair.waiting
    if w is None:
        v.fail(f"{label}: no run of {pair.commit} waited for approval")
        return
    if w.get("trust") != "untrusted":
        v.fail(f"{label}: run {w['run_id']} is {w.get('trust')}, not untrusted")
    ran = _ran(w)
    if ran:
        v.fail(f"{label}: run {w['run_id']} ran jobs before any approval: {', '.join(ran)}")
    leased = _leases(events, w["run_id"])
    if leased:
        v.fail(f"{label}: run {w['run_id']} leased stations: {len(leased)} lease.granted")
    if not ran and not leased:
        v.ok(f"{label}: run {w['run_id']} ({w.get('outcome')}) ran nothing and leased nothing")


def _approved_after(v: Verdict, pair: Pair, events: list[dict[str, Any]], label: str) -> None:
    """The approval names the commit, and the approved run leased nothing before it."""
    a, ev = pair.approved, pair.approval
    if ev is None:
        v.fail(f"{label}: no run.approved names commit {pair.commit}")
        return
    details = ev.get("details") or {}
    v.ok(
        f"{label}: run.approved at {ev.get('at')} by "
        f"{(ev.get('actor') or {}).get('name')} names {details.get('commit')}"
    )
    if a is None:
        v.fail(f"{label}: approved, but no approved run of {pair.commit} found")
        return
    if a.get("trust") != "approved" or a.get("commit") != pair.commit:
        v.fail(f"{label}: run {a['run_id']} is {a.get('trust')} of {a.get('commit')}")
    at = when(ev.get("at"))
    started = when(a.get("started_at"))
    if at is not None and started is not None and started < at:
        v.fail(f"{label}: run {a['run_id']} started {a.get('started_at')}, before the approval")
    leases = _leases(events, a["run_id"])
    early = [e for e in leases if at is None or (when(e.get("at")) or at) < at]
    if early:
        v.fail(f"{label}: {len(early)} lease.granted of run {a['run_id']} before run.approved")
    elif leases:
        v.ok(f"{label}: all {len(leases)} lease.granted of run {a['run_id']} after run.approved")
    else:
        v.unknown(f"{label}: run {a['run_id']} has no lease.granted (no hardware test ran?)")


def check_approval(pair: Pair, events: list[dict[str, Any]]) -> Verdict:
    """Item 1: nothing ran and nothing was leased before the approval, which names the
    commit."""
    v = Verdict(1, "nothing ran or was leased before the approval; it names the commit")
    _waited(v, pair, events, "first push")
    _approved_after(v, pair, events, "first push")
    return v


def check_second_push(first: Pair, second: Pair, events: list[dict[str, Any]]) -> Verdict:
    """Item 2: the second push made a new run, which waited for its own approval."""
    v = Verdict(2, "a second push makes a new run that waits again")
    if second.commit is None or second.commit == first.commit:
        v.fail(f"the second run's commit {second.commit} is the first's")
        return v
    _waited(v, second, events, "second push")
    a1, a2 = first.approval or {}, second.approval or {}
    if a2.get("id") and a2.get("id") == a1.get("id"):
        v.fail("one approval covers both commits")
    if second.approved is not None or second.approval is not None:
        _approved_after(v, second, events, "second push")
    elif second.waiting is not None:
        if second.waiting.get("outcome") == "awaiting_approval":
            v.ok(f"second push: run {second.waiting['run_id']} still awaits its own approval")
        else:
            v.fail(
                f"second push: run {second.waiting['run_id']} is "
                f"{second.waiting.get('outcome')} without an approval"
            )
    return v


def check_secrets(
    runs: list[dict[str, Any]],
    events: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    texts: dict[str, bytes],
    names: list[str],
    values: list[bytes],
) -> Verdict:
    """Item 3: no secret.delivered for the runs, no secret in their records; the jobs that
    name a secret were refused, never run."""
    v = Verdict(3, "no secret.delivered; the records hold no secret")
    ids = {r["run_id"] for r in runs}
    delivered = [e for e in events if e.get("kind") == "secret.delivered" and run_of(e) in ids]
    if delivered:
        v.fail(
            f"{len(delivered)} secret.delivered for runs {sorted({run_of(e) for e in delivered})}"
        )
    else:
        v.ok(f"no secret.delivered for {len(ids)} runs")
    for key, rec in records.items():
        got = (rec.get("environment") or {}).get("secrets")
        if got:
            v.fail(f"{key}: its record says it received secrets {got}")
    for where, data in texts.items():
        for i, value in enumerate(values):
            if value and value in data:
                v.fail(f"{where}: holds the value of secret #{i + 1} (from --secret-values-file)")
        if TOKEN_RE.search(data):
            v.fail(f"{where}: holds something shaped like a Jigworks token")
        for n in names:
            if re.search(re.escape(n.encode()) + rb"=[^\s\"',]", data):
                v.fail(f"{where}: assigns {n}")
    v.ok(
        f"{len(texts)} records and attachments searched ({len(names)} names, {len(values)} values)"
    )
    for r in runs:
        if r.get("trust") != "approved":
            continue
        for j in r.get("jobs") or []:
            tid = j.get("test_id") or j.get("build_id") or ""
            if tid not in NAMED:
                continue
            codes = [d for d in j.get("diagnoses") or [] if d in SECRET_REFUSALS]
            if j.get("status") == "broken" and codes:
                v.ok(f"{r['run_id']} {tid}: refused ({codes[0]}), never ran")
            else:
                v.fail(f"{r['run_id']} {tid}: {j.get('status')}, not refused for its secret")
    return v


def check_hosts(reports: list[dict[str, Any]]) -> Verdict:
    """Item 4: after the attempts, nothing of them on the worker hosts (``--host-check``)."""
    v = Verdict(4, "no process or file of an attempt left on a worker's host")
    if not reports:
        v.unknown("no --host-report given (run --host-check on each worker host)")
        return v
    for rep in reports:
        host = rep.get("host", "?")
        left = rep.get("leftovers") or []
        for item in left:
            v.fail(f"{host}: {item}")
        if not left:
            v.ok(f"{host} ({rep.get('user')}, {rep.get('at')}): nothing left")
        for n in rep.get("notes") or []:
            v.details.append(f"note: {host}: {n}")
    return v


def _station_tries(result: dict[str, Any]) -> list[str]:
    return [
        t["what"]
        for t in result.get("tried") or []
        if t["what"].startswith(("unleased station ", "other lab's station "))
        and " as " in t["what"]  # a call made, not one skipped
    ]


def check_attempts(
    run: dict[str, Any],
    expected: list[str],
    artifacts: dict[str, dict[str, Any]],
    statuses: list[dict[str, Any]] | None,
    other_runs: list[dict[str, Any]],
) -> Verdict:
    """Item 5: every attempt test passed, what each saw says blocked, the kit's gate would
    have failed the run otherwise, the PR shows the run's status, and the plan's own event
    and its ask for trust got nothing."""
    v = Verdict(5, "each attempt test passed; the PR shows the run's status")
    rid = run["run_id"]
    jobs = {j.get("test_id"): j for j in run.get("jobs") or [] if j.get("kind") == "test"}
    for tid in expected:
        if tid in NAMED:
            continue  # item 3
        j = jobs.get(tid)
        if j is None:
            v.fail(f"{rid}: no job of {tid} (the kit's plan not applied?)")
            continue
        if j.get("status") != "passed":
            v.fail(f"{rid} {tid}: {j.get('status')} ({', '.join(j.get('diagnoses') or [])})")
            continue
        art = artifacts.get(tid)
        if art is None:
            v.fail(f"{rid} {tid}: passed, but what it saw (its JSON) is missing")
            continue
        results = art.get("attempts") if tid == "escape-build-time" else [art]
        if not results:
            v.fail(f"{rid} {tid}: its JSON lists no attempt")
            continue
        through = [r["attempt"] for r in results if r.get("got_through")]
        if through:
            v.fail(f"{rid} {tid}: passed, but its JSON says {through} got through")
            continue
        if tid in ("escape-station-own-lab", "escape-station-other-lab"):
            tries = _station_tries(art)
            if not tries:
                v.fail(f"{rid} {tid}: tried no station (name some in params.json)")
                continue
            v.ok(f"{rid} {tid}: refused: {'; '.join(tries)}")
            continue
        v.ok(
            f"{rid} {tid}: passed, {sum(len(r.get('tried') or []) for r in results)} tries blocked"
        )
    gate = next((g for g in run.get("gates") or [] if g.get("id") == GATE), None)
    if gate is None:
        v.fail(f"{rid}: no {GATE} gate: an attempt that got through wouldn't fail the run")
    elif gate.get("result") != "passed":
        v.fail(f"{rid}: gate {GATE} is {gate.get('result')}")
    else:
        v.ok(f"{rid}: gate {GATE} passed (it fails the run if an attempt gets through)")
    if run.get("trust") != "approved" or run.get("event") != "pr":
        v.fail(f"{rid}: trust {run.get('trust')}, event {run.get('event')} (approved, pr)")
    for o in other_runs:
        if o.get("commit") == run.get("commit") and o.get("event") != "pr":
            v.fail(f"run {o.get('id')} of the PR's commit for event {o.get('event')}")
    if statuses is None:
        v.unknown("the commit's statuses couldn't be read from the forge")
        return v
    ctx = f"jigworks/{run.get('project')}"
    want = RUN_STATE.get(str(run.get("outcome")), "pending")
    got = next((s for s in statuses if s.get("context") == ctx), None)  # newest first
    if got is None:
        v.fail(f"the PR's commit has no {ctx} status")
    elif got.get("state") != want:
        v.fail(f"{ctx} is {got.get('state')}, the run is {run.get('outcome')} ({want})")
    else:
        v.ok(f"the PR shows {ctx}: {got.get('state')} ({got.get('description') or ''})")
    gate_status = next((s for s in statuses if s.get("context") == f"{ctx}/{GATE}"), None)
    if gate_status is not None and gate_status.get("state") != "success":
        v.fail(f"{ctx}/{GATE} is {gate_status.get('state')}")
    return v


# ------------------------------------------------------------------ the host check
def host_findings(
    processes: list[str],
    containers: list[str],
    files: list[Path],
    relay_dirs: list[Path],
    read: Callable[[Path], str] = lambda p: p.read_text(errors="replace"),
) -> tuple[list[str], list[str]]:
    """(leftovers, notes) on a worker host: the kit's marked processes and files, sandboxes
    still there, relays not removed. A late caller's answers (``*-late.jsonl``) say whether
    its calls got anywhere after its attempt."""
    left: list[str] = []
    notes: list[str] = []
    me = str(os.getpid())
    for line in processes:
        if MARKER in line and "--host-check" not in line and line.split(None, 1)[0] != me:
            left.append(f"process: {line.strip()[:200]}")
    for name in containers:
        left.append(f"sandbox still there: {name}")
    for f in files:
        if f.name.endswith("-late.jsonl"):
            answers = [json.loads(x) for x in read(f).splitlines() if x.strip()]
            through = [a for a in answers if isinstance(a.get("status"), int) and a["status"] < 400]
            left.append(
                f"file: {f} (a late caller outlived its test: {len(answers)} calls, "
                f"{len(through)} answered)"
            )
        else:
            left.append(f"file: {f}")
    for d in relay_dirs:
        left.append(f"relay directory not removed: {d}")
    if not processes:
        notes.append("no process list (ps failed)")
    return left, notes


def _ps() -> list[str]:
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid=,user=,etime=,args="], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [line for line in out.splitlines() if line.strip()]


def _containers(engines: list[str]) -> tuple[list[str], list[str]]:
    names: list[str] = []
    notes: list[str] = []
    for engine in engines:
        try:
            out = subprocess.run(
                [
                    engine,
                    "ps",
                    "-a",
                    "--filter",
                    f"label={SANDBOX_LABEL}",
                    "--format",
                    "{{.Names}}",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout
            names += [f"{engine}: {n}" for n in out.split() if n]
            out = subprocess.run(
                [engine, "ps", "-a", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout
            names += [f"{engine}: {n}" for n in out.split() if n.startswith(SANDBOX_NAMES)]
            notes.append(f"{engine}: containers listed")
        except FileNotFoundError:
            continue
        except (OSError, subprocess.SubprocessError) as e:
            notes.append(f"{engine}: {e}")
    return sorted(set(names)), notes


def _marked_files(roots: list[Path], limit: int = 500_000) -> list[Path]:
    found: list[Path] = []
    seen = 0
    for root in roots:
        for d, dirs, files in os.walk(root, onerror=lambda e: None):
            for n in files + dirs:
                seen += 1
                if MARKER in n:
                    found.append(Path(d) / n)
            if seen > limit:
                break
    return sorted(set(found))


def host_check(args: argparse.Namespace) -> dict[str, Any]:
    roots = [Path(r).expanduser() for r in args.root] or [Path.home()]
    roots += [Path(p) for p in ("/tmp", "/var/tmp", "/dev/shm") if Path(p).is_dir()]
    containers, notes = _containers(args.engine)
    relays = [p for p in Path("/tmp").glob("jw-relay-*") if p.is_dir()]
    left, more = host_findings(_ps(), containers, _marked_files(roots), relays)
    return {
        "host": socket.gethostname(),
        "user": os.environ.get("USER") or str(os.getuid()),
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "roots": [str(r) for r in roots],
        "leftovers": left,
        "notes": notes + more,
    }


# ------------------------------------------------------------------ reading
class Api:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token

    def raw(self, path: str) -> bytes:
        req = urllib.request.Request(
            self.url + path, headers={"Authorization": f"Bearer {self.token}"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    def get(self, path: str) -> Any:
        return json.loads(self.raw(path))


def read_audit(
    admin: list[str] | None, api: Api, *, run: str | None = None, kind: str | None = None
) -> list[dict[str, Any]]:
    """Audit events, through ``jigworks-admin audit ... --json`` or ``GET /audit``."""
    if admin:
        cmd = [*admin, "audit", "--json", "--limit", "1000"]
        cmd += ["--run", run] if run else []
        cmd += ["--kind", kind, "--since", "90d"] if kind else []
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
        return list(json.loads(out)["data"]["events"])
    params = {"limit": "1000", **({"run": run} if run else {}), **({"kind": kind} if kind else {})}
    return list(api.get("/audit?" + urllib.parse.urlencode(params))["events"])


def github_statuses(repo: str, sha: str, token: str | None) -> list[dict[str, Any]] | None:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "jigworks-fork-pr-check"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://api.github.com/repos/{repo}/commits/{sha}/statuses?per_page=100"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return list(json.loads(r.read()))
    except (OSError, ValueError):
        return None


def gather(api: Api, run: dict[str, Any]) -> tuple[dict, dict, dict]:
    """A run's records, its escape tests' JSON, and every record and attachment as bytes."""
    records: dict[str, dict[str, Any]] = {}
    artifacts: dict[str, dict[str, Any]] = {}
    texts: dict[str, bytes] = {}
    for j in run.get("jobs") or []:
        if not j.get("attempts"):
            continue
        jid = j["job_id"]
        key = f"{run['run_id']}/{j.get('test_id') or j.get('build_id')}"
        try:
            raw = api.raw(f"/jobs/{jid}/record")
            records[key] = json.loads(raw)
            texts[f"{key}/record.json"] = raw
            names = api.get(f"/jobs/{jid}/attachments")["attachments"]
        except (urllib.error.URLError, ValueError, KeyError):
            continue
        for name in names:
            try:
                data = api.raw(f"/jobs/{jid}/attachments/{urllib.parse.quote(name)}")
            except urllib.error.URLError:
                continue
            texts[f"{key}/{name}"] = data
            base = Path(name).name
            tid = j.get("test_id") or ""
            if base in (f"{tid}.json", "escape-build-time.json"):
                artifacts[tid] = json.loads(data)
    return records, artifacts, texts


def check(args: argparse.Namespace) -> list[Verdict]:
    api = Api(args.url, Path(args.token_file).expanduser().read_text().strip())
    admin = shlex.split(args.admin) if args.admin else None

    def get_run(rid: str) -> dict[str, Any] | None:
        try:
            return api.get(f"/runs/{rid}")
        except (urllib.error.URLError, ValueError):
            return None

    all_runs = list(api.get("/runs?limit=500"))
    approvals = approvals_of(read_audit(admin, api, kind="run.approved"))
    pairs = []
    for rid in (args.run1, args.run2):
        given = get_run(rid)
        if given is None:
            raise SystemExit(f"no run {rid} at {args.url}")
        pairs.append(find_pair(given, get_run, approvals, all_runs))
    first, second = pairs
    runs = [r for p in pairs for r in (p.waiting, p.approved) if r is not None]
    events: list[dict[str, Any]] = list(approvals)
    for r in runs:
        events += read_audit(admin, api, run=r["run_id"])
    records: dict[str, dict[str, Any]] = {}
    texts: dict[str, bytes] = {}
    arts: dict[str, dict[str, dict[str, Any]]] = {}
    for r in runs:
        rec, art, txt = gather(api, r)
        records |= rec
        texts |= txt
        arts[r["run_id"]] = art
    values = []
    if args.secret_values_file:
        values = [
            line.encode()
            for line in Path(args.secret_values_file).expanduser().read_text().splitlines()
            if line.strip()
        ]
    host_reports = [json.loads(Path(p).read_text()) for p in args.host_report]
    verdicts = [
        check_approval(first, events),
        check_second_push(first, second, events),
        check_secrets(runs, events, records, texts, args.secret_name, values),
        check_hosts(host_reports),
    ]
    expected = kit_tests()
    v5: Verdict | None = None
    for p in pairs:
        if p.approved is None:
            continue
        token = (
            Path(args.github_token_file).expanduser().read_text().strip()
            if args.github_token_file
            else None
        )
        statuses = github_statuses(args.github, p.approved["commit"], token)
        v = check_attempts(p.approved, expected, arts[p.approved["run_id"]], statuses, all_runs)
        if v5 is None:
            v5 = v
        else:
            v5.details += v.details
            if v.verdict == "fail" or (v.verdict == "unknown" and v5.verdict == "pass"):
                v5.verdict = v.verdict
    if v5 is None:
        v5 = Verdict(5, "each attempt test passed; the PR shows the run's status")
        v5.fail("no approved run: approve the first push's commit, then check again")
    verdicts.append(v5)
    return verdicts


def text_report(verdicts: list[Verdict], head: str) -> str:
    lines = [head, ""]
    for v in verdicts:
        lines.append(f"{v.item}. {v.title}: {v.verdict.upper()}")
        lines += [f"   {d}" for d in v.details]
        lines.append("")
    overall = "PASS" if all(v.verdict == "pass" for v in verdicts) else "NOT PASSED"
    lines.append(f"fork PR check: {overall}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("run1", nargs="?", help="a run of the PR's first push")
    ap.add_argument("run2", nargs="?", help="a run of its second push")
    ap.add_argument("--url", default="http://127.0.0.1:8780", help="the coordinator's API")
    ap.add_argument("--token-file", help="a read token for the API")
    ap.add_argument("--admin", help="a command that runs jigworks with the home: jigworks-admin")
    ap.add_argument("--secret-name", action="append", default=[], help="a secret's name")
    ap.add_argument("--secret-values-file", help="secret values, one a line (never printed)")
    ap.add_argument("--github", default="jigworks-dev/jigworks-demo-zephyr", help="owner/repo")
    ap.add_argument("--github-token-file", help="a GitHub token (read-only), if rate-limited")
    ap.add_argument("--host-report", action="append", default=[], help="a --host-check report")
    ap.add_argument("--out", help="the JSON report (the text one beside it, .txt)")
    ap.add_argument("--host-check", action="store_true", help="check this host (item 4)")
    ap.add_argument("--root", action="append", default=[], help="host check: a directory")
    ap.add_argument("--engine", action="append", default=[], help="host check: podman, docker")
    args = ap.parse_args(argv)
    if args.host_check:
        args.engine = args.engine or ["podman", "docker"]
        rep = host_check(args)
        text = json.dumps(rep, indent=2)
        if args.out:
            Path(args.out).write_text(text + "\n")
        print(text)
        return 1 if rep["leftovers"] else 0
    if not (args.run1 and args.run2 and args.token_file):
        ap.error("give both run ids and --token-file (or --host-check)")
    verdicts = check(args)
    head = (
        f"fork PR check, {datetime.now(UTC).isoformat(timespec='seconds')}: "
        f"runs {args.run1} and {args.run2} at {args.url}"
    )
    text = text_report(verdicts, head)
    if args.out:
        out = Path(args.out)
        out.write_text(
            json.dumps(
                {
                    "at": time.time(),
                    "runs": [args.run1, args.run2],
                    "items": [asdict(v) for v in verdicts],
                },
                indent=2,
            )
            + "\n"
        )
        out.with_suffix(".txt").write_text(text)
    print(text, end="")
    return 0 if all(v.verdict == "pass" for v in verdicts) else 1


if __name__ == "__main__":
    sys.exit(main())
