"""``hillab import junit``: results a team's own CI ran, into HIL Lab's history, flaky
detection, report and gates (``records/importer.py``)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json

import_app = typer.Typer(
    help="Bring in test results that ran outside HIL Lab.", no_args_is_help=True
)
app.add_typer(import_app, name="import")

Finish = Callable[..., NoReturn]  # the command's way out: exit code, message
WRITER_WAIT = 120.0  # seconds a local import waits for another one to finish


@import_app.command("junit")
def junit(
    files: Annotated[
        list[Path] | None,
        typer.Argument(help="JUnit XML files.", exists=True, dir_okay=False, readable=True),
    ] = None,
    plan: Annotated[
        str, typer.Option("--plan", "-p", help="The plan name the results go under.")
    ] = "",
    target: Annotated[
        str | None, typer.Option("--target", "-t", help="The board or target they ran on.")
    ] = None,
    variant: Annotated[
        str, typer.Option("--variant", "-V", help="The variant name: how they ran.")
    ] = "ci",
    test: Annotated[
        str | None,
        typer.Option(
            "--test", "-T", help="The test id for every suite; default: each suite's name."
        ),
    ] = None,
    label: Annotated[
        list[str] | None,
        typer.Option("--label", "-l", help="A label for every job, key=value (owner, severity)."),
    ] = None,
    run_key: Annotated[
        str | None,
        typer.Option(
            "--run-key",
            help="Import into the open run with this key: CI jobs that share it share a run.",
        ),
    ] = None,
    close: Annotated[
        bool, typer.Option("--close", help="Close the run and judge its gate after this import.")
    ] = False,
    url: Annotated[
        str | None,
        typer.Option("--url", envvar="HILLAB_URL", help="A coordinator; default: this home."),
    ] = None,
    repo: Annotated[
        str | None, typer.Option("--repo", help="Repo URL; default: the CI job's, else origin.")
    ] = None,
    ref: Annotated[
        str | None, typer.Option("--ref", help="Branch or tag; default: the CI job's, else HEAD's.")
    ] = None,
    commit: Annotated[
        str | None, typer.Option("--commit", help="Commit SHA; default: the CI job's, else HEAD.")
    ] = None,
    event: Annotated[
        str | None,
        typer.Option("--event", help="push, pr or manual; default: from the ref."),
    ] = None,
    known_issues: Annotated[
        Path | None,
        typer.Option(
            "--known-issues",
            help="A YAML file whose known_issues: list mutes known failures (a plan file will do).",
            exists=True,
            dir_okay=False,
            readable=True,
        ),
    ] = None,
    root: Annotated[
        Path | None,
        typer.Option(
            "--dir",
            help="Files the XML names must be under this directory; default: the current one.",
            file_okay=False,
        ),
    ] = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Import JUnit XML results from your own CI into a run.

    Each <testsuite> becomes a job of the run, and each <testcase> a case. <failure> is
    failed, <skipped> is skipped, and <error> is broken. The suites' output, and files a case
    names with [[ATTACHMENT|path]] or an attachment property, come in as attachments.

    Without --run-key the run is closed when this import ends. With it, CI jobs that pass
    the same key import into one run, and the run stays open until `--run-key KEY --close`
    (no files needed) or until the coordinator has had no file for imports.close_after.

    --known-issues FILE reads the file's known_issues: list, as a plan has it: a failure an
    entry matches is recorded failed and muted, and the run's gate counts it neither way.

    Exit code: once the run is closed, its outcome (0 passed, 1 failed, 3 incomplete); 0
    while it stays open; 2 for a bad file or a refusal; 4 when the coordinator can't be
    reached.
    """
    from hillab.cli.submit import OUTCOME_EXIT, _same_repo, source_defaults
    from hillab.records.importer import ImportRequest, read_files

    out: dict[str, Any] = {}

    def finish(code: int, message: str | None = None) -> NoReturn:
        if message:
            out["message"] = message
            if not json_out:
                typer.echo(message, err=True)
        out["exit_code"] = code
        if json_out:
            emit_json("import.junit", out, ok=code == 0)
        raise typer.Exit(code)

    if not plan:
        finish(2, "give the plan name the results go under (--plan)")
    paths = list(files or [])
    if not paths and not (close and run_key):
        finish(2, "give a JUnit XML file, or --run-key KEY --close to close a run")
    if paths and not target:
        finish(2, "give the target the results ran on (--target)")
    labels: dict[str, str] = {}
    for item in label or []:
        k, eq, v = item.partition("=")
        if not eq or not k:
            finish(2, f"--label takes key=value, not {item!r}")
        labels[k.strip()] = v.strip()
    mutes = _known_issues(known_issues, finish) if known_issues is not None else []

    src = source_defaults(os.environ, Path.cwd())
    if repo is None:
        repo = src["repo"]
    elif not (src["repo"] and _same_repo(repo, src["repo"])):
        src = {"repo": None, "ref": None, "commit": None}  # another repo: nothing to default from
    if commit is None and ref is None:
        ref, commit = src["ref"], src["commit"]
    from hillab.util.ci import ci_job_url

    try:  # the CI job's link, as `hillab submit` reads it: the run links back to it
        ci_url = ci_job_url(os.environ)
    except ValueError as e:
        ci_url = None
        typer.echo(f"warning: the run won't link to its CI job: {e}", err=True)
    try:
        read, warnings = read_files(paths, root or Path.cwd())
    except ValueError as e:
        finish(2, str(e))
    for w in warnings:
        typer.echo(f"warning: {w}", err=True)
    out.update(repo=repo, ref=ref, commit=commit, warnings=warnings)

    base: dict[str, Any] = {
        "plan": plan,
        "target": target,
        "variant": variant,
        "test": test,
        "labels": labels,
        "run_key": run_key,
        "repo": repo,
        "ref": ref,
        "commit": commit,
        "event": event,
        "ci_url": ci_url,
        "known_issues": mutes,
    }
    # one request per suite (each within the coordinator's body limit), the last one closing
    # the run when asked, or when no key lets another job add to it
    batches = [(name, s) for name, suites in read for s in suites]
    if paths and not batches:
        finish(2, "the files hold no <testsuite>")
    shut = close or run_key is None
    try:
        requests = [
            ImportRequest.model_validate(
                {
                    **base,
                    "source": name,
                    "suites": [s],
                    "close": shut and i == len(batches) - 1,
                }
            )
            for i, (name, s) in enumerate(batches)
        ] or [ImportRequest.model_validate({**base, "close": True})]
    except ValueError as e:
        finish(2, f"can't import: {e}")

    send = _remote(url, finish) if url else _local(home, finish)
    results: list[dict[str, Any]] = []
    run_id: str | None = None
    for req in requests:
        if run_id is not None:
            req.run_id = run_id
        res = send(req)
        run_id = res["run_id"]
        results.append(res)
    last = results[-1]
    jobs = [j for r in results for j in r["jobs"]]
    out.update(
        run_id=last["run_id"],
        closed=last["closed"],
        outcome=last["outcome"],
        jobs=jobs,
        gates=last["gates"],
    )
    if url:
        out["run_url"] = f"{url.rstrip('/')}/runs/{last['run_id']}"
    if not json_out:
        _print(out)
    code = OUTCOME_EXIT.get(last["outcome"], 2) if last["closed"] else 0
    finish(code)


