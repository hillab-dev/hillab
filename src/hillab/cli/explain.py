"""``hillab explain``: the evidence behind a job that didn't pass (report/explain.py)."""

from __future__ import annotations

import urllib.parse
from typing import Annotated

import typer

from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.history import UrlOpt, _fail, _local_home, _remote
from hillab.cli.output import emit_json


@app.command("explain")
def explain_cmd(
    job_id: Annotated[str, typer.Argument(help="A job id (j_...), from a report or status.")],
    attempt: Annotated[
        int | None,
        typer.Option("--attempt", min=1, help="This attempt. Default: the last that didn't pass."),
    ] = None,
    lines: Annotated[
        int, typer.Option("--lines", min=1, max=500, help="Lines to show of each log.")
    ] = 60,
    url: UrlOpt = None,
    home: HomeOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Show the evidence behind a job that didn't pass: the failing phase, measurements and
    cases, the diagnoses, the console around the failure, the last comparable pass and what
    changed since.

    It reports what was recorded, and doesn't guess at a cause.
    """
    from hillab.report.explain import as_text, explain

    if url is not None:
        path = f"/jobs/{urllib.parse.quote(job_id, safe='')}/explain"
        data = _remote(url, path, {"attempt": attempt, "lines": lines})
    else:
        from hillab.records.writer import ResultsTree

        index, config, where = _local_home(home)
        got = explain(
            index, config, ResultsTree(where.results), job_id, attempt=attempt, lines=lines
        )
        if got is None:
            _fail(f"no job {job_id}" + (f" with an attempt {attempt}" if attempt else ""))
        data = got.model_dump(mode="json")
    if json_out:
        emit_json("explain", data)
        return
    for line in as_text(data):
        typer.echo(line)
