"""``jigworks secret``: named secrets for trusted runs (decision 0016, section 5.4).

They work on this home's store directly, as the daemon's own user (like ``jigworks token``);
the daemon reads the store for each attempt, so a new value applies to the next one. A value
is read from stdin or a file, never from the command line.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

import typer

from jigworks.cli import HomeOpt, JsonOpt, app
from jigworks.cli.output import emit_json
from jigworks.home import Home

secret_app = typer.Typer(help="Secrets for trusted runs.", no_args_is_help=True)
app.add_typer(secret_app, name="secret")

EVENTS = ("push", "tag", "pr", "schedule", "manual", "submit")


def _home(home: Path | None) -> Home:
    return Home.resolve(home).ensure()


@contextlib.contextmanager
def _audited(h: Home) -> Iterator[None]:
    """Changes are audited like the daemon's (required events: no record, no change)."""
    from jigworks import audit, plugins

    cfg = h.config()
    before = getattr(audit, "_sink")  # noqa: B009  (put back: tests run commands in-process)
    sink = plugins.audit_sink(h, cfg)
    if not isinstance(sink, audit.NullSink):  # no audit log: leave what's installed (tests)
        audit.install(sink)
    try:
        yield
    finally:
        audit.install(before)


@secret_app.command("list")
def list_(
    project: Annotated[str | None, typer.Option("--project", help="Only this project's.")] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Secrets' names and bindings (never their values)."""
    from jigworks.service.secrets.manage import list_secrets

    h = _home(home)
    rows = list_secrets(h.config(), h, project)
    if json_out:
        emit_json("secret.list", rows)
        return
    if not rows:
        typer.echo("no secrets")
        return
    for r in rows:
        typer.echo(
            f"{r['project'] or '*'}/{r['name']:<20} {r['source']:<6} refs: {', '.join(r['refs'])}; "
            f"events: {', '.join(r['events'])}; {r['jobs']}; as {r['as']}"
            + (f"; workers: {', '.join(r['workers'])}" if r["workers"] else "")
        )


@secret_app.command("set")
def set_(
    project: Annotated[str, typer.Argument(help="The project (a repo's name, as in labs:).")],
    name: Annotated[str, typer.Argument(help="The secret's name: A-Z, 0-9, _.")],
    ref: Annotated[
        list[str],
        typer.Option(
            "--ref", help="Repeatable: a branch or tag it's for (globs), e.g. refs/heads/main."
        ),
    ],
    event: Annotated[
        list[str] | None,
        typer.Option(
            "--event", help=f"Repeatable: {', '.join(EVENTS)} (default: push, tag, schedule)."
        ),
    ] = None,
    jobs: Annotated[str, typer.Option("--jobs", help="tests, builds or both.")] = "tests",
    worker: Annotated[
        list[str] | None,
        typer.Option("--worker", help="Repeatable: only these workers get it."),
    ] = None,
    as_: Annotated[str, typer.Option("--as", help="env (a variable) or file.")] = "env",
    from_file: Annotated[
        Path | None,
        typer.Option("--from-file", help="Read the value from this file (else from stdin)."),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Set a secret's value (from stdin or --from-file, never an argument) and binding."""
    from jigworks.audit import AuditUnavailable
    from jigworks.principal import local
    from jigworks.service.secrets.manage import set_secret
    from jigworks.service.secrets.store import StoreError

    if from_file is not None:
        try:
            value = from_file.read_text()
        except OSError as e:
            typer.echo(f"can't read {from_file}: {e}", err=True)
            raise typer.Exit(2) from e
    else:
        if sys.stdin.isatty():
            typer.echo(f"value for {name} (then Ctrl-D):", err=True)
        value = sys.stdin.read()
    value = value.removesuffix("\n")
    binding = {
        "refs": ref,
        "events": event or ["push", "tag", "schedule"],
        "jobs": jobs,
        "workers": worker or [],
        "as": as_,
    }
    h = _home(home)
    try:
        with _audited(h):
            out = set_secret(h.config(), h, project, name, value, binding, local(), via="cli")
    except AuditUnavailable as e:
        typer.echo(f"not done: {e}", err=True)
        raise typer.Exit(1) from e
    except (StoreError, ValueError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    if json_out:
        emit_json("secret.set", out)
        return
    typer.echo(f"secret {project}/{name} set (refs: {', '.join(out['refs'])})")


@secret_app.command("rm")
def rm(
    project: Annotated[str, typer.Argument(help="The project.")],
    name: Annotated[str, typer.Argument(help="The secret's name.")],
    home: HomeOpt = None,
) -> None:
    """Remove a stored secret (one in config.yaml is removed there)."""
    from jigworks.audit import AuditUnavailable
    from jigworks.principal import local
    from jigworks.service.secrets.manage import remove_secret
    from jigworks.service.secrets.store import StoreError

    h = _home(home)
    try:
        with _audited(h):
            remove_secret(h.config(), h, project, name, local(), via="cli")
    except AuditUnavailable as e:
        typer.echo(f"not done: {e}", err=True)
        raise typer.Exit(1) from e
    except (StoreError, ValueError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    typer.echo(f"secret {project}/{name} removed")