def _known_issues(path: Path, finish: Finish) -> list[dict[str, Any]]:
    """The file's ``known_issues:`` entries, checked as a plan's are, ready to send."""
    from pydantic import ValidationError

    from hillab.plan.models import KnownIssue
    from hillab.records.importer import KNOWN_ISSUES_MAX
    from hillab.util.yamlio import YamlError, load_yaml

    try:
        loaded = load_yaml(path)
    except (YamlError, OSError, UnicodeDecodeError) as e:
        finish(2, f"--known-issues: {e if isinstance(e, YamlError) else f'{path}: {e}'}")
    if loaded.lint:
        finish(2, f"--known-issues: {loaded.lint[0]}")
    entries = loaded.data.get("known_issues") if isinstance(loaded.data, dict) else None
    if not isinstance(entries, list):
        finish(2, f"--known-issues: {path} has no known_issues: list at its top level")
    if len(entries) > KNOWN_ISSUES_MAX:
        finish(2, f"--known-issues: {path} has {len(entries)} entries; at most {KNOWN_ISSUES_MAX}")
    out: list[dict[str, Any]] = []
    for i, entry in enumerate(entries):
        try:
            issue = KnownIssue.model_validate(entry)
        except ValidationError as err:
            e = err.errors()[0]
            loc = ("known_issues", i, *e["loc"])
            line = loaded.line_for(loc)
            where = f"{path}:{line}" if line else str(path)
            field = ".".join(str(p) for p in loc)
            msg = str(e["msg"]).removeprefix("Value error, ")
            finish(2, f"--known-issues: {where}: {field}: {msg}")
        if issue.expired():
            typer.echo(
                f"warning: --known-issues: {issue.test} ({issue.issue}) expired on "
                f"{issue.expires}: it mutes nothing",
                err=True,
            )
        out.append(issue.model_dump(mode="json"))
    return out


