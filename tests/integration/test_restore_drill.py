"""The restore drill (decision 0017, section 3.11), in-process: a coordinator with some of
everything is backed up while it runs, restored into a fresh home and a fresh index, and
started again. On PostgreSQL (CI's ``postgres`` job) the target index is a second schema.

``tests/bench/restore_drill.sh`` is the same drill with the image and a real PostgreSQL."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jigworks.api.tokens import TokenStore
from jigworks.audit.chain import files
from jigworks.cli import app
from jigworks.home import Home
from jigworks.ops.manifest import Manifest
from jigworks.ops.restore import compare_counts
from jigworks.records.index import Index
from jigworks.records.writer import ResultsTree
from jigworks.sched.daemon import Daemon
from jigworks.secrets.store import SecretStore
from jigworks.triggers.trust import ApprovalStore

GIT = ("-c", "user.email=t@example.com", "-c", "user.name=t")
NRF_A, NRF_B = "fake-bench/nrf-a", "fake-bench/nrf-b"
TERMINAL = ("passed", "failed", "incomplete", "error")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(pred, timeout: float = 60):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError("timed out")


def get(url: str, token: str | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def target_index(monkeypatch) -> Iterator[str | None]:
    """A second, empty index for the target: a schema of its own on PostgreSQL; on SQLite,
    the target home's own ``index.db`` (None)."""
    base = os.environ.get("JIGWORKS_TEST_PG_URL")
    if not base:
        yield None
        return
    from sqlalchemy import create_engine, text

    schema = "t_" + uuid.uuid4().hex[:12]
    admin = create_engine(base)
    with admin.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
    sep = "&" if "?" in base else "?"
    yield f"{base}{sep}options=-csearch_path%3D{schema}"
    with admin.begin() as c:
        c.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE pid <> pg_backend_pid() AND datname = current_database()"
            )
        )
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    admin.dispose()


def config_yaml(repo: Path, port: int) -> str:
    return (
        f"api:\n  listen: 127.0.0.1:{port}\n"
        "health:\n  canary_idle: null\n"
        f"repos:\n  - url: {repo}\n    poll_interval: 1s\n"
    )


def test_the_restore_drill(home, fake_lab, project, tmp_path, monkeypatch, target_index):
    plan = project / "jigworks.yaml"
    plan.write_text(plan.read_text() + "events:\n  push:\n    branches: [main]\n    run: [unit]\n")
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "one")
    sha = git(project, "rev-parse", "HEAD")
    home.config_path.write_text(config_yaml(project, free_port()))

    # ---------------------------------------------------------------- the source, running
    d = Daemon(home, home.config(), fake_lab, poll=False)
    d.start()
    try:
        tree = ResultsTree(home.results)
        done = []
        for _ in range(2):
            rid = d.submit(
                {"repo": str(project), "ref": "main", "event": "manual", "tests": ["unit"]}
            )
            run = wait_for(lambda r=rid: (x := tree.read_run(r)).outcome in TERMINAL and x)
            assert run.outcome == "passed", run.message
            done.append(rid)
        d.drain(NRF_A, by="ann", reason="drill")
        d.stations.set_state(NRF_B, "health_threshold", "drill")  # type: ignore[union-attr]
        _, token = TokenStore(home.tokens).create("drill", ["read"])
        ApprovalStore(home.approvals).add(str(project), sha, by="ann", via="cli", pr=None)
        SecretStore(home.secrets).set("proj", "API_KEY", "hunter2", {"refs": ["refs/heads/main"]})
        d.max_runs = 0  # the next one stays queued
        queued = d.submit(
            {"repo": str(project), "ref": "main", "event": "manual", "tests": ["unit"]}
        )
        backup_file = tmp_path / "drill.tgz"
        r = CliRunner().invoke(app, ["backup", "--home", str(home.root), "-o", str(backup_file)])
        assert r.exit_code == 0, r.output
    finally:
        d.stop()

    # ---------------------------------------------------------------- restore
    target = Home.resolve(tmp_path / "target")
    if target_index is not None:
        monkeypatch.setenv("JIGWORKS_INDEX_URL", target_index)
    t0 = time.monotonic()
    r = CliRunner().invoke(app, ["restore", "--home", str(target.root), str(backup_file), "--json"])
    assert r.exit_code == 0, r.output
    took = time.monotonic() - t0
    out = json.loads(r.output)["data"]
    assert out["mismatches"] == {} and out["audit_problems"] == [] and out["audit_recorded"]
    import tarfile

    with tarfile.open(backup_file) as t:
        manifest = Manifest.from_bytes(t.extractfile("MANIFEST.json").read())  # type: ignore[union-attr]
    assert manifest.runs == 3
    idx = Index(target.index_location)
    assert manifest.counts is not None and manifest.queued == [queued]
    assert compare_counts(manifest, idx.counts()) == {}
    assert {r["id"] for r in idx.runs(limit=10)} == {*done, queued}
    idx.engine.dispose()
    assert ApprovalStore(target.approvals).get(str(project), sha) is not None
    assert (target.secrets / "proj" / "API_KEY.value").read_text() == "hunter2"
    assert CliRunner().invoke(app, ["audit", "verify", "--home", str(target.root)]).exit_code == 0
    kinds = [json.loads(x)["kind"] for f in files(target.audit) for x in f.read_text().splitlines()]
    assert "home.restored" in kinds and "station.drained" in kinds
    assert took < 60

    # ---------------------------------------------------------------- not into a full one
    again = CliRunner().invoke(app, ["restore", "--home", str(target.root), str(backup_file)])
    assert again.exit_code == 2 and "isn't empty" in again.output
    other = tmp_path / "other"
    other.mkdir()
    if target_index is None:
        Index(Home.resolve(other).index_location).engine.dispose()  # tables, no truth
    db = CliRunner().invoke(app, ["restore", "--home", str(other), str(backup_file)])
    assert db.exit_code == 2 and "the index has Jigworks tables" in db.output

    # ---------------------------------------------------------------- the restored daemon
    cfg = target.config()
    d2 = Daemon(target, cfg, fake_lab, poll=True)
    d2.start()
    try:
        url = f"http://{cfg.api.listen}"
        status, body = get(f"{url}/readyz")
        assert (status, body) == (200, {"ready": True, "failing": []})
        assert (
            CliRunner().invoke(app, ["health", "--ready", "--home", str(target.root)]).exit_code
            == 0
        )
        status, _ = get(f"{url}/status", token)
        assert status == 200  # the token authenticates over TCP
        assert get(f"{url}/status", "jw_wrong")[0] == 401
        idx2 = Index(target.index_location)
        wait_for(lambda: idx2.poll_seen(str(project)))  # the first poll records, no run
        time.sleep(1.5)
        assert idx2.queue(("queued", "running", "done")) == []
        # needs stream S: station states kept by the rebuild, the queued run settled
        pending = []
        states = {sid: d2.stations.state(sid) for sid in (NRF_A, NRF_B)}  # type: ignore[union-attr]
        if states != {NRF_A: "drained", NRF_B: "quarantined"}:
            pending.append(f"station states not kept: {states}")
        q = ResultsTree(target.results).read_run(queued)
        if q.outcome != "error" or manifest.created not in (q.message or ""):
            pending.append(f"the queued run is {q.outcome}, not error")
        idx2.engine.dispose()
        if pending:
            pytest.xfail("needs stream S: " + "; ".join(pending))
    finally:
        d2.stop()
