"""The limits in config.yaml reach what they limit (#200, step 3)."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from hillab.home import Config, Home, auth_days

AUTH = {
    "public_url": "https://ci.example",
    "providers": [
        {"name": "github", "kind": "github", "client_id": "x", "allow": {"users": ["alice"]}}
    ],
}


def _config(**kw) -> Config:
    return Config.model_validate(kw)


@pytest.mark.parametrize(
    "bad",
    [
        {"max_runs": 0},
        {"repos": [{"url": "u", "fetch_timeout": 0}]},
        {"repos": [{"url": "u", "forge": {"timeout": "soon"}}]},
        {"notify": [{"url": "u", "timeout": 0}]},
        {"health": {"notify_timeout": "0s"}},
        {"execution": {"stop_grace": 0}},
        {"execution": {"exit_grace": "x"}},
        {"environments": {"timeout": 0}},
        {"builds": {"at_once": 0}},
        {"limits": {"source_mb": 0}},
        {"limits": {"upload_gb": float("inf")}},
        {"agent": {"coordinator": "ci-host:8470"}},
        {"agent": {"listen": "8790"}},
        {"agent": {"runs": ["builds"]}},
        {"agent": {"token": "abc"}},
        {
            "store": {
                "mirror": {
                    "url": "s3://b",
                    "access_key": "env:A",
                    "secret_key": "env:B",
                    "retries": -1,
                }
            }
        },
    ],
)
def test_a_bad_limit_is_refused_when_the_config_loads(bad):
    with pytest.raises(ValidationError):
        _config(**bad)


@pytest.mark.parametrize(
    ("days", "why"),
    [
        ({"personal_token_days": 100, "personal_token_max_days": 30}, "is more than"),
        ({"invite_days": 0}, "invite_days"),
        ({"personal_token_max_days": 4000}, "personal_token_max_days"),
    ],
)
def test_impossible_token_and_invitation_days_are_refused(days, why):
    with pytest.raises(ValidationError, match=why):
        _config(api={"listen": "127.0.0.1:0"}, auth={**AUTH, **days})


def test_a_clone_and_a_fetch_get_the_repos_own_time(tmp_path, monkeypatch):
    from hillab.git import mirror

    cfg = _config(repos=[{"url": "https://x/big.git", "fetch_timeout": "2h"}])
    assert cfg.fetch_timeout_s("https://x/big.git") == 7200
    assert cfg.fetch_timeout_s("https://x/other.git") == 300
    took: list[tuple[str, float]] = []

    def run(argv, timeout, **kw):
        took.append((argv[1], timeout))
        if argv[1] == "clone":
            Path(argv[-1]).mkdir(parents=True)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    mirror.Mirror(tmp_path, "https://x/big.git", 7200).fetch()
    assert took == [("clone", 7200), ("fetch", 7200)]


def test_the_poller_uses_it(tmp_path, monkeypatch):
    from hillab.git import poller

    made: list[float] = []

    class Stop(Exception): ...

    def mirror(repos_dir, url, fetch_timeout_s):
        made.append(fetch_timeout_s)
        raise Stop

    monkeypatch.setattr(poller, "Mirror", mirror)
    monkeypatch.setattr(poller, "ls_remote", lambda *a, **k: {"refs/heads/main": "a" * 40})
    repo = _config(repos=[{"url": "u", "fetch_timeout": "20m"}]).repos[0]
    with pytest.raises(Stop):
        poller.poll_repo(repo, tmp_path / "repos", {}, lambda ref, sha: None, False)
    assert made == [1200]


def test_max_runs_is_the_configs_unless_the_option_says(tmp_path):
    from hillab.sched.daemon import Daemon

    cfg = _config(max_runs=7, limits={"upload_gb": 0.5})
    d = Daemon(Home(tmp_path / "a"), cfg, None)
    assert d.max_runs == 7
    assert d.lease_grants.upload_cap == 512 * 2**20
    d.lease_grants.grant("l-1", {}, 60)
    assert d.lease_grants._grants["l-1"].upload_cap == 512 * 2**20
    if d.grants is not None:  # the workers plug-in's
        assert d.grants.upload_cap == 512 * 2**20
    assert Daemon(Home(tmp_path / "b"), cfg, None, max_runs=2).max_runs == 2


def test_a_plan_directory_may_be_as_big_as_the_config_says(tmp_path):
    from hillab.remote.sources import SourceTooLarge, pack

    (tmp_path / "f").write_bytes(b"x" * 2**20)
    pack(tmp_path, 1.5)
    with pytest.raises(SourceTooLarge, match=r"more than 0.5 MB.*limits.source_mb"):
        pack(tmp_path, 0.5)


def test_every_step_of_an_environment_gets_the_configs_time(tmp_path, monkeypatch):
    from hillab.sched import environments

    monkeypatch.setattr(environments, "prune", lambda *a, **k: None)
    for timeout, want in ((None, [3600, 14400]), ("8h", [28800, 28800])):
        eng = SimpleNamespace(
            config=_config(environments={"timeout": timeout}),
            home=Home(tmp_path),
            env_sandbox=None,
            listener=lambda *a: None,
        )
        builder = environments.env_maker(eng).builder  # type: ignore[arg-type]
        got: list[float] = []
        monkeypatch.setattr(
            type(builder),
            "_host",
            lambda self, argv, cwd, log, env, timeout, got=got: (
                got.append(timeout) or subprocess.CompletedProcess(argv, 0)
            ),
        )
        builder._run(["pip"], tmp_path, tmp_path / "log")
        builder._run(["west", "update"], tmp_path, tmp_path / "log", timeout=4 * 3600)
        assert got == want


def test_the_forge_and_chat_get_their_own_time(monkeypatch):
    import urllib.request

    from hillab.integrations import chat
    from hillab.integrations.forge import forge_for

    took: list[float] = []

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a): ...

        def read(self):
            return b"{}"

    def urlopen(req, timeout):
        took.append(timeout)
        return Answer()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    cfg = _config(
        repos=[{"url": "https://github.com/a/b.git", "forge": {"token": "t", "timeout": "40s"}}],
        notify=[{"url": "https://chat.example/x", "timeout": "50s"}],
    )
    forge = forge_for(cfg.repos[0])
    assert forge is not None
    forge.http("GET", "https://api.github.com/x", {}, None)  # type: ignore[attr-defined]
    chat.send(cfg.notify[0], "hello")
    assert took == [40, 50]


def test_notify_command_and_the_mirror_get_theirs(tmp_path, monkeypatch):
    from hillab.sched.health import HealthKeeper
    from hillab.service.store.s3 import S3

    keeper = HealthKeeper.__new__(HealthKeeper)
    keeper.config = _config(health={"notify_command": "true", "notify_timeout": "2m"}).health
    keeper.home = Home(tmp_path)
    took: list[float] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, timeout, **k: took.append(timeout))
    keeper.notify("s", "quarantined", "x")
    assert took == [120]
    monkeypatch.setenv("K", "k")
    keys = {"access_key": "env:K", "secret_key": "env:K"}
    cfg = _config(store={"mirror": {"url": "s3://b/p", **keys, "timeout": "5m", "retries": 9}})
    assert cfg.store.mirror is not None
    s3 = S3.from_config(cfg.store.mirror)
    assert (s3.timeout, s3.retries) == (300, 9)


def test_the_graces_are_this_machines(tmp_path):
    from hillab.sched.executor import EXIT_GRACE_S, TERM_GRACE_S, Graces

    assert Graces.of(Config()) == Graces(TERM_GRACE_S, EXIT_GRACE_S)
    got = Graces.of(_config(execution={"stop_grace": "2m", "exit_grace": 5}))
    assert got == Graces(120, 5)


def test_a_worker_gets_the_coordinators_graces():
    from hillab.sched.executor import EXIT_GRACE_S, TERM_GRACE_S, Graces

    sent = Graces(120, 5)
    assert Graces.from_body({"graces": sent.to_body()}) == sent
    assert Graces.from_body({}) == Graces(TERM_GRACE_S, EXIT_GRACE_S)


@pytest.mark.posix_only
@pytest.mark.parametrize(("kept", "ends"), [(True, "grace"), (False, "at once")])
def test_the_lease_is_kept_while_a_stopped_test_tears_down(tmp_path, kept, ends):
    """Without a heartbeat its station would go to another test in the middle of it."""
    from hillab.sched.executor import _stop
    from hillab.util import hostos

    deaf = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"
    proc = subprocess.Popen(
        [sys.executable, "-c", deaf], stdout=subprocess.PIPE, **hostos.group_popen_kwargs()
    )
    assert proc.stdout is not None
    proc.stdout.readline()
    beats: list[float] = []

    def beat() -> bool:
        beats.append(time.monotonic())
        return kept

    t0 = time.monotonic()
    _stop(proc, tmp_path / "stop", 2.0, beat, 0.2)
    took = time.monotonic() - t0
    assert proc.poll() is not None
    if ends == "grace":
        assert took >= 2 and len(beats) >= 4
    else:
        assert took < 1.5 and len(beats) == 1


def test_a_worker_builds_as_many_at_once_as_it_says(tmp_path, monkeypatch):
    from hillab.records.models import TestRecord
    from hillab.service.workers.jobs import AgentJobs

    tarball = tmp_path / "src.tar"
    tarball.write_bytes(b"x")
    go = threading.Event()

    def build(self, job, secrets):
        go.wait(10)
        return TestRecord(
            kind="build", test_id="b", job_id=job.id, attempt=1, run_id="r",
            status="passed", started_at="2026-01-01T00:00:00Z",
        )  # fmt: skip

    monkeypatch.setattr(AgentJobs, "_build", build)
    jobs = AgentJobs(
        Home(tmp_path / "home").ensure(), ["zephyr"], lambda d: tarball, builds_at_once=2
    )
    body = {"kind": "build", "system": "zephyr", "attempt": 1, "source": "d", "run_id": "r"}
    ids = [jobs.start({**body, "job_id": f"j{i}"})["id"] for i in range(3)]

    def states() -> list[str]:
        return sorted(jobs.get(i).state for i in ids)

    def wait_for(want: list[str]) -> None:
        deadline = time.monotonic() + 10
        while states() != want:
            assert time.monotonic() < deadline, states()
            time.sleep(0.02)

    wait_for(["queued", "running", "running"])
    go.set()
    wait_for(["done"] * 3)


def test_how_long_invitations_and_personal_tokens_last():
    assert auth_days(Config()) == {"invite": 7, "personal_token": 90, "personal_token_max": 365}
    days = {"invite_days": 2, "personal_token_days": 10, "personal_token_max_days": 20}
    assert auth_days(_config(api={"listen": "127.0.0.1:0"}, auth={**AUTH, **days})) == {
        "invite": 2,
        "personal_token": 10,
        "personal_token_max": 20,
    }


# ------------------------------------------------------------------ agent:
@pytest.fixture
def served(tmp_path, monkeypatch):
    """What ``hillab agent``/``worker`` would serve with, from its options and this config."""
    from typer.testing import CliRunner

    from hillab import plugins
    from hillab.cli import agent as cli
    from hillab.cli import app
    from hillab.remote import agent as remote

    home = tmp_path / "home"
    home.mkdir()

    class Served(Exception): ...

    seen: dict = {}

    def jobs(h, offers, path, **kw):
        seen.update(offers=offers, **kw)
        return SimpleNamespace(recover=lambda: None)

    def agent(inv, root, locks, *, name, key, jobs):
        seen["name"] = name
        raise Served

    monkeypatch.setattr(plugins, "worker_jobs", jobs)
    monkeypatch.setattr(plugins, "worker_sandbox", lambda engine, cfg, root: f"sandbox:{engine}")
    monkeypatch.setattr(remote, "Agent", agent)
    monkeypatch.setattr(cli, "offerable_builds", lambda: ("zephyr", "yocto"))
    monkeypatch.delenv("HILLAB_COORDINATOR", raising=False)

    def run(config: str, *args: str) -> dict:
        (home / "config.yaml").write_text(config)
        seen.clear()
        res = CliRunner().invoke(app, [*args, "--home", str(home)])
        assert isinstance(res.exception, Served), res.output
        return dict(seen)

    return run


CONFIG = """
agent:
  coordinator: https://ci.example
  name: bench-1
  builds: [zephyr]
  runs: [sims]
  sandbox: podman
  untrusted_only: true
  no_secrets: true
