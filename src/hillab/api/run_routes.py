"""Status (and the agents it shows), the live event stream, runs and jobs: the run list, a run's jobs, events, records and attachments; submitting, reproducing, overriding and approving."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from hillab import policy
from hillab.api import visibility
from hillab.api.access import Access
from hillab.api.models import (
    ApproveRequest,
    JobArtifact,
    OverrideRequest,
    ReproRequest,
    RunEvents,
    SubmitRequest,
    SubmitResponse,
)
from hillab.home import auth_days
from hillab.policy import restricted
from hillab.principal import Principal
from hillab.records.models import RunRecord, TestRecord
from hillab.report import explain
from hillab.report.explain import Explanation
from hillab.util.urls import norm_url

if TYPE_CHECKING:
    from hillab.sched.daemon import Daemon


def router(daemon: Daemon, acc: Access, *, tcp: bool) -> APIRouter:
    r = APIRouter()
    who = acc.who
    run_json = acc.run_json
    job_row = acc.job_row
    attempt_dir = acc.attempt_dir
    forbid = acc.forbid
    station_lab = acc.station_lab
    visible_jobs = acc.visible_jobs
    visible_run = acc.visible_run
    check_job = acc.check_job
    check_project = acc.check_project
    read = acc.read
    submit_scope = acc.submit_scope
    rerun_scope = acc.rerun_scope
    lease_scope = acc.lease_scope
    approve_scope = acc.approve_scope
    override_scope = acc.override_scope
    cancel_scope = Depends(acc.need("submit", refused="run.cancelled"))

    # -------------------------------------------------------------- reads
    @r.get("/status")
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

        from hillab.sched.projects import LOCAL

        queue = [q for q in st["queue"] if run_visible(q)]
        shown = {q["run_id"] for q in queue}
        seen = {s for s in st["stations"] if visibility.sees_station(daemon, token, s)}
        out: dict[str, Any] = {
            "queue": queue,
            "running": [r for r in st["running"] if r in shown],
            "stations": {s: v for s, v in st["stations"].items() if s in seen},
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
            "held": {s: v for s, v in st.get("held", {}).items() if s in seen},
            "equipment": [
                {**p, "stations": [s for s in p["stations"] if s in seen]}
                for p in st.get("equipment", [])
                if any(s in seen for s in p["stations"])
            ],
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

    @r.get("/me")
    def me(token: Principal = read) -> dict[str, Any]:
        """Who the caller is and where it may act: for each action the dashboard offers
        (``submit``: cancel a run; ``station.operate``: drain, undrain, requalify;
        ``approve``: approve a fork's commit; ``override``: publish a lab-blocked run as
        passed; ``rerun``: repro a job; ``sessions.manage``: see people and end their sessions;
        ``access.manage``: manage everyone's access; ``access.project``: manage a project's
        viewers and developers; ``tokens.manage``: manage everyone's API tokens; ``tokens.own``:
        make personal tokens; ``audit.read``: read the
        audit log), whether it may anywhere, and the projects and labs it
        may in (null: all). The routes still decide: a person's override or repro has checks
        this can't summarise. ``report``: whether it may open the whole static report at
        ``/report`` (it shows every project and lab). ``version``: the coordinator's build
        (only for a caller with a credential; the public routes never say it). ``days``: how
        long invitations and personal tokens last here (``auth.invite_days`` and so on)."""
        labs = sorted(
            {daemon.station_lab(s) or "" for s in (daemon.stations.info if daemon.stations else {})}
            - {""}
        )
        may: dict[str, Any] = {}
        for action in (
            "submit",
            "station.operate",
            "approve",
            "override",
            "rerun",
            "sessions.manage",
            "access.manage",
            "access.project",
            "tokens.manage",
            "tokens.own",
            "audit.read",
        ):
            v = policy.visible(token, action, config=daemon.config, labs=labs)
            may[action] = {
                "any": policy.may(token, action),
                "projects": list(v.projects) if v.projects is not None else None,
                "labs": list(v.labs) if v.labs is not None else None,
            }
        from hillab import __version__

        return {
            "kind": token.kind,
            "name": token.name,
            "may": may,
            "report": policy.reads_everything(token),
            "version": __version__,
            "days": auth_days(daemon.config),
        }

    @r.get("/runs")
    def runs(
        limit: int = Query(50, le=500),
        project: str | None = None,
        token: Principal = read,
    ) -> list[dict[str, Any]]:
        """Recent runs, newest first (those the token sees). ``project``: a policy project's
        runs (its repos'), not a plan's name."""
        assert daemon.index is not None
        from hillab.records.history import repos_of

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

    @r.get("/runs/{run_id}", response_model=RunRecord)
    def run(run_id: str, token: Principal = read) -> dict[str, Any]:
        """A run record: outcome, jobs, gates. A token that sees only some of its jobs (a lab's
        admin) gets those, and no gates."""
        rec, jobs = visible_run(token, run_id)
        if jobs is None:
            return rec
        return {**rec, "jobs": [j for j in rec["jobs"] if j["job_id"] in jobs], "gates": []}

    @r.get("/runs/{run_id}/jobs")
    def run_jobs(run_id: str, token: Principal = read) -> list[dict[str, Any]]:
        """A run's jobs, as indexed (status, station, attempts, timings)."""
        assert daemon.index is not None
        _, jobs = visible_run(token, run_id)
        return [j for j in daemon.index.jobs(run_id) if jobs is None or j["id"] in jobs]

    @r.get("/runs/{run_id}/events", response_model=RunEvents)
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

    @r.get("/runs/{run_id}/export/{fmt}", response_class=Response)
    def run_export(run_id: str, fmt: str, token: Principal = read) -> Response:
        """A finished run's results in another format: the file that ``hil report --format
        <fmt>`` writes, such as ``junit`` (JUnit XML), sent as an attachment. The whole run's: a
        token must see its project. 404 for a format no installed exporter has, 409 while the
        run is queued or running."""
        import mimetypes
        import tempfile
        from pathlib import Path

        from hillab.records.writer import ResultsTree
        from hillab.report import exporters

        rec = run_json(run_id)
        if restricted(token) and visible_jobs(token, rec) is not None:
            raise HTTPException(404, "no such run")
        exporter = exporters.get(fmt)
        if exporter is None:
            known = ", ".join(exporters.names()) or "none"
            raise HTTPException(404, f"no exporter {fmt!r} (known: {known})")
        if rec.get("outcome") in ("queued", "running"):
            raise HTTPException(409, f"run {run_id} hasn't finished")
        tree = ResultsTree(daemon.home.results)
        with tempfile.TemporaryDirectory(prefix="hillab-export-") as tmp:
            files = exporter.write(RunRecord.model_validate(rec), tree, Path(tmp))
            if len(files) != 1:
                raise HTTPException(
                    501,
                    f"exporter {fmt!r} wrote {len(files)} files; only one can be returned "
                    "(run `hillab report --format` where the results are kept)",
                )
            [path] = files
            body = path.read_bytes()
        media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return Response(
            body,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{path.name}"'},
        )

    @r.get("/jobs/{job_id}")
    def job(job_id: str, token: Principal = read) -> dict[str, Any]:
        """A job and its diagnoses."""
        assert daemon.index is not None
        row = job_row(job_id)
        check_job(token, row)
        return {**row, "diagnoses": daemon.index.diagnoses(job_id)}

    @r.get("/jobs/{job_id}/record", response_model=TestRecord)
    def job_record(
        job_id: str, attempt: int | None = None, token: Principal = read
    ) -> dict[str, Any]:
        """A job's test record (the last attempt unless ``attempt`` is given)."""
        row = job_row(job_id)
        check_job(token, row)
        d, _ = attempt_dir(row, attempt)
        return json.loads((d / "record.json").read_text(encoding="utf-8"))

    @r.get("/jobs/{job_id}/explain", response_model=Explanation)
    def job_explain(
        job_id: str,
        attempt: int | None = Query(None, ge=1),
        lines: int = Query(explain.DEFAULT_LINES, ge=1, le=explain.MAX_LINES),
        token: Principal = read,
    ) -> Explanation:
        """The evidence behind a job that didn't pass: the failing phases, measurements and
        cases of its last attempt that didn't pass (or ``attempt``), the diagnoses, up to
        ``lines`` lines of each log around the failure, the last comparable pass and what
        changed since. It doesn't name a cause."""
        from hillab.api.history_routes import scope_for
        from hillab.records.writer import ResultsTree

        assert daemon.index is not None
        check_job(token, job_row(job_id))
        got = explain.explain(
            daemon.index,
            daemon.config,
            ResultsTree(daemon.home.results),
            job_id,
            scope_for(daemon, token),
            attempt,
            lines,
        )
        if got is None:
            raise HTTPException(404, f"job {job_id} has no attempt {attempt}")
        return got

    @r.get("/jobs/{job_id}/attachments")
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

    @r.get("/jobs/{job_id}/attachments/{name:path}")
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
        # A test wrote it: never let it run on the coordinator's origin, even opened directly
        return FileResponse(
            path,
            filename=path.name,  # Content-Disposition: attachment
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    def built(token: Principal, job_id: str) -> tuple[dict[str, Any], str, dict[str, str]]:
        """The job's run, and the artifact it built or ran, for flashing it by hand."""
        from hillab.build.artifacts import ArtifactBlobs, ArtifactGone

        row = job_row(job_id)
        check_job(token, row)
        run = run_json(row["run_id"])
        if run.get("trust") == "untrusted":  # as its hardware jobs, which wait for that too
            raise HTTPException(
                409,
                f"run {row['run_id']} is untrusted: approve {str(run.get('commit'))[:10]} first "
                "(`hil approve`), then use the approved run's job",
            )
        d, _ = attempt_dir(row, None)
        artifact = json.loads((d / "record.json").read_text(encoding="utf-8")).get("artifact")
        if not artifact:
            raise HTTPException(404, f"job {job_id} has no build artifact")
        try:
            return run, artifact, ArtifactBlobs(daemon.home.artifacts).manifest(artifact)["files"]
        except ArtifactGone as e:
            raise HTTPException(410, str(e)) from e

    @r.get("/jobs/{job_id}/artifact", response_model=JobArtifact)
    def job_artifact(job_id: str, token: Principal = lease_scope) -> dict[str, Any]:
        """The firmware a job built, or a test job ran: its files, for flashing them on a leased
        station. 409 for an untrusted run's, until its commit is approved; 410 once the artifact
        has been removed."""
        from hillab.build.artifacts import ArtifactBlobs
        from hillab.build.runner import retained_build_dir
        from hillab.station.guard import kconfig_locks, locking_kconfig

        run, artifact, files = built(token, job_id)
        store = ArtifactBlobs(daemon.home.artifacts)
        try:
            listed = [
                {"name": n, "sha256": h, "size": store.path(h).stat().st_size}
                for n, h in files.items()
            ]
            locks = locking_kconfig(retained_build_dir(daemon.home.work, artifact))
            for n, h in files.items():  # a worker's build has no directory here
                if f"/{n}".endswith("/zephyr/.config"):
                    text = store.path(h).read_text(encoding="utf-8", errors="replace")
                    locks += kconfig_locks(text, n)
        except FileNotFoundError:
            raise HTTPException(410, f"job {job_id}'s artifact isn't here any more") from None
        return {
            "artifact": artifact,
            "commit": run.get("commit"),
            "trust": run.get("trust") or "trusted",
            "files": listed,
            "locks": sorted(set(locks)),
        }

    @r.get("/jobs/{job_id}/artifact/{name:path}")
    def job_artifact_file(job_id: str, name: str, token: Principal = lease_scope) -> FileResponse:
        """One file of the firmware a job built or ran."""
        from hillab.build.artifacts import ArtifactBlobs, use

        _, _, files = built(token, job_id)
        if name not in files:
            raise HTTPException(404, "no such file in the artifact")
        path = ArtifactBlobs(daemon.home.artifacts).path(files[name])
        if not use(path):
            raise HTTPException(410, f"job {job_id}'s artifact isn't here any more")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=name.rsplit("/", 1)[-1],
            headers={"X-Content-Type-Options": "nosniff"},
        )

    # -------------------------------------------------------------- writes
    @r.post("/runs", status_code=201, response_model=SubmitResponse)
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
                    if body.repo and norm_url(r.url) == norm_url(body.repo)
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

    @r.post("/jobs/{job_id}/repro", status_code=201)
    def repro(job_id: str, body: ReproRequest, token: Principal = rerun_scope) -> dict[str, Any]:
        """Rebuild the job's commit and rerun it, on the same station unless told otherwise."""
        from hillab.sched.repro import ReproError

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
            if token.token is not None and token.token.labs is not None:
                # a personal token's own limit, whatever its owner may do
                if body.any_station:
                    raise forbid(token, "any station (it's restricted to labs; name one)")
                target = (body.station or row.get("station_id") or "").replace("~", "/")
                if (lab := daemon.station_lab(target)) not in token.token.labs:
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

    @r.post("/runs/{run_id}/cancel")
    def cancel(run_id: str, token: Principal = cancel_scope) -> dict[str, Any]:
        """Cancel a queued, running or held run (decision 0023): queued, it leaves the queue;
        held for approval, it stops waiting, and approving its commit later doesn't start it;
        running, its jobs stop and end ``skipped`` (``cancelled``), and each station gets its
        known-good image back. The run ends ``incomplete``. 409 when it has already finished."""
        run_rec = run_json(run_id)  # 404 for unknown (or malformed) ids
        try:
            check_project(token, run_rec, "submit")
        except HTTPException as e:
            from hillab.audit import Subject

            policy.audit_refused(
                "run.cancelled",
                token,
                Subject("run", run_id),
                visibility.project_of(daemon, run_rec),
                str(e.detail),
            )
            raise
        try:
            result = daemon.cancel_run(run_id, by=who(token, None), principal=token)
        except KeyError:
            raise HTTPException(404, "no such run") from None
        if result == "finished":
            raise HTTPException(409, f"run {run_id} has already finished")
        return {"ok": True, "run_id": run_id, "result": result}

    @r.post("/runs/{run_id}/override")
    def override(
        run_id: str, body: OverrideRequest, token: Principal = override_scope
    ) -> dict[str, Any]:
        """Publish a run the lab blocked as success, with who and why; refused if any failure
        is the code's or the test's."""
        import getpass

        from hillab.records.override import OverrideRefused

        run_rec = run_json(run_id)  # 404 for unknown (or malformed) ids
        if not policy.may_override(token, run_rec, daemon.config):
            from hillab.audit import Subject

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

    @r.post("/approvals")
    def approve(body: ApproveRequest, token: Principal = approve_scope) -> dict[str, Any]:
        """Approve an untrusted commit (a fork PR head): its hardware jobs run (D17)."""
        import getpass

        from hillab.sched.approvals import ApprovalError, ApprovalForbidden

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

    def registered(token: Principal) -> dict[str, dict[str, Any]]:
        """Every registration the token sees, with its link health: agents and workers."""
        return (
            status(token)["agents"]
            if not token.local
            else {n: daemon.agent_json(n, a) for n, a in sorted(daemon.agents.items())}
        )

    @r.get("/agents")
    def agents(token: Principal = read) -> dict[str, Any]:
        """Registered agents (they serve stations) and their link health: those serving the
        token's labs. A worker that serves no station is under ``/workers``."""
        return {
            n: a
            for n, a in registered(token).items()
            if a.get("stations") or not (a.get("builds") or a.get("runs"))
        }

    @r.get("/workers")
    def workers(token: Principal = read) -> dict[str, Any]:
        """Registered workers (they take builds, tests or simulations; decision 0015) and their
        link health. One that also serves stations is under ``/agents`` too."""
        return {n: a for n, a in registered(token).items() if a.get("builds") or a.get("runs")}

    @r.get("/events", response_class=StreamingResponse)
    async def events(request: Request, token: Principal = read) -> StreamingResponse:
        """The lab's changes as server-sent events (decision 0023): a ``snapshot`` first, then
        ``station``, ``agent``, ``queue``, ``run`` and ``job`` events, each showing what the
        route it comes from would show the token. Reconnecting starts with a new snapshot."""
        import asyncio
        import time

        from hillab.api import events as ev

        def snapshot() -> dict[str, Any]:
            st = status(token)
            jobs: dict[str, list[dict[str, Any]]] = {}
            for run_id in st["running"]:
                log = daemon.logs.get(run_id)
                if log is None:
                    continue
                if restricted(token):
                    try:
                        if visible_jobs(token, run_json(run_id)) is not None:
                            continue  # part of the run: its finished jobs come with /runs
                    except HTTPException:
                        continue
                jobs[run_id] = ev.live_jobs(list(log.events))
            recent = runs(limit=ev.RECENT_RUNS, project=None, token=token)
            return {"status": st, "runs": recent, "jobs": jobs}

        async def stream() -> AsyncIterator[str]:
            differ = ev.Differ()
            seq = 0
            quiet = 0.0
            still: Callable[[Principal], bool] | None = None
            if token.kind == "person":
                still = getattr(daemon.sessions, "still", None)
            elif token.kind == "token":
                from hillab.api.tokens import TokenRegistry

                good = TokenRegistry(daemon.home.tokens).good
                still = lambda p: good(p.id)  # noqa: E731
            yield "retry: 3000\n\n"
            while not daemon.stop_event.is_set() and not await request.is_disconnected():
                # a person suspended, logged out or given other roles, a token revoked or
                # expired: reconnecting decides
                if still is not None and not await asyncio.to_thread(still, token):
                    return
                changes = differ.changes(await asyncio.to_thread(snapshot), time.monotonic())
                for kind, data in changes:
                    seq += 1
                    yield ev.frame(kind, data, seq)
                quiet = 0.0 if changes else quiet + ev.TICK_S
                if quiet >= ev.KEEPALIVE_S:
                    quiet = 0.0
                    yield ev.keepalive()
                await asyncio.sleep(ev.TICK_S)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return r
