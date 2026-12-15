"""The daemon's HTTP API (decisions D4, D13, D14).

One FastAPI app per listener: on the Unix socket every request is the daemon's own user (no
token); on TCP each request needs a bearer token whose scopes allow it, and may only run repos
the daemon is configured for (a repo URL or local path is code to run).

The OpenAPI document (``/openapi.json``) is generated from these models and committed under
``schemas/`` like the other formats.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from jigworks import __version__
from jigworks.api import visibility
from jigworks.api.tokens import TokenStore
from jigworks.audit import AuditUnavailable
from jigworks.integrations import webhooks
from jigworks.principal import Principal, from_token
from jigworks.principal import local as local_principal
from jigworks.records.models import RunRecord, TestRecord
from jigworks.remote.tunnel import add_tunnel_route
from jigworks.service.auth import policy
from jigworks.service.auth.policy import restricted
from jigworks.service.auth.sessions import COOKIE, SESSION_PREFIX
from jigworks.service.workers.proxy import add_station_proxy

if TYPE_CHECKING:
    from jigworks.sched.daemon import Daemon

from jigworks.sched.engine import Priority

# ------------------------------------------------------------------ models
# A commit is hex; a ref is what git names one. Neither may look like an option to git. Shared by
# POST /runs and POST /submit.
COMMIT = r"^[0-9a-fA-F]{7,64}$"
REF = r"^[A-Za-z0-9_][A-Za-z0-9_./+@-]{0,254}$"


class FiltersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tests: list[str] | None = None
    variants: list[str] | None = None
    kinds: list[str] | None = None
    targets: list[str] | None = None
    builds_only: bool = False


class AgentAdopt(BaseModel):
    """`jigworks agent adopt`: the token the agent registers with."""

    token: str = Field(description="The token's name or id, as `jigworks token list` shows it")


class AgentRegistration(BaseModel):
    """What `jigworks agent` sends to register (and to heartbeat)."""

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
    # where the coordinator reaches the agent's API; "tunnel" for an agent that dials out
    # (decision D39): its URL is then its tunnel's port on the coordinator
    url: str = Field(pattern=r"^(https?://|tunnel$)")
    key: str = Field(min_length=16)
    # It accepts secrets for trusted attempts (decision 0016): not if it sandboxes trusted runs,
    # takes only untrusted ones or was started with --no-secrets.
    secrets: bool = False
    protocol: int = 1
    version: str = ""
    stations: list[dict[str, Any]] = []
    leases: dict[str, str] = {}
    busy: list[str] = []
    profile: dict[str, Any] = {}  # its host (decision 0009); older agents send none
    builds: list[str] = []  # a build agent's systems (decision 0011)
    holds: list[str] = []  # and the Yocto work dirs it has
    runs: list[str] = []  # a worker's other jobs: tests, sims (decision 0015)
    sandbox: str | None = None  # its sandbox's engine: it takes untrusted work
    untrusted_only: bool = False  # and nothing else


class SubmitRequest(BaseModel):
    """Start a run: a configured repo at a ref or commit (or, over the Unix socket only, a
    local plan directory)."""

    model_config = ConfigDict(extra="forbid")
    repo: str | None = Field(None, description="Repo URL; over TCP one of the daemon's repos")
    ref: str | None = Field(None, pattern=REF)
    commit: str | None = Field(None, pattern=COMMIT)
    event: str = Field("manual", description="Over TCP always manual (another is refused)")
    filters: FiltersIn = Field(default_factory=FiltersIn)
    station: str | None = None
    priority: Priority = "interactive"
    trigger: Literal["manual", "api", "hook"] | None = Field(
        None, description="hook: a git post-receive hook (jigworks enqueue); over TCP always api"
    )
    requested_by: str | None = Field(None, description="Set from the token over TCP")
    project: str | None = None
    plan_root: str | None = Field(None, description="Local plan directory (Unix socket only)")
    inventory: str | None = Field(None, description="Local inventory path (Unix socket only)")


class SubmitResponse(BaseModel):
    run_id: str


class RunEvents(BaseModel):
    events: list[dict[str, Any]]
    next: int
    done: bool


class StationOut(BaseModel):
    id: str
    state: str
    health: float | None = None
    owner: str | None = None
    labels: dict[str, Any] = Field(default_factory=dict)


class HookResult(BaseModel):
    action: Literal["poll", "ignored", "pong"]
    repo: str | None = None
    reason: str | None = None


class ByRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    by: str | None = None  # Unix socket only; over TCP it's the token's name


class DrainRequest(ByRequest):
    reason: str = Field("", max_length=500)


class LeaseRequest(ByRequest):
    selector: str = Field(description="A station id, or labels: board=nrf52840dk[,k=v]")
    seconds: float = Field(1800, gt=0, le=24 * 3600, description="How long; at most a day")


class ReproRequest(ByRequest):
    station: str | None = None
    any_station: bool = False


class ApproveRequest(BaseModel):
    commit: str = Field(min_length=7, max_length=40, description="SHA (or a 7+ digit prefix)")
    repo: str | None = Field(
        None, description="The repo the commit waits in; needed if it waits in more than one"
    )
    by: str | None = None  # Unix socket only; over TCP it's the token's name


class OverrideRequest(BaseModel):
    """Publish a lab-blocked run as success. Refused unless every non-passing job has only
    station diagnoses."""

    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1)
    by: str | None = Field(None, description="Who decided; set from the token over TCP")


class Ok(BaseModel):
    ok: bool = True


API_VERSION = "1"


# ------------------------------------------------------------------ app
def openapi_document() -> str:
    """The OpenAPI document as committed in ``schemas/openapi.json`` (TCP listener's view)."""
    from types import SimpleNamespace

    stub: Any = SimpleNamespace(home=SimpleNamespace(tokens=Path("/nonexistent/tokens.json")))
    doc = create_app(stub, tcp=True).openapi()
    doc["info"]["description"] = doc["info"]["description"].split(" Served by")[0]
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def create_app(daemon: Daemon, *, tcp: bool) -> FastAPI:
    app = FastAPI(
        title="Jigworks",
        version=API_VERSION,
        description=(
            "The Jigworks daemon API. Over TCP, send `Authorization: Bearer <token>`. "
            f"Served by jigworks {__version__}."
        ),
    )
    store = TokenStore(daemon.home.tokens)

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": str(exc.errors())}, status_code=422)

    @app.exception_handler(AuditUnavailable)
    async def _audit_down(_: Request, exc: AuditUnavailable) -> JSONResponse:
        return JSONResponse({"error": f"audit_unavailable: {exc}"}, status_code=503)

    @app.exception_handler(policy.Forbidden)
    async def _forbidden(_: Request, exc: policy.Forbidden) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=403)

    socket_user = local_principal()

    def refused_at(request: Request) -> tuple[Any, str | None, str | None]:
        """The audit subject, lab and project a refused request names in its path, if any."""
        from jigworks.audit import Subject

        params = request.path_params
        lab: str | None = None
        project: str | None = params.get("project")
        subject: Any = None
        try:
            if "run_id" in params:
                subject = Subject("run", params["run_id"])
                path = daemon.home.results / "runs" / params["run_id"] / "run.json"
                if "/" not in params["run_id"] and path.is_file():
                    project = daemon.config.project_of(json.loads(path.read_text()).get("repo"))
            elif "station_id" in params:
                sid = params["station_id"].replace("~", "/")
                subject, lab = Subject("station", sid), daemon.station_lab(sid)
            elif "session_id" in params:
                subject = Subject("session", params["session_id"])
            elif project is not None and "name" in params:
                subject = Subject("secret", f"{project}/{params['name']}")
        except Exception as e:  # best effort: the refusal stands without them
            logging.getLogger("jigworks.api").debug("a refusal's subject: %s", e)
        return subject, lab, project

    def need(action: str, refused: str | None = "") -> Callable[[Request], Principal]:
        """The caller, if it may do ``action`` somewhere (decision 0016, section 4.4): the Unix
        socket's user, a token (its scope, as before), or a person's session. The route then
        checks the run, job, station or lease it loads.

        A refusal (401, 403) of a request that changes something is audited as ``refused``
        (``outcome: refused``), by default as the action's required kind
        (``policy.refused_as``); ``refused`` names another kind, None: not audited."""
        scope_name = policy.ACTION_SCOPE[action]

        def check(request: Request) -> Principal:
            if not tcp:
                return socket_user
            caller: list[Principal] = []
            try:
                return authorize(request, caller)
            except HTTPException as e:
                kind = policy.refused_as(action, request.method) if refused == "" else refused
                if kind:
                    from jigworks.audit import SYSTEM

                    subject, lab, project = refused_at(request)
                    policy.audit_refused(
                        kind,
                        caller[0] if caller else SYSTEM,
                        subject,
                        project,
                        str(e.detail),
                        lab=lab,
                        client_addr=request.client.host if request.client else None,
                    )
                raise

        def authorize(request: Request, caller: list[Principal]) -> Principal:
            auth = request.headers.get("authorization")
            bearer = ""
            if auth is not None:
                # a header that's there must be a usable bearer: never fall through to the
                # cookie (which would skip its CSRF check, a header-less browser request's)
                scheme, _, cred = auth.strip().partition(" ")
                bearer = cred.strip()
                if scheme.lower() != "bearer" or not bearer:
                    raise HTTPException(
                        401, "a valid token is required (Authorization: Bearer ...)"
                    )
            p: Principal | None = None
            sessions = getattr(daemon, "sessions", None)
            if bearer.startswith(SESSION_PREFIX) or (not bearer and request.cookies.get(COOKIE)):
                p = sessions.resolve(request, bearer or None) if sessions is not None else None
                if p is not None and sessions is not None:
                    caller.append(p)
                    why = sessions.check_csrf(request, p, via_bearer=bool(bearer))
                    if why:
                        raise HTTPException(403, why)
            elif bearer:
                entry = store.check(bearer)
                p = from_token(entry) if entry is not None else None
            if p is None:
                raise HTTPException(401, "a valid token is required (Authorization: Bearer ...)")
            if not caller:
                caller.append(p)
            if p.kind == "person":  # sensitive actions need a recent login (0016, 3.3)
                from jigworks.service.auth.sessions import require_fresh

                require_fresh(p, action, daemon.config)
            if not policy.may(p, action):
                if p.kind == "token":
                    raise HTTPException(403, f"token {p.name!r} lacks scope {scope_name!r}")
                raise HTTPException(403, f"{p.name} may not {action}")
            return p

        check.scope = scope_name  # type: ignore[attr-defined]  # for the OpenAPI document
        check.action = action  # type: ignore[attr-defined]
        return check

    read = Depends(need("read"))
    submit_scope = Depends(need("submit"))
    rerun_scope = Depends(need("rerun"))
    lease_scope = Depends(need("lease"))
    approve_scope = Depends(need("approve"))
    override_scope = Depends(need("override"))
    operate_scope = Depends(need("station.operate"))  # a refusal: station.drained
    undrain_scope = Depends(need("station.operate", refused="station.returned"))
    requalify_scope = Depends(need("station.operate", refused="station.requalified"))
    agent_scope = Depends(need("agent.register"))
    shutdown_scope = Depends(need("shutdown"))

    def results() -> Path:
        return daemon.home.results / "runs"

    def run_json(run_id: str) -> dict[str, Any]:
        path = results() / run_id / "run.json"
        if "/" in run_id or not path.exists():
            raise HTTPException(404, "no such run")
        return json.loads(path.read_text())

    def job_row(job_id: str) -> dict[str, Any]:
        assert daemon.index is not None
        row = daemon.index.job(job_id)
        if row is None:
            raise HTTPException(404, "no such job")
        return row

    def attempt_dir(job: dict[str, Any], attempt: int | None) -> tuple[Path, int]:
        n = attempt or int(job.get("attempts") or 1)
        d = results() / job["run_id"] / "jobs" / job["id"] / "attempts" / str(n)
        if not (d / "record.json").exists():
            raise HTTPException(404, f"job {job['id']} has no attempt {n}")
        return d, n

    # Labs and projects (decision 0014): what a restricted token may act on --------------------
    def forbid(token: Principal, what: str) -> HTTPException:
        return HTTPException(403, f"{token.kind} {token.name!r} may not act on {what}")

    def station_lab(token: Principal, station_id: str, action: str, audit: str = "") -> str:
        """The station's id, after checking the caller may do ``action`` in its lab (404: no
        station). ``audit``: the event kind a refusal is recorded as (``outcome: refused``)."""
        sid = station_id.replace("~", "/")
        lab = daemon.station_lab(sid)
        if lab is None:
            raise HTTPException(404, f"no station {station_id}")
        if not policy.may(token, action, lab=lab, config=daemon.config):
            err = forbid(token, f"lab {lab!r}")
            if audit:
                from jigworks.audit import Subject

                policy.audit_refused(
                    audit, token, Subject("station", sid), None, str(err.detail), lab=lab
                )
            raise err
        return sid

    # What a token sees (api/visibility.py): its labs' stations, leases and agents; its
    # projects' runs whole, and of other runs the jobs that ran on its labs' stations.
    def visible_jobs(token: Principal, run: dict[str, Any]) -> set[str] | None:
        """The run's jobs the token may see: None for all of them."""
        if policy.may(token, "read", project=visibility.project_of(daemon, run)):
            return None
        assert daemon.index is not None
        return {
            j["id"]
            for j in daemon.index.jobs(run.get("run_id") or run["id"])  # a record, or an index row
            if visibility.sees_job_on_station(daemon, token, j.get("station_id"))
        }

    def visible_run(token: Principal, run_id: str) -> tuple[dict[str, Any], set[str] | None]:
        run = run_json(run_id)
        jobs = visible_jobs(token, run)
        if jobs is not None and not jobs:
            raise HTTPException(404, "no such run")  # one it can't see: as if it weren't there
        return run, jobs

    def check_job(token: Principal, row: dict[str, Any]) -> None:
        run = run_json(row["run_id"])
        if policy.may(
            token, "read", project=visibility.project_of(daemon, run)
        ) or visibility.sees_job_on_station(daemon, token, row.get("station_id")):
            return
        raise HTTPException(404, "no such job")

    def check_project(token: Principal, run: dict[str, Any], action: str) -> None:
        project = visibility.project_of(daemon, run)
        if not policy.may(token, action, project=project, config=daemon.config):
            raise forbid(token, f"project {project!r}" if project else "a local directory's runs")

    # -------------------------------------------------------------- reads
    @app.get("/status")
    def status(token: Principal = read) -> dict[str, Any]:
        """The queue, running jobs, stations, active leases and agents (those the token sees)."""
        st = daemon.status()
        if not restricted(token):
            return st

        def run_visible(row: dict[str, Any]) -> bool:
            req = json.loads(row.get("request") or "{}")
            return policy.may(token, "read", project=daemon.config.project_of(req.get("repo")))

        def share_seen(v: dict[str, Any]) -> dict[str, Any]:
            """A project's share, on the labs the token sees only (as the stations list)."""
            labs = {
                lab: s
                for lab, s in v["labs"].items()
                if policy.may(token, "read", lab=lab, config=daemon.config)
            }
            return {**v, "labs": labs, "usage_s": round(sum(labs.values()), 1)}

        from jigworks.sched.projects import LOCAL

        queue = [q for q in st["queue"] if run_visible(q)]
        shown = {q["run_id"] for q in queue}
        out: dict[str, Any] = {
            "queue": queue,
            "running": [r for r in st["running"] if r in shown],
            "stations": {
                s: v for s, v in st["stations"].items() if visibility.sees_station(daemon, token, s)
            },
            "leases": [
                x
                for x in st["leases"]
                if visibility.sees_station(daemon, token, x.get("station_id"))
            ],
            "agents": {
                n: a
                for n, a in st["agents"].items()
                if token.labs is None
                or any(visibility.sees_station(daemon, token, s) for s in a["stations"])
            },
        }
        if "share" in st:  # the fairshare plug-in's
            out["share"] = {
                **st["share"],
                "projects": {
                    name: share_seen(v)
                    for name, v in st["share"]["projects"].items()
                    if policy.may(token, "read", project=None if name == LOCAL else name)
                },
            }
        return out

    @app.get("/runs")
    def runs(
        limit: int = Query(50, le=500),
        project: str | None = None,
        token: Principal = read,
    ) -> list[dict[str, Any]]:
        """Recent runs, newest first (those the token sees). ``project``: a policy project's
        runs (its repos'), not a plan's name."""
        assert daemon.index is not None
        from jigworks.records.history import repos_of

        repos = repos_of(daemon.index, daemon.config, project) if project else None
        if not restricted(token):
            return daemon.index.runs(limit=limit, repos=repos)
        out = []
        for row in daemon.index.runs(limit=500, repos=repos):
            if visible_jobs(token, row) != set():
                out.append(row)
            if len(out) >= limit:
                break
        return out

    @app.get("/runs/{run_id}", response_model=RunRecord)
    def run(run_id: str, token: Principal = read) -> dict[str, Any]:
        """A run record: outcome, jobs, gates. A token that sees only some of its jobs (a lab's
        admin) gets those, and no gates."""
        rec, jobs = visible_run(token, run_id)
        if jobs is None:
            return rec
        return {**rec, "jobs": [j for j in rec["jobs"] if j["job_id"] in jobs], "gates": []}

    @app.get("/runs/{run_id}/jobs")
    def run_jobs(run_id: str, token: Principal = read) -> list[dict[str, Any]]:
        """A run's jobs, as indexed (status, station, attempts, timings)."""
        assert daemon.index is not None
        _, jobs = visible_run(token, run_id)
        return [j for j in daemon.index.jobs(run_id) if jobs is None or j["id"] in jobs]

    @app.get("/runs/{run_id}/events", response_model=RunEvents)
    def run_events(
        run_id: str,
        after: int = 0,
        wait: float = Query(10, le=30),
        token: Principal = read,
    ) -> RunEvents:
        """A run's events after ``after``; waits up to ``wait`` seconds for new ones (long poll).
        The whole run's: a token must see its project."""
        if restricted(token) and visible_jobs(token, run_json(run_id)) is not None:
            raise HTTPException(404, "no such run")
        ev = daemon.logs.get(run_id)
        if ev is None:
            raise HTTPException(
                404, "no events for this run (finished before this daemon started?)"
            )
        items, done = ev.since(after, wait)
        return RunEvents(events=items, next=after + len(items), done=done)

    @app.get("/jobs/{job_id}")
    def job(job_id: str, token: Principal = read) -> dict[str, Any]:
        """A job and its diagnoses."""
        assert daemon.index is not None
        row = job_row(job_id)
        check_job(token, row)
        return {**row, "diagnoses": daemon.index.diagnoses(job_id)}

    @app.get("/jobs/{job_id}/record", response_model=TestRecord)
    def job_record(
        job_id: str, attempt: int | None = None, token: Principal = read
    ) -> dict[str, Any]:
        """A job's test record (the last attempt unless ``attempt`` is given)."""
        row = job_row(job_id)
        check_job(token, row)
        d, _ = attempt_dir(row, attempt)
        return json.loads((d / "record.json").read_text())

    @app.get("/jobs/{job_id}/attachments")
    def job_attachments(
        job_id: str, attempt: int | None = None, token: Principal = read
    ) -> dict[str, Any]:
        """The files of a job attempt."""
        row = job_row(job_id)
        check_job(token, row)
        d, n = attempt_dir(row, attempt)
        files = sorted(
            str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and p.name != "record.json"
        )
        return {"attempt": n, "attachments": files}

    @app.get("/jobs/{job_id}/attachments/{name:path}")
    def job_attachment(
        job_id: str, name: str, attempt: int | None = None, token: Principal = read
    ) -> FileResponse:
        """One file of a job attempt (a console log, say)."""
        row = job_row(job_id)
        check_job(token, row)
        d, _ = attempt_dir(row, attempt)
        path = (d / name).resolve()
        if not path.is_relative_to(d.resolve()) or not path.is_file():
            raise HTTPException(404, "no such attachment")
        return FileResponse(path)

    @app.get("/stations", response_model=list[StationOut])
    def stations(token: Principal = read) -> list[StationOut]:
        """Stations with their state, health, owner and labels."""
        assert daemon.stations is not None
        inv = {s.qualified_id: s for s in (daemon.inventory.stations if daemon.inventory else [])}
        return [
            StationOut(
                id=sid,
                state=i.state,
                health=round(i.health, 3),
                owner=i.owner,
                labels=dict(inv[sid].labels) if sid in inv else {},
            )
            for sid, i in sorted(daemon.stations.info.items())
            if visibility.sees_station(daemon, token, sid)
        ]

    @app.get("/stations/{station_id}/events")
    def station_events(
        station_id: str, limit: int = Query(50, le=500), token: Principal = read
    ) -> list[dict[str, Any]]:
        """A station's recent events (state changes, canaries, quarantines). Use ``~`` for ``/`` in the id."""
        assert daemon.index is not None
        if not visibility.sees_station(daemon, token, station_id.replace("~", "/")):
            raise HTTPException(404, f"no station {station_id}")
        return daemon.index.station_events(station_id.replace("~", "/"), limit=limit)

    @app.get("/leases")
    def leases(token: Principal = read) -> list[dict[str, Any]]:
        """Active leases (on the stations the token sees)."""
        assert daemon.index is not None
        return [
            x
            for x in daemon.index.active_leases()
            if visibility.sees_station(daemon, token, x.get("station_id"))
        ]

    # -------------------------------------------------------------- writes
    @app.post("/runs", status_code=201, response_model=SubmitResponse)
    def submit(body: SubmitRequest, token: Principal = submit_scope) -> SubmitResponse:
        """Start a run: one of the daemon's repos at a ref or commit (or, locally, a plan directory)."""
        data = body.model_dump(exclude_none=True)
        if tcp:
            if body.plan_root or body.inventory:
                raise HTTPException(403, "plan_root and inventory are only accepted locally")
            repo = next(
                (
                    r
                    for r in daemon.config.repos
                    if body.repo and webhooks.norm_url(r.url) == webhooks.norm_url(body.repo)
                ),
                None,
            )
            if repo is None:
                raise HTTPException(403, "over TCP, repo must be one of the daemon's repos")
            check_project(token, {"repo": repo.url}, "submit")
            # The caller doesn't choose the event over TCP: a secret bound to push or tag events
            # checks no ref ancestry, so a chosen "push" would hand it to any commit.
            if body.event != "manual":
                raise HTTPException(422, f"over TCP the event is always manual, not {body.event!r}")
            data["event"] = "manual"
            data["repo"] = repo.url
            data["trigger"] = "api"
            data["requested_by"] = token.name
        elif not body.repo and not body.plan_root:
            raise HTTPException(422, "give repo or plan_root")
        return SubmitResponse(run_id=daemon.submit(data, principal=token))

    @app.post("/stations/{station_id}/requalify")
    def requalify(station_id: str, token: Principal = requalify_scope) -> dict[str, Any]:
        """Return a quarantined or suspect station to ready after repeated canary cycles pass."""
        sid = station_lab(token, station_id, "station.operate", "station.requalified")
        try:
            return daemon.requalify(sid, principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e

    def who(token: Principal, by: str | None) -> str:
        import getpass

        return token.name if tcp else (by or getpass.getuser())

    @app.post("/stations/{station_id}/drain")
    def drain(
        station_id: str, body: DrainRequest, token: Principal = operate_scope
    ) -> dict[str, Any]:
        """Take a station out of scheduling; a busy one drains when its job or lease ends."""
        sid = station_lab(token, station_id, "station.operate", "station.drained")
        try:
            return daemon.drain(sid, by=who(token, body.by), reason=body.reason, principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e

    @app.post("/stations/{station_id}/undrain")
    def undrain(
        station_id: str, body: ByRequest, token: Principal = undrain_scope
    ) -> dict[str, Any]:
        """Return a drained station to scheduling."""
        from jigworks.sched.operator import OperatorError

        sid = station_lab(token, station_id, "station.operate", "station.returned")
        try:
            return daemon.undrain(sid, by=who(token, body.by), principal=token)
        except KeyError as e:
            raise HTTPException(404, f"no station {station_id}") from e
        except OperatorError as e:
            raise HTTPException(409, str(e)) from e

    def check_lease(token: Principal, lease_id: str) -> None:
        sid = daemon.lease_station(lease_id)
        if sid is not None:  # an unknown lease: the route's own answer
            station_lab(token, sid, "lease")

    @app.post("/leases", status_code=201)
    def lease_start(body: LeaseRequest, token: Principal = lease_scope) -> dict[str, Any]:
        """Lease a station to a person for interactive work (``jigworks lab lease``)."""
        from jigworks.sched.operator import OperatorError

        inv = daemon.inventory.stations if daemon.inventory is not None else []
        labs = policy.visible(
            token, "lease", config=daemon.config, labs={s.lab for s in inv if s.lab}
        ).labs
        try:
            return daemon.lease_start(
                body.selector,
                by=who(token, body.by),
                seconds=body.seconds,
                labs=list(labs) if labs is not None else None,
                principal=token,
            )
        except OperatorError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/leases/{lease_id}/heartbeat")
    def lease_heartbeat(lease_id: str, token: Principal = lease_scope) -> dict[str, Any]:
        """Keep a lease alive; 410 once it has ended or was revoked."""
        check_lease(token, lease_id)
        if not daemon.lease_heartbeat(lease_id):
            raise HTTPException(410, f"lease {lease_id} has ended or was revoked")
        return {"ok": True}

    @app.post("/leases/{lease_id}/end")
    def lease_end(lease_id: str, token: Principal = lease_scope) -> dict[str, Any]:
        """End a lease: the station's teardown (and canary reflash) runs."""
        from jigworks.sched.operator import OperatorError

        check_lease(token, lease_id)
        try:
            return daemon.lease_end(lease_id, principal=token)
        except OperatorError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/jobs/{job_id}/repro", status_code=201)
    def repro(job_id: str, body: ReproRequest, token: Principal = rerun_scope) -> dict[str, Any]:
        """Rebuild the job's commit and rerun it, on the same station unless told otherwise."""
        from jigworks.sched.repro import ReproError

        # It runs the project's code again: the project's token may, and so may the admin of
        # the lab it ran in, on that lab's stations.
        row = job_row(job_id)
        ran_in = daemon.station_lab(row["station_id"]) if row.get("station_id") else None
        if token.kind == "person" and not policy.is_admin(token):
            # a developer of the project; or the admin of the lab it ran in, on that lab's
            # stations (decision 0016, section 4.1)
            run = run_json(row["run_id"])
            if not policy.may(token, "rerun", project=visibility.project_of(daemon, run)):
                if body.any_station or ran_in is None or not policy.lab_jobs(token, ran_in):
                    check_project(token, run, "rerun")
                target = body.station or row.get("station_id") or ""
                lab = daemon.station_lab(target.replace("~", "/"))
                if lab is None:
                    raise HTTPException(404, f"no station {target}")
                if not policy.lab_jobs(token, lab):
                    raise forbid(token, f"lab {lab!r}")
        elif token.labs is not None:
            if body.any_station:
                raise forbid(token, "any station (it's restricted to labs; name one)")
            station_lab(token, body.station or row.get("station_id") or "", "rerun")
            if ran_in not in token.labs:
                check_project(token, run_json(row["run_id"]), "rerun")
        else:
            check_project(token, run_json(row["run_id"]), "rerun")

        try:
            return daemon.repro(
                job_id,
                by=who(token, body.by),
                station=body.station,
                any_station=body.any_station,
                principal=token,  # the audited actor (stream DAEMON adds the parameter)
            )
        except ReproError as e:
            raise HTTPException(409 if "approve" in str(e) else 404, str(e)) from e

    @app.post("/runs/{run_id}/override")
    def override(
        run_id: str, body: OverrideRequest, token: Principal = override_scope
    ) -> dict[str, Any]:
        """Publish a run the lab blocked as success, with who and why; refused if any failure
        is the code's or the test's."""
        import getpass

        from jigworks.records.override import OverrideRefused

        run_rec = run_json(run_id)  # 404 for unknown (or malformed) ids
        if not policy.may_override(token, run_rec, daemon.config):
            from jigworks.audit import Subject

            project = visibility.project_of(daemon, run_rec)
            err = forbid(token, f"project {project!r}" if project else "a local directory's runs")
            policy.audit_refused(
                "run.overridden", token, Subject("run", run_id), project, str(err.detail)
            )
            raise err
        by = token.name if tcp else (body.by or getpass.getuser())
        try:
            run = daemon.override(run_id, by=by, reason=body.reason, principal=token)
        except OverrideRefused as e:
            raise HTTPException(409, "override refused: " + "; ".join(e.reasons)) from e
        return run.model_dump()

    @app.post("/approvals")
    def approve(body: ApproveRequest, token: Principal = approve_scope) -> dict[str, Any]:
        """Approve an untrusted commit (a fork PR head): its hardware jobs run (D17)."""
        import getpass

        from jigworks.sched.daemon import ApprovalError, ApprovalForbidden

        by = token.name if tcp else (body.by or getpass.getuser())
        try:
            return daemon.approve(
                body.commit,
                repo=body.repo,  # stream DAEMON: refuses a commit waiting in more than one repo
                by=by,
                via="api" if tcp else "cli",
                may=lambda repo: policy.may_approve(token, repo, daemon.config),
                principal=token,
            )
        except ApprovalForbidden as e:
            raise HTTPException(403, str(e)) from e
        except ApprovalError as e:
            raise HTTPException(409, str(e)) from e

    def authorize_tunnel(websocket: Any) -> str | None:
        if not tcp:
            return None
        auth = websocket.headers.get("authorization", "")
        token = store.check(auth.removeprefix("Bearer ").strip()) if auth else None
        if token is None:
            return "a valid token is required"
        if not policy.may(from_token(token), "agent.register"):
            return f"token {token.name!r} lacks scope 'agent'"
        # an agent's name belongs to the token that first registered it: no other token may
        # open its tunnel, and a registration through a tunnel needs the tunnel's own token
        name = str(websocket.path_params.get("name", ""))
        why = daemon.claim_tunnel(name, from_token(token).id)
        if why:
            return why
        return None

    add_tunnel_route(app, lambda: daemon.tunnels, authorize_tunnel)
    # attempts reach their stations through here, with their attempt tokens (decision 0015)
    add_station_proxy(app, lambda: getattr(daemon, "grants", None))

    @app.post("/agents/register")
    def register_agent(body: AgentRegistration, token: Principal = agent_scope) -> dict[str, Any]:
        """A `jigworks agent` offers its stations; repeated every few seconds as its heartbeat.
        A token restricted to labs registers stations in those labs only."""
        for lab in sorted({str(s.get("lab") or "") for s in body.stations}):
            if not policy.may(token, "agent.register", lab=lab, config=daemon.config):
                raise forbid(token, f"lab {lab!r}: it can't register stations there")
        try:
            # bound to the registering token (stream DAEMON adds the parameter)
            return daemon.register_agent(body.model_dump(), principal=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    def _socket_only(p: Principal, what: str) -> None:
        if not p.local:
            raise HTTPException(
                403, f"{what} is done on the coordinator itself (the Unix socket), not over TCP"
            )

    @app.post("/agents/{name}/adopt")
    def adopt_agent(
        name: str, body: AgentAdopt, token: Principal = shutdown_scope
    ) -> dict[str, Any]:
        """Bind an agent name to the token it registers with (`jigworks agent adopt`; Unix
        socket only). A name the coordinator knows with no owner is refused to every token
        until then."""
        _socket_only(token, "adopting an agent")
        try:
            return daemon.adopt_agent(name, body.token, actor=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/agents/{name}/disown")
    def disown_agent(name: str, token: Principal = shutdown_scope) -> dict[str, Any]:
        """Unbind an agent name from its token (`jigworks agent disown`; Unix socket only)."""
        _socket_only(token, "disowning an agent")
        try:
            return daemon.disown_agent(name, actor=token)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.get("/agents")
    def agents(token: Principal = read) -> dict[str, Any]:
        """Registered remote agents and their link health (those serving the token's labs)."""
        return (
            status(token)["agents"]
            if not token.local
            else {n: a.to_json() for n, a in sorted(daemon.agents.items())}
        )

    @app.post("/shutdown", status_code=202, response_model=Ok)
    def shutdown(_: Principal = shutdown_scope) -> Ok:
        """Stop the daemon (running jobs finish their teardown)."""
        daemon.stop_event.set()
        return Ok()

    # -------------------------------------------------------------- webhooks
    @app.post("/hooks", response_model=HookResult)
    async def hooks(request: Request) -> HookResult:
        """Forge webhooks (GitHub, GitLab, Forgejo/Gitea), verified by the repo's shared secret
        instead of a token: a push makes the daemon poll that repo now."""
        body = await request.body()
        hook = webhooks.parse(dict(request.headers), body)
        if hook is None:
            raise HTTPException(400, "not a GitHub, GitLab or Forgejo/Gitea webhook")
        repo = webhooks.match_repo(hook, daemon.config.repos)
        if repo is None:
            raise HTTPException(404, "no configured repo matches this webhook")
        secret = repo.secret()
        if not secret:
            raise HTTPException(403, f"set webhook_secret for {repo.url} in config.yaml")
        if not webhooks.verify(hook, secret, body):
            raise HTTPException(401, "bad webhook signature")
        if hook.kind == "ping":
            return HookResult(action="pong", repo=repo.url)
        if hook.kind in ("push", "tag"):
            daemon.poll_now(repo.url)
            return HookResult(action="poll", repo=repo.url)
        reason = (
            "pull request runs need trust levels and approval (not yet supported)"
            if hook.kind == "pull_request"
            else "event not used"
        )
        return HookResult(action="ignored", repo=repo.url, reason=reason)

    # each M4 and M5 stream's routes (decisions 0016, 0017): their own files, included here
    from jigworks import plugins
    from jigworks.api import (
        auth_routes,
        history_routes,
        ops_routes,
        store_routes,
        submit_routes,
    )

    _document_scopes(app.routes)
    for routes in (
        auth_routes,
        submit_routes,
        history_routes,
        store_routes,
        ops_routes,
    ):
        included = routes.router(daemon, need, tcp=tcp)
        _document_scopes(included.routes)  # before including: the app copies each route
        app.include_router(included)
    for included in plugins.routers(daemon, need, tcp=tcp):  # the active plug-ins' own
        _document_scopes(included.routes)
        app.include_router(included)
    return app


def _document_scopes(routes: Any) -> None:
    """Name each route's token scope in the OpenAPI document (``x-jigworks-scope``)."""
    from fastapi.routing import APIRoute

    for route in routes:
        if not isinstance(route, APIRoute):
            continue
        deps = [*route.dependant.dependencies]
        scopes = set()
        actions = set()
        while deps:
            d = deps.pop()
            if getattr(d.call, "scope", None):
                scopes.add(d.call.scope)  # type: ignore[union-attr]
            if getattr(d.call, "action", None):
                actions.add(d.call.action)  # type: ignore[union-attr]
            deps.extend(d.dependencies)
        if scopes:
            route.openapi_extra = {**(route.openapi_extra or {}), "x-jigworks-scope": min(scopes)}
        if actions:
            route.openapi_extra = {**(route.openapi_extra or {}), "x-jigworks-action": min(actions)}
