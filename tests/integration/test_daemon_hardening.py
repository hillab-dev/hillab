"""The daemon's M4 review fixes: a repro is audited as its caller and only of configured repos
(audit #2, roles #7, secrets #5), and a run's commit is resolved to one full SHA before its
trust is decided (submit #3, secrets #6)."""

from __future__ import annotations

import getpass
from pathlib import Path
from typing import Any

import pytest

from jigworks import audit
from jigworks.api.tokens import TokenEntry
from jigworks.home import Config, HealthConfig, RepoConfig
from jigworks.plan.compile import Filters
from jigworks.principal import from_token
from jigworks.records.index import Index
from jigworks.sched.daemon import Daemon
from jigworks.sched.engine import Engine, RunRequest
from jigworks.sched.repro import ReproError
from tests.integration.test_operator import git

TOKEN = from_token(
    TokenEntry(
        id="t1",
        name="jberi",
        sha256="0" * 64,
        scopes=["lab", "read"],
        created_at="2026-12-13T00:00:00Z",
    )
)


def committed(project: Path) -> str:
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    return git(project, "rev-parse", "HEAD")


def original_job(home, fake_lab, project: Path, cfg: Config) -> str:
    sha = committed(project)
    engine = Engine(home, cfg, inventory=fake_lab, index=Index(home.index_location))
    run = engine.execute(
        engine.prepare(
            RunRequest(
                plan_root=project, filters=Filters(tests=["unit"]), repo=str(project), commit=sha
            )
        )
    )
    [job] = [j for j in run.jobs if j.kind == "test"]
    return job.job_id


def daemon(home, fake_lab, cfg: Config) -> Daemon:
    d = Daemon(home, cfg, fake_lab, poll=False)
    d.index = Index(home.index_location)
    return d


def test_a_repro_is_audited_as_its_caller_never_as_requested_by(home, fake_lab, project):
    cfg = Config(health=HealthConfig(canary_idle=None), repos=[RepoConfig(url=str(project))])
    job_id = original_job(home, fake_lab, project, cfg)
    d = daemon(home, fake_lab, cfg)
    with audit.capture() as events:
        d.repro(job_id, by="someone-else", principal=TOKEN)  # over TCP: the token
        d.repro(job_id, by="alice")  # over the socket: the daemon's own user
    actors = [e["actor"] for e in events if e["kind"] == "run.submitted"]
    assert [a["id"] for a in actors] == ["token:t1", f"local:{getpass.getuser()}"]


def test_only_a_configured_repos_run_is_reproduced_over_tcp(home, fake_lab, project):
    cfg = Config(health=HealthConfig(canary_idle=None))  # the run's repo is a local path
    job_id = original_job(home, fake_lab, project, cfg)
    d = daemon(home, fake_lab, cfg)
    with pytest.raises(ReproError, match="not a configured repo"):
        d.repro(job_id, by="jberi", principal=TOKEN)
    assert d.repro(job_id, by="me")["run_id"]  # the socket's user still may


@pytest.mark.plugin("secrets")
def test_a_run_of_an_unconfigured_repo_gets_no_secrets(home, project, monkeypatch):
    import jigworks.sched.daemon as daemon_mod

    sha = committed(project)
    seen: dict[str, Any] = {}

    class FakeEngine:
        def __init__(self, *a: Any, **kw: Any):
            pass

        def prepare(self, req: Any) -> Any:
            seen["secrets"] = self.secrets  # type: ignore[attr-defined]
            raise daemon_mod.RunError("stop")

    monkeypatch.setattr(daemon_mod, "Engine", FakeEngine)
    for cfg, has in ((Config(), False), (Config(repos=[RepoConfig(url=str(project))]), True)):
        d = Daemon(home, cfg, None, poll=False)
        d.index = Index(home.index_location)
        d.logs["r_1"] = daemon_mod.EventLog()
        d._run("r_1", {"repo": str(project), "commit": sha})
        assert (seen["secrets"] is d.secrets) is has


def test_the_commit_is_resolved_to_a_full_sha_before_trust(home, project, monkeypatch):
    import jigworks.sched.daemon as daemon_mod
    from jigworks.git.mirror import Mirror

    sha = committed(project)
    seen: dict[str, Any] = {"trust": [], "checkout": []}
    on_branch, checkout = Mirror.on_branch_or_tag, Mirror.checkout

    def spy_trust(self, s):
        seen["trust"].append(s)
        return on_branch(self, s)

    def spy_checkout(self, s, dest):
        seen["checkout"].append(s)
        return checkout(self, s, dest)

    class FakeEngine:
        def __init__(self, *a: Any, **kw: Any):
            pass

        def prepare(self, req: Any) -> Any:
            seen["request"] = req.commit
            raise daemon_mod.RunError("stop")

    monkeypatch.setattr(Mirror, "on_branch_or_tag", spy_trust)
    monkeypatch.setattr(Mirror, "checkout", spy_checkout)
    monkeypatch.setattr(daemon_mod, "Engine", FakeEngine)
    d = Daemon(home, Config(repos=[RepoConfig(url=str(project))]), None, poll=False)
    d.index = Index(home.index_location)
    for given in (sha[:8], "main"):
        seen["trust"].clear()
        seen["checkout"].clear()
        d.logs["r_1"] = daemon_mod.EventLog()
        body = {"repo": str(project), "commit": given}
        d._run("r_1", body)
        assert seen["trust"] == [sha] and seen["checkout"] == [sha]
        assert seen["request"] == sha and body["commit"] == sha
