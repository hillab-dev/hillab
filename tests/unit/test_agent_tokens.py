"""An agent's name belongs to the token that first registered it, and a restricted token's
agent takes only its projects' jobs (decisions 0014, 0015 and 0016; secrets review #2)."""

from __future__ import annotations

from typing import Any

import pytest

from jigworks.api.tokens import TokenEntry
from jigworks.home import Config, LabConfig, RepoConfig
from jigworks.principal import Principal, from_token, local
from jigworks.sched import loops
from jigworks.sched.daemon import Daemon
from jigworks.sched.runstate import EventLog

FW = "https://github.com/acme/fw"
OTHER = "https://github.com/acme/other"


def tok(tid: str, labs: list[str] | None = None, projects: list[str] | None = None) -> Principal:
    return from_token(
        TokenEntry(
            id=tid,
            name=f"agent-{tid}",
            sha256="0" * 64,
            scopes=["agent"],
            labs=labs,
            projects=projects,
            created_at="2026-12-13T00:00:00Z",
        )
    )


def worker(url: str = "http://10.0.0.1:9", key: str = "k" * 16, **kw: Any) -> dict[str, Any]:
    from jigworks.remote.protocol import PROTOCOL_VERSION

    return {
        "protocol": PROTOCOL_VERSION,
        "name": "secure",
        "url": url,
        "key": key,
        "builds": ["command"],
        "runs": ["sims", "tests"],
        "secrets": True,
        **kw,
    }


def config() -> Config:
    return Config(
        repos=[RepoConfig(url=FW), RepoConfig(url=OTHER)],
        labs=[LabConfig(id="fw-bench", projects=["fw"])],
    )


def test_an_agents_name_belongs_to_the_token_that_first_registered_it(home):
    d = Daemon(home, config(), None, poll=False)
    good, evil = tok("good"), tok("evil", labs=["otherlab"])
    d.register_agent(worker(), principal=good)
    with pytest.raises(ValueError, match="another token"):
        d.register_agent(worker("http://6.6.6.6:9", "e" * 16), principal=evil)
    (w,) = d.connected_workers()
    assert (w.url, w.key) == ("http://10.0.0.1:9", "k" * 16)
    d.register_agent(worker(), principal=good)  # its heartbeat: still fine

    # a restart remembers the owner, even of an agent with no stations (no inventory file)
    d2 = Daemon(home, config(), None, poll=False)
    with pytest.raises(ValueError, match="another token"):
        d2.register_agent(worker("http://6.6.6.6:9", "e" * 16), principal=evil)
    assert "secure" not in d2.agents
    d2.register_agent(worker(), principal=good)
    assert d2.agents["secure"].token_id == "token:good"
    assert (home.root / "agents" / "secure.owner.json").stat().st_mode & 0o777 == 0o600


def test_an_agents_tunnel_belongs_to_the_token_that_registered_it(home, monkeypatch):
    d = Daemon(home, config(), None, poll=False)
    good, evil = tok("good"), tok("evil")
    monkeypatch.setattr(d.tunnels, "url", lambda name: "http://127.0.0.1:1")
    # a tunnel opened by one token can't carry another token's registration
    assert d.claim_tunnel("secure", evil.id) is None
    with pytest.raises(ValueError, match="tunnel was opened with another token"):
        d.register_agent(worker("tunnel"), principal=good)
    # the owner's own tunnel works; then no other token may open that name's tunnel
    assert d.claim_tunnel("secure", good.id) is None
    d.register_agent(worker("tunnel"), principal=good)
    assert d.claim_tunnel("secure", evil.id) == "agent secure is registered with another token"
    assert d.claim_tunnel("secure", good.id) is None


def test_the_unix_socket_registers_as_before(home):
    d = Daemon(home, config(), None, poll=False)
    d.register_agent(worker())
    d.register_agent(worker("http://10.0.0.2:9"), principal=local())
    assert (
        d.agents["secure"].token_id is None and d.connected_workers()[0].url == "http://10.0.0.2:9"
    )
    # R-S1: no token takes over a name the socket registered; it's adopted (below)
    with pytest.raises(ValueError, match="jigworks agent adopt secure"):
        d.register_agent(worker(), principal=tok("first"))
    assert d.agents["secure"].token_id is None


@pytest.mark.parametrize(
    ("labs", "projects", "takes"),
    [
        (None, None, {"fw", "other", None}),  # unrestricted: every run, as before
        (None, ["fw"], {"fw"}),
        (["fw-bench"], None, {"fw"}),  # the projects its labs allow
        (["fw-bench"], ["other"], set()),
        # a lab with no entry is public: every project, but never a local directory (R-S2)
        (["public-bench"], None, {"fw", "other"}),
    ],
)
def test_a_restricted_agent_token_takes_only_its_projects_jobs(home, labs, projects, takes):
    d = Daemon(home, config(), None, poll=False)
    d.register_agent(worker(), principal=tok("w", labs=labs, projects=projects))
    got = {p for p in ("fw", "other", None) if d.connected_workers(p)}
    assert got == takes
    assert len(d.connected_workers()) == 1  # no project given: the engine's other callers


def test_the_engine_gets_the_runs_project(home, monkeypatch):
    """The daemon binds connected_workers to the run's project (not the engine's choice)."""
    import jigworks.sched.daemon as daemon_mod

    seen: dict[str, Any] = {}

    class Engine:
        def __init__(self, *a: Any, connected_workers: Any = None, **kw: Any):
            seen["agents"] = connected_workers()

        def prepare(self, req: Any) -> Any:
            raise loops.RunError("stop here")

    monkeypatch.setattr(loops, "Engine", Engine)
    d = Daemon(home, config(), None, poll=False)
    d.index = daemon_mod.Index(home.index_location)
    d.register_agent(worker(), principal=tok("w", projects=["fw"]))
    plan = home.root / "plan"
    plan.mkdir()
    d.logs["r_1"] = EventLog()
    loops.run_one(d, "r_1", {"plan_root": str(plan), "repo": FW})  # a local directory: no project
    assert seen["agents"] == []
