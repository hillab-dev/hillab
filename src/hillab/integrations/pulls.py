"""Pull requests through the forge (decisions D17, 0016): who wrote a PR head the poller
found, and what happened on the PRs that wait for approval: ``/hillab approve <sha>`` comments
by maintainers, and closing."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hillab.records.writer import ResultsTree
from hillab.sched.approvals import PrDecision, continued

if TYPE_CHECKING:
    from hillab.integrations.forge import PullInfo
    from hillab.records.models import RunRecord

log = logging.getLogger("hillab.integrations.pulls")


def decide(daemon: Any, repo: Any, t: Any) -> PrDecision:
    """Whether to run a PR head the poller found, and its trust (forge errors: untrusted)."""
    from hillab.integrations.forge import ForgeError, forge_for
    from hillab.integrations.trust import decide_pr

    forge = None
    if repo.forge is not None:
        try:
            forge = forge_for(repo, daemon.publish_http)
        except ForgeError as e:
            log.warning("%s: %s", repo.url, e)
    return decide_pr(forge, t.pr, t.sha, t.base_branches)


def _pull(forge: Any, number: int) -> PullInfo | None:
    """The PR, or None if the forge can't say now: it's then taken as open, never as closed."""
    try:
        return forge.pull(number)
    except Exception as e:
        log.warning("PR %s: %s; can't tell whether it's open", number, e)
        return None


def _say_closed(daemon: Any, repo: Any, forge: Any, run: RunRecord) -> None:
    """HIL Lab's comment on the PR asked for an approval: say that it was closed instead. The
    commit's statuses stay as they are: a merge may have put the same commit on a branch, whose
    run reports there too."""
    from hillab.integrations.forge import PullRequest
    from hillab.integrations.publish import comment, marker, run_link

    if not repo.forge.pr_comment or run.partial or run.pr is None:
        return
    body = comment(run, report_url=run_link(daemon.config, run))
    try:
        forge.upsert_comment(PullRequest(run.pr), marker(run), body)
    except Exception as e:  # the run is cancelled all the same
        log.warning("PR %s: comment: %s", run.pr, e)


def scan_approvals(daemon: Any, repo: Any) -> None:
    """``/hillab approve <sha>`` comments by maintainers on PRs that wait for approval. The runs
    of a PR that was closed or merged are cancelled, so its comments aren't read again.
    Reopening it starts nothing until a new commit is pushed: noticing that would mean asking
    about closed PRs for ever."""
    from hillab import plugins
    from hillab.integrations.forge import PullRequest, forge_for
    from hillab.integrations.trust import approver
    from hillab.sched.approvals import ApprovalError, ApprovalLog, cancel_closed
    from hillab.util.urls import norm_url

    assert daemon.index is not None
    rows = [
        r
        for r in daemon.index.awaiting_approval()
        if r["repo"] and norm_url(r["repo"]) == norm_url(repo.url)
    ]
    if not rows:
        return
    forge = forge_for(repo, daemon.publish_http)
    if forge is None:
        return
    store = ApprovalLog(daemon.home.approvals)
    tree = ResultsTree(daemon.home.results)
    checked: set[str] = set()
    pulls: dict[int, PullInfo | None] = {}
    for row in rows:
        run = tree.read_run(row["id"])
        if run.pr is None or not run.commit or continued(run.message):
            continue
        if run.pr not in pulls:
            pulls[run.pr] = _pull(forge, run.pr)
        info = pulls[run.pr]
        if info is not None and not info.open:
            # an older commit's run says nothing on the PR: the comment there is the head's
            if cancel_closed(daemon, run.run_id) and info.head_sha == run.commit:
                _say_closed(daemon, repo, forge, tree.read_run(run.run_id))
            continue
        if run.commit in checked:
            continue
        checked.add(run.commit)
        if store.get(repo.url, run.commit) is not None:
            continue
        c = approver(
            forge,
            # left out, not refused below: theirs would keep a maintainer's later one from counting
            [
                c
                for c in forge.comments(PullRequest(run.pr))
                if plugins.comment_refusal(daemon, repo.url, c.author, c.author_id) is None
            ],
            run.commit,
            author=run.author,  # never the PR's own author (decision 0016, section 4.3)
            maintainers_approve="maintainer" in repo.policy.approve,
        )
        if c is not None:
            try:
                daemon.approve(
                    run.commit,
                    by=c.author,
                    via=f"PR comment {c.id}",
                    repo=repo.url,  # this repo's runs only: the comment's on its PR
                    author_id=c.author_id,
                )
            except ApprovalError as e:
                log.info("approval comment %s: %s", c.id, e)
