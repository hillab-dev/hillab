"""``hillab audit reconcile``: the audit log against the results tree (decision 0018,
section 4).

It reads files only (the month files in ``<home>/audit/`` and ``<home>/results/``), so it needs
no daemon and no index, and it works on a restored backup's tree. Four rules, each matched on
stable ids (run, job and attempt, station, commit):

1. ``lease``: every attempt that held a station has a ``lease.granted`` and a
   ``lease.released`` for it; every job's ``lease.granted`` has its attempt and its release.
2. ``approval`` and ``override``: every approved run has a ``run.approved`` for its commit
   before its first lease; every override in a run's record has its ``run.overridden``, and
   every ``run.overridden`` its override.
3. ``station``: every quarantine, drain, return and requalify in a station's history has its
   ``station.*`` event.
4. ``secret``: every secret an attempt's record says it received has its
   ``secret.delivered``, and every ``secret.delivered`` its attempt.

Only what falls in the window is checked: from the log's first event (older months may have
been pruned) or ``--since``, whichever is later. Records from before then aren't missing
anything the log can show. Some gaps are explained, not mismatches: a run still running, a run
lost by a restore or rebuild, a daemon that restarted while it held a lease, and a run made in
this process before ``hillab run`` audited (no event at all names it). They're listed as notes.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hillab.service.audit.chain import files, lines
from hillab.util.timefmt import iso

# how far apart an event and the record it explains may be, in seconds (the event is written
# just before or after the record; a requalify's three canaries come before both)
TOLERANCE_S = 120.0

RULES = ("lease", "approval", "override", "station", "secret")
UNFINISHED = ("queued", "running")


@dataclass
class Finding:
    """A mismatch (or, as a note, a gap that's explained)."""

    rule: str
    message: str
    run: str | None = None
    job: str | None = None
    attempt: int | None = None
    station: str | None = None
    event: str | None = None  # the audit event's id

    def as_json(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class Report:
    since: str | None = None  # --since
    log_start: str | None = None  # the log's first event
    pruned: bool = False  # older months were deleted (audit.keep_days)
    window: str | None = None  # checked from here on
    events: int = 0
    checked: dict[str, int] = field(default_factory=lambda: dict.fromkeys(RULES, 0))
    mismatches: list[Finding] = field(default_factory=list)
    notes: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.mismatches

    def as_json(self) -> dict[str, Any]:
        return {
            "since": self.since,
            "log_start": self.log_start,
            "pruned": self.pruned,
            "window": self.window,
            "events": self.events,
            "checked": self.checked,
            "mismatches": [m.as_json() for m in self.mismatches],
            "notes": [n.as_json() for n in self.notes],
        }


def _t(value: Any) -> float | None:
    """An ISO time as epoch seconds (no zone: UTC); None if it isn't one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass
class Event:
    raw: dict[str, Any]
    t: float

    @property
    def kind(self) -> str:
        return str(self.raw.get("kind"))

    @property
    def id(self) -> str | None:
        v = self.raw.get("id")
        return v if isinstance(v, str) else None

    @property
    def at(self) -> str:
        return str(self.raw.get("at"))

    @property
    def ok(self) -> bool:
        return self.raw.get("outcome", "ok") == "ok"

    @property
    def details(self) -> dict[str, Any]:
        d = self.raw.get("details")
        return d if isinstance(d, dict) else {}

    @property
    def subject_id(self) -> str | None:
        s = self.raw.get("subject")
        v = s.get("id") if isinstance(s, dict) else None
        return v if isinstance(v, str) else None

    @property
    def run(self) -> str | None:
        s = self.raw.get("subject")
        if isinstance(s, dict) and s.get("kind") == "run" and isinstance(s.get("id"), str):
            return s["id"]
        v = self.details.get("run")
        return v if isinstance(v, str) else None


@dataclass
class Attempt:
    run: str
    job: str
    attempt: int
    stations: list[str]  # the stations it held: station_id, and a topology's others
    started: float | None
    secrets: list[str] | None

    @property
    def name(self) -> str:
        return f"{self.run}/{self.job}#{self.attempt}"


def read_log(directory: Path) -> tuple[list[Event], bool]:
    """Every event in the month files, oldest first, and whether older months were pruned."""
    out: list[Event] = []
    pruned = False
    for i, path in enumerate(files(directory)):
        for n, (_, raw) in enumerate(lines(path)):
            try:
                rec = json.loads(raw)
            except ValueError:
                continue  # `audit verify` reports it
            if not isinstance(rec, dict):
                continue
            if i == 0 and n == 0 and rec.get("prev") is not None:
                pruned = True  # the very first line chains to a month that's gone
            t = _t(rec.get("at"))
            if t is None:
                continue
            if rec.get("kind") == "audit.pruned":
                pruned = True
            out.append(Event(rec, t))
    return out, pruned


def read_tree(results: Path) -> tuple[dict[str, dict[str, Any]], list[Attempt]]:
    """The runs' ``run.json`` (by id) and their attempts' records."""
    runs: dict[str, dict[str, Any]] = {}
    attempts: list[Attempt] = []
    root = results / "runs"
    if not root.is_dir():
        return runs, attempts
    for rdir in sorted(root.iterdir()):
        run = _load(rdir / "run.json")
        if run is None:
            continue
        run_id = str(run.get("run_id") or rdir.name)
        runs[run_id] = run
        for path in sorted(rdir.glob("jobs/*/attempts/*/record.json")):
            rec = _load(path)
            if rec is None:
                continue
            n = _int(rec.get("attempt")) or _int(path.parent.name) or 1
            env = rec.get("environment") if isinstance(rec.get("environment"), dict) else {}
            assert isinstance(env, dict)
            held: list[str] = []
            if isinstance(rec.get("station_id"), str) and rec["station_id"]:
                held.append(rec["station_id"])
            topo = env.get("stations")
            if isinstance(topo, dict):
                held += [s for s in topo.values() if isinstance(s, str) and s not in held]
            secrets = env.get("secrets")
            attempts.append(
                Attempt(
                    run=str(rec.get("run_id") or run_id),
                    job=str(rec.get("job_id") or path.parent.parent.parent.name),
                    attempt=n,
                    stations=held,
                    started=_t(rec.get("started_at")),
                    secrets=sorted(str(s) for s in secrets) if isinstance(secrets, list) else None,
                )
            )
    return runs, attempts


def read_histories(results: Path) -> dict[str, list[dict[str, Any]]]:
    """Each station's ``history.jsonl`` entries (by station id)."""
    out: dict[str, list[dict[str, Any]]] = {}
    root = results / "stations"
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        path = d / "history.jsonl"
        if not path.is_file():
            continue
        entries: list[dict[str, Any]] = []
        for line in path.read_text(errors="replace", encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                entries.append(e)
        out[d.name.replace("__", "/")] = entries
    return out


class _Reconciler:
    def __init__(
        self,
        events: list[Event],
        runs: dict[str, dict[str, Any]],
        attempts: list[Attempt],
        histories: dict[str, list[dict[str, Any]]],
        start: float | None,
        report: Report,
        slack: float = 0.0,
    ):
        self.r = report
        self.runs = runs
        self.histories = histories
        # an empty log: nothing is in the window
        self.start = start if start is not None else float("inf")
        # when the window cuts the log (pruned months, --since), a record this close to its
        # start may have its event just before it
        self.cutoff = self.start + slack
        self.events = [e for e in events if e.t >= self.start]
        self.attempts = attempts
        self.by_attempt = {(a.run, a.job, a.attempt): a for a in attempts}
        self.restarts = sorted(e.t for e in events if e.kind in ("audit.started", "home.restored"))
        named = {e.run for e in events if e.run}
        submitted = {e.run for e in events if e.kind == "run.submitted"}
        # runs made in this process (`hillab run`, `repro` with no daemon) before they were
        # audited: no event at all names them (only those with something to check)
        self.unaudited: set[str] = set()
        held = {a.run for a in attempts if a.stations or a.secrets}
        for rid, run in runs.items():
            t = _t(run.get("started_at"))
            if (
                run.get("trigger") in ("manual", "repro")
                and rid not in submitted
                and rid not in named
                and rid in held
                and t is not None
                and t >= self.cutoff
            ):
                self.unaudited.add(rid)

    def mismatch(self, rule: str, message: str, **kw: Any) -> None:
        self.r.mismatches.append(Finding(rule, message, **kw))

    def note(self, rule: str, message: str, **kw: Any) -> None:
        self.r.notes.append(Finding(rule, message, **kw))

    def explain(self, run_id: str | None, after: float) -> str | None:
        """Why an event after ``after`` about ``run_id`` may have no record or no end."""
        run = self.runs.get(run_id or "")
        if run is not None and run.get("outcome") in UNFINISHED:
            return f"its run is still {run.get('outcome')}"
        if run is not None and str(run.get("message") or "").startswith("lost:"):
            return "its run was lost by a restore or a rebuild"
        # a restart while its run was going (a run finished before it ended its leases)
        end = _t(run.get("finished_at")) if run is not None else None
        if any(after <= t and (end is None or t <= end) for t in self.restarts):
            return "the daemon restarted (or the home was restored) while its run went on"
        return None

    def checked(self, a: Attempt) -> bool:
        return a.started is not None and a.started >= self.cutoff and a.run not in self.unaudited

    # ------------------------------------------------------------------ 1. leases
    def leases(self) -> None:
        granted = [
            e for e in self.events if e.kind == "lease.granted" and e.ok and e.details.get("run")
        ]
        released_ids = {e.subject_id for e in self.events if e.kind == "lease.released"}
        granted_ids = {e.subject_id for e in granted}
        by_key: dict[tuple[str, str, int | None], list[Event]] = defaultdict(list)
        for e in granted:
            key = (str(e.details.get("run")), str(e.details.get("job")))
            by_key[(*key, _int(e.details.get("attempt")))].append(e)
        for a in self.attempts:
            if not a.stations or not self.checked(a):
                continue
            self.r.checked["lease"] += 1
            # events from before 0.16.1 name no attempt: any of its job's will do
            got = by_key.get((a.run, a.job, a.attempt), []) + by_key.get((a.run, a.job, None), [])
            if not got:
                self.mismatch(
                    "lease",
                    f"attempt {a.name} held {', '.join(a.stations)} but has no lease.granted",
                    run=a.run,
                    job=a.job,
                    attempt=a.attempt,
                    station=a.stations[0],
                )
                continue
            named = {s for e in got for s in (e.details.get("stations") or [])}
            if named and not set(a.stations) <= named:
                self.mismatch(
                    "lease",
                    f"attempt {a.name} held {', '.join(a.stations)}; its lease.granted names "
                    f"{', '.join(sorted(named))}",
                    run=a.run,
                    job=a.job,
                    attempt=a.attempt,
                    station=a.stations[0],
                    event=got[0].id,
                )
        for e in granted:
            self.r.checked["lease"] += 1
            run, job = str(e.details.get("run")), str(e.details.get("job"))
            n = _int(e.details.get("attempt"))
            lid = e.subject_id
            where = f"{run}/{job}" + (f"#{n}" if n is not None else "")
            kw: dict[str, Any] = {"run": run, "job": job, "attempt": n, "event": e.id}
            if n is not None:
                has = (run, job, n) in self.by_attempt
            else:
                has = any(a.run == run and a.job == job and a.stations for a in self.attempts)
            why = self.explain(run, e.t)
            if not has:
                text = f"lease {lid} ({e.at}) for {where} has no attempt record"
                if why:
                    self.note("lease", f"{text}: {why}", **kw)
                else:
                    self.mismatch("lease", text, **kw)
            if lid not in released_ids:
                text = f"lease {lid} ({e.at}) for {where} has no lease.released"
                if why:
                    self.note("lease", f"{text}: {why}", **kw)
                else:
                    self.mismatch("lease", text, **kw)
        for e in self.events:
            if e.kind != "lease.released" or e.subject_id in granted_ids:
                continue
            run, job = e.details.get("run"), e.details.get("job")
            n = _int(e.details.get("attempt"))
            a = self.by_attempt.get((str(run), str(job), n)) if n is not None else None
            # a release with no run (an interactive lease, or one a daemon's sweeper revoked)
            # can't be tied to a grant from before the window
            if run and (a is None or self.checked(a)):
                self.mismatch(
                    "lease",
                    f"lease {e.subject_id} ({e.at}) for {run}/{job} was released, never granted",
                    run=str(run),
                    job=str(job) if job else None,
                    attempt=n,
                    event=e.id,
                )

    # ------------------------------------------------------------------ 2. approvals, overrides
    def approvals(self) -> None:
        approved = [e for e in self.events if e.kind == "run.approved" and e.ok]
        first_lease: dict[str, float] = {}
        for e in self.events:
            if e.kind == "lease.granted" and (rid := e.details.get("run")):
                first_lease[rid] = min(first_lease.get(rid, e.t), e.t)
        for rid, run in self.runs.items():
            if run.get("trust") != "approved":
                continue
            approval = run.get("approval") if isinstance(run.get("approval"), dict) else {}
            assert isinstance(approval, dict)
            t = _t(approval.get("at")) or _t(run.get("started_at"))
            if t is None or t < self.cutoff:
                continue
            self.r.checked["approval"] += 1
            commit, repo = run.get("commit"), run.get("repo")
            got = [
                e
                for e in approved
                if commit
                and e.details.get("commit") == commit
                and (not repo or not e.details.get("repo") or e.details.get("repo") == repo)
            ]
            short = str(commit or "?")[:12]
            if not got:
                self.mismatch(
                    "approval",
                    f"run {rid} is approved, but no run.approved names its commit {short}",
                    run=rid,
                )
                continue
            first = min(e.t for e in got)
            lease = first_lease.get(rid)
            if lease is not None and first > lease:
                self.mismatch(
                    "approval",
                    f"run {rid}: its commit {short} was approved ({got[0].at}) after its first "
                    "lease",
                    run=rid,
                    event=got[0].id,
                )

    def overrides(self) -> None:
        events = [e for e in self.events if e.kind == "run.overridden" and e.ok]
        by_run: dict[str, list[Event]] = defaultdict(list)
        for e in events:
            if e.run:
                by_run[e.run].append(e)
        for rid, run in self.runs.items():
            o = run.get("override")
            if not isinstance(o, dict):
                continue
            t = _t(o.get("at"))
            if t is None or t < self.cutoff:
                continue
            self.r.checked["override"] += 1
            if not by_run.get(rid):
                self.mismatch(
                    "override",
                    f"run {rid} was overridden by {o.get('by')} ({o.get('at')}), but has no "
                    "run.overridden",
                    run=rid,
                )
        for e in events:
            self.r.checked["override"] += 1
            run = self.runs.get(e.run or "")
            if run is None:
                self.mismatch(
                    "override",
                    f"run.overridden ({e.at}) names run {e.run}, which isn't in the results",
                    run=e.run,
                    event=e.id,
                )
            elif not isinstance(run.get("override"), dict):
                self.mismatch(
                    "override",
                    f"run.overridden ({e.at}): run {e.run}'s record has no override",
                    run=e.run,
                    event=e.id,
                )

    # ------------------------------------------------------------------ 3. stations
    def stations(self) -> None:
        pool: dict[tuple[str, str], list[Event]] = defaultdict(list)
        for e in self.events:
            if e.kind.startswith("station.") and e.subject_id:
                pool[(e.kind, e.subject_id)].append(e)
        for sid, entries in sorted(self.histories.items()):
            used: set[int] = set()
            for entry in entries:
                t = _t(entry.get("at"))
                if t is None or t < self.cutoff:
                    continue
                kind, to, frm = entry.get("kind"), entry.get("to"), entry.get("from")
                if to == "quarantined" and frm != "quarantined":
                    want, lo = "station.quarantined", -TOLERANCE_S
                elif kind == "drain" and to == "drained":
                    # asked for before, taken when its job ended: as long ago as it needs
                    want, lo = "station.drained", float("-inf")
                elif kind == "undrain":
                    want, lo = "station.returned", -TOLERANCE_S
                elif kind in ("requalify_pass", "requalify_fail"):
                    want, lo = "station.requalified", -TOLERANCE_S
                else:
                    continue
                self.r.checked["station"] += 1
                near = [
                    e
                    for e in pool.get((want, sid), [])
                    if id(e) not in used and lo <= e.t - t <= TOLERANCE_S
                ]
                if near:
                    when: float = t
                    used.add(id(min(near, key=lambda e: abs(e.t - when))))
                    continue
                self.mismatch(
                    "station",
                    f"{sid}: its history's {kind} ({entry.get('at')}, {frm} -> {to}) has no {want}",
                    station=sid,
                )

    # ------------------------------------------------------------------ 4. secrets
    def secrets(self) -> None:
        delivered = [e for e in self.events if e.kind == "secret.delivered" and e.ok]
        by_key: dict[tuple[str, str, int | None], list[Event]] = defaultdict(list)
        for e in delivered:
            key = (str(e.details.get("run")), str(e.subject_id), _int(e.details.get("attempt")))
            by_key[key].append(e)
        for a in self.attempts:
            if not a.secrets or not self.checked(a):
                continue
            self.r.checked["secret"] += 1
            got = by_key.get((a.run, a.job, a.attempt), []) + by_key.get((a.run, a.job, None), [])
            kw: dict[str, Any] = {"run": a.run, "job": a.job, "attempt": a.attempt}
            if not got:
                self.mismatch(
                    "secret",
                    f"attempt {a.name} received {', '.join(a.secrets)} but has no secret.delivered",
                    **kw,
                )
                continue
            names = sorted({str(n) for e in got for n in (e.details.get("names") or [])})
            if names != a.secrets:
                self.mismatch(
                    "secret",
                    f"attempt {a.name} received {', '.join(a.secrets)}; its secret.delivered "
                    f"names {', '.join(names) or 'none'}",
                    event=got[0].id,
                    **kw,
                )
        for e in delivered:
            self.r.checked["secret"] += 1
            run, job = str(e.details.get("run")), str(e.subject_id)
            n = _int(e.details.get("attempt"))
            kw = {"run": run, "job": job, "attempt": n, "event": e.id}
            names = ", ".join(str(x) for x in e.details.get("names") or [])
            where = f"{run}/{job}" + (f"#{n}" if n is not None else "")
            if n is not None:
                a = self.by_attempt.get((run, job, n))
            else:
                a = next((x for x in self.attempts if x.run == run and x.job == job), None)
            if a is None:
                text = f"secret.delivered ({e.at}) of {names} to {where} has no attempt record"
                why = self.explain(run, e.t)
                if why:
                    self.note("secret", f"{text}: {why}", **kw)
                else:
                    self.mismatch("secret", text, **kw)
            elif not a.secrets:
                self.mismatch(
                    "secret",
                    f"secret.delivered ({e.at}) of {names} to {where}: its record names no secrets",
                    **kw,
                )


def reconcile(audit_dir: Path, results: Path, since: str | None = None) -> Report:
    """The audit log in ``audit_dir`` against the results tree at ``results``."""
    events, pruned = read_log(audit_dir)
    runs, attempts = read_tree(results)
    histories = read_histories(results)
    report = Report(since=since, pruned=pruned, events=len(events))
    log_start = events[0].t if events else None
    report.log_start = events[0].at if events else None
    start = log_start
    cut = pruned
    since_t = _t(since)
    if start is not None and since_t is not None and since_t > start:
        start, cut = since_t, True
    if start is not None:
        report.window = iso(datetime.fromtimestamp(start, UTC))
    r = _Reconciler(events, runs, attempts, histories, start, report, TOLERANCE_S if cut else 0.0)
    for rid in sorted(r.unaudited):
        r.note("run", f"run {rid} ran in-process and no event names it: not checked", run=rid)
    r.leases()
    r.approvals()
    r.overrides()
    r.stations()
    r.secrets()
    return report
