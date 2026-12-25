"""What a request to the daemon's API may do (decision 0016, section 4.4): ``need(action)``,
the dependency every route declares, and the checks a route makes of the run, job, station or
project it loads (decision 0014). One ``Access`` per app (``make_access``)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, HTTPException, Request

from hillab import plugins, policy
from hillab.api import visibility
from hillab.api.tokens import TokenRegistry, day
from hillab.principal import Principal, from_token
from hillab.principal import local as local_principal

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon


@dataclass(frozen=True)
class Access:
    """The checks, bound to one daemon and listener (``tcp``)."""

    refused_at: Any
    need: Any
    results: Any
    run_json: Any
    job_row: Any
    attempt_dir: Any
    forbid: Any
    station_lab: Any
    visible_jobs: Any
    visible_run: Any
    check_job: Any
    check_project: Any
    read: Any
    submit_scope: Any
    rerun_scope: Any
    lease_scope: Any
    approve_scope: Any
    override_scope: Any
    operate_scope: Any
    undrain_scope: Any
    requalify_scope: Any
    agent_scope: Any
    shutdown_scope: Any
    socket_user: Any
    who: Any
    store: Any


def make_access(daemon: Daemon, *, tcp: bool) -> Access:
    store = TokenRegistry(daemon.home.tokens)

    socket_user = local_principal()

    def refused_at(request: Request) -> tuple[Any, str | None, str | None]:
        """The audit subject, lab and project a refused request names in its path, if any."""
        from hillab.audit import Subject

        params = request.path_params
        lab: str | None = None
        project: str | None = params.get("project")
        subject: Any = None
        try:
            if "run_id" in params:
                subject = Subject("run", params["run_id"])
                path = daemon.home.results / "runs" / params["run_id"] / "run.json"
                if "/" not in params["run_id"] and path.is_file():
                    project = daemon.config.project_of(
                        json.loads(path.read_text(encoding="utf-8")).get("repo")
                    )
            elif "station_id" in params:
                sid = params["station_id"].replace("~", "/")
                subject, lab = Subject("station", sid), daemon.station_lab(sid)
            elif "session_id" in params:
                subject = Subject("session", params["session_id"])
            elif "token_id" in params:
                subject = Subject("token", params["token_id"])
            elif "person" in params:
                subject = Subject("person", params["person"].replace("~", "/"))
            elif "grant_id" in params:
                subject = Subject("grant", params["grant_id"])
            elif project is not None and "name" in params:
                subject = Subject("secret", f"{project}/{params['name']}")
        except Exception as e:  # best effort: the refusal stands without them
            logging.getLogger("hillab.api").debug("a refusal's subject: %s", e)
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
                    from hillab.audit import SYSTEM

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
            # a plug-in's credential first (auth: a session, by bearer or cookie), then a token
            p: Principal | None = plugins.identify(daemon, request, bearer, caller)
            if p is None and bearer:
                entry = store.check(bearer)
                if entry is not None and entry.owner is not None:  # no plug-in knew its owner
                    raise HTTPException(
                        401,
                        f"personal token {entry.name!r} doesn't work: nobody can log in to this "
                        "coordinator now",
                    )
                p = from_token(entry) if entry is not None else None
            if p is None:
                # only its holder can hear this: it takes the secret
                old = store.find(bearer) if bearer else None
                if old is not None and old.expired():
                    raise HTTPException(
                        401, f"token {old.name!r} expired on {day(old.expires_at)}: use a new one"
                    )
                raise HTTPException(401, "a valid token is required (Authorization: Bearer ...)")
            if not caller:
                caller.append(p)
            if why := policy.token_refusal(p, action):  # someone's personal token
                raise HTTPException(403, why)
            if p.kind == "person":  # sensitive actions need a recent login (0016, 3.3)
                plugins.require_fresh(p, action, daemon.config)
            if not policy.may(p, action):
                if p.kind == "token":
                    raise HTTPException(403, f"token {p.name!r} lacks scope {scope_name!r}")
                raise HTTPException(403, f"{p.name} may not {action}")
            return p

        check.scope = scope_name  # type: ignore[attr-defined]  # for the OpenAPI document
        check.action = action  # type: ignore[attr-defined]
        return check

    def results() -> Path:
        return daemon.home.results / "runs"

    def run_json(run_id: str) -> dict[str, Any]:
        path = results() / run_id / "run.json"
        if "/" in run_id or not path.exists():
            raise HTTPException(404, "no such run")
        return json.loads(path.read_text(encoding="utf-8"))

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
                from hillab.audit import Subject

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

    def who(token: Principal, by: str | None) -> str:
        """Who acts: the caller's name over TCP; on the Unix socket ``by`` or the local user."""
        import getpass

        return token.name if tcp else (by or getpass.getuser())

    return Access(
        refused_at=refused_at,
        need=need,
        results=results,
        run_json=run_json,
        job_row=job_row,
        attempt_dir=attempt_dir,
        forbid=forbid,
        station_lab=station_lab,
        visible_jobs=visible_jobs,
        visible_run=visible_run,
        check_job=check_job,
        check_project=check_project,
        read=read,
        submit_scope=submit_scope,
        rerun_scope=rerun_scope,
        lease_scope=lease_scope,
        approve_scope=approve_scope,
        override_scope=override_scope,
        operate_scope=operate_scope,
        undrain_scope=undrain_scope,
        requalify_scope=requalify_scope,
        agent_scope=agent_scope,
        shutdown_scope=shutdown_scope,
        socket_user=socket_user,
        who=who,
        store=store,
    )
