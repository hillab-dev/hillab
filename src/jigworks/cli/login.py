"""``jigworks login``, ``logout``, ``whoami`` and ``session`` (decision 0016, section 3.2).

``login`` is a device flow with the coordinator as the authorization server: the CLI gets a
code, the person approves it in any browser after logging in there, and the CLI receives a
session. The provider's tokens never leave the coordinator.
"""

from __future__ import annotations

import getpass
import platform
import time
from typing import Annotated, Any
from urllib.parse import urlsplit

import typer

from jigworks import __version__
from jigworks.cli import JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.service.auth import credentials

session_app = typer.Typer(help="People's sessions on a coordinator.", no_args_is_help=True)
app.add_typer(session_app, name="session")

UrlOpt = Annotated[
    str | None,
    typer.Option(
        "--url",
        help="The coordinator, e.g. https://ci.example.com. Default: the only one logged in to.",
    ),
]

_sleep = time.sleep  # tests replace it
_clock = time.monotonic


def _client(url: str, secret: str | None) -> Any:
    from jigworks.sched.client import DaemonClient

    return DaemonClient(None, url=url, token=secret)


def _pick_url(url: str | None) -> str:
    """``--url``, or the one coordinator this machine is logged in to."""
    if url:
        return url
    known = credentials.urls()
    if len(known) == 1:
        return known[0]
    typer.echo(
        "give --url (logged in to: " + (", ".join(known) or "none") + ")",
        err=True,
    )
    raise typer.Exit(2)


def _credential(url: str) -> str:
    from jigworks.sched.client import credential_for

    secret = credential_for(url)
    if not secret:
        typer.echo(f"not logged in to {url}: run jigworks login --url {url}", err=True)
        raise typer.Exit(2)
    return secret


def _fail(e: Exception) -> typer.Exit:
    typer.echo(f"jigworks: {e}", err=True)
    return typer.Exit(1)


@app.command("login")
def login(
    url: Annotated[
        str, typer.Option("--url", help="The coordinator, e.g. https://ci.example.com.")
    ],
    json_out: JsonOpt = False,
) -> None:
    """Log in to a coordinator through its provider: approve the code shown here in a browser."""
    from jigworks.sched.client import DaemonError, session_transport_error

    # the device flow's answer carries a session: never over plain http to another machine
    if session_transport_error(url):
        parts = urlsplit(url)
        typer.echo(
            f"refusing to log in over plain {parts.scheme or 'http'} to {parts.hostname or url}: "
            "the session would cross the network readable; use the coordinator's https:// URL",
            err=True,
        )
        raise typer.Exit(2)
    c = _client(url, None)
    agent = f"jigworks {__version__} on {platform.node() or 'unknown'} ({getpass.getuser()})"
    try:
        start = c.post("/auth/device", {"client": agent})
    except (OSError, DaemonError) as e:
        raise _fail(e) from None
    typer.echo(f"Open {start['verification_uri_complete']}", err=json_out)
    typer.echo(f"and check that it shows the code {start['user_code']}.", err=json_out)
    interval = max(1, int(start.get("interval") or 5))
    deadline = _clock() + float(start.get("expires_in") or 600)
    while True:
        _sleep(interval)
        if _clock() > deadline:
            typer.echo("the code expired; run jigworks login again", err=True)
            raise typer.Exit(1)
        try:
            got = c.post("/auth/device/token", {"device_code": start["device_code"]})
        except DaemonError as e:
            why = str(e)
            if why == "authorization_pending":
                continue
            if why == "slow_down":
                interval += 5
                continue
            if why == "access_denied":
                typer.echo("the login was denied", err=True)
            elif why == "expired_token":
                typer.echo("the code expired; run jigworks login again", err=True)
            else:
                typer.echo(f"jigworks: {why}", err=True)
            raise typer.Exit(1) from None
        except OSError as e:
            raise _fail(e) from None
        break
    credentials.save(
        url,
        {"session": got["session"], "person": got.get("person"), "expires_at": got["expires_at"]},
    )
    if json_out:
        emit_json(
            "login", {"url": url, "person": got.get("person"), "expires_at": got["expires_at"]}
        )
        return
    typer.echo(f"Logged in to {url} as {got.get('person')} until {got['expires_at']}.")


