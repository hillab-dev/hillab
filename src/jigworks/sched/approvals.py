"""Per-commit approvals of untrusted runs (decision D17), and what is decided about a PR head
before it runs. Core's: ``jigworks approve`` and the poller use them; the forge plug-in checks
PR authors and reads ``/jigworks approve`` comments."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jigworks import plugins
from jigworks.records.writer import ResultsTree
from jigworks.util.fs import atomic_write_text
from jigworks.util.timefmt import iso
from jigworks.util.urls import norm_url

if TYPE_CHECKING:
    from jigworks.sched.daemon import Daemon

log = logging.getLogger("jigworks.daemon")


class ApprovalStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, dict[str, dict[str, Any]]]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def get(self, repo: str, sha: str) -> dict[str, Any] | None:
        return self.load().get(norm_url(repo), {}).get(sha)

    def add(
        self, repo: str, sha: str, *, by: str, via: str, pr: int | None, by_id: str | None = None
    ) -> dict[str, Any]:
        """``by_id``: the approver's stable id (decision 0016), so a rename can't hide who."""
        data = self.load()
        entry: dict[str, Any] = {"by": by, "at": iso(), "via": via}
        if by_id:
            entry["by_id"] = by_id
        if pr is not None:
            entry["pr"] = pr
        data.setdefault(norm_url(repo), {})[sha] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, json.dumps(data, indent=2, sort_keys=True) + "\n")
        return entry


@dataclass
class PrDecision:
    run: bool
    trust: str = "untrusted"
    author: str | None = None
    base_ref: str | None = None
    why: str = ""


class ApprovalError(Exception):
    pass


class ApprovalForbidden(ApprovalError):
    """The caller may not act for the commit's project (decision 0014)."""


def _forge_actor(provider: str, login: str, author_id: int | str | None) -> Any:
    """A PR comment's author as an audit actor, by the forge's immutable id when there is one
    (decision 0016, section 4.3)."""
    from jigworks.principal import forge_actor

    return forge_actor(provider, login, author_id=author_id)


