"""``hillab token``: API tokens for the daemon's TCP listener (decision D14).

On the coordinator it works on ``tokens.json``. With ``--url``, from anywhere, it manages the
personal tokens of whoever ran ``hil login`` (decision 0043, section 11).
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Annotated, Any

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
from hillab.util.text import esc
from hillab.util.timefmt import parse_duration

UrlOpt = Annotated[
    str | None,
    typer.Option(
        "--url",
        help="A coordinator you logged in to with hil login: work on your personal tokens there.",
    ),
]

token_app = typer.Typer(help="API tokens for the daemon's TCP listener.", no_args_is_help=True)
app.add_typer(token_app, name="token")


def _mine(url: str, method: str, path: str = "", body: dict[str, Any] | None = None) -> Any:
    """``/auth/tokens`` as the person logged in to ``url``. Never with ``HILLAB_TOKEN``: a token
    can't manage tokens this way."""
    from hillab import plugins
    from hillab.sched.client import DaemonClient, DaemonError

    session = plugins.stored_credential(url)
    if not session:
        typer.echo(f"not logged in to {url}: run hil login --url {url}", err=True)
        raise typer.Exit(2)
    try:
        return DaemonClient(None, url=url, token=session)._request(
            method, f"/auth/tokens{path}", body
        )
    except (OSError, DaemonError) as e:
        typer.echo(f"hillab: {e}", err=True)
        raise typer.Exit(1) from None


def _entry(got: dict[str, Any]) -> TokenEntry:
    """A token as the API shows it."""
    return TokenEntry.model_validate({**got, "sha256": ""})


def _not_both(url: str | None, home: HomeOpt) -> None:
    if url is not None and home is not None:
        typer.echo("give --url or --home, not both", err=True)
        raise typer.Exit(2)


def _store(home: HomeOpt) -> TokenRegistry:
    return TokenRegistry(Home.resolve(home).ensure().tokens)


def _writable(home: HomeOpt) -> TokenRegistry:
    """The store, to change it: not as root, whose files the daemon's own user can't read."""
    if why := Home.resolve(home).not_as_root():
        typer.echo(why, err=True)
        raise typer.Exit(2)
    return _store(home)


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
            help="Repeatable: restrict it to this lab's stations (for a lab-admin's or agent's "
            "token). It then acts for no project unless --project is given too.",
        ),
    ] = None,
    project: Annotated[
        list[str] | None,
        typer.Option("--project", help="Repeatable: restrict it to this project's runs."),
    ] = None,
    expires: Annotated[
        str | None,
        typer.Option(
            "--expires",
            help="How long it works, e.g. 90d or 12h, or never (the default). With --url: whole "
            "days; the coordinator's auth.personal_token_days (90) by default.",
        ),
    ] = None,
    url: UrlOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Make a token. The secret is printed once; only its hash is kept.

    With --url, it's a personal token: it can do what you can on that coordinator, within its scopes
    (read, submit, lab), labs and projects."""
    _not_both(url, home)
    if url is not None:
        try:
            days = _days(expires)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from e
        body = {
            "name": name,
            "scopes": scope,
            "labs": lab or None,
            "projects": project or None,
            "expires_in_days": days,
        }
        got = _mine(url, "POST", body=body)
        _created(_entry(got), got["secret"], json_out)
        return
    store = _writable(home)
    try:
        with _auditing(home):
            entry, secret = store.create(
                name,
                scope,
                labs=lab or None,
                projects=project or None,
                expires_in=_expires_in(expires or "never"),
                by=local(),
                record=lambda t: audit_created(t, local()),
            )
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    except AuditUnavailable as e:
        typer.echo(f"no token was made: {e}", err=True)
        raise typer.Exit(1) from e
    _created(entry, secret, json_out)


def _created(entry: TokenEntry, secret: str, json_out: bool) -> None:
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
def list_(url: UrlOpt = None, home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """List tokens (never their secrets). With --url: your personal ones there."""
    _not_both(url, home)
    tokens = [_entry(t) for t in _mine(url, "GET")] if url is not None else _store(home).list()
    if json_out:
        emit_json("token.list", [t.view() for t in tokens])
        return
    for t in tokens:
        used = f"used {t.last_used_at}" if t.last_used_at else "never used"
        by = f"; made by {esc(t.created_by.name)}" if t.created_by is not None else ""
        if t.owner is not None:
            by = f"; {esc(t.owner.name)}'s personal token"
        typer.echo(
            f"{t.id}  {esc(t.name):<16} {','.join(t.scopes):<24} {_expiry(t):<22} {used}{by}{_limits(t)}"
        )


def _days(text: str | None) -> int | None:
    """``--expires`` for a personal token; None: the coordinator's default."""
    if text is None:
        return None
    left = _expires_in(text)
    if left is None:
        raise ValueError("a personal token always expires: say e.g. --expires 90d")
    if left % timedelta(days=1):
        raise ValueError(f"--expires {text}: a personal token lasts whole days, e.g. 90d")
    return left.days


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


def _terminal() -> bool:
    """Is there someone to ask? A script's call goes ahead, as it always has."""
    return sys.stdin.isatty()


@token_app.command("revoke")
def revoke(
    token: Annotated[str, typer.Argument(help="Token id or name; for a personal token, its id.")],
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Don't ask before revoking several.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what it would revoke, and change nothing.")
    ] = False,
    url: UrlOpt = None,
    home: HomeOpt = None,
) -> None:
    """Revoke a token, and any tokens it made; requests using them fail at once.

    If that's more than one token, it lists them and asks first (in a terminal). With --url: one of
    your personal tokens there, by its id."""
    from urllib.parse import quote

    _not_both(url, home)
    if url is not None:
        if dry_run:
            found = [t for t in _mine(url, "GET") if t["id"] == token]
            if not found:
                typer.echo(f"no token {token!r}", err=True)
                raise typer.Exit(1)
            typer.echo(f"would revoke {token}")
            return
        _mine(url, "DELETE", f"/{quote(token, safe='')}")
        typer.echo(f"revoked {token}")
        return
    store = _store(home) if dry_run else _writable(home)
    asking = not yes and _terminal()
    if dry_run or asking:
        found = store.would_revoke(token)
        if dry_run or len(found) > 1:
            for t in found:
                used = f"used {t.last_used_at}" if t.last_used_at else "never used"
                made = "" if token in (t.id, t.name) else "; made by a token above"
                typer.echo(f"{t.id}  {esc(t.name)}  {used}{made}")
        if dry_run and found:
            return
        if len(found) > 1 and not typer.confirm(f"Revoke these {len(found)} tokens?"):
            typer.echo("Nothing was revoked.", err=True)
            raise typer.Exit(1)
    gone = store.revoke(token) if not dry_run else []
    if not gone:
        typer.echo(f"no token {token!r}", err=True)
        raise typer.Exit(1)
    with _auditing(home):
        unaudited = audit_revoked(gone, local())
    typer.echo(f"revoked {token}")
    for t in gone:
        if token not in (t.id, t.name):
            typer.echo(f"revoked {t.id} ({esc(t.name)}) too: a token you revoked made it")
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
