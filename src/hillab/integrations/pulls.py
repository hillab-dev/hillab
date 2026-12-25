"""Pull requests through the forge (decisions D17, 0016): who wrote a PR head the poller
found, and ``/hillab approve <sha>`` comments by maintainers on PRs that wait for approval."""

from __future__ import annotations

import logging
from typing import Any

from hillab.records.writer import ResultsTree
from hillab.sched.approvals import PrDecision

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


def scan_approvals(daemon: Any, repo: Any) -> None:
    """``/hillab approve <sha>`` comments by maintainers on PRs that wait for approval."""
    from hillab import plugins
    from hillab.integrations.forge import PullRequest, forge_for
    from hillab.integrations.trust import approver
    from hillab.sched.approvals import ApprovalError, ApprovalLog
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
    for row in rows:
        run = tree.read_run(row["id"])
        if run.pr is None or not run.commit or run.commit in checked:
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
