"""``hillab history`` and ``hillab timeline``: a test's history across runs and the
stations' use over time (decision 0017, section 4).

Both read this machine's index directly (the operator's view: everything), or a coordinator's
API with ``--url`` (with ``HILLAB_TOKEN`` or the session from ``hillab login``; only what
that caller sees). ``--json`` gives the same document either way.
"""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json

UrlOpt = Annotated[
    str | None,
    typer.Option(
        "--url",
        help="A coordinator's API (HILLAB_TOKEN or `hillab login`). Default: this machine's index.",
    ),
]


def _fail(message: str, code: int = 1) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code)


def _remote(url: str, path: str, params: dict[str, Any]) -> Any:
    from hillab.sched.client import DaemonClient, DaemonError, check_transport, credential_for

    credential = credential_for(url)
    if not credential:
        _fail(f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`", 2)
    try:
        warning = check_transport(url, credential)
        if warning:
            typer.echo(warning, err=True)
        query = urllib.parse.urlencode(
            [(k, x) for k, v in params.items() if v is not None for x in _many(v)]
        )
        return DaemonClient(None, url=url, token=credential).get(
            path + ("?" + query if query else "")
        )
    except DaemonError as e:
        _fail(str(e))
    except OSError as e:
        _fail(f"can't reach {url}: {e}", 2)


def _many(v: Any) -> list[str]:
    if isinstance(v, list | tuple):
        return [str(x) for x in v]
    if isinstance(v, bool):
        return ["true" if v else "false"]
    return [str(v)]


def _local(home: Path | None) -> tuple[Any, Any]:
    index, config, _ = _local_home(home)
    return index, config


def _local_home(home: Path | None) -> tuple[Any, Any, Any]:
    from hillab.home import Home

    h = Home.resolve(home)
    if not h.root.exists() or not h.has_index():
        _fail(f"no index in {h.root}: run something first, or give --url", 2)
    from hillab.cli.common import read_index

    return read_index(h), h.config(), h


def _run_ids(path: Path | None) -> list[str] | None:
    """Run ids from a file: whitespace or comma separated, ``#`` comments (a soak's list)."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        _fail(f"--runs: {e}", 2)
    ids = re.findall(r"[^\s,]+", re.sub(r"#.*", "", text))
    if not ids:
        _fail(f"--runs: no run ids in {path}", 2)
    return ids


# ------------------------------------------------------------------ printing
def _pct(x: float | None) -> str:
    return f"{x:.0%}" if x is not None else "-"


def _ms(ms: float | None) -> str:
    from hillab.report.history import fmt_ms

    return fmt_ms(ms) or "-"


def _table(head: list[str], rows: list[list[str]]) -> None:
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(head)]
    for r in [head, *rows]:
        typer.echo("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


def _label(s: dict[str, Any]) -> str:
    name = f"{s['test']}:{s['variant']}" if s.get("variant") else str(s["test"])
    return name + (f" @ {s['target']}" if s.get("target") else "")


def _figures_line(sm: dict[str, Any]) -> str:
    d = sm.get("duration_ms")
    parts = [
        f"{sm['runs']} runs",
        f"{sm['passed']} passed",
        f"{sm['failed']} failed",
        f"{sm['broken']} broken",
        f"pass rate {_pct(sm['pass_rate'])}",
        f"{sm['first_try']} first try",
        f"{sm['retried']} retried",
        f"{sm['flaky']} flaky" + (f" ({_pct(sm['flaky_rate'])})" if sm.get("flaky") else ""),
    ]
    if sm.get("muted"):
        parts.append(f"{sm['muted']} muted")
    if d:
        parts.append(f"median {_ms(d['median'])} ({_ms(d['min'])}-{_ms(d['max'])})")
    line = ", ".join(parts)
    cases = sm.get("flaky_cases") or []
    if cases:
        shown = ", ".join(f"{c['case']} ({c['flaky']})" for c in cases[:5])
        line += f"\n  flaky cases: {shown}" + (
            f" and {len(cases) - 5} more" if len(cases) > 5 else ""
        )
    return line


def _print_summary(data: dict[str, Any]) -> None:
    runs = data["runs"]
    tally = ", ".join(f"{n} {k}" for k, n in runs["outcomes"].items())
    window = f"since {data['since']}" if data.get("since") else "all time"
    typer.echo(f"runs: {runs['total']}" + (f" ({tally})" if tally else "") + f", {window}")
    if not data["series"]:
        typer.echo("no test results in this window")
    else:
        rows = []
        for s in data["series"]:
            sm = s["summary"]
            emu = sm.get("emulated")
            rows.append(
                [
                    s["project"] or "-",
                    _label(s),
                    str(sm["runs"]) + ("+" if s["truncated"] else ""),
                    _pct(sm["pass_rate"]),
                    str(sm["passed"]),
                    str(sm["failed"]),
                    str(sm["broken"]),
                    str(sm["retried"]),
                    str(sm["flaky"]),
                    _ms((sm.get("duration_ms") or {}).get("median")),
                    f"{emu['runs']} ({emu['passed']} passed)" if emu else "",
                    s["latest"] or "-",
                ]
            )
        typer.echo("")
        _table(
            [
                "PROJECT",
                "TEST",
                "RUNS",
                "PASS",
                "PASSED",
                "FAILED",
                "BROKEN",
                "RETRIED",
                "FLAKY",
                "MEDIAN",
                "EMULATED",
                "LATEST",
            ],
            rows,
        )
        if data.get("truncated"):
            typer.echo("(the first 500 tests shown: narrow the window or filter by project)")
    if data.get("failures") is not None:
        typer.echo("")
        if not data["failures"]:
            typer.echo("no failures")
            return
        _table(
            ["RUN", "JOB", "STATUS", "REASON", "STATION", "ATTEMPTS", "DIAGNOSES"],
            [
                [
                    f["run_id"],
                    f["key"] or f["job_id"],
                    f["status"] or "-",
                    f["reason"] or "-",
                    ", ".join(f["stations"]) or "-",
                    str(f["attempts"]),
                    ", ".join(f["codes"]) or "-",
                ]
                for f in data["failures"]
            ],
        )
        if data.get("failures_truncated"):
            typer.echo("(the newest 1000 failures shown: narrow the window or the runs)")


def _print_history(data: dict[str, Any]) -> None:
    if not data["series"]:
        typer.echo(f"{data['test']}: no runs in this window")
        return
    for n, s in enumerate(data["series"]):
        if n:
            typer.echo("")
        more = " (more before these)" if s["truncated"] else ""
        typer.echo(f"{s['project'] or '-'} · {_label(s)} · plan {s['plan']}{more}")
        names = [m["name"] for m in s["measurements"]][:4]
        rows = []
        for r in s["rows"]:
            tries = r["tries"]
            stations = (
                " ".join(f"#{t['n']}:{t['station']}:{t['status']}" for t in tries if t["station"])
                if len(tries) > 1
                else ", ".join(r["stations"])
            )
            rows.append(
                [
                    r["run_id"],
                    (r["started_at"] or "")[:19].replace("T", " "),
                    (r["commit"] or "")[:10],
                    r["status"] or "-",
                    str(r["attempts"]),
                    stations or ("emulated" if r["emulated"] else "-"),
                    _ms(r["duration_ms"]),
                    *(f"{r['values'][k]:g}" if k in r["values"] else "" for k in names),
                    ", ".join(r["codes"]),
                ]
            )
        _table(
            [
                "RUN",
                "STARTED",
                "COMMIT",
                "STATUS",
                "TRIES",
                "STATIONS",
                "DURATION",
                *names,
                "DIAGNOSES",
            ],
            rows,
        )
        sm = s["summary"]
        typer.echo(_figures_line(sm))
        for st in sm["stations"]:
            typer.echo(
                f"  {st['id']}: {st['attempts']} attempts, {st['passed']} passed, "
                f"{st['failed']} failed, {st['broken']} broken, median {_ms(st['median_ms'])}"
            )
        if sm.get("emulated"):
            typer.echo("emulated, apart: " + _figures_line(sm["emulated"]))


def _first_line(text: str | None) -> str:
    """A message's first non-blank line: a JUnit message keeps its traceback after it."""
    return next((" ".join(ln.split()) for ln in (text or "").splitlines() if ln.strip()), "")


def _print_case_history(data: dict[str, Any]) -> None:
    if data.get("candidates") is not None:
        shown = data["candidates"]
        if not shown:
            typer.echo(f"{data['test']}: no case matches {data['case']!r} in these runs")
        else:
            typer.echo(f"{data['test']}: {data['case']!r} matches more than one case:")
            for p in shown:
                typer.echo(f"  {p}")
        return
    if not data["series"]:
        typer.echo(f"{data['test']}::{data['case']}: no runs in this window")
        return
    for n, s in enumerate(data["series"]):
        if n:
            typer.echo("")
        more = " (more before these)" if s["truncated"] else ""
        typer.echo(f"{s['project'] or '-'} · {_label(s)} · plan {s['plan']}{more}")
        typer.echo(f"case {s['case']}")
        rows = []
        for r in s["rows"]:
            status = r["status"]
            if r["recorded"] != status:
                status += f" (ran: {r['recorded']})"
            rows.append(
                [
                    r["run_id"],
                    (r["started_at"] or "")[:19].replace("T", " "),
                    (r["commit"] or "")[:10],
                    status,
                    str(r["attempts"]),
                    ", ".join(r["stations"]) or ("emulated" if r["emulated"] else "-"),
                    _ms(r["duration_ms"]),
                    _first_line(r["message"])[:60],
                ]
            )
        _table(
            ["RUN", "STARTED", "COMMIT", "STATUS", "TRIES", "STATIONS", "DURATION", "MESSAGE"],
            rows,
        )
        sm = s["summary"]
        typer.echo(_figures_line(sm))
        if s["absent"]:
            typer.echo(f"  not in {s['absent']} of the runs read")
        if sm.get("emulated"):
            typer.echo("emulated, apart: " + _figures_line(sm["emulated"]))


def _print_timeline(data: dict[str, Any]) -> None:
    span = data["span_s"] or 1
    typer.echo(
        f"{data['since']} to {data['until']}"
        + (" (newest 5000 attempts)" if data["truncated"] else "")
    )
    if not data["lanes"]:
        typer.echo("nothing ran and no station changed in this window")
        return
    typer.echo("")
    _table(
        ["LANE", "ATTEMPTS", "BUSY", "HELD"],
        [
            [
                lane["name"],
                str(lane["attempts"]),
                f"{lane['busy_s'] / span:.0%}",
                f"{lane['held_s'] / span:.0%}" if lane["station"] else "",
            ]
            for lane in data["lanes"]
        ],
    )
    items = [
        (
            b["start"],
            b["end"],
            b["lane"],
            b["state"]
            + (f" ({b['by']})" if b.get("by") else "")
            + (f": {b['detail']}" if b.get("detail") else ""),
        )
        for b in data["bands"]
    ]
    for a in data["attempts"]:
        if a["status"] == "busy":
            what = "busy (another project's job)"
        else:
            name = (
                f"build {a['build']}" if a.get("kind") == "build" else f"{a['test']}:{a['variant']}"
            )
            what = f"{name} #{a['attempt']} {a['status']} ({a['project'] or '-'}, {a['run_id']})"
        items.append((a["start"], a["end"], a["lane"], what))
    typer.echo("")
    for start, end, lane, what in sorted(items):
        typer.echo(f"{start[:19].replace('T', ' ')}  {end[11:19]}  {lane}  {what}")


# ------------------------------------------------------------------ commands
@app.command("history")
def history_cmd(
    test: Annotated[
        str | None,
        typer.Argument(help="A test id (smoke, or <plan>/smoke). None: every test's summary."),
    ] = None,
    variant: Annotated[
        str | None, typer.Option("--variant", "-V", help="Only this variant.")
    ] = None,
    target: Annotated[str | None, typer.Option("--target", "-t", help="Only this target.")] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Only this project's runs.")
    ] = None,
    lab: Annotated[
        str | None, typer.Option("--lab", help="Only jobs that ran in this lab.")
    ] = None,
    station: Annotated[
        str | None, typer.Option("--station", help="Only jobs that ran on this station.")
    ] = None,
    ref: Annotated[str | None, typer.Option("--ref", help="Only runs of this ref.")] = None,
    event: Annotated[str | None, typer.Option("--event", help="Only runs of this event.")] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="An ISO time or an age (24h, 7d). Summary default: 7d."),
    ] = None,
    until: Annotated[str | None, typer.Option("--until", help="An ISO time or an age.")] = None,
    runs: Annotated[
        Path | None, typer.Option("--runs", help="Only the run ids in this file (a soak's).")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Runs per series (at most 500).")] = 50,
    failures: Annotated[
        bool, typer.Option("--failures", help="List every job that didn't pass.")
    ] = False,
    measurement: Annotated[
        list[str] | None,
        typer.Option("--measurement", "-m", help="phase.name to show (repeatable)."),
    ] = None,
    case: Annotated[
        str | None,
        typer.Option(
            "--case",
            help="One case of the test: its path, or the end of it (test_boot) if only one "
            "path ends that way.",
        ),
    ] = None,
    url: UrlOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Tests' results across runs, per project, variant and target.

    With no TEST: a tally of the runs by outcome, then each test's pass rate, retries, flaky
    runs and durations (emulated runs apart); --failures adds every job that didn't pass, with
    its reason, station, attempts and diagnoses. With TEST: its runs, newest first, and the
    figures per station. With --case: one case of the test (a pytest test, a Twister case),
    with its own status, duration and message in each run.
    """
    from hillab.records import history as h

    if not 1 <= limit <= h.MAX_LIMIT:
        _fail(f"--limit: 1 to {h.MAX_LIMIT}", 2)
    run_ids = _run_ids(runs)
    params: dict[str, Any] = {
        "since": since,
        "until": until,
        "ref": ref,
        "event": event,
        "project": project,
        "lab": lab,
        "station": station,
        "run": run_ids,
        "limit": limit,
    }
    if test is not None and failures:
        _fail("--failures goes with no TEST (the summary)", 2)
    if test is None and (variant or target or measurement or case is not None):
        _fail("--variant, --target, --measurement and --case go with a TEST", 2)
    if case is not None and measurement:
        _fail("--measurement doesn't go with --case", 2)
    if url is not None:
        if run_ids and len(run_ids) > h.MAX_RUN_IDS:
            _fail(
                f"--runs: {len(run_ids)} runs, at most {h.MAX_RUN_IDS} with --url;"
                " run it on the coordinator (no --url) for a longer list",
                2,
            )
        if test is None:
            data = _remote(url, "/tests", {**params, "failures": failures or None})
        else:
            q = {
                **params,
                "variant": variant,
                "target": target,
                "measurement": measurement,
                "case": case,
            }
            data = _remote(
                url, f"/tests/{urllib.parse.quote(test.replace('/', '~'), safe='~')}/history", q
            )
    else:
        index, config, where = _local_home(home)
        window = h.Window(
            since=since,
            until=until,
            ref=ref,
            event=event,
            project=project,
            lab=lab,
            station=station,
            run_ids=tuple(run_ids) if run_ids else None,
            limit=limit,
        )
        try:
            if test is None:
                data = h.test_summary(index, config, window, h.HistoryView.ALL, failures)
            elif case is not None:
                from hillab.records.writer import ResultsTree

                data = h.case_history(
                    index,
                    config,
                    ResultsTree(where.results),
                    test,
                    case,
                    window,
                    h.HistoryView.ALL,
                    variant=variant,
                    target=target,
                )
                if not data.pop("found"):
                    _fail(f"no test {test}")
            else:
                data = h.test_history(
                    index,
                    config,
                    test,
                    window,
                    h.HistoryView.ALL,
                    variant=variant,
                    target=target,
                    measurements=measurement or (),
                )
                if not data.pop("found"):
                    _fail(f"no test {test}")
        except h.HistoryError as e:
            _fail(str(e), 2)
    if json_out:
        emit_json("history", data)
    elif test is None:
        _print_summary(data)
    elif case is not None:
        _print_case_history(data)
    else:
        _print_history(data)


@app.command("timeline")
def timeline_cmd(
    since: Annotated[
        str | None,
        typer.Option("--since", help="An ISO time or an age. Default: 24h before --until."),
    ] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="An ISO time or an age. Default: now.")
    ] = None,
    lab: Annotated[str | None, typer.Option("--lab", help="Only this lab's stations.")] = None,
    station: Annotated[str | None, typer.Option("--station", help="Only this station.")] = None,
    project: Annotated[
        str | None, typer.Option("--project", help="Only this project's attempts.")
    ] = None,
    url: UrlOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Stations' use over time (at most 7 days): each lane's busy and held share, then its
    states (leased, held for a run's next job, restoring, suspect, quarantined, drained) and
    attempts in time order."""
    from hillab.records import history as h

    params = {"since": since, "until": until, "lab": lab, "station": station, "project": project}
    if url is not None:
        data = _remote(url, "/timeline", params)
    else:
        index, config = _local(home)
        try:
            window = h.Window(since=since, until=until, lab=lab, station=station, project=project)
            data = h.timeline_data(index, window, h.HistoryView.ALL, config=config)
        except h.HistoryError as e:
            _fail(str(e), 2)
    if json_out:
        emit_json("timeline", data)
    else:
        _print_timeline(data)
