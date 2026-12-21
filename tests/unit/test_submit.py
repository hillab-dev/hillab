"""``hillab submit``'s defaults and the event it gets (decision 0016, section 7)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from hillab.api import submit_routes
from hillab.cli.submit import source_defaults

GIT = ["-c", "user.email=t@example.com", "-c", "user.name=t"]


def test_github_actions_environment():
    env = {
        "GITHUB_SERVER_URL": "https://github.com/",
        "GITHUB_REPOSITORY": "acme/fw",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": "3f2a" * 10,
    }
    assert source_defaults(env, Path("/nonexistent")) == {
        "repo": "https://github.com/acme/fw",
        "ref": "refs/heads/main",
        "commit": "3f2a" * 10,
    }
    # GitHub Enterprise; no server URL falls back to github.com
    env2 = {"GITHUB_SERVER_URL": "https://ghe.acme.test", "GITHUB_REPOSITORY": "a/b"}
    assert source_defaults(env2, Path("/nonexistent"))["repo"] == "https://ghe.acme.test/a/b"
    assert source_defaults({"GITHUB_REPOSITORY": "a/b"}, Path("/x"))["repo"] == (
        "https://github.com/a/b"
    )


def test_gitlab_ci_environment():
    base = {
        "GITLAB_CI": "true",
        "CI_PROJECT_URL": "https://gitlab.com/acme/fw",
        "CI_COMMIT_SHA": "3f2a" * 10,
    }
    nowhere = Path("/nonexistent")
    branch = {**base, "CI_COMMIT_BRANCH": "main"}
    assert source_defaults(branch, nowhere) == {
        "repo": "https://gitlab.com/acme/fw",
        "ref": "refs/heads/main",
        "commit": "3f2a" * 10,
    }
    tag = {**base, "CI_COMMIT_TAG": "v1.2.0"}
    assert source_defaults(tag, nowhere)["ref"] == "refs/tags/v1.2.0"
    mr = {**base, "CI_MERGE_REQUEST_IID": "12", "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": "9b1c" * 10}
    # a merged-results pipeline: the merge request's head, not GitLab's merge commit
    assert source_defaults(mr, nowhere) == {
        "repo": "https://gitlab.com/acme/fw",
        "ref": "refs/merge-requests/12/head",
        "commit": "9b1c" * 10,
    }
    # a plain merge request pipeline leaves the source SHA empty
    mr_plain = {**mr, "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": ""}
    assert source_defaults(mr_plain, nowhere)["commit"] == "3f2a" * 10


def test_a_gitlab_job_never_sends_its_checkouts_origin(tmp_path: Path):
    """GitLab's checkout has the job token in origin's URL: the job's variables win."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    origin = "https://gitlab-ci-token:glcbt-secret@gitlab.com/acme/fw.git"
    subprocess.run(["git", "remote", "add", "origin", origin], cwd=tmp_path, check=True)
    env = {"GITLAB_CI": "true", "CI_PROJECT_URL": "https://gitlab.com/acme/fw"}
    assert source_defaults(env, tmp_path)["repo"] == "https://gitlab.com/acme/fw"


def test_git_checkout(tmp_path: Path):
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *GIT, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "dev")
    (tmp_path / "f").write_text("x")
    git("add", "-A")
    git("commit", "-qm", "one")
    git("remote", "add", "origin", "git@github.com:acme/fw.git")
    assert source_defaults({}, tmp_path) == {
        "repo": "git@github.com:acme/fw.git",
        "ref": "refs/heads/dev",
        "commit": git("rev-parse", "HEAD"),
    }
    git("checkout", "-q", "--detach")
    assert source_defaults({}, tmp_path)["ref"] is None


def test_outside_a_checkout(tmp_path: Path):
    assert source_defaults({}, tmp_path) == {"repo": None, "ref": None, "commit": None}


def test_submit_event_follows_what_the_coordinator_knows(monkeypatch):
    from hillab.plan import models

    assert submit_routes.submit_event()[0] == (
        "submit" if "submit" in models.BUILTIN_EVENTS else "manual"
    )
    monkeypatch.setattr(models, "BUILTIN_EVENTS", (*models.BUILTIN_EVENTS, "submit"))
    assert submit_routes.submit_event()[0] == "submit"
