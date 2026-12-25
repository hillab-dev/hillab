"""``hillab audit``: read and verify the audit log (decision 0016, section 6.3)."""

from __future__ import annotations

import json
import sys
import urllib.parse
from typing import Annotated, Any

import typer

from hillab.cli import HomeOpt
from hillab.cli.output import emit_json
from hillab.home import Home

audit_app = typer.Typer(help="The audit log: who did what.")


@audit_app.callback(invoke_without_command=True)
def audit(
    ctx: typer.Context,
    since: Annotated[str | None, typer.Option("--since", help="7d, 12h, or an ISO time.")] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="7d, 12h, or an ISO time (exclusive).")
    ] = None,
    kind: Annotated[
        str | None, typer.Option("--kind", help="An event kind, or a glob: 'secret.*'.")
    ] = None,
    actor: Annotated[str | None, typer.Option("--actor", help="A name or an id.")] = None,
    run: Annotated[str | None, typer.Option("--run", help="A run id.")] = None,
    station: Annotated[str | None, typer.Option("--station", help="A station id.")] = None,
    lab: Annotated[str | None, typer.Option("--lab")] = None,
    project: Annotated[str | None, typer.Option("--project")] = None,
    outcome: Annotated[str | None, typer.Option("--outcome", help="ok, refused or error.")] = None,
    limit: Annotated[int, typer.Option("--limit", help="The newest this many (max 1000).")] = 100,
    home: HomeOpt = None,
    json_out: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
    jsonl: Annotated[bool, typer.Option("--jsonl", help="The log's own lines.")] = False,
) -> None:
    """List audit events, oldest first (the newest --limit of those that match)."""
    if ctx.invoked_subcommand is not None:
        return
    from hillab.service.audit.query import MAX_LIMIT, Filters, parse_time

    try:
        f = Filters(
            since=parse_time(since),
            until=parse_time(until),
            kind=kind,
            actor=actor,
            run=run,
            station=station,
            lab=lab,
            project=project,
            outcome=outcome,
        )
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    limit = max(1, min(limit, MAX_LIMIT))
    h = Home.resolve(home)
    lines = _read(h, f, limit)
    if jsonl:
        for line in lines:
            sys.stdout.write(line + "\n")
        return
    events = [json.loads(line) for line in lines]
    if json_out:
        emit_json("audit", {"events": events})
        return
    if not events:
        typer.echo("no audit events", err=True)
        return
    rows = [_row(e) for e in events]
    head = ("TIME", "ACTOR", "KIND", "SUBJECT", "OUTCOME", "DETAIL")
    widths = [max(len(head[i]), *(len(r[i]) for r in rows)) for i in range(5)]
    typer.echo("  ".join(h.ljust(w) for h, w in zip(head[:5], widths, strict=True)) + "  DETAIL")
    for r in rows:
        typer.echo("  ".join(c.ljust(w) for c, w in zip(r[:5], widths, strict=True)) + "  " + r[5])


def _read(h: Home, f: Any, limit: int) -> list[str]:
    """The newest ``limit`` matching lines, oldest first: from the daemon if it runs, else from
    the home's files (through the index if there is one)."""
    from hillab.sched.client import DaemonClient, DaemonError
    from hillab.service.audit.chain import encode

    client = DaemonClient(h)
    if client.alive():
        params = {**f.params(), "limit": str(limit), "order": "desc"}
        try:
            page = client.get("/audit?" + urllib.parse.urlencode(params))
        except DaemonError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
        return [encode(e).decode() for e in reversed(page["events"])]
    store = _offline_store(h)
    for p in store.refill():
        typer.echo(f"warning: audit log: {p}", err=True)
    found, _ = store.query(f, limit=limit, newest=True)
    return list(reversed(found))


def _offline_store(h: Home) -> Any:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from hillab.service.audit.store import AuditIndex

    if h.has_index():
        from hillab.cli.common import read_index

        return AuditIndex(read_index(h).engine, h.audit)
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    return AuditIndex(engine, h.audit)