def _print(out: dict[str, Any]) -> None:
    if out["jobs"]:
        n = len(out["jobs"])
        typer.echo(f"imported {n} job{'s' if n != 1 else ''} into run {out['run_id']}")
    for j in out["jobs"]:
        flaky = " (flaky)" if j["flaky"] else ""
        muted = f" (muted: {j['muted']})" if j.get("muted") else ""
        typer.echo(f"  {j['status']:<8} {j['key']}{flaky}{muted}")
    if out["closed"]:
        typer.echo(f"run {out['run_id']} closed: {out['outcome']}")
        for g in out["gates"]:
            typer.echo(f"  gate {g['id']}: {g['result']}  {'; '.join(g.get('details') or [])}")
    else:
        typer.echo(f"run {out['run_id']} stays open for more results (--close ends it)")
    if out.get("run_url"):
        typer.echo(out["run_url"])


def _remote(url: str, finish: Finish) -> Any:
    """Send each request to a coordinator."""
    from hillab.cli.submit import ERROR, PENDING, Coordinator, Refused, Unreachable
    from hillab.sched.client import DaemonError, check_transport, credential_for

    credential = credential_for(url)
    if not credential:
        finish(
            ERROR, f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`"
        )
    try:
        warning = check_transport(url, credential)
    except DaemonError as e:
        finish(ERROR, str(e))
    if warning:
        typer.echo(warning, err=True)
    co = Coordinator(url, credential or "")

    def send(req: Any) -> dict[str, Any]:
        try:
            return co.call("POST", "/imports/junit", req.model_dump(mode="json"), timeout=300)
        except Refused as e:
            if e.status in (404, 405) and "run" not in str(e):
                finish(ERROR, "this coordinator doesn't take imports: upgrade it")
            finish(ERROR, f"refused ({e.status}): {e}")
        except Unreachable as e:
            finish(PENDING, f"coordinator unreachable at {url}: {e}")

    return send


def _local(home: Path | None, finish: Finish) -> Any:
    """Import into this home: through its daemon when one is running, else as its writer
    (waiting for another import's turn)."""
    from hillab.home import Home
    from hillab.sched.client import DaemonClient, DaemonError

    h = Home.resolve(home).ensure()
    client = DaemonClient(h)
    if client.alive():

        def via_daemon(req: Any) -> dict[str, Any]:
            try:
                return client.post("/imports/junit", req.model_dump(mode="json"), timeout=300)
            except DaemonError as e:
                finish(2, str(e))

        return via_daemon

    def here(req: Any) -> dict[str, Any]:
        from hillab.records.importer import ImportRefused, apply_import
        from hillab.records.index import Index
        from hillab.records.writer import ResultsTree

        writer = _writer(h, finish)
        try:
            index = Index(h.index_location)
            try:
                res = apply_import(ResultsTree(h.results), index, req)
            except ImportRefused as e:
                finish(2, str(e))
            if res.closed:
                _report(h, index)
            return res.json()
        finally:
            writer.release()

    return here


def _writer(h: Any, finish: Finish) -> Any:
    """The home's writer lock, once another import (or run) lets go of it."""
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    deadline = time.monotonic() + WRITER_WAIT
    while True:
        try:
            return WriterLock(h).acquire("hillab import")
        except WriterBusy as e:
            # another writer: wait for it; a store that isn't this home's won't change
            if type(e) is not WriterBusy or time.monotonic() > deadline:
                finish(2, str(e))
            time.sleep(0.2)


def _report(h: Any, index: Any) -> None:
    """The report again after a closed import, as after a run (``report.auto``)."""
    config = h.config()
    if not config.report.auto:
        return
    try:
        from hillab.report.generate import generate

        out = config.report.out
        generate(h, index, config, out=Path(out).expanduser() if out else None)
    except Exception as e:
        typer.echo(f"warning: report: {e}", err=True)