builds: { at_once: 3 }
"""


@pytest.mark.posix_only
@pytest.mark.parametrize("command", ["agent", "worker"])
def test_an_agent_starts_from_its_config_alone(served, command):
    got = served(CONFIG, command)
    assert got["name"] == "bench-1"
    assert got["coordinator"] == "https://ci.example"
    assert (got["offers"], got["runs"]) == (["zephyr"], ["sims"])
    assert got["sandbox"] == "sandbox:podman"
    assert got["untrusted_only"] and got["no_secrets"]
    assert got["builds_at_once"] == 3


@pytest.mark.posix_only
def test_an_option_wins_over_the_config(served, monkeypatch):
    options = ["--name", "other", "--builds", "yocto", "--runs", "tests", "--sandbox", "docker"]
    got = served(CONFIG, "worker", "--coordinator", "http://b", *options)
    assert (got["name"], got["coordinator"]) == ("other", "http://b")
    assert (got["offers"], got["runs"], got["sandbox"]) == (["yocto"], ["tests"], "sandbox:docker")
    monkeypatch.setenv("HILLAB_COORDINATOR", "http://env")
    assert served(CONFIG, "worker")["coordinator"] == "http://env"


@pytest.mark.posix_only
def test_a_worker_needs_a_coordinator_from_somewhere(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from hillab.cli import app

    monkeypatch.delenv("HILLAB_COORDINATOR", raising=False)
    res = CliRunner().invoke(app, ["worker", "--home", str(tmp_path)])
    assert res.exit_code == 2
    assert "agent.coordinator" in res.output


@pytest.mark.posix_only
def test_a_worker_without_runs_takes_both_kinds(served):
    got = served("agent: { coordinator: 'http://c' }", "worker")
    assert got["runs"] == ["sims", "tests"]
