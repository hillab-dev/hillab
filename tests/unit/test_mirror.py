"""The coordinator's clones of the repos it runs."""

from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hillab.git import mirror as mirror_module
from hillab.git.mirror import Mirror


def _repo(root: Path) -> Path:
    root.mkdir()

    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n")
    git("add", "-A")
    git("commit", "-qm", "a")
    return root


def test_runs_that_start_together_share_one_clone(tmp_path):
    repo = _repo(tmp_path / "repo")
    repos = tmp_path / "repos"
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: Mirror(repos, str(repo)).fetch().resolve("main"), range(8)))
    assert len(set(got)) == 1


def test_a_clone_cut_short_is_started_again(tmp_path):
    repo = _repo(tmp_path / "repo")
    mirror = Mirror(tmp_path / "repos", str(repo))
    part = mirror.path.with_suffix(".part")
    part.mkdir(parents=True)
    (part / "HEAD").write_text("half a clone")
    assert mirror.fetch().resolve("main")
    assert not part.exists()


def test_nothing_else_changes_a_clone_while_a_run_does(tmp_path, monkeypatch):
    """A fetch fails on another run's checkout that is half made ("bad object
    worktrees/<run>/HEAD"), so what changes a repo's clone never overlaps."""
    repo = _repo(tmp_path / "repo")
    git, busy, overlaps = mirror_module._git, threading.Lock(), []

    def watched(args, *a, **kw):
        if args[0] not in ("clone", "fetch", "worktree"):
            return git(args, *a, **kw)
        alone = busy.acquire(blocking=False)
        if not alone:
            overlaps.append(args[:2])
        try:
            time.sleep(0.02)
            return git(args, *a, **kw)
        finally:
            if alone:
                busy.release()

    monkeypatch.setattr(mirror_module, "_git", watched)

    def run(n: int) -> None:
        m = Mirror(tmp_path / "repos", str(repo)).fetch()
        dest = m.checkout(m.resolve("main"), tmp_path / "checkouts" / str(n))
        assert (dest / "a.txt").exists()
        m.checkout(m.resolve("main"), dest)  # over one left behind
        m.remove_checkout(dest)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(run, range(6)))
    assert not overlaps
    assert not list((tmp_path / "checkouts").iterdir())
