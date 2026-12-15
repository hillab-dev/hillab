"""``jigworks backup``, ``restore`` and ``health``: operating a coordinator (decision 0017,
section 3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.home import Home


def _size(n: int) -> str:
    x = float(n)
    for unit in ("B", "KB", "MB"):
        if x < 1024:
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.1f} {unit}"
        x /= 1024
    return f"{x:.1f} GB"


@app.command("backup")
def backup(
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            metavar="FILE|-",
            help="Where to write (- for stdout). Default: jigworks-backup-HOST-TIME.tgz here.",
        ),
    ] = None,
    with_artifacts: Annotated[
        bool, typer.Option("--with-artifacts", help="Also the build artifacts (can be large).")
    ] = False,
    no_secrets: Annotated[
        bool, typer.Option("--no-secrets", help="Leave out the secrets' values.")
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """A tar.gz of what the home must keep, taken online (no need to stop the daemon).

    The index isn't in it: a restore rebuilds it. Encrypt it outside Jigworks:
    jigworks backup -o - | age -r age1... > jw.tgz.age"""
    from jigworks.service.ops.backup import BackupError

    h = Home.resolve(home)
    if not h.root.is_dir():
        typer.echo(f"no Jigworks home at {h.root}", err=True)
        raise typer.Exit(2)
    try:
        config = h.config()
    except Exception as e:
        typer.echo(f"config.yaml: {e}", err=True)
        raise typer.Exit(2) from e
    try:
        _backup(h, config, output, with_artifacts, no_secrets, json_out)
    except BackupError as e:
        typer.echo(f"no backup: {e}", err=True)
        raise typer.Exit(2) from e


def _backup(
    h: Home,
    config: Any,
    output: str | None,
    with_artifacts: bool,
    no_secrets: bool,
    json_out: bool,
) -> None:
    from jigworks.service.ops.backup import backup as take
    from jigworks.service.ops.backup import default_name, to_file

    if output == "-":
        if json_out:
            typer.echo("--json needs -o FILE: the archive goes to stdout", err=True)
            raise typer.Exit(2)
        if sys.stdout.isatty():
            typer.echo("refusing to write an archive to a terminal: redirect it", err=True)
            raise typer.Exit(2)
        manifest = take(
            h, config, sys.stdout.buffer, with_artifacts=with_artifacts, no_secrets=no_secrets
        )
        sys.stdout.buffer.flush()
        where = "stdout"
    else:
        path = Path(output or default_name()).expanduser().resolve()
        if path.is_relative_to(h.root):
            typer.echo(f"{path} is inside the home: write the backup elsewhere", err=True)
            raise typer.Exit(2)
        box: list[Any] = []
        to_file(
            path,
            lambda f: box.append(
                take(
                    h,
                    config,
                    f,
                    with_artifacts=with_artifacts,
                    no_secrets=no_secrets,
                    spool_dir=path.parent,
                )
            ),
        )
        manifest = box[0]
        where = str(path)
    size = sum(m.size for m in manifest.members)
    if json_out:
        emit_json(
            "backup",
            {
                "file": where,
                "path": where,
                "files": len(manifest.members),
                "bytes": size,
                "runs": manifest.runs,
                "queued": manifest.queued,
                "counts": manifest.counts,
                "counts_before": manifest.counts_before,
                "created": manifest.created,
                "settled": manifest.settled,
                "left_out": manifest.left_out,
                "notes": manifest.notes,
            },
        )
        return
    out = sys.stderr if output == "-" else sys.stdout
    print(
        f"backup: {where}: {len(manifest.members)} files ({_size(size)} before compression), "
        f"{manifest.runs} runs",
        file=out,
    )
    for note in manifest.left_out:
        print(f"left out: {note}", file=out)
    for note in manifest.notes:
        print(f"warning: {note}", file=sys.stderr)
    if not manifest.settled:
        print("note: runs wrote while it was taken; a restore allows for that", file=out)


@app.command("restore")
def restore(
    file: Annotated[str, typer.Argument(metavar="FILE|-", help="A backup (- for stdin).")],
    force: Annotated[
        bool,
        typer.Option(
            "--force", help="Empty a home and index that aren't: their truth and tables go."
        ),
    ] = False,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """A backup into an empty home and index, with the daemon stopped.

    Runs that were queued or running end as error; the index is rebuilt, the audit log
    verified and the counts compared with the backup's. Exit 1 if any check fails."""
    from jigworks.service.ops.manifest import ManifestError
    from jigworks.service.ops.restore import BadArchive, PartiallyRestored, RestoreRefused
    from jigworks.service.ops.restore import restore as put_back

    h = Home.resolve(home)
    try:
        if file == "-":
            result = put_back(h, sys.stdin.buffer, force=force)
        else:
            path = Path(file).expanduser()
            if not path.is_file():
                typer.echo(f"no such file: {path}", err=True)
                raise typer.Exit(2)
            with path.open("rb") as f:
                result = put_back(h, f, force=force)
    except RestoreRefused as e:
        typer.echo(f"not restored: {e}", err=True)
        raise typer.Exit(2) from e
    except (BadArchive, ManifestError) as e:
        typer.echo(f"not restored: {e}", err=True)
        raise typer.Exit(1) from e
    except PartiallyRestored as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    if json_out:
        emit_json("restore", result.to_json(), ok=result.ok)
    else:
        m = result.manifest
        typer.echo(
            f"restored {result.files} files into {h.root} from a backup of {m.hostname} "
            f"taken at {m.created} (jigworks {m.version})"
        )
        if result.settled:
            typer.echo(f"{len(result.settled)} unfinished runs set to error")
        for table, (want, got) in sorted(result.mismatches.items()):
            typer.echo(f"count mismatch: {table}: the backup had {want}, now {got}", err=True)
        for p in result.audit_problems:
            typer.echo(f"audit log: {p}", err=True)
        if result.audit_error:
            typer.echo(
                f"the home is restored, but home.restored couldn't be recorded: "
                f"{result.audit_error}",
                err=True,
            )
        for note in result.notes:
            typer.echo(f"note: {note}")
        typer.echo("ok" if result.ok else "FAILED: see above")
    if not result.ok:
        raise typer.Exit(1)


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
