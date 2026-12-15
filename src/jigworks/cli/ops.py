"""``jigworks health``: is the coordinator alive, or ready (decision 0017, section 3).
``backup`` and ``restore`` are the ops plug-in's."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.home import Home


@app.command("health")
def health(
    ready: Annotated[
        bool, typer.Option("--ready", help="Readiness (/readyz) rather than liveness.")
    ] = False,
    url: Annotated[
        str | None,
        typer.Option("--url", help="The coordinator's URL (default: this home's Unix socket)."),
    ] = None,
    timeout: Annotated[float, typer.Option("--timeout", help="Seconds.")] = 5.0,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Exit 0 if the coordinator is healthy (--ready: ready to serve), else 1."""
    path = "/readyz" if ready else "/healthz"
    try:
        status, body = _probe(Home.resolve(home), url, path, timeout)
    except OSError as e:
        status, body = 0, {"error": str(e)}
    ok = status == 200
    if json_out:
        emit_json("health", {"path": path, "status": status, **body}, ok=ok)
    elif ok:
        typer.echo("ready" if ready else "ok")
    elif status == 0:
        typer.echo(f"unreachable: {body.get('error')}", err=True)
    else:
        failing = ", ".join(body.get("failing") or []) or "stopping"
        typer.echo(f"not {'ready' if ready else 'healthy'} (HTTP {status}): {failing}", err=True)
    if not ok:
        raise typer.Exit(1)


def _probe(h: Home, url: str | None, path: str, timeout: float) -> tuple[int, dict[str, Any]]:
    import http.client
    from urllib.parse import urlsplit

    if url is None:
        from jigworks.sched.client import _UnixConnection

        conn: http.client.HTTPConnection = _UnixConnection(str(h.socket), timeout=timeout)
    else:
        parts = urlsplit(url)
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = cls(parts.netloc, timeout=timeout)
        path = parts.path.rstrip("/") + path
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        raw = resp.read()
    finally:
        conn.close()
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    return resp.status, body if isinstance(body, dict) else {}
