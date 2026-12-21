"""``hillab submit``: an existing CI job hands HIL work to a coordinator and waits
(decision 0016, section 7)."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from hillab.cli import JsonOpt, app
from hillab.cli.output import emit_json

# Exit codes, as `hillab run`'s: the run's outcome, then 4 for no result yet.
PASSED, FAILED, ERROR, INCOMPLETE, PENDING = 0, 1, 2, 3, 4
OUTCOME_EXIT = {
    "passed": PASSED,
    "failed": FAILED,
    "error": ERROR,
    "incomplete": INCOMPLETE,
    "awaiting_approval": PENDING,
}
DONE = frozenset({"passed", "failed", "incomplete", "awaiting_approval", "error"})
UNREACHABLE_FOR = 60.0  # seconds the coordinator may be unreachable while we wait


class Unreachable(Exception):
    pass


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Coordinator:
    """The few calls ``submit`` makes, over HTTP(S), with the status kept."""

    def __init__(self, url: str, credential: str):
        self.base = url.rstrip("/")
        self.credential = credential

    def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 60
    ) -> Any:
        try:
            return json.loads(self._send(method, path, body, timeout)[0] or b"{}")
        except ValueError as e:  # a non-JSON answer
            raise Unreachable(str(e)) from e

    def export(self, run_id: str, fmt: str, timeout: float = 120) -> tuple[str, bytes]:
        """A finished run through one of the coordinator's exporters (``junit``): the file's
        name and its contents."""
        data, headers = self._send("GET", f"/runs/{run_id}/export/{fmt}", None, timeout)
        disposition = headers.get("Content-Disposition") or ""
        name = disposition.partition('filename="')[2].partition('"')[0]
        return Path(name).name or f"{fmt}-{run_id}", data

    def report_archive(self, project: str | None = None, timeout: float = 600) -> bytes:
        """The coordinator's static report as a gzipped tar (``GET /report.tar.gz``), one
        project's with ``project``."""
        query = f"?project={urllib.parse.quote(project, safe='')}" if project else ""
        return self._send("GET", f"/report.tar.gz{query}", None, timeout)[0]

    def _send(
        self, method: str, path: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[bytes, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        # never on a redirect: urllib would send it to wherever the Location points
        req.add_unredirected_header("Authorization", f"Bearer {self.credential}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
                msg = payload.get("error") or payload.get("detail") or f"HTTP {e.code}"
            except ValueError:
                msg = f"HTTP {e.code}"
            raise Refused(e.code, str(msg)) from e
        except (OSError, ValueError) as e:  # URLError, timeouts, a reset, a bad URL
            raise Unreachable(str(getattr(e, "reason", e))) from e


# ------------------------------------------------------------------ where the commit comes from
def _git(cwd: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


def _gitlab_ref(env: Mapping[str, str]) -> str | None:
    """A GitLab CI job's ref: its tag, its merge request's head, or its branch."""
    if env.get("CI_COMMIT_TAG"):
        return f"refs/tags/{env['CI_COMMIT_TAG']}"
    if env.get("CI_MERGE_REQUEST_IID"):
        return f"refs/merge-requests/{env['CI_MERGE_REQUEST_IID']}/head"
    if env.get("CI_COMMIT_BRANCH"):
        return f"refs/heads/{env['CI_COMMIT_BRANCH']}"
    return None


def source_defaults(env: Mapping[str, str], cwd: Path) -> dict[str, str | None]:
    """The repo, ref and commit to submit: a GitHub Actions job's (``GITHUB_*``) or a GitLab CI
    job's (``CI_*``) when present, else the git checkout in ``cwd``. A GitLab job's checkout is
    a detached HEAD whose origin URL carries the job's token, so its own variables come first."""
    if env.get("GITLAB_CI") and env.get("CI_PROJECT_URL"):
        return {
            "repo": env["CI_PROJECT_URL"],
            "ref": _gitlab_ref(env),
            # a merged-results pipeline's CI_COMMIT_SHA is a merge commit the repo doesn't
            # hold; the merge request's own head is
            "commit": env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_SHA") or env.get("CI_COMMIT_SHA"),
        }
    if env.get("GITHUB_REPOSITORY"):
        server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        return {
            "repo": f"{server}/{env['GITHUB_REPOSITORY']}",
            "ref": env.get("GITHUB_REF") or None,
            "commit": env.get("GITHUB_SHA") or None,
        }
    return {
        "repo": _git(cwd, "remote", "get-url", "origin"),
        "ref": _git(cwd, "symbolic-ref", "-q", "HEAD"),
        "commit": _git(cwd, "rev-parse", "HEAD"),
    }


def _same_repo(a: str, b: str) -> bool:
    from hillab.util.urls import norm_url

    return norm_url(a) == norm_url(b)


# ------------------------------------------------------------------ the command
@app.command("submit")
def submit(
    url: Annotated[
        str,
        typer.Option("--url", envvar="HILLAB_URL", help="The coordinator, e.g. https://ci.example"),
    ],
    repo: Annotated[
        str | None, typer.Option("--repo", help="Repo URL; default: the CI job's, else origin.")
    ] = None,
    ref: Annotated[
        str | None, typer.Option("--ref", help="Branch or tag; default: the CI job's, else HEAD's.")
    ] = None,
    commit: Annotated[
        str | None, typer.Option("--commit", help="Commit SHA; default: the CI job's, else HEAD.")
    ] = None,
    plan: Annotated[
        str | None,
        typer.Option(
            "--plan", help="The plan's path in the repo (the coordinator's config decides)."
        ),
    ] = None,
    test: Annotated[
        list[str] | None, typer.Option("--test", "-T", help="Only these tests.")
    ] = None,
    variant: Annotated[
        list[str] | None, typer.Option("--variant", "-V", help="Only these variants.")
    ] = None,
    only: Annotated[
        list[str] | None,
        typer.Option("--only", help="Only these variant kinds: host, emulated, hardware."),
    ] = None,
    target: Annotated[
        list[str] | None, typer.Option("--target", "-t", help="Only these targets.")
    ] = None,
    builds_only: Annotated[bool, typer.Option("--builds-only", help="Only build.")] = False,
    wait: Annotated[
        bool, typer.Option("--wait/--no-wait", help="Wait for the run and exit with its result.")
    ] = True,
    timeout: Annotated[
        str | None, typer.Option("--timeout", help="Stop waiting after this long, e.g. 30m.")
    ] = None,
    junit: Annotated[
        Path | None,
        typer.Option(
            "--junit", help="Write the finished run's results here as JUnit XML.", dir_okay=False
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Start a run on a coordinator and wait for its gate.

    Authenticates with HILLAB_TOKEN (a token with the submit scope), else the session from
    `hillab login`. Exit code, as `hillab run`'s: 0 passed, 1 failed, 2 error or a usage
    error, 3 incomplete (the lab's fault), 4 no result yet: timed out, the coordinator
    unreachable, or waiting for approval. A `--junit` file that can't be fetched is
    a warning: the exit code is still the run's.
    """
    from hillab.sched.client import DaemonError, check_transport, credential_for
    from hillab.util.timefmt import parse_duration

    out: dict[str, Any] = {"url": url}

    def finish(code: int, message: str | None = None) -> NoReturn:
        if message:
            out["message"] = message
            if not json_out:
                typer.echo(message, err=True)
        out["exit_code"] = code
        if json_out:
            emit_json("submit", out, ok=code == PASSED)
        raise typer.Exit(code)

    deadline: float | None = None
    if timeout is not None:
        try:
            deadline = time.monotonic() + parse_duration(timeout)
        except ValueError as e:
            finish(ERROR, str(e))
    if junit is not None and not wait:
        finish(ERROR, "--junit needs --wait: the file is written once the run is done")
    kinds = list(only) if only else None
    if kinds and not set(kinds) <= {"host", "emulated", "hardware"}:
        finish(ERROR, "--only takes host, emulated or hardware")
    credential = credential_for(url)
    if not credential:
        finish(
            ERROR,
            f"no credentials for {url}: set HILLAB_TOKEN or run `hillab login --url {url}`",
        )
    try:
        warning = check_transport(url, credential)
    except DaemonError as e:
        finish(ERROR, str(e))
    if warning:
        typer.echo(warning, err=True)

    src = source_defaults(os.environ, Path.cwd())
    if repo is None:
        repo = src["repo"]
    elif not (src["repo"] and _same_repo(repo, src["repo"])):
        src = {"repo": None, "ref": None, "commit": None}  # another repo: nothing to default from
    if not repo:
        finish(ERROR, "give --repo (no GitHub Actions or GitLab CI environment, no git origin)")
    if commit is None and ref is None:
        ref, commit = src["ref"], src["commit"]
    out.update(repo=repo, ref=ref, commit=commit)
    from hillab.util.ci import ci_job_url

    try:
        ci_url = ci_job_url(os.environ)
    except ValueError as e:
        ci_url = None
        typer.echo(f"warning: the run won't link to its CI job: {e}", err=True)
    if ci_url:
        out["ci_url"] = ci_url

    filters = {
        "tests": test or None,
        "variants": variant or None,
        "kinds": kinds,
        "targets": target or None,
        "builds_only": builds_only,
    }
    body: dict[str, Any] = {
        "repo": repo,
        "ref": ref,
        "commit": commit,
        "plan": plan,
        "ci_url": ci_url,
    }
    body["filters"] = {k: v for k, v in filters.items() if v}
    body = {k: v for k, v in body.items() if v is not None}
    co = Coordinator(url, credential)
    try:
        try:
            started = _post_submit(co, body)
        except Refused as e:
            if e.status not in (404, 405):
                raise
            # A coordinator from before `hillab submit`: today's POST /runs, event manual.
            if plan is not None:
                finish(ERROR, "this coordinator doesn't take --plan; drop it")
            body.pop("plan", None)
            body.pop("ci_url", None)
            started = co.call("POST", "/runs", {**body, "event": "manual"})
            started.setdefault("event", "manual")
    except Refused as e:
        finish(ERROR, f"refused ({e.status}): {e}")
    except Unreachable as e:
        finish(PENDING, f"coordinator unreachable at {url}: {e}")
    run_id = started["run_id"]
    run_url = f"{co.base}/runs/{run_id}"
    out.update(run_id=run_id, run_url=run_url, event=started.get("event"))
    if not json_out:
        typer.echo(f"submitted run {run_id}: {run_url}")
    if not wait:
        finish(PASSED)

    from hillab.cli.run import human_listener

    listener = None if json_out else human_listener
    try:
        record = _follow(co, run_id, deadline, listener)
    except TimeoutError:
        finish(PENDING, f"timed out waiting for run {run_id}; it goes on: {run_url}")
    except Unreachable as e:
        finish(PENDING, f"lost the coordinator while waiting for run {run_id}: {e}")
    except Refused as e:
        finish(ERROR, f"refused ({e.status}) while waiting for run {run_id}: {e}")
    outcome = record.get("outcome")
    out.update(outcome=outcome, trust=record.get("trust"), run=record)
    if junit is not None:
        _write_export(co, run_id, "junit", junit, out, json_out)
    code = OUTCOME_EXIT.get(outcome or "", ERROR)
    message = None
    if outcome == "awaiting_approval":
        message = f"run {run_id} is untrusted and waits for approval (hillab approve)"
    elif outcome == "error" and record.get("message"):
        message = f"run {run_id}: {str(record['message']).strip().splitlines()[-1]}"
    finish(code, message)


def _post_submit(co: Coordinator, body: dict[str, Any]) -> Any:
    """POST /submit; to a coordinator from before runs linked to their CI job (it refuses the
    field it doesn't know), again without the link."""
    try:
        return co.call("POST", "/submit", body)
    except Refused as e:
        if e.status != 422 or "ci_url" not in body or "ci_url" not in str(e):
            raise
        return co.call("POST", "/submit", {k: v for k, v in body.items() if k != "ci_url"})


def _write_export(
    co: Coordinator, run_id: str, fmt: str, path: Path, out: dict[str, Any], json_out: bool
) -> None:
    """The run through the coordinator's exporter, to ``path``. A failure is a warning: the
    run's result is what the exit code says."""
    try:
        _, data = co.export(run_id, fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except (Refused, Unreachable, OSError) as e:
        why = f"refused ({e.status}): {e}" if isinstance(e, Refused) else str(e)
        out[f"{fmt}_error"] = why
        typer.echo(f"warning: no {fmt} file for run {run_id}: {why}", err=True)
        return
    out[fmt] = str(path)
    if not json_out:
        typer.echo(f"{fmt}: {path}")


def _remaining(deadline: float | None) -> float:
    if deadline is None:
        return float("inf")
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _follow(co: Coordinator, run_id: str, deadline: float | None, listener: Any) -> dict[str, Any]:
    """Stream the run's events until it's done (as ``hillab run`` does through a local
    daemon), then return its record. Without events (a coordinator restarted since), poll the
    record. Rides out short outages; raises TimeoutError at ``deadline``."""
    after = 0
    events = True
    down_since: float | None = None
    while True:
        wait = min(10.0, max(1.0, _remaining(deadline)))
        try:
            if events:
                try:
                    res = co.call(
                        "GET", f"/runs/{run_id}/events?after={after}&wait={wait:.0f}", timeout=45
                    )
                except Refused as e:
                    if e.status != 404:
                        raise
                    events = False
                    continue
                for ev in res["events"]:
                    if listener is not None:
                        listener(ev["kind"], ev["data"])
                after = res["next"]
                if res["done"]:
                    return co.call("GET", f"/runs/{run_id}")
            else:
                record = co.call("GET", f"/runs/{run_id}")
                if record.get("outcome") in DONE:
                    return record
                time.sleep(min(3.0, _remaining(deadline)))
            down_since = None
        except Unreachable:
            now = time.monotonic()
            down_since = down_since or now
            if now - down_since > UNREACHABLE_FOR:
                raise
            time.sleep(min(2.0, _remaining(deadline)))
