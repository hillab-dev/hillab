"""``hillab token``: API tokens for the daemon's TCP listener (decision D14)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Annotated

import typer

from hillab.api.tokens import (
    SCOPES,
    TokenEntry,
    TokenRegistry,
    audit_created,
    audit_revoked,
    day,
)
from hillab.audit import AuditUnavailable
from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json
from hillab.home import Home
from hillab.principal import local
from hillab.util.timefmt import parse_duration

token_app = typer.Typer(help="API tokens for the daemon's TCP listener.", no_args_is_help=True)
app.add_typer(token_app, name="token")


def _store(home: HomeOpt) -> TokenRegistry:
    return TokenRegistry(Home.resolve(home).ensure().tokens)


@token_app.command("create")
def create(
    name: Annotated[str, typer.Argument(help="Who or what uses it, e.g. ci or alice.")],
    scope: Annotated[
        list[str],
        typer.Option("--scope", "-s", help=f"Repeatable: {', '.join(SCOPES)}."),
    ],
    lab: Annotated[
        list[str] | None,
        typer.Option(
            "--lab",
            help="Repeatable: restrict it to this lab's stations (a lab admin's or agent's "
            "token). It then acts for no project unless --project is given too.",
        ),
    ] = None,
    project: Annotated[
        list[str] | None,
        typer.Option("--project", help="Repeatable: restrict it to this project's runs."),
    ] = None,
    expires: Annotated[
        str,
        typer.Option("--expires", help="How long it works, e.g. 90d or 12h, or never."),
    ] = "never",
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Create a token. The secret is printed once; only its hash is kept."""
    store = _store(home)
    try:
        with _auditing(home):
            entry, secret = store.create(
                name,
                scope,
                labs=lab or None,
                projects=project or None,
                expires_in=_expires_in(expires),
                by=local(),
                record=lambda t: audit_created(t, local()),
            )
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    except AuditUnavailable as e:
        typer.echo(f"token not created: {e}", err=True)
        raise typer.Exit(1) from e
    if json_out:
        emit_json("token.create", {**entry.view(), "secret": secret})
        return
    typer.echo(
        f"token {entry.id} ({entry.name}, scopes: {', '.join(entry.scopes)}{_limits(entry)})"
    )
    typer.echo(secret)
    typer.echo("Save it now: it isn't shown again. Send it as 'Authorization: Bearer <token>'.")
    if entry.expires_at is None:
        typer.echo("It never expires. To make one that does, pass --expires, e.g. --expires 90d.")
    else:
        typer.echo(f"It works until {entry.expires_at}.")


@token_app.command("list")
def list_(home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """List tokens (never their secrets)."""
    tokens = _store(home).list()
    if json_out:
        emit_json("token.list", [t.view() for t in tokens])
        return
    for t in tokens:
        used = f"used {t.last_used_at}" if t.last_used_at else "never used"
        by = f"; made by {t.created_by.name}" if t.created_by is not None else ""
        typer.echo(
            f"{t.id}  {t.name:<16} {','.join(t.scopes):<24} {_expiry(t):<22} {used}{by}{_limits(t)}"
        )


def _expires_in(text: str) -> timedelta | None:
    """``--expires``; None: never."""
    text = text.strip().lower()
    if text == "never":
        return None
    if text.replace(".", "", 1).isdigit():  # parse_duration would read seconds
        raise ValueError(f"--expires {text} needs a unit: {text}d for days, {text}h for hours")
    try:
        return timedelta(seconds=parse_duration(text))
    except (ValueError, OverflowError) as e:
        raise ValueError(f"--expires {text!r} isn't a time: say 90d, 12h or never") from e


def _expiry(t: TokenEntry) -> str:
    if t.expires_at is None:
        return "never expires"
    return f"{'EXPIRED' if t.expired() else 'expires'} {day(t.expires_at)}"


def _limits(t: TokenEntry) -> str:
    parts = []
    if t.labs is not None:
        parts.append(f"labs: {', '.join(t.labs)}")
    if t.projects is not None:
        parts.append(f"projects: {', '.join(t.projects) or '(none)'}")
    return "; " + "; ".join(parts) if parts else ""


@token_app.command("revoke")
def revoke(
    token: Annotated[str, typer.Argument(help="Token id or name.")], home: HomeOpt = None
) -> None:
    """Revoke a token, and any tokens it made; requests using them fail at once."""
    store = _store(home)
    gone = store.revoke(token)
    if not gone:
        typer.echo(f"no token {token!r}", err=True)
        raise typer.Exit(1)
    with _auditing(home):
        unaudited = audit_revoked(gone, local())
    typer.echo(f"revoked {token}")
    for t in gone:
        if token not in (t.id, t.name):
            typer.echo(f"revoked {t.id} ({t.name}) too: a revoked token made it")
    if unaudited is not None:
        # said loudly, and the exit status says it too
        typer.echo(f"warning: the revocation isn't in the audit log: {unaudited}", err=True)
        raise typer.Exit(1)


@contextmanager
def _auditing(home: HomeOpt) -> Iterator[None]:
    """Required events, written from this process (the daemon may not run)."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink as offline

    with audit.installed(offline(Home.resolve(home))):
        yield
