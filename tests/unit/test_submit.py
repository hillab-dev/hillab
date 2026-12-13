"""``jigworks submit``'s defaults and the event it gets (decision 0016, section 7)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from jigworks.api import submit_routes
from jigworks.cli.submit import source_defaults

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
    from jigworks.plan import models

    assert submit_routes.submit_event()[0] == (
        "submit" if "submit" in models.BUILTIN_EVENTS else "manual"
    )
    monkeypatch.setattr(models, "BUILTIN_EVENTS", (*models.BUILTIN_EVENTS, "submit"))
    assert submit_routes.submit_event()[0] == "submit"
