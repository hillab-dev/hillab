"""API tokens (decision 0043): expiry, who made them, the file two processes write, and the
``/tokens`` routes."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hillab import audit, policy
from hillab.api import tokens as tokens_mod
from hillab.api.app import create_app
from hillab.api.report_cookie import ReportCookies
from hillab.api.tokens import TokenRegistry, token_warnings
from hillab.cli import app as cli
from hillab.home import Config
from hillab.principal import Principal, from_token, local

DAY = timedelta(days=1)


@pytest.fixture
def store(home) -> TokenRegistry:
    return TokenRegistry(home.tokens)


@pytest.fixture
def clock(monkeypatch):
    """The tokens' clock: ``clock.now`` moves it."""
    c = SimpleNamespace(now=datetime.now(UTC))
    monkeypatch.setattr(tokens_mod, "utcnow", lambda: c.now)
    monkeypatch.setattr(tokens_mod, "iso", lambda dt=None: _iso(dt or c.now))
    return c


def _iso(dt: datetime) -> str:
    from hillab.util.timefmt import iso

    return iso(dt)


# ------------------------------------------------------------------ the file
CHECKER = """
import sys
from pathlib import Path
from hillab.api import tokens
tokens.USED_EVERY_S = 0  # every use is written: the most the coordinator could ever do
r = tokens.TokenRegistry(Path(sys.argv[1]))
print("up", flush=True)
while True:
    assert r.check(sys.argv[2]) is not None
"""


def test_two_processes_never_undo_each_others_changes(store):
    """The coordinator records uses while ``hil token`` creates and revokes: before the file
    lock, a token was lost, a revoked one came back, or the file was left empty."""
    _, busy = store.create("busy", ["read"])
    p = subprocess.Popen(
        [sys.executable, "-c", CHECKER, str(store.path), busy], stdout=subprocess.PIPE
    )
    try:
        assert p.stdout is not None and p.stdout.readline().strip() == b"up"
        kept = {"busy"}
        for i in range(60):
            entry, _ = store.create(f"gone{i}", ["read"])
            store.create(f"kept{i}", ["read"])
            kept.add(f"kept{i}")
            assert store.revoke(entry.id), f"gone{i} was lost"
        assert p.poll() is None, "the checking process failed"
    finally:
        p.kill()
        p.wait()
    assert {t.name for t in store.list()} == kept


def test_recording_a_use_cant_bring_back_a_revoked_token(store, monkeypatch):
    """Revoked between the check's read and its write: it stays revoked, and the request that
    was being checked is refused."""
    entry, secret = store.create("ci", ["read"])
    real, other = tokens_mod.file_lock, TokenRegistry(store.path)

    def slow_lock(path: Path, **kw: Any) -> Any:
        monkeypatch.setattr(tokens_mod, "file_lock", real)
        assert other.revoke(entry.id)
        return real(path, **kw)

    monkeypatch.setattr(tokens_mod, "file_lock", slow_lock)
    assert store.check(secret) is None
    assert store.list() == []


def test_a_use_is_written_at_most_once_a_minute(store, clock, monkeypatch):
    _, secret = store.create("ci", ["read"])
    writes = []
    real = tokens_mod.atomic_write_text
    monkeypatch.setattr(
        tokens_mod, "atomic_write_text", lambda p, t: (writes.append(1), real(p, t))
    )
    for _ in range(5):
        assert store.check(secret) is not None
    assert len(writes) == 1
    clock.now += timedelta(seconds=61)
    assert store.check(secret) is not None and len(writes) == 2
    clock.now -= DAY  # the clock was set back: the time to come is corrected, once
    assert store.check(secret) is not None and store.check(secret) is not None
    assert len(writes) == 3