@app.command("logout")
def logout(
    url: UrlOpt = None,
    all_: Annotated[
        bool, typer.Option("--all", help="End every session of yours, on every machine.")
    ] = False,
) -> None:
    """End this machine's session on a coordinator (``--all``: every session of yours)."""
    from jigworks.sched.client import DaemonError

    target = _pick_url(url)
    secret = credentials.load(target)
    if secret is None and credentials.entry(target) is None:
        typer.echo(f"not logged in to {target}", err=True)
        raise typer.Exit(1)
    revoked: int | None = None
    if secret is not None:
        try:
            res = _client(target, secret).post("/auth/logout" + ("?all=1" if all_ else ""), {})
            revoked = int(res.get("revoked") or 0)
        except (OSError, DaemonError) as e:
            typer.echo(
                f"warning: couldn't end the session on {target} ({e}); "
                "it ends by itself when it expires",
                err=True,
            )
    credentials.delete(target)
    if revoked is not None and all_:
        typer.echo(f"Logged out of {target} ({revoked} sessions ended).")
    else:
        typer.echo(f"Logged out of {target}.")


@app.command("whoami")
def whoami(url: UrlOpt = None, json_out: JsonOpt = False) -> None:
    """Who the coordinator thinks you are, and your roles. Without ``--url``: this machine's
    daemon, over its Unix socket, where you are its own user."""
    from jigworks.sched.client import DaemonError

    if not url:
        me = {"kind": "local", "name": getpass.getuser(), "roles": ["admin"]}
        if json_out:
            emit_json("whoami", me)
        else:
            typer.echo(f"local ({me['name']})")
        return
    try:
        me = _client(url, _credential(url)).get("/auth/session")
    except (OSError, DaemonError) as e:
        raise _fail(e) from None
    if json_out:
        emit_json("whoami", me)
        return
    line = f"{me['name']} ({me['kind']}"
    if me.get("expires_at"):
        line += f", until {me['expires_at']}"
    typer.echo(line + ")")
    if me.get("roles"):
        typer.echo("roles: " + ", ".join(me["roles"]))
    elif me["kind"] == "person":
        typer.echo("roles: none (ask an admin to give you one in the coordinator's config)")
    if me.get("scopes"):
        typer.echo("scopes: " + ", ".join(me["scopes"]))


@session_app.command("list")
def session_list(
    url: UrlOpt = None,
    person: Annotated[
        str | None, typer.Option("--person", help="Only this person's, e.g. github:alice.")
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Everyone's live sessions on a coordinator (an admin's command)."""
    from urllib.parse import quote

    from jigworks.sched.client import DaemonError

    target = _pick_url(url)
    path = "/auth/sessions" + (f"?person={quote(person)}" if person else "")
    try:
        rows = _client(target, _credential(target)).get(path)
    except (OSError, DaemonError) as e:
        raise _fail(e) from None
    if json_out:
        emit_json("session.list", rows)
        return
    for s in rows:
        typer.echo(
            f"{s['id']}  {s['person']:<24} {s['kind']:<4} until {s['expires_at']}  "
            f"{s['client_addr']}  {s['client_agent']}"
        )


@session_app.command("revoke")
def session_revoke(
    session_id: Annotated[str, typer.Argument(help="The session's id (from session list).")],
    url: UrlOpt = None,
) -> None:
    """End someone's session (an admin's command); it stops working on its next request."""
    from jigworks.sched.client import DaemonError

    target = _pick_url(url)
    try:
        _client(target, _credential(target))._request("DELETE", f"/auth/sessions/{session_id}")
    except (OSError, DaemonError) as e:
        raise _fail(e) from None
    typer.echo(f"Revoked {session_id}.")
