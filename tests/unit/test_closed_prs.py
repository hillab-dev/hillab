"""Runs that wait for approval when their pull request is closed or merged (#172)."""

from __future__ import annotations

import pytest

from hillab.home import Config, ForgeConfig, RepoConfig
from hillab.records.index import Index
from hillab.records.models import RunRecord
from hillab.records.writer import ResultsTree
from hillab.sched.approvals import ApprovalError, cancel_closed
from hillab.sched.daemon import Daemon
from tests.helpers.replay import Replay

pytestmark = pytest.mark.plugin("forge")

FW = "https://github.com/acme/fw.git"
SHA, OLD = "a" * 40, "b" * 40
MARK = "<!-- hillab:demo -->"


def pull(number: int = 7, state: str = "closed", sha: str = SHA) -> dict:
    return {
        "number": number,
        "state": state,
        "user": {"login": "mallory", "id": 66},
        "head": {"sha": sha, "repo": {"full_name": "mallory/fw"}},
        "base": {"ref": "main", "repo": {"full_name": "acme/fw"}},
    }


ASKS = {"id": 900, "user": {"login": "bot", "id": 9}, "body": f"/hillab approve {SHA} {MARK}"}
APPROVES = {"id": 3, "user": {"login": "maint", "id": 5}, "body": f"/hillab approve {SHA[:8]}"}


@pytest.fixture
def d(home, monkeypatch):
    monkeypatch.setenv("GH_TOKEN_TEST", "tok")
    repo = RepoConfig(url=FW, pull_requests=True, forge=ForgeConfig(token="env:GH_TOKEN_TEST"))
    d = Daemon(home, Config(repos=[repo]), None, poll=False)
    d.index = Index(home.index_location)
    d.submitted = []  # type: ignore[attr-defined]
    d.submit = lambda body, **kw: d.submitted.append(body) or "r_new"  # type: ignore
    return d


def waits(d, run_id: str = "r_1", *, sha: str = SHA, pr: int = 7, message=None) -> str:
    run = RunRecord(
        run_id=run_id,
        project="demo",
        event="pr",
        trigger="poller",
        trust="untrusted",
        repo=FW,
        ref=f"pull/{pr}",
        commit=sha,
        pr=pr,
        author="mallory",
        started_at="2026-12-25T00:00:00Z",
        outcome="awaiting_approval",
        message=message,
    )
    ResultsTree(d.home.results).write_run(run)
    d.index.upsert_run(run)
    return run_id


def scan(d, http: Replay) -> Replay:
    from hillab.integrations.pulls import scan_approvals

    d.publish_http = http
    scan_approvals(d, d.config.repos[0])
    return http


def read(d, run_id: str = "r_1") -> RunRecord:
    return ResultsTree(d.home.results).read_run(run_id)


def forge(*pulls: dict, comments: list | None = None) -> Replay:
    http = Replay()
    for p in pulls:
        http.on("GET", rf"/pulls/{p['number']}$", 200, p)
    return (
        http.on("GET", r"/issues/\d+/comments", 200, comments if comments is not None else [ASKS])
        .on("GET", r"/collaborators/maint/permission$", 200, {"permission": "write"})
        .on("PATCH", r"/issues/comments/900$", 200, {})
    )


def test_its_waiting_run_is_cancelled_and_the_comment_says_why(d):
    waits(d)
    http = scan(d, forge(pull()))
    run = read(d)
    assert run.outcome == "incomplete" and run.finished_at
    assert run.message == "cancelled: its pull request was closed"
    assert not d.index.awaiting_approval()
    [said] = [c.body["body"] for c in http.sent("PATCH", r"/issues/comments/900$")]
    assert "closed while its run waited" in said and "push a commit" in said
    assert "/hillab approve" not in said and MARK in said
    # a merge may have put the commit on a branch, whose run reports on it
    assert not http.sent("POST", r"/statuses/")
    with pytest.raises(ApprovalError, match="no run is waiting"):
        d.approve(SHA, by="maint")


def test_the_forge_isnt_asked_again(d):
    waits(d)
    scan(d, forge(pull()))
    assert scan(d, forge(pull())).calls == []


def test_the_audit_log_says_hil_lab_did_it(d, monkeypatch):
    from hillab import audit

    seen: list = []
    emit = audit.emit
    monkeypatch.setattr(
        audit, "emit", lambda kind, **kw: seen.append((kind, kw)) or emit(kind, **kw)
    )
    waits(d)
    scan(d, forge(pull()))
    [(kind, kw)] = seen
    assert kind == "run.cancelled" and kw["actor"].kind == "system"


def test_an_approval_doesnt_count_once_its_closed(d):
    waits(d)
    scan(d, forge(pull(), comments=[ASKS, APPROVES]))
    assert d.submitted == [] and read(d).outcome == "incomplete"


@pytest.mark.parametrize("status", [404, 500])
def test_a_forge_that_cant_say_cancels_nothing_and_approvals_still_count(d, status):
    waits(d)
    http = Replay().on("GET", r"/pulls/7$", status, {})
    http.on("GET", r"/issues/7/comments", 200, [])
    scan(d, http)
    assert read(d).outcome == "awaiting_approval"
    http = Replay().on("GET", r"/pulls/7$", status, {})
    http.on("GET", r"/issues/7/comments", 200, [APPROVES])
    http.on("GET", r"/collaborators/maint/permission$", 200, {"permission": "write"})
    scan(d, http)
    assert [b["approval"]["by"] for b in d.submitted] == ["maint"]


def test_older_commits_go_too_but_only_the_heads_run_is_commented_on(d):
    waits(d, "r_1", sha=OLD)
    waits(d, "r_2", sha=SHA)
    http = scan(d, forge(pull()))
    assert not d.index.awaiting_approval()
    assert len(http.sent("GET", r"/pulls/7$")) == 1  # one question for each PR
    assert len(http.sent("PATCH", r"/issues/comments/900$")) == 1


def test_the_same_commit_in_an_open_pr_still_waits(d):
    waits(d, "r_1", pr=8)
    waits(d, "r_2", pr=7)
    scan(d, forge(pull(7), pull(8, "open"), comments=[]))
    assert read(d, "r_2").outcome == "incomplete"
    assert read(d, "r_1").outcome == "awaiting_approval"


def test_a_run_an_approval_continued_is_left_alone(d):
    waits(d, message="approved by maint: continued in run r_9")
    assert scan(d, forge(pull())).calls == []
    assert cancel_closed(d, "r_1") is False  # approved between the question and the cancel
    assert read(d).outcome == "awaiting_approval"


def test_the_run_ends_even_if_the_comment_cant_be_edited(d):
    waits(d)
    http = Replay().on("GET", r"/pulls/7$", 200, pull())
    http.on("GET", r"/issues/7/comments", 403, {})
    scan(d, http)
    assert read(d).outcome == "incomplete"