# line and paragraph separators, and bidi controls: they rearrange what a terminal shows
BIDI_AND_SEPARATORS = frozenset({0x2028, 0x2029, *range(0x202A, 0x202F), *range(0x2066, 0x206A)})


def esc(text: Any) -> str:
    """Control characters escaped: a terminal shows what's there, never acts on it."""
    s = "" if text is None else str(text)
    out = []
    for ch in s:
        o = ord(ch)
        if o < 0x20 or o == 0x7F or 0x80 <= o < 0xA0 or o in BIDI_AND_SEPARATORS:
            out.append(f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _row(e: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    actor = e.get("actor") or {}
    subject = e.get("subject") or {}
    sub = f"{subject.get('kind')}:{subject.get('id')}" if subject else ""
    details = dict(e.get("details") or {})
    for k in ("lab", "project"):
        if e.get(k):
            details = {k: e[k], **details}
    detail = " ".join(
        f"{k}={v if isinstance(v, str) else json.dumps(v, separators=(',', ':'))}"
        for k, v in details.items()
    )
    who = str(actor.get("name") or actor.get("id"))
    if with_token := actor.get("with_token"):
        who += f" (token {with_token.get('name')})"
    return (
        esc(str(e.get("at", ""))[:19].replace("T", " ")),
        esc(who),
        esc(e.get("kind")),
        esc(sub),
        esc(e.get("outcome")),
        esc(detail),
    )


@audit_app.command("verify")
def verify(
    home: HomeOpt = None,
    json_out: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Walk the whole hash chain; exit 1 where it breaks (an edited, cut or missing part)."""
    from hillab.service.audit.chain import verify as walk

    h = Home.resolve(home)
    tails = None
    if h.has_index():
        try:
            from hillab.records.index import Index
            from hillab.service.audit.store import AuditIndex

            tails = AuditIndex(Index(h.index_location, migrate=False).engine, h.audit).tails()
        except Exception as e:  # the index is a help, not the truth
            typer.echo(f"warning: the index: {e}", err=True)
    w = walk(h.audit, tails)
    problems = w.problems or []
    if json_out:
        emit_json(
            "audit.verify",
            {
                "events": w.events,
                "files": w.files,
                "problems": [
                    {"file": p.file, "line": p.line, "message": p.message} for p in problems
                ],
            },
            ok=not problems,
        )
    else:
        for p in problems:
            typer.echo(esc(str(p)), err=True)
        state = "BROKEN" if problems else "ok"
        typer.echo(f"{state}: {w.events} events in {w.files} files")
    if problems:
        raise typer.Exit(1)


@audit_app.command("reconcile")
def reconcile(
    since: Annotated[
        str | None, typer.Option("--since", help="Only from then on: 7d, 12h, or an ISO time.")
    ] = None,
    home: HomeOpt = None,
    json_out: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Match the audit log against the results tree: leases, approvals, overrides, stations'
    drains and quarantines, secrets. Files only (a backup's tree too); exit 1 on a mismatch."""
    from hillab.service.audit.query import parse_time
    from hillab.service.audit.reconcile import reconcile as match

    try:
        start = parse_time(since)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    h = Home.resolve(home)
    r = match(h.audit, h.results, start)
    if json_out:
        emit_json("audit.reconcile", r.as_json(), ok=r.ok)
    else:
        if r.log_start is None:
            typer.echo("the audit log is empty: nothing to check", err=True)
        elif r.pruned or (r.window and r.window != r.log_start):
            why = "older months were pruned" if r.pruned else "the log's first event"
            typer.echo(
                f"the audit log starts at {r.log_start} ({why}); only records from "
                f"{r.window} on are checked",
                err=True,
            )
        for n in r.notes:
            typer.echo(esc(f"note: {n.rule}: {n.message}"), err=True)
        for m in r.mismatches:
            typer.echo(esc(f"{m.rule}: {m.message}"))
        total = sum(r.checked.values())
        counts = ", ".join(f"{k} {v}" for k, v in r.checked.items())
        state = f"{len(r.mismatches)} MISMATCHES" if r.mismatches else "ok"
        typer.echo(f"{state}: {total} checks ({counts}), {r.events} events")
    if not r.ok:
        raise typer.Exit(1)
