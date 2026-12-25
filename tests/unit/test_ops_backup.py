"""``hillab backup`` and ``restore`` (decision 0017, sections 3.7-3.8), without a daemon."""

from __future__ import annotations

import ast
import io
import json
import os
import stat
import sys
import tarfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from hillab import audit
from hillab.cli import app
from hillab.home import Home
from hillab.principal import local
from hillab.records.models import RunRecord
from hillab.records.writer import ResultsTree
from hillab.service.audit.chain import files, verify
from hillab.service.audit.sink import FileSink
from hillab.service.ops.backup import BackupError, backup, member_name_ok
from hillab.service.ops.manifest import FORMAT, NAME, AuditTail, Manifest, ManifestError, Member
from hillab.service.ops.restore import (
    BadArchive,
    RestoreRefused,
    check_member,
    checked,
    drop_all_tables,
    extract,
    hillab_metadata,
    index_tables,
    restore,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "hillab"


def make_home(root: Path) -> Home:
    """A home with a little of everything a backup keeps."""
    h = Home.resolve(root).ensure()
    tree = ResultsTree(h.results)
    tree.write_run(RunRecord(run_id="run-done", project="p", event="manual", outcome="passed"))
    tree.write_run(RunRecord(run_id="run-queued", project="p", event="manual", outcome="queued"))
    # as in a real home, the finished run is in the index (a queued one has no row yet)
    from hillab.records.index import Index

    idx = Index(h.index_location)
    idx.upsert_run(tree.read_run("run-done"))
    idx.engine.dispose()
    h.config_path.write_text("audit:\n  enabled: true\n")
    h.tokens.write_text('{"tokens": []}')
    h.approvals.write_text("{}\n")
    s = h.secrets / "p"
    s.mkdir(parents=True)
    (s / "KEY.value").write_text("hunter2")
    (s / "KEY.yaml").write_text("{}\n")
    (h.auth).mkdir()
    (h.auth / "state.json").write_text("{}")
    with audit.installed(FileSink(h.audit)):
        audit.emit("station.drained", actor=local("ann"), subject=audit.Subject("station", "b/x"))
    # things a backup never keeps
    (h.root / "writer.lock").write_text("x")
    (h.audit / ".lock").touch()
    (h.results / ".run.json.abcd_123").write_text("half")
    return h


_FRESH_INDEX: list = []


@pytest.fixture(autouse=True)
def _restore_into_another_index(fresh_index):
    """A restore's target needs an index of its own: on PostgreSQL, another schema."""
    _FRESH_INDEX[:] = [fresh_index]
    yield
    _FRESH_INDEX.clear()


def take(h: Home, **kw) -> tuple[bytes, Manifest]:
    """A backup of ``h``; afterwards the index is a fresh one (PostgreSQL: another schema), so
    a restore into another home starts empty, as it would on another machine."""
    buf = io.BytesIO()
    m = backup(h, h.config(), buf, **kw)
    _FRESH_INDEX[0]()
    return buf.getvalue(), m


def names(raw: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
        return t.getnames()


# ------------------------------------------------------------------ the manifest
def test_the_manifest_round_trips():
    m = Manifest(
        version="1.2.3",
        created="2026-12-13T00:00:00Z",
        hostname="h",
        home="/var/lib/hillab",
        index_backend="postgresql",
        runs=2,
        counts={"run": 2},
        counts_before={"run": 1},
        audit={"audit-2026-12.jsonl": AuditTail(10, "sha256:ab")},
        members=[Member("config.yaml", "00", 3, 0o600, "state")],
        no_secrets=True,
        left_out=["x"],
        external={"external/0": "/etc/lab"},
    )
    back = Manifest.from_bytes(m.to_bytes())
    assert back == m and not back.settled
    assert json.loads(m.to_bytes())["format"] == FORMAT
    with pytest.raises(ManifestError):
        Manifest.from_bytes(b'{"format": "something/9"}')
    with pytest.raises(ManifestError):
        Manifest.from_bytes(b"not json")


def test_a_backup_holds_the_truth_and_nothing_else(tmp_path):
    from hillab.records.index import Index

    h = make_home(tmp_path / "home")
    idx = Index(h.index_location)
    idx.upsert_run(ResultsTree(h.results).read_run("run-done"))
    idx.engine.dispose()
    raw, m = take(h)
    got = names(raw)
    assert got[0] == NAME
    assert set(got[1:]) == {x.name for x in m.members}
    assert "results/runs/run-done/run.json" in got and "config.yaml" in got
    assert "secrets/p/KEY.value" in got and "tokens.json" in got
    assert "results/.store-id" in got
    assert any(n.startswith("audit/audit-") for n in got)
    for never in ("writer.lock", "audit/.lock", "index.db", "results/.run.json.abcd_123"):
        assert never not in got
    assert m.runs == 2 and m.index_backend in ("sqlite", "postgresql")
    assert m.counts is not None and m.counts["run"] == 1 and m.settled
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
        man = t.extractfile(NAME).read()  # type: ignore[union-attr]
    assert b"://" not in man  # the backend's kind, never its URL


def test_no_secrets_leaves_the_values_out_and_says_so(tmp_path):
    h = make_home(tmp_path / "home")
    raw, m = take(h, no_secrets=True)
    got = names(raw)
    assert "secrets/p/KEY.value" not in got and "secrets/p/KEY.yaml" in got
    assert m.no_secrets and any("--no-secrets" in x for x in m.left_out)
    target = Home.resolve(tmp_path / "target")
    r = restore(target, io.BytesIO(raw))
    assert any("no secret values" in n for n in r.notes)


@pytest.mark.plugin("ops")
def test_the_cli_writes_a_private_file_and_refuses_a_terminal(tmp_path, monkeypatch):
    h = make_home(tmp_path / "home")
    out = tmp_path / "b.tgz"
    r = CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", str(out), "--json"])
    assert r.exit_code == 0, r.output
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not out.with_name("b.tgz.partial").exists()
    assert json.loads(r.output)["data"]["runs"] == 2
    inside = CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", str(h.root / "x")])
    assert inside.exit_code == 2
    from hillab.service.ops import cli as cli_ops

    tty = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(cli_ops, "sys", SimpleNamespace(stdout=tty, stderr=sys.stderr))
    r = CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", "-"])
    assert r.exit_code == 2 and "terminal" in r.output


# ------------------------------------------------------------------ online: the audit log
def test_audit_files_are_cut_at_the_last_complete_line_while_appended(tmp_path):
    h = make_home(tmp_path / "home")
    sink = FileSink(h.audit)
    stop = threading.Event()

    def writer() -> None:
        while not stop.is_set():
            sink.write(
                audit.event("station.drained", actor=local("x"), details={"n": "y" * 300}), False
            )

    # partial writes, as a crash or a slow writer leaves them, at the moment of the copy
    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        for i in range(5):
            raw, m = take(h)
            d = tmp_path / f"x{i}"
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
                for mem in tar.getmembers()[1:]:
                    if mem.name.startswith("audit/"):
                        data = tar.extractfile(mem).read()  # type: ignore[union-attr]
                        assert data.endswith(b"\n")
                        (d / "audit").mkdir(parents=True, exist_ok=True)
                        (d / mem.name).write_bytes(data)
                        assert m.audit[Path(mem.name).name].length == len(data)
            assert verify(d / "audit").problems == []
    finally:
        stop.set()
        t.join()


def test_a_cut_line_in_a_jsonl_file_is_left_out(tmp_path):
    h = make_home(tmp_path / "home")
    [f] = files(h.audit)
    whole = f.read_bytes()
    with f.open("ab") as fh:
        fh.write(b'{"partial": ')
    raw, m = take(h)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        got = tar.extractfile(f"audit/{f.name}").read()  # type: ignore[union-attr]
    assert got == whole and m.audit[f.name].length == len(whole)


# ------------------------------------------------------------------ unsafe archives
def member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    m = tarfile.TarInfo(name)
    m.type = kind
    m.linkname = link
    return m


@pytest.mark.parametrize("use_filter", [True, False])
@pytest.mark.parametrize(
    "m",
    [
        member("../evil"),
        member("results/../../evil"),
        member("/etc/passwd"),
        member("results/l", tarfile.SYMTYPE, "/etc/passwd"),
        member("results/l", tarfile.SYMTYPE, "../../../etc/passwd"),
        member("results/h", tarfile.LNKTYPE, "../../etc/passwd"),
        member("results/dev", tarfile.CHRTYPE),
        member("results/blk", tarfile.BLKTYPE),
        member("results/fifo", tarfile.FIFOTYPE),
    ],
    ids=lambda m: f"{m.name}:{m.type!r}" if isinstance(m, tarfile.TarInfo) else str(m),
)
def test_unsafe_members_are_refused(tmp_path, m, use_filter):
    with pytest.raises(BadArchive):
        checked(m, tmp_path, use_filter=use_filter)


def test_the_manual_check_alone_refuses_them_too():
    assert check_member(member("ok/file")) is None
    assert check_member(member("ok/dir", tarfile.DIRTYPE)) is None
    for bad in ("../x", "/x", "a/../../x", ""):
        assert check_member(member(bad)), bad
    assert check_member(member("a", tarfile.SYMTYPE, "b"))  # even inside the tree: no links


def evil_archive(manifest: Manifest, evil: tarfile.TarInfo, data: bytes = b"x") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        raw = manifest.to_bytes()
        info = tarfile.TarInfo(NAME)
        info.size = len(raw)
        t.addfile(info, io.BytesIO(raw))
        if evil.isreg():
            evil.size = len(data)
            t.addfile(evil, io.BytesIO(data))
        else:
            t.addfile(evil)
    return buf.getvalue()


def test_an_unsafe_archive_puts_nothing_in_place(tmp_path):
    m = Manifest("1", "t", "h", "/h", None, 0)
    target = Home.resolve(tmp_path / "home")
    for evil in (member("../../outside"), member("x", tarfile.SYMTYPE, "/etc")):
        with pytest.raises(BadArchive):
            restore(target, io.BytesIO(evil_archive(m, evil)))
    assert not (tmp_path / "outside").exists()
    assert not any(p.name.startswith(".restore-") for p in target.root.iterdir())


def test_a_tampered_or_incomplete_archive_is_refused(tmp_path):
    h = make_home(tmp_path / "home")
    _, m = take(h)
    # a member whose bytes changed
    m2 = Manifest.from_bytes(m.to_bytes())
    m2.members[0].sha256 = "0" * 64
    with pytest.raises(BadArchive, match="hash mismatch"):
        extract(io.BytesIO(evil_archive(m2, member(m2.members[0].name))), tmp_path / "s1")
    # members the manifest lists but the archive lacks
    with pytest.raises(BadArchive, match="missing"):
        extract(io.BytesIO(evil_archive(m, member("results/other"))), tmp_path / "s2")
    with pytest.raises(BadArchive):
        extract(io.BytesIO(b"not a tarball"), tmp_path / "s3")


# ------------------------------------------------------------------ restore
@pytest.mark.plugin("audit")
def test_restore_sets_modes_and_refuses_a_non_empty_home(tmp_path):
    h = make_home(tmp_path / "home")
    for p in (h.tokens, h.secrets / "p" / "KEY.value", *files(h.audit)):
        os.chmod(p, 0o644)
    for p in (h.secrets, h.secrets / "p", h.audit, h.auth):
        os.chmod(p, 0o755)
    raw, _ = take(h)
    target = Home.resolve(tmp_path / "target")
    r = restore(target, io.BytesIO(raw))
    assert r.ok, r.to_json()
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)  # noqa: E731
    assert mode(target.tokens) == 0o600
    assert mode(target.secrets) == 0o700 and mode(target.secrets / "p") == 0o700
    assert mode(target.secrets / "p" / "KEY.value") == 0o600
    assert mode(target.audit) == 0o700 and all(mode(f) == 0o600 for f in files(target.audit))
    assert mode(target.auth) == 0o700 and mode(target.auth / "state.json") == 0o600
    assert (target.secrets / "p" / "KEY.value").read_text() == "hunter2"
    # home.restored, after the restored log, and the chain still holds
    kinds = [json.loads(x)["kind"] for f in files(target.audit) for x in f.read_text().splitlines()]
    assert kinds[-1] == "home.restored"
    assert verify(target.audit).problems == []
    # again: the home and index aren't empty any more
    with pytest.raises(RestoreRefused, match="isn't empty"):
        restore(target, io.BytesIO(raw))
    r2 = restore(target, io.BytesIO(raw), force=True)
    assert r2.ok, r2.to_json()


def test_restore_refuses_an_index_with_hillab_tables(tmp_path, index_location):
    from hillab.records.index import Index

    h = make_home(tmp_path / "home")
    raw, _ = take(h)
    target = Home.resolve(tmp_path / "target")
    target.root.mkdir()
    Index(target.index_location).engine.dispose()  # its index.db, or the test's PG schema
    with pytest.raises(RestoreRefused, match="the index has HIL Lab tables"):
        restore(target, io.BytesIO(raw))
    assert restore(target, io.BytesIO(raw), force=True).ok


def test_restore_settles_unfinished_runs(tmp_path):
    h = make_home(tmp_path / "home")
    raw, m = take(h)
    target = Home.resolve(tmp_path / "target")
    r = restore(target, io.BytesIO(raw))
    assert r.settled == ["run-queued"]
    run = ResultsTree(target.results).read_run("run-queued")
    assert run.outcome == "error" and m.created in (run.message or "")


@pytest.mark.plugin("audit")
def test_home_restored_that_cannot_be_written_fails_the_restore(tmp_path, monkeypatch):
    h = make_home(tmp_path / "home")
    raw, _ = take(h)

    def broken(self, ev, required):
        raise audit.AuditUnavailable("disk full")

    monkeypatch.setattr(FileSink, "write", broken)
    target = Home.resolve(tmp_path / "target")
    r = CliRunner().invoke(app, ["restore", "--home", str(target.root), "-"], input=raw)
    assert r.exit_code == 1
    assert "home is restored" in r.output and "disk full" in r.output
    assert (target.results / "runs" / "run-done" / "run.json").exists()


@pytest.mark.plugin("audit")
def test_the_cli_restores_and_reports(tmp_path):
    h = make_home(tmp_path / "home")
    out = tmp_path / "b.tgz"
    assert CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", str(out)]).exit_code == 0
    _FRESH_INDEX[0]()  # the target's own index (PostgreSQL: another schema)
    target = tmp_path / "target"
    r = CliRunner().invoke(app, ["restore", "--home", str(target), str(out), "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)["data"]
    assert data["audit_recorded"] and data["backup"]["runs"] == 2
    again = CliRunner().invoke(app, ["restore", "--home", str(target), str(out)])
    assert again.exit_code == 2 and "isn't empty" in again.output


# ------------------------------------------------------------------ the index's tables
def test_drop_all_tables_covers_every_hillab_metadata(index_location):
    from sqlalchemy import inspect as sa_inspect

    from hillab.records.index import Index
    from hillab.service.audit.store import AuditIndex
    from hillab.service.auth.sessions import session_meta

    idx = Index(index_location)
    AuditIndex(idx.engine, Path("/nonexistent"))
    session_meta.create_all(idx.engine)
    known = {t for md in hillab_metadata() for t in md.tables}
    assert set(index_tables(index_location)) == known
    idx.engine.dispose()
    drop_all_tables(index_location)
    assert index_tables(index_location) == []
    if isinstance(index_location, Path):
        assert not index_location.exists()
    else:
        from sqlalchemy import create_engine

        e = create_engine(index_location)
        assert not set(sa_inspect(e).get_table_names()) & known
        e.dispose()


@pytest.mark.plugin("audit")
def test_every_metadata_in_the_source_is_dropped():
    """A new MetaData() somewhere must join hillab_metadata(), or --force leaves its tables."""
    found = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", "")) == "MetaData"
            ):
                found.append(path.relative_to(SRC).as_posix())
    assert sorted(found) == [
        "records/schema.py",
        "service/audit/store.py",
        "service/auth/people.py",
        "service/auth/sessions.py",
    ]
    assert len(hillab_metadata()) == len(found)


def test_an_empty_home_backs_up_and_restores(tmp_path):
    h = Home.resolve(tmp_path / "home").ensure()
    raw, m = take(h)
    assert m.members and m.runs == 0
    assert restore(Home.resolve(tmp_path / "t"), io.BytesIO(raw)).ok


def test_an_inventory_outside_the_home_comes_back_under_external(tmp_path):
    h = make_home(tmp_path / "home")
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "bench.yaml").write_text("lab: b\nstations: []\n")
    h.config_path.write_text(f"inventory: {lab}\n")
    raw, m = take(h)
    assert m.external == {"external/0": str(lab)}
    assert "external/0/lab/bench.yaml" in names(raw)
    target = Home.resolve(tmp_path / "target")
    r = restore(target, io.BytesIO(raw))
    assert r.ok, r.to_json()
    assert (target.root / "external/0/lab/bench.yaml").read_text().startswith("lab: b")
    assert any(str(lab) in n for n in r.notes)


# ------------------------------------------------------------------ M5 review: the inventory
def test_a_relative_inventory_out_of_the_home_is_external_and_force_leaves_it(tmp_path):
    """``inventory: ../shared/inv.yaml`` is outside the home: the backup keeps it under
    ``external/`` (restorable), and ``restore --force`` into such a home never deletes it."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "inv.yaml").write_text("stations: []\n")
    h = make_home(tmp_path / "home")
    h.config_path.write_text("inventory: ../shared/inv.yaml\n")
    raw, m = take(h)
    assert m.external == {"external/0": str(shared / "inv.yaml")}
    assert all(member_name_ok(x.name) for x in m.members)
    assert "external/0/inv.yaml" in names(raw)
    assert restore(Home.resolve(tmp_path / "t1"), io.BytesIO(raw)).ok
    # --force into a home whose config points out of it: the shared file stays
    _FRESH_INDEX[0]()
    r = restore(h, io.BytesIO(raw), force=True)
    assert r.ok, r.to_json()
    assert (shared / "inv.yaml").read_text() == "stations: []\n"


@pytest.mark.parametrize("inv", [".", "./", "..", "results", "work/lab", "index.db"])
def test_an_inventory_that_would_take_in_the_home_is_left_out(tmp_path, inv):
    """The home itself, a parent of it, a path holding other durable paths, a cache or the
    index: never a durable path; the backup says so and ``--force`` keeps the home's staging."""
    from hillab.store import durable

    h = make_home(tmp_path / "home")
    (h.root / "work" / "lab").mkdir(parents=True)
    h.config_path.write_text(f"inventory: {inv}\n")
    paths = [d.path for d in durable(h, h.config())]
    assert len(paths) == len(set(paths)) == 11  # the fixed ones only
    raw, m = take(h)
    assert any(x.startswith("inventory:") for x in m.left_out), m.left_out
    assert "index.db" not in names(raw) and m.external == {}
    _FRESH_INDEX[0]()
    r = restore(h, io.BytesIO(raw), force=True)
    assert r.ok and r.files == len(m.members)
    assert h.tokens.exists() and (h.results / "runs" / "run-done" / "run.json").exists()


def test_an_inventory_inside_the_home_is_relative_to_it_and_restores(tmp_path, monkeypatch):
    """A relative inventory is relative to the home, for the daemon (the CLI's resolver) as
    for the backup; it comes back in place."""
    from hillab.cli.common import resolve_inventory

    h = make_home(tmp_path / "home")
    (h.root / "lab").mkdir()
    (h.root / "lab" / "bench.yaml").write_text("lab: b\nstations: []\n")
    h.config_path.write_text("inventory: lab\n")
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    inv = resolve_inventory(None, h, None, with_agents=False)
    assert inv is not None and inv.sources == [str(h.root.resolve() / "lab" / "bench.yaml")]
    raw, m = take(h)
    assert "lab" in (m.durable or []) and "lab/bench.yaml" in names(raw)
    target = Home.resolve(tmp_path / "target")
    assert restore(target, io.BytesIO(raw)).ok
    assert (target.root / "lab" / "bench.yaml").exists()


@pytest.mark.plugin("ops")
def test_a_member_name_out_of_the_home_fails_the_backup(tmp_path, monkeypatch):
    from hillab.service.ops import backup as backup_mod
    from hillab.store import Durable

    h = make_home(tmp_path / "home")
    (tmp_path / "x").write_text("x")
    monkeypatch.setattr(
        backup_mod, "durable", lambda home, cfg: [Durable(h.root / ".." / "x", "state", False)]
    )
    with pytest.raises(BackupError, match="out of the home"):
        backup(h, h.config(), io.BytesIO())
    r = CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", str(tmp_path / "b.tgz")])
    assert r.exit_code == 2 and "out of the home" in r.output
    assert not (tmp_path / "b.tgz").exists() and not (tmp_path / "b.tgz.partial").exists()


# ------------------------------------------------------------------ M5 review: planted members
def planted(h: Home, extra: dict[str, bytes], **changes) -> bytes:
    """A backup of ``h`` with ``extra`` members added, the manifest updated to match."""
    import hashlib

    raw, m = take(h)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
        members = {x.name: t.extractfile(x).read() for x in t if x.isreg() and x.name != NAME}  # type: ignore[union-attr]
    members.update(extra)
    m.members = [
        Member(n, hashlib.sha256(b).hexdigest(), len(b), 0o644, "records")
        for n, b in members.items()
    ]
    for k, v in changes.items():
        setattr(m, k, v)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        man = m.to_bytes()
        i = tarfile.TarInfo(NAME)
        i.size = len(man)
        tar.addfile(i, io.BytesIO(man))
        for n, b in members.items():
            i = tarfile.TarInfo(n)
            i.size = len(b)
            tar.addfile(i, io.BytesIO(b))
    return out.getvalue()


@pytest.mark.parametrize(
    ("extra", "changes"),
    [
        ({"index.db": b"SQLite format 3\0"}, {}),
        ({"index.db-wal": b"x"}, {}),
        ({"work/repos/evil/hooks/post-checkout": b"#!/bin/sh\necho pwned\n"}, {}),
        ({"envs/x/bin/python": b"x"}, {}),
        ({"artifacts/sha256/ab/x": b"x"}, {}),  # not with_artifacts
        ({"lab/x.yaml": b"x"}, {}),  # an inventory the manifest doesn't list
        ({"work/x": b"x"}, {"durable": ["work"]}),  # a manifest listing a cache
        ({"index.db": b"x"}, {"durable": ["index.db"]}),
        ({".restore-x/y": b"x"}, {"durable": [".restore-x"]}),
        ({"external/x/y": b"x"}, {"external": {"external/x": "/etc"}}),
    ],
    ids=lambda v: ",".join(v) if isinstance(v, dict) else str(v),
)
def test_a_member_outside_the_durable_paths_is_refused(tmp_path, extra, changes):
    h = make_home(tmp_path / "home")
    raw = planted(h, extra, **changes)
    target = Home.resolve(tmp_path / "target")
    with pytest.raises(BadArchive):
        restore(target, io.BytesIO(raw))
    assert not target.index_db.exists() and not (target.root / "work").exists()
    assert not (target.results / "runs").exists()


def test_artifacts_and_a_listed_inventory_are_allowed(tmp_path):
    h = make_home(tmp_path / "home")
    raw = planted(
        h,
        {"artifacts/sha256/ab/x": b"x", "lab/x.yaml": b"x"},
        with_artifacts=True,
        durable=["config.yaml", "lab"],
    )
    target = Home.resolve(tmp_path / "target")
    assert restore(target, io.BytesIO(raw)).ok
    assert (target.root / "lab" / "x.yaml").exists()


# ------------------------------------------------------------------ M5 review: placing files
def test_placing_across_file_systems_copies(tmp_path, monkeypatch):
    import errno

    from hillab.service.ops import restore as restore_mod

    h = make_home(tmp_path / "home")
    raw, m = take(h)
    real = os.replace

    def replace(a, b):
        if ".restore-" in str(a):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(a, b)

    monkeypatch.setattr(restore_mod.os, "replace", replace)
    target = Home.resolve(tmp_path / "target")
    r = restore(target, io.BytesIO(raw))
    assert r.ok and r.files == len(m.members)
    assert (target.secrets / "p" / "KEY.value").read_text() == "hunter2"
    assert not [p for p in target.root.rglob(".*") if p.name.startswith(".KEY")]


@pytest.mark.plugin("ops")
def test_a_failure_while_placing_says_the_home_is_partial(tmp_path, monkeypatch):
    import errno

    from hillab.service.ops import restore as restore_mod

    h = make_home(tmp_path / "home")
    raw, _ = take(h)
    real = os.replace
    calls = []

    def replace(a, b):
        calls.append(a)
        if len(calls) > 3:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(a, b)

    monkeypatch.setattr(restore_mod.os, "replace", replace)
    r = CliRunner().invoke(app, ["restore", "--home", str(tmp_path / "t"), "-"], input=raw)
    assert r.exit_code == 1, r.output
    assert "home partially restored: 3 of" in r.output and "No space left" in r.output
    assert r.exception is None or isinstance(r.exception, SystemExit)


def test_a_file_in_the_way_of_a_directory_refuses_before_anything_changes(tmp_path):
    h = make_home(tmp_path / "home")
    raw, _ = take(h)
    target = Home.resolve(tmp_path / "target")
    target.root.mkdir()
    (target.results).write_text("a file where results/ goes")
    with pytest.raises(RestoreRefused, match="is a file"):
        restore(target, io.BytesIO(raw), force=True)
    assert target.results.read_text().startswith("a file")
    assert not any(p.name.startswith(".restore-") for p in target.root.iterdir())


def test_a_directory_in_the_way_of_a_file_refuses(tmp_path):
    h = make_home(tmp_path / "home")
    raw, _ = take(h)
    target = Home.resolve(tmp_path / "target")
    (target.results / "runs" / "run-done" / "run.json").mkdir(parents=True)  # empty: no truth
    with pytest.raises(RestoreRefused, match="is a directory"):
        restore(target, io.BytesIO(raw))
    assert not (target.results / "runs" / "run-queued").exists()


# ------------------------------------------------------------------ M5 review: secrets, --json
@pytest.mark.plugin("ops")
def test_no_secrets_warns_about_credentials_inline_in_config(tmp_path):
    h = make_home(tmp_path / "home")
    h.config_path.write_text(
        "repos:\n"
        "  - url: https://github.com/a/b.git\n"
        "    webhook_secret: s3cret\n"
        "    forge: { token: env:GH }\n"
        "notify:\n"
        "  - url: https://hooks.slack.com/services/T/B/x\n"
    )
    _, m = take(h, no_secrets=True)
    [note] = m.notes
    assert "repos[0].webhook_secret" in note and "notify[0].url" in note
    assert "forge" not in note
    _, plain = take(h)
    assert plain.notes == []
    out = tmp_path / "b.tgz"
    r = CliRunner().invoke(
        app, ["backup", "--home", str(h.root), "-o", str(out), "--no-secrets", "--json"]
    )
    assert r.exit_code == 0 and "webhook_secret" in json.dumps(json.loads(r.stdout)["data"])


def test_config_yaml_is_private_after_a_restore(tmp_path):
    h = make_home(tmp_path / "home")
    os.chmod(h.config_path, 0o644)
    raw, _ = take(h)
    target = Home.resolve(tmp_path / "target")
    assert restore(target, io.BytesIO(raw)).ok
    assert stat.S_IMODE(target.config_path.stat().st_mode) == 0o600


@pytest.mark.plugin("ops")
def test_backup_json_has_the_path_and_counts(tmp_path):
    h = make_home(tmp_path / "home")
    out = tmp_path / "b.tgz"
    r = CliRunner().invoke(app, ["backup", "--home", str(h.root), "-o", str(out), "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)["data"]
    assert data["path"] == str(out.resolve())
    assert data["counts"]["run"] == 1 and data["counts_before"]["run"] == 1
    assert data["queued"] == ["run-queued"]


@pytest.mark.plugin("auth")
def test_a_restore_says_who_has_access_again(tmp_path):
    """The backup is from before someone's role went and before someone was suspended."""
    from hillab.service.auth.access import AccessFile, Grant, Suspension, put_grant

    h = make_home(tmp_path / "home")
    with AccessFile.at(h).change(config_admins=True) as d:
        put_grant(d, Grant(subject="github:eve", role="admin", by="x", by_id="x"))
        d.suspended.append(
            Suspension(person_id="github:id/7", label="github:mal", by="x", by_id="x")
        )
    raw, m = take(h)
    root = tmp_path / "t"
    r = CliRunner().invoke(app, ["restore", "--home", str(root), "-"], input=raw)
    assert r.exit_code == 0, r.output
    assert f"removed after {m.created}" in r.output
    assert "github:eve" in r.output and "github:mal (github:id/7)" in r.output
    r = CliRunner().invoke(
        app, ["restore", "--home", str(root), "--force", "--json", "-"], input=raw
    )
    data = json.loads(r.stdout)["data"]
    assert [g["subject"] for g in data["access"]["grants"]] == ["github:eve"]


@pytest.mark.plugin("auth")
def test_a_restore_with_an_access_file_it_cannot_read_still_restores(tmp_path):
    h = make_home(tmp_path / "home")
    (h.auth / "access.json").write_text("{")
    raw, _ = take(h)
    r = CliRunner().invoke(app, ["restore", "--home", str(tmp_path / "t"), "-"], input=raw)
    assert r.exit_code == 0 and "can't tell who has access" in r.output