def test_a_token_works_when_its_use_cant_be_recorded(store, monkeypatch):
    _, secret = store.create("ci", ["read"])

    def full(*_: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(tokens_mod, "atomic_write_text", full)
    assert store.check(secret) is not None


def test_a_file_from_before_expiry_still_loads(store):
    _, secret = store.create("old", ["read"])
    data = json.loads(store.path.read_text())
    for t in data["tokens"]:
        del t["expires_at"], t["created_by"]
    store.path.write_text(json.dumps(data))
    entry = store.check(secret)
    assert entry is not None and entry.expires_at is None and entry.created_by is None
    assert not entry.expired()


# ------------------------------------------------------------------ expiry
def test_an_expired_token_is_refused_and_stays_listed(store, clock):
    _, secret = store.create("ci", ["read"], expires_in=DAY, by=local("ann"))
    cookies = ReportCookies(store)
    entry = store.check(secret)
    assert entry is not None and entry.created_by.model_dump() == {
        "name": "ann",
        "id": "local:ann",
    }
    value, _ = cookies.issue(from_token(entry))
    assert cookies.resolve(value) is not None
    clock.now += DAY
    assert store.check(secret) is None
    assert cookies.resolve(value) is None  # nor through the report's cookie
    [listed] = store.list()
    assert listed.view()["expired"] is True and "sha256" not in listed.view()
    assert store.revoke(listed.id) and store.list() == []


@pytest.mark.parametrize("bad", ["", "soon", "2026-13-01T00:00:00Z"])
def test_an_expiry_that_cant_be_read_has_passed(store, bad):
    _, secret = store.create("ci", ["read"], expires_in=DAY)
    data = json.loads(store.path.read_text())
    data["tokens"][0]["expires_at"] = bad
    store.path.write_text(json.dumps(data))
    assert store.check(secret) is None


def test_warnings_for_tokens_that_expire_soon_or_have(store, clock):
    for name, days in (("soon", 5), ("later", 60), ("over", 1)):
        store.create(name, ["read"], expires_in=days * DAY)
    store.create("never", ["read"])
    clock.now += 2 * DAY - timedelta(hours=1)
    ws = token_warnings(Config(), store.path)
    assert len(ws) == 2
    assert "'soon'" in ws[0] and "in 3 days" in ws[0]
    assert "'over'" in ws[1] and "expired on" in ws[1]


# ------------------------------------------------------------------ what a token may make
def test_a_token_cant_make_one_that_outranks_or_outlives_it(store, clock):
    def make(maker: Any, scopes: list[str], **kw: Any) -> Any:
        return store.create("child", scopes, by=from_token(maker), **kw)[0]

    ends, _ = store.create("ends", ["admin"], expires_in=10 * DAY)
    for kw in ({}, {"expires_in": 11 * DAY}):
        with pytest.raises(policy.Forbidden, match="must expire by then"):
            make(ends, ["read"], **kw)
    assert make(ends, ["read"], expires_in=9 * DAY)
    never, _ = store.create("never", ["admin"])
    assert make(never, ["admin"]).expires_at is None
    # not reachable through the routes, which need admin: the rule holds all the same
    lab, _ = store.create("lab", ["read", "lab"], labs=["a"])
    with pytest.raises(policy.Forbidden, match="lacks scope 'admin'"):
        make(lab, ["admin"])
    for kw in ({}, {"labs": ["a", "b"]}):
        with pytest.raises(policy.Forbidden, match="restricted to some labs"):
            make(lab, ["read"], **kw)
    assert make(lab, ["read"], labs=["a"])
    # a request let in just before its token was revoked, or expired, makes nothing
    store.revoke(never.id)
    clock.now += 10 * DAY
    n = len(store.list())
    for gone in (never, ends):
        with pytest.raises(policy.Forbidden, match="revoked or has expired"):
            make(gone, ["read"], expires_in=DAY)
    assert len(store.list()) == n


def test_revoking_a_token_revokes_what_it_made(store):
    top, _ = store.create("top", ["admin"], by=local("ann"))
    child, _ = store.create("child", ["admin"], by=from_token(top))
    _, secret = store.create("grandchild", ["read"], by=from_token(child))
    store.create("other", ["read"], by=local("ann"))
    assert [t.name for t in store.revoke(top.id)] == ["top", "child", "grandchild"]
    assert [t.name for t in store.list()] == ["other"]
    assert store.check(secret) is None


# ------------------------------------------------------------------ the routes
def _h(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


@pytest.fixture
def client(home) -> TestClient:
    daemon: Any = SimpleNamespace(home=home, config=Config())
    return TestClient(create_app(daemon, tcp=True))


def test_routes_make_list_and_revoke(client, store):
    admin, secret = store.create("ops", ["admin"])
    with audit.capture() as events:
        r = client.post(
            "/tokens",
            json={"name": "ci", "scopes": ["submit"], "projects": ["fw"], "expires_in_days": 30},
            headers=_h(secret),
        )
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    made = r.json()
    assert store.check(made["secret"]) is not None
    assert made["created_by"] == {"name": "ops", "id": f"token:{admin.id}"}
    assert made["expires_at"] and not made["expired"] and "sha256" not in made
    [e] = events
    assert (e["kind"], e["actor"]["id"]) == ("token.created", f"token:{admin.id}")
    assert e["details"]["expires_at"] == made["expires_at"]
    assert made["secret"] not in json.dumps(events)

    r = client.get("/tokens", headers=_h(secret))
    assert [t["name"] for t in r.json()] == ["ops", "ci"]
    assert "secret" not in r.text and "sha256" not in r.text

    # by id only: a name could be another token's
    assert client.delete("/tokens/ci", headers=_h(secret)).status_code == 404
    with audit.capture() as events:
        r = client.delete(f"/tokens/{made['id']}", headers=_h(secret))
    assert r.status_code == 200
    assert r.json() == {"ok": True, "dry_run": False, "also": [], "also_revoked": []}
    assert [e["kind"] for e in events] == ["token.revoked"]
    assert client.delete(f"/tokens/{made['id']}", headers=_h(secret)).json()["code"] == "no_token"


def test_routes_need_admin_and_a_token_that_works(client, store, clock):
    entry, secret = store.create("ops", ["admin"], expires_in=DAY)
    _, weak = store.create("ci", ["read", "submit", "lab", "agent"])
    body = {"name": "x", "scopes": ["read"]}
    for method, path, kw in (
        ("GET", "/tokens", {}),
        ("POST", "/tokens", {"json": body}),
        ("DELETE", f"/tokens/{entry.id}", {}),
    ):
        assert client.request(method, path, headers=_h(weak), **kw).status_code == 403
        assert client.request(method, path, **kw).status_code == 401
    r = client.post("/tokens", json=body, headers=_h(secret))
    assert (r.status_code, r.json()["code"]) == (403, "beyond_yours")
    clock.now += DAY
    r = client.get("/tokens", headers=_h(secret))
    assert r.status_code == 401 and "expired on" in r.json()["error"]
    assert len(store.list()) == 2


@pytest.mark.parametrize(
    "extra",
    [
        {"expires_in_day": 30},  # a typo must not make one that never expires
        {"expires_in_days": 0},
        {"expires_in_days": 100000},
        {"name": "two\nlines"},
        {"name": ""},
        {"scopes": []},
        {"scopes": ["root"]},
        {"scopes": ["admin"], "labs": ["a"]},
    ],
)
def test_a_request_that_makes_no_sense_makes_no_token(client, store, extra):
    _, secret = store.create("ops", ["admin"])
    r = client.post("/tokens", json={"name": "x", "scopes": ["read"], **extra}, headers=_h(secret))
    assert r.status_code in (400, 422), r.text
    assert len(store.list()) == 1


def test_without_the_audit_log_nothing_is_made_but_revoking_goes_ahead(client, store, monkeypatch):
    _, secret = store.create("ops", ["admin"])
    victim, _ = store.create("ci", ["read"])

    def down(*_: Any, **__: Any) -> None:
        raise audit.AuditUnavailable("disk full")

    monkeypatch.setattr(audit, "emit", down)
    r = client.post("/tokens", json={"name": "x", "scopes": ["read"]}, headers=_h(secret))
    assert (r.status_code, r.json()["code"]) == (503, "audit_unavailable")
    assert [t.name for t in store.list()] == ["ops", "ci"]
    r = client.delete(f"/tokens/{victim.id}", headers=_h(secret))
    assert r.status_code == 503 and "is revoked" in r.json()["error"]
    assert [t.name for t in store.list()] == ["ops"]


def test_the_unix_socket_makes_tokens_as_its_user(home, store):
    daemon: Any = SimpleNamespace(home=home, config=Config())
    r = TestClient(create_app(daemon, tcp=False)).post(
        "/tokens", json={"name": "x", "scopes": ["admin"]}
    )
    assert r.status_code == 201 and r.json()["created_by"]["id"].startswith("local:")


def test_a_persons_token_says_who_made_it(store):
    ann = Principal(kind="person", id="github:id/7", name="github:ann", roles=("admin",))
    entry, _ = store.create("ci", ["read"], by=ann)
    assert entry.created_by is not None and entry.created_by.id == "github:id/7"


# ------------------------------------------------------------------ hil token
def test_cli_expiry(home, store):
    run = CliRunner()
    args = ["--home", str(home.root)]
    r = run.invoke(cli, ["token", "create", "ci", "-s", "read", *args])
    assert r.exit_code == 0 and "never expires" in r.output
    r = run.invoke(cli, ["token", "create", "tmp", "-s", "read", "--expires", "90d", *args])
    assert r.exit_code == 0 and "It works until" in r.output
    never, tmp = store.list()
    assert never.expires_at is None and tmp.expiry() is not None
    left = tmp.expiry() - datetime.now(UTC)
    assert 89 * DAY < left <= 90 * DAY
    for bad in ("90", "soon", "0d", "99999d", "9" * 400 + "d"):
        r = run.invoke(cli, ["token", "create", "x", "-s", "read", "--expires", bad, *args])
        assert r.exit_code == 2, (bad, r.output)
    r = run.invoke(cli, ["token", "list", *args])
    lines = r.output.splitlines()
    assert len(lines) == 2
    assert "never expires" in lines[0] and f"expires {tmp.expires_at[:10]}" in lines[1]
    assert all("; made by " in x for x in lines)


def test_cli_revoke_names_the_tokens_that_go_too(home, store):
    top, _ = store.create("top", ["admin"])
    child, _ = store.create("child", ["read"], by=from_token(top))
    r = CliRunner().invoke(cli, ["token", "revoke", "top", "--home", str(home.root)])
    assert r.exit_code == 0 and f"revoked {child.id} (child) too" in r.output
    assert store.list() == []
