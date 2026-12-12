"""``jigworks token``: API tokens for the daemon's TCP listener (decision D14)."""

from __future__ import annotations

from typing import Annotated

import typer

from jigworks.api.tokens import SCOPES, TokenEntry, TokenStore
from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.home import Home

token_app = typer.Typer(help="API tokens for the daemon's TCP listener.", no_args_is_help=True)
app.add_typer(token_app, name="token")


def _store(home: HomeOpt) -> TokenStore:
    return TokenStore(Home.resolve(home).ensure().tokens)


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
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Create a token. The secret is printed once; only its hash is kept."""
    try:
        entry, secret = _store(home).create(name, scope, labs=lab or None, projects=project or None)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    if json_out:
        emit_json("token.create", {**entry.model_dump(exclude={"sha256"}), "secret": secret})
        return
    typer.echo(
        f"token {entry.id} ({entry.name}, scopes: {', '.join(entry.scopes)}{_limits(entry)})"
    )
    typer.echo(secret)
    typer.echo("Save it now: it isn't shown again. Send it as 'Authorization: Bearer <token>'.")


@token_app.command("list")
def list_(home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """List tokens (never their secrets)."""
    tokens = _store(home).list()
    if json_out:
        emit_json("token.list", [t.model_dump(exclude={"sha256"}) for t in tokens])
        return
    for t in tokens:
        used = t.last_used_at or "never used"
        typer.echo(f"{t.id}  {t.name:<16} {','.join(t.scopes):<24} {used}{_limits(t)}")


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
    """Revoke a token; requests using it fail at once."""
    if not _store(home).revoke(token):
        typer.echo(f"no token {token!r}", err=True)
        raise typer.Exit(1)
    typer.echo(f"revoked {token}")