# ------------------------------------------------------------------ trust (D17)
def approve(
    dm: Daemon,
    commit: str,
    *,
    by: str,
    via: str = "cli",
    may: Callable[[str], bool] | None = None,
    principal: Any = None,
    repo: str | None = None,
    author_id: int | str | None = None,
) -> dict[str, Any]:
    """Approve an untrusted commit: re-run it as ``approved`` (hardware jobs included).
    ``may``: whether the caller may act for a repo URL (its token's projects).
    ``principal``: who asked (decision 0016): checked by ``policy.check_approve``, and
    recorded in the audit log and as ``by_id``. Without one, a ``PR comment`` approval is
    the comment's forge author (``author_id``: its immutable forge id); anything else is the
    Unix socket's user. ``repo``: approve the commit's runs of this repo only; without it,
    a commit waiting in more than one repo is refused."""
    from jigworks import audit, policy
    from jigworks.principal import local
    from jigworks.sched.approvals import ApprovalStore
    from jigworks.util.urls import norm_url

    actor: Any = principal if principal is not None else local(by)

    assert dm.index is not None
    commit = commit.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        raise ApprovalError("give a commit SHA (at least 7 hex digits)")
    with dm._approve_lock:
        rows = dm.index.awaiting_approval(commit)
        if repo is not None:  # a PR comment approves its own repo's runs, nobody else's
            rows = [r for r in rows if r["repo"] and norm_url(r["repo"]) == norm_url(repo)]
        if not rows:
            raise ApprovalError(
                f"no run is waiting for approval of commit {commit}"
                + (f" in {repo}" if repo is not None else "")
            )
        if len({r["commit"] for r in rows}) > 1:
            raise ApprovalError(f"{commit} matches several commits; give more digits")
        repos = sorted({norm_url(r["repo"]) for r in rows if r["repo"]})
        if len(repos) > 1:
            raise ApprovalError(
                f"{commit} waits for approval in several repos ({', '.join(repos)}): "
                "name the one to approve (--repo)"
            )
        tree = ResultsTree(dm.home.results)
        run = tree.read_run(rows[0]["id"])
        assert run.commit is not None and run.repo is not None
        project = dm.config.project_of(run.repo)
        if principal is None and via.startswith("PR comment"):  # the comment's author
            actor = _forge_actor(policy.forge_kind(dm.config, run.repo), by, author_id)
        known_labs = [s.lab for s in dm.inventory.stations] if dm.inventory else ()
        # where approved code would run: their lab-admins read the event (decision 0016)
        labs = policy.approve_labs(dm.config, project, known_labs)
        refusal: str | None = None
        if may is not None and not may(run.repo):
            refusal = (
                f"{run.commit[:10]} is a commit of {project!r}, "
                "a project this token doesn't act for"
            )
        else:
            try:
                policy.check_approve(actor, run, dm.config, known_labs=known_labs)
            except policy.Forbidden as e:
                refusal = str(e)
        if refusal is not None:
            audit.refused(
                "run.approved",
                actor=actor,
                subject=audit.Subject("run", run.run_id),
                project=project,
                reason=refusal,
                labs=labs,
            )
            raise ApprovalForbidden(refusal)
        store = ApprovalStore(dm.home.approvals)
        done = store.get(run.repo, run.commit)
        if done is not None:
            raise ApprovalError(
                f"{run.commit[:10]} was already approved by {done['by']} ({done['at']})"
            )
        # required: if it can't be recorded, the approval isn't made (decision 0016)
        audit.emit(
            "run.approved",
            actor=actor,
            subject=audit.Subject("run", run.run_id),
            labs=labs,
            project=project,
            commit=run.commit,
            repo=run.repo,
            via=via,
            approved_runs=[r["id"] for r in rows],
        )
        entry = store.add(run.repo, run.commit, by=by, via=via, pr=run.pr, by_id=actor.id)
        rid = dm.submit(
            {
                "repo": run.repo,
                "ref": run.ref,
                "commit": run.commit,
                "event": run.event,
                "trigger": "approval",
                "priority": "pr",
                "trust": "approved",
                "pr": run.pr,
                "author": run.author,
                "approval": {"by": by, "by_id": actor.id, "at": entry["at"]},
                "baseline_run": run.baseline_run,
                "project": run.project,
            }
        )
        for row in rows:  # the runs that waited now point at the approved one
            waited = tree.read_run(row["id"])
            waited.message = f"approved by {by}: continued in run {rid}"
            tree.write_run(waited)
    log.info("commit %s approved by %s (%s) -> run %s", run.commit[:10], by, via, rid)
    return {"run_id": rid, "commit": run.commit, "approved_runs": [r["id"] for r in rows]}


def pr_body(dm: Daemon, repo: Any, t: Any) -> dict[str, Any] | None:
    """Trust and baseline for a PR head the poller found; None: don't run it."""
    from jigworks.sched.approvals import ApprovalStore

    assert dm.index is not None
    d = plugins.decide_pr(dm, repo, t)  # the forge plug-in asks who wrote it
    if not d.run:
        log.info("PR %s@%s not run: %s", t.pr, t.sha[:10], d.why)
        return None
    body: dict[str, Any] = {"trust": d.trust, "pr": t.pr, "author": d.author}
    if d.base_ref:  # what a trusted PR's secrets' refs match (decision 0016, 5.1)
        body["base_ref"] = d.base_ref
    if d.trust == "untrusted":
        approved = ApprovalStore(dm.home.approvals).get(repo.url, t.sha)
        if approved is not None:
            body["trust"] = "approved"
            body["approval"] = {"by": approved["by"], "at": approved["at"]}
    if d.base_ref and t.project:
        rows = dm.index.find_runs(project=t.project, ref=d.base_ref)
        if rows:
            body["baseline_run"] = rows[0]["id"]
    log.info("PR %s@%s: %s (%s)", t.pr, t.sha[:10], body["trust"], d.why)
    return body
