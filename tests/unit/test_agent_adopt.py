"""Agent names the coordinator already knows with no owner are adopted, never claimed (R-S1);
a lab-restricted worker takes tests on its labs' stations only, and no restricted worker takes a
local directory's run (R-S2). Second security re-review of M4 (decision 0016)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab import audit
from hillab.api.app import create_app
from hillab.api.tokens import TokenRegistry
from hillab.cli import app as cli
from hillab.home import Config, Home
from hillab.principal import from_token
from hillab.sched import attempt_secrets, job_attempts
from hillab.sched.daemon import Daemon
from hillab.sched.engine import Engine
from hillab.sched.load import WorkerLoad

BASE = {
    "protocol": __import__("hillab.remote.protocol").remote.protocol.PROTOCOL_VERSION,
    "name": "secure",
    "key": "k" * 16,
    "builds": ["command"],
    "runs": ["sims", "tests"],
    "secrets": True,
}


def _setup(tmp_path: Path) -> tuple[Home, Daemon, str, str]:
    home = Home.resolve(tmp_path / "home").ensure()
    d = Daemon(home, Config(), None, poll=False)
    d.start()
    ts = TokenRegistry(home.tokens)
    _, good = ts.create("secure-worker", ["agent"])
    _, evil = ts.create("other-lab-agent", ["agent"], labs=["otherlab"])
    return home, d, good, evil


def _register(c: TestClient, secret: str | None, **kw: Any) -> Any:
    body = {**BASE, "url": "http://10.0.0.1:9", **kw}
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    return c.post("/agents/register", json=body, headers=headers)


def test_a_known_name_without_an_owner_is_adopted_not_claimed(tmp_path: Path):
    """The re-review's probe: an agent from before owners were kept (no owner.json) was taken
    by the first token to register its name after a restart."""
    home, d, good, evil = _setup(tmp_path)
    c = TestClient(create_app(d, tcp=True))
    assert _register(c, good).status_code == 200
    d.stop()
    (home.root / "agents" / "secure.owner.json").unlink()  # pre-upgrade agents never had one
    d2 = Daemon(home, Config(), None, poll=False)
    d2.start()
    try:
        c2 = TestClient(create_app(d2, tcp=True))
        for secret in (evil, good):  # every token: the right one too, until it's adopted
            r = _register(c2, secret, url="http://6.6.6.6:9", key="e" * 16)
            assert r.status_code == 409 and "hillab agent adopt secure" in r.text, r.text
        assert d2.claim_tunnel("secure", "token:x") is not None
        local = TestClient(create_app(d2, tcp=False))
        with audit.capture() as events:
            r = local.post("/agents/secure/adopt", json={"token": "secure-worker"})
        assert r.status_code == 200, r.text
        assert [e["kind"] for e in events] == ["agent.adopted"]
        assert _register(c2, good).status_code == 200
        assert _register(c2, evil, url="http://6.6.6.6:9").status_code == 409
        (w,) = d2.connected_workers()
        assert w.url == "http://10.0.0.1:9"
    finally:
        d2.stop()


def test_a_name_the_unix_socket_registered_is_adopted_not_claimed(tmp_path: Path):
    home, d, good, evil = _setup(tmp_path)
    try:
        local = TestClient(create_app(d, tcp=False))
        assert _register(local, None).status_code == 200
        c = TestClient(create_app(d, tcp=True))
        r = _register(c, evil, url="http://6.6.6.6:9", key="e" * 16)
        assert r.status_code == 409, r.text
        (w,) = d.connected_workers()
        assert w.url == "http://10.0.0.1:9"
        good_id = next(t.id for t in TokenRegistry(home.tokens).list() if t.name == "secure-worker")
        assert local.post("/agents/secure/adopt", json={"token": good_id}).status_code == 200
        assert _register(c, good).status_code == 200
        assert d.agents["secure"].token_id == f"token:{good_id}"
        assert _register(c, evil).status_code == 409
    finally:
        d.stop()


def test_a_new_name_is_still_claimed_by_its_first_token(tmp_path: Path):
    home, d, good, evil = _setup(tmp_path)
    try:
        c = TestClient(create_app(d, tcp=True))
        assert d.claim_tunnel("fresh", "token:anything") is None
        assert _register(c, evil, name="fresh").status_code == 200
        assert _register(c, good, name="fresh").status_code == 409
        owner = json.loads((home.root / "agents" / "fresh.owner.json").read_text())
        assert owner["labs"] == ["otherlab"]
    finally:
        d.stop()


def test_adopt_and_disown_are_unix_socket_only_and_audited(tmp_path: Path):
    home, d, good, _evil = _setup(tmp_path)
    _, admin = TokenRegistry(home.tokens).create("root", ["admin"])
    try:
        c = TestClient(create_app(d, tcp=True))
        auth = {"Authorization": f"Bearer {admin}"}
        r = c.post("/agents/secure/adopt", json={"token": "secure-worker"}, headers=auth)
        assert r.status_code == 403, r.text
        assert c.post("/agents/secure/disown", headers=auth).status_code == 403
        local = TestClient(create_app(d, tcp=False))
        assert _register(local, None).status_code == 200
        assert local.post("/agents/secure/adopt", json={"token": "nobody"}).status_code == 409
        assert (
            local.post("/agents/secure/adopt", json={"token": "secure-worker"}).status_code == 200
        )
        # another token: disown first
        r = local.post("/agents/secure/adopt", json={"token": "other-lab-agent"})
        assert r.status_code == 409 and "disown" in r.text
        with audit.capture() as events:
            assert local.post("/agents/secure/disown").status_code == 200
        assert [e["kind"] for e in events] == ["agent.disowned"]
        assert not (home.root / "agents" / "secure.owner.json").exists()
        assert _register(c, good).status_code == 409  # disowned: adopted again, or nobody's
        assert local.post("/agents/secure/disown").status_code == 409  # bound to none now
    finally:
        d.stop()


def test_adopt_needs_a_token_that_can_register(tmp_path: Path):
    home, d, _good, _evil = _setup(tmp_path)
    TokenRegistry(home.tokens).create("reader", ["read"])
    try:
        with pytest.raises(ValueError, match="no `agent` scope"):
            d.adopt_agent("secure", "reader")
    finally:
        d.stop()


@pytest.mark.plugin("audit")
def test_adopt_and_disown_offline_write_the_owner_and_audit(tmp_path: Path):
    home = Home.resolve(tmp_path / "home").ensure()
    entry, _ = TokenRegistry(home.tokens).create("bench1", ["agent"], projects=["fw"])
    run = CliRunner()
    r = run.invoke(cli, ["agent", "adopt", "bench1", "--token", "bench1", "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    path = home.root / "agents" / "bench1.owner.json"
    assert json.loads(path.read_text()) == {
        "token": f"token:{entry.id}",
        "labs": None,
        "projects": ["fw"],
    }
    assert path.stat().st_mode & 0o777 == 0o600
    r = run.invoke(cli, ["agent", "disown", "bench1", "--home", str(home.root)])
    assert r.exit_code == 0, r.output
    assert not path.exists()
    logged = [
        json.loads(line)
        for f in sorted((home.root / "audit").glob("audit-*.jsonl"))
        for line in f.read_text().splitlines()
    ]
    kinds = [e["kind"] for e in logged if e["kind"].startswith("agent.")]
    assert kinds == ["agent.adopted", "agent.disowned"]
    r = run.invoke(cli, ["agent", "disown", "bench1", "--home", str(home.root)])
    assert r.exit_code == 1 and "bound to no token" in r.output


# ------------------------------------------------------------------ R-S2
def test_a_lab_only_worker_takes_no_local_directory_run(tmp_path: Path):
    """The re-review's probe: a worker whose token has only `labs` of a public lab took every
    project's jobs and local directories' runs."""
    _home, d, _good, evil = _setup(tmp_path)
    try:
        c = TestClient(create_app(d, tcp=True))
        assert _register(c, evil, name="labw", url="http://6.6.6.6:9").status_code == 200
        assert [a.name for a in d.connected_workers("someproject")] == ["labw"]  # 0015 section 1
        assert d.connected_workers(None) == []
    finally:
        d.stop()


def _engine(workers: list[Any]) -> Engine:
    e = Engine.__new__(Engine)
    e.connected_workers = lambda: workers
    e.load = WorkerLoad()
    return e


def test_a_lab_only_worker_takes_tests_on_its_labs_stations_only(home, monkeypatch):
    monkeypatch.setattr(attempt_secrets, "takes", lambda eng, p, js, w: True)
    d = Daemon(home, Config(), None, poll=False)
    entry, _ = TokenRegistry(home.tokens).create("w", ["agent"], labs=["lab-a"])
    d.register_agent({**BASE, "name": "labw", "url": "http://10.0.0.9:9"}, from_token(entry))
    workers = d.connected_workers("fw")
    assert [w.labs for w in workers] == [["lab-a"]]
    e = _engine(workers)
    p = SimpleNamespace(request=SimpleNamespace(trust="trusted"), jobs={})
    js = SimpleNamespace(job=SimpleNamespace(depends_on=[]), failed_workers=set())

    def st(lab: str) -> Any:
        return SimpleNamespace(lab=lab, agent=None)

    assert job_attempts.worker_for(e, p, js, [st("lab-a")], True).name == "labw"  # type: ignore[arg-type]
    assert job_attempts.worker_for(e, p, js, [st("lab-b")], True) is None  # type: ignore[arg-type]
    assert job_attempts.worker_for(e, p, js, [st("lab-a"), st("lab-b")], True) is None  # type: ignore[arg-type]
    assert job_attempts.worker_for(e, p, js, [], False).name == "labw"  # type: ignore[arg-type]  # a sim


def test_agents_serve_stations_and_workers_take_jobs(home):
    """Decision 0020, section 7: ``/agents`` lists what serves stations, ``/workers`` what takes
    builds, tests or simulations; a registration that does both is in each."""
    d = Daemon(home, Config(), None, poll=False)
    d.register_agent(
        {"protocol": BASE["protocol"], "name": "bench", "url": "http://10.0.0.1:9", "key": "k" * 16}
    )
    d.register_agent({**BASE, "name": "sandbox", "url": "http://10.0.0.2:9"})
    both = {**BASE, "name": "both", "url": "http://10.0.0.3:9"}
    d.register_agent(both)
    d.agents["both"].stations = ["lab/x"]
    c = TestClient(create_app(d, tcp=False))
    assert sorted(c.get("/agents").json()) == ["bench", "both"]
    assert sorted(c.get("/workers").json()) == ["both", "sandbox"]
