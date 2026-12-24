"""The audit log (decision 0016, section 6): the file sink, the hash chain, the index, rate
limiting, retention and ``hillab audit``."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

from hillab import audit
from hillab.audit.events import FORBIDDEN_KEYS, KINDS
from hillab.cli import app as cli
from hillab.home import AuditConfig, Config
from hillab.principal import SYSTEM, local
from hillab.service.audit.chain import files, line_hash, verify
from hillab.service.audit.prune import prune
from hillab.service.audit.query import Filters, parse_time
from hillab.service.audit.sink import FileSink, open_sink
from hillab.service.audit.store import AuditIndex

SRC = Path(__file__).parents[2] / "src" / "hillab"


def memory_store(directory: Path) -> AuditIndex:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    return AuditIndex(engine, directory)


def lines_of(directory: Path) -> list[dict]:
    return [json.loads(x) for p in files(directory) for x in p.read_text().splitlines()]


def at_month(monkeypatch, when: datetime) -> None:
    """The sink's clock for the month file and ``at``."""

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return when

    monkeypatch.setattr("hillab.service.audit.sink.datetime", Fixed)


# ------------------------------------------------------------------ the file sink
def test_events_are_chained_lines_in_a_private_month_file(tmp_path):
    d = tmp_path / "audit"
    with audit.installed(FileSink(d)):
        audit.emit("station.drained", actor=local("ann"), subject=audit.Subject("station", "b/x"))
        audit.emit("lease.granted", actor=SYSTEM, lab="b", station="b/x")
    [f] = files(d)
    if os.name == "posix":
        assert stat.S_IMODE(d.stat().st_mode) == 0o700
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert f.name == f"audit-{datetime.now(UTC):%Y-%m}.jsonl"
    raw = f.read_bytes().splitlines()
    first, second = (json.loads(x) for x in raw)
    assert list(first) == [
        "v",
        "id",
        "at",
        "kind",
        "actor",
        "subject",
        "lab",
        "project",
        "outcome",
        "details",
        "prev",
    ]
    assert first["v"] == 1 and first["id"].startswith("e_") and first["at"].endswith("Z")
    assert first["actor"] == {"kind": "local", "id": "local:ann", "name": "ann"}
    assert first["prev"] is None
    assert second["prev"] == line_hash(raw[0])
    assert verify(d).problems == []


def test_a_months_first_line_chains_to_the_last_month(tmp_path, monkeypatch):
    d = tmp_path / "audit"
    sink = FileSink(d, keep_days=0)
    at_month(monkeypatch, datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
    sink.write(audit.event("audit.started", actor=SYSTEM), False)
    at_month(monkeypatch, datetime(2026, 12, 1, 0, 1, tzinfo=UTC))
    sink.write(audit.event("audit.started", actor=SYSTEM), False)
    nov, dec = files(d)
    assert (nov.name, dec.name) == ("audit-2026-11.jsonl", "audit-2026-12.jsonl")
    assert json.loads(dec.read_text())["prev"] == line_hash(nov.read_bytes())
    assert verify(d).problems == []


def test_a_forbidden_key_never_reaches_a_file(tmp_path):
    d = tmp_path / "audit"
    with audit.installed(FileSink(d)):
        audit.emit(
            "run.submitted",
            actor=SYSTEM,
            token="hlt_LEAKED1",
            Session="hlsess_LEAKED2",
            nested={"ok": 1, "value": "LEAKED3", "deeper": [{"password": "LEAKED4"}]},
        )
    text = "".join(p.read_text() for p in files(d))
    assert "LEAKED" not in text
    [e] = lines_of(d)
    assert e["details"] == {"nested": {"ok": 1, "deeper": [{}]}}
    # in tests (capture) a forbidden key is a bug: it raises, at any depth
    for key in FORBIDDEN_KEYS:
        with audit.capture(), pytest.raises(ValueError, match="may not carry"):
            audit.emit("run.submitted", actor=SYSTEM, x={key: "v"})


def test_a_required_event_that_cant_be_written_raises_a_best_effort_one_is_counted(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    sink = FileSink(blocker / "audit")
    with audit.installed(sink):
        with pytest.raises(audit.AuditUnavailable):
            audit.emit("run.approved", actor=local("ann"), subject=audit.Subject("run", "r_1"))
        audit.emit("lease.granted", actor=SYSTEM)  # no exception
    assert sink.dropped == 1


def test_the_default_sink_writes_nothing_and_disabled_audit_is_null(tmp_path):
    assert isinstance(audit.current(), audit.NullSink)
    audit.emit("run.approved", actor=SYSTEM)  # nowhere, no error
    cfg = Config(audit=AuditConfig(enabled=False))
    from hillab.home import Home

    assert isinstance(open_sink(Home.resolve(tmp_path / "h"), cfg), audit.NullSink)


def test_best_effort_events_are_rate_limited_per_kind_and_actor(tmp_path):
    now = [1000.0]
    d = tmp_path / "audit"
    sink = FileSink(d, rate_limit=3, clock=lambda: now[0])
    with audit.installed(sink):
        for _ in range(5):
            audit.emit("lease.granted", actor=SYSTEM)
        for _ in range(4):
            audit.emit("lease.granted", actor=local("ann"))  # another actor: its own budget
        for _ in range(5):
            audit.emit("station.drained", actor=SYSTEM)  # required: never limited
        now[0] += 61
        audit.emit("lease.released", actor=SYSTEM)
    kinds = [e["kind"] for e in lines_of(d)]
    assert kinds.count("lease.granted") == 6
    assert kinds.count("station.drained") == 5
    [sup] = [e for e in lines_of(d) if e["kind"] == "audit.suppressed"]
    counts = {(c["kind"], c["actor"]): c["suppressed"] for c in sup["details"]["counts"]}
    assert counts == {("lease.granted", "system"): 2, ("lease.granted", "local:ann"): 1}
    assert kinds[-1] == "lease.released" and kinds[-2] == "audit.suppressed"
    assert sink.suppressed == 3


def test_refused_attempts_at_required_kinds_are_rate_limited_and_not_fsynced(tmp_path, monkeypatch):
    now = [1000.0]
    d = tmp_path / "audit"
    sink = FileSink(d, rate_limit=3, clock=lambda: now[0])
    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(
        "hillab.service.audit.sink.os.fsync", lambda fd: (synced.append(fd), real_fsync(fd))
    )
    ann = local("ann")
    with audit.installed(sink):
        for _ in range(10):  # a flood of refusals: limited like best-effort events
            audit.emit("run.overridden", actor=ann, outcome="refused", reason="code")
        assert synced == []  # and not fsynced
        for _ in range(5):  # a successful required event is never dropped, and is fsynced
            audit.emit("run.overridden", actor=ann)
        assert len(synced) == 5
        now[0] += 61
        audit.emit("lease.released", actor=SYSTEM)
    got = lines_of(d)
    refused = [e for e in got if e["kind"] == "run.overridden" and e["outcome"] == "refused"]
    ok = [e for e in got if e["kind"] == "run.overridden" and e["outcome"] == "ok"]
    assert (len(refused), len(ok)) == (3, 5)
    [sup] = [e for e in got if e["kind"] == "audit.suppressed"]
    [count] = sup["details"]["counts"]
    assert count["kind"] == "run.overridden" and count["suppressed"] == 7
    assert count["first"]["outcome"] == "refused" and count["first"]["reason"] == "code"
    # a refusal that can't be written doesn't raise (the refusal stands): it's counted
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    down = FileSink(blocker / "audit")
    with audit.installed(down):
        audit.emit("secret.set", actor=ann, outcome="refused", reason="no")
    assert down.dropped == 1


def test_system_events_are_rate_limited_per_originator(tmp_path):
    now = [1000.0]
    d = tmp_path / "audit"
    sink = FileSink(d, rate_limit=3, clock=lambda: now[0])
    with audit.installed(sink):
        for _ in range(50):  # one client floods failed logins
            audit.emit(
                "auth.login_failed",
                actor=SYSTEM,
                outcome="refused",
                provider="gh",
                reason="state",
                client_addr="10.0.0.66",
            )
        # another client's failed login still gets in
        audit.emit(
            "auth.login_failed",
            actor=SYSTEM,
            outcome="refused",
            provider="gh",
            reason="pin",
            client_addr="10.0.0.5",
        )
        for i in range(4):  # runs and stations are originators too
            audit.emit("run.untrusted_refused", actor=SYSTEM, outcome="refused", run=f"r_{i}")
        now[0] += 61
        audit.emit("lease.released", actor=SYSTEM)
    got = lines_of(d)
    failed = [e for e in got if e["kind"] == "auth.login_failed"]
    assert [e["details"]["client_addr"] for e in failed].count("10.0.0.66") == 3
    assert [e["details"]["client_addr"] for e in failed][-1] == "10.0.0.5"
    assert sum(e["kind"] == "run.untrusted_refused" for e in got) == 4
    [sup] = [e for e in got if e["kind"] == "audit.suppressed"]
    [count] = sup["details"]["counts"]
    assert count["originator"] == "client_addr=10.0.0.66" and count["suppressed"] == 47
    assert count["first"] == {"outcome": "refused", "client_addr": "10.0.0.66", "reason": "state"}


def test_system_events_have_a_budget_over_all_originators(tmp_path):
    d = tmp_path / "audit"
    sink = FileSink(d, rate_limit=2, clock=lambda: 1000.0)
    with audit.installed(sink):
        for i in range(100):  # many addresses: the kind's total is still bounded
            audit.emit("auth.login_failed", actor=SYSTEM, client_addr=f"10.0.{i}.1")
    assert sum(e["kind"] == "auth.login_failed" for e in lines_of(d)) == 20
    assert sink.suppressed == 80


def test_a_line_cut_short_is_cut_off_before_the_next_append(tmp_path):
    d = tmp_path / "audit"
    with audit.installed(FileSink(d)):
        audit.emit("run.submitted", actor=SYSTEM, i=1)
    [f] = files(d)
    fragment = b'{"v":1,"id":"e_partial","at":"2026'
    with f.open("ab") as fh:
        fh.write(fragment)  # a crash mid-line
    with audit.installed(FileSink(d)):
        audit.emit("token.revoked", actor=SYSTEM, name="ci")  # required, fsynced
        audit.emit("run.submitted", actor=SYSTEM, i=2)
    got = lines_of(d)
    assert [e["kind"] for e in got] == [
        "run.submitted",
        "audit.chain_broken",
        "token.revoked",
        "run.submitted",
    ]
    broken = got[1]["details"]
    assert broken["bytes"] == len(fragment) and broken["count"] == 1
    assert "incomplete last line" in broken["problems"][0]
    assert verify(d).problems == []
    store = memory_store(d)
    assert store.refill() == []
    found, _ = store.query(Filters(kind="token.revoked"))
    assert len(found) == 1


def test_a_failed_append_after_a_cut_puts_the_fragment_back(tmp_path, monkeypatch):
    import errno

    from hillab.service.audit import sink as sinkmod

    d = tmp_path / "audit"
    with audit.installed(FileSink(d)):
        audit.emit("run.submitted", actor=SYSTEM, i=1)
    [f] = files(d)
    fragment = b'{"v":1,"id":"e_partial","kind":"secret.delivered"'
    with f.open("ab") as fh:
        fh.write(fragment)  # a crash mid-line
    before = f.read_bytes()

    write = os.write

    def full(fd, data):
        if data == fragment:  # put back with os.write on Windows, which has no pwrite
            return write(fd, data)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(sinkmod.os, "write", full)
    s = FileSink(d)
    with audit.installed(s):
        audit.emit("run.submitted", actor=SYSTEM, i=2)  # best effort: dropped
        with pytest.raises(audit.AuditUnavailable):
            audit.emit("token.revoked", actor=SYSTEM, name="ci")
    monkeypatch.undo()
    assert s.dropped == 1
    assert f.read_bytes() == before  # as it was: the fragment is still there
    # the next append that works cuts it, and says so
    with audit.installed(FileSink(d)):
        audit.emit("run.submitted", actor=SYSTEM, i=3)
    got = lines_of(d)
    assert [e["kind"] for e in got] == ["run.submitted", "audit.chain_broken", "run.submitted"]
    broken = got[1]["details"]
    assert broken["bytes"] == len(fragment)
    assert broken["sha256"] == "sha256:" + hashlib.sha256(fragment).hexdigest()
    assert verify(d).problems == []


def test_system_events_without_an_originator_are_limited_per_subject(tmp_path):
    d = tmp_path / "audit"
    sink = FileSink(d, rate_limit=3, clock=lambda: 1000.0)
    with audit.installed(sink):
        for _ in range(10):  # one run refused over and over
            audit.emit(
                "run.untrusted_refused",
                actor=SYSTEM,
                subject=audit.Subject("run", "r_flood"),
                outcome="refused",
            )
        audit.emit(
            "run.untrusted_refused",
            actor=SYSTEM,
            subject=audit.Subject("run", "r_other"),
            outcome="refused",
        )
        for i in range(3):  # each lease revoked has its own budget
            audit.emit("lease.released", actor=SYSTEM, subject=audit.Subject("lease", f"l_{i}"))
    got = lines_of(d)
    refused = [e["subject"]["id"] for e in got if e["kind"] == "run.untrusted_refused"]
    assert refused == ["r_flood"] * 3 + ["r_other"]
    assert sum(e["kind"] == "lease.released" for e in got) == 3
    assert sink.suppressed == 7
    sink.flush()


def test_an_event_about_several_labs_is_read_by_an_admin_of_any(tmp_path):
    d = tmp_path / "audit"
    with audit.installed(FileSink(d)):
        audit.emit("run.approved", actor=local("op"), labs=["west", None, "east"], project="fw")
        audit.emit("run.overridden", actor=local("op"), labs=["north"], project="fw")
        audit.emit("run.overridden", actor=local("op"), lab="south", labs=["east"])
    got = lines_of(d)
    assert got[0]["lab"] == "east" and got[0]["details"]["labs"] == ["east", "west"]
    assert got[1]["lab"] == "north" and "labs" not in got[1]["details"]
    assert got[2]["lab"] == "south"  # given: kept
    store = memory_store(d)
    assert store.refill() == []

    def ids(lab: str | None = None, visible=(None, None, True)) -> list[str]:
        found, _ = store.query(Filters(lab=lab), visible=visible)
        return [json.loads(x)["id"] for x in found]

    first, second, _ = (e["id"] for e in got)
    assert ids(visible=(("west",), (), False)) == [first]
    assert ids(visible=(("east",), (), False)) == [first]
    assert ids(visible=(("north",), (), False)) == [second]
    assert ids(visible=(("mars",), (), False)) == []
    assert ids(lab="west") == [first]
    # rebuilt from the files: the same
    store.forget([f.name for f in files(d)])
    assert store.refill() == []
    assert ids(visible=(("west",), (), False)) == [first]


# ------------------------------------------------------------------ the chain
def _log(d: Path, n: int = 5) -> None:
    with audit.installed(FileSink(d)):
        for i in range(n):
            audit.emit("run.submitted", actor=SYSTEM, i=i)


def test_verify_finds_an_edited_line(tmp_path):
    d = tmp_path / "audit"
    _log(d)
    [f] = files(d)
    f.write_text(f.read_text().replace('"i":2', '"i":7'), newline="\n")
    [p] = verify(d).problems or []
    assert p.line == 4 and "changed or removed" in p.message


def test_verify_finds_a_removed_line_and_a_cut_tail(tmp_path):
    d = tmp_path / "audit"
    _log(d)
    store = memory_store(d)
    assert store.refill() == []
    [f] = files(d)
    lines = f.read_text().splitlines(keepends=True)
    # the last two lines removed: the chain alone holds; the index knows better
    f.write_text("".join(lines[:3]), newline="\n")
    assert verify(d).problems == []
    [cut] = verify(d, store.tails()).problems or []
    assert "cut" in cut.message
    # the store notices at its next refill, too
    assert any("cut" in p.message for p in store.refill())
    # a line in the middle removed
    f.write_text(lines[0] + lines[2], newline="\n")
    assert [p.line for p in verify(d).problems or []] == [2]
    # half a line
    f.write_text("".join(lines[:2]) + lines[2][:10], newline="\n")
    assert "incomplete" in (verify(d).problems or [])[0].message


def test_verify_finds_a_cut_earlier_month_and_a_missing_file(tmp_path, monkeypatch):
    d = tmp_path / "audit"
    sink = FileSink(d, keep_days=0)
    for month in (10, 11, 12):
        at_month(monkeypatch, datetime(2026, month, 2, tzinfo=UTC))
        for i in range(2):
            sink.write(audit.event("run.submitted", actor=SYSTEM, details={"i": i}), False)
    oct_, nov, _ = files(d)
    store = memory_store(d)
    store.refill()
    nov.write_text(nov.read_text().splitlines(keepends=True)[0], newline="\n")
    [p] = verify(d).problems or []
    assert p.file == "audit-2026-12.jsonl" and "previous month" in p.message
    oct_.unlink()  # the oldest month gone, and no audit.pruned says so
    problems = verify(d, store.tails()).problems or []
    assert any("gap" in p.message for p in problems)
    assert any(p.file == "audit-2026-10.jsonl" and "missing" in p.message for p in problems)


def test_two_processes_appending_never_interleave(tmp_path):
    d = tmp_path / "audit"
    code = textwrap.dedent(
        f"""
        from pathlib import Path
        from hillab import audit
        from hillab.service.audit.sink import FileSink
        from hillab.principal import SYSTEM
        sink = FileSink(Path({str(d)!r}), rate_limit=10_000)
        for i in range(150):
            sink.write(audit.event("station.drained", actor=SYSTEM,
                                   details={{"i": i, "pad": "x" * 3000}}), True)
        """
    )
    procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(2)]
    assert [p.wait(timeout=120) for p in procs] == [0, 0]
    w = verify(d)
    assert w.problems == [] and w.events == 300


# ------------------------------------------------------------------ the index
def test_the_index_filters_pages_and_rebuilds(tmp_path):
    d = tmp_path / "audit"
    with audit.installed(FileSink(d, rate_limit=100)):
        audit.emit("secret.set", actor=local("ann"), project="fw", name="K")
        audit.emit("secret.removed", actor=local("bob"), project="fw", name="K")
        audit.emit("run.approved", actor=local("ann"), subject=audit.Subject("run", "r_9"))
        audit.emit("lease.granted", actor=SYSTEM, lab="bench", station="bench/a", run="r_9")
        audit.emit("token.created", actor=local("ann"), outcome="refused")
        for i in range(5):
            audit.emit("run.submitted", actor=SYSTEM, i=i)
    store = memory_store(d)
    assert store.refill() == []

    def kinds(f: Filters, **kw) -> list[str]:
        found, _ = store.query(f, **kw)
        return [json.loads(x)["kind"] for x in found]

    assert kinds(Filters(kind="secret.*")) == ["secret.set", "secret.removed"]
    assert kinds(Filters(kind="secret")) == []
    assert kinds(Filters(actor="bob")) == ["secret.removed"]
    assert kinds(Filters(actor="local:ann", outcome="refused")) == ["token.created"]
    assert kinds(Filters(run="r_9")) == ["run.approved", "lease.granted"]
    assert kinds(Filters(station="bench/a")) == ["lease.granted"]
    assert kinds(Filters(lab="bench")) == ["lease.granted"]
    assert kinds(Filters(project="fw")) == ["secret.set", "secret.removed"]
    assert kinds(Filters(since=parse_time("1h"))) and not kinds(Filters(until=parse_time("1h")))
    # what a principal may read: lab and project lists; admin-only events (neither) apart
    assert kinds(Filters(), visible=((), (), False)) == []
    assert kinds(Filters(), visible=(("bench",), (), False)) == ["lease.granted"]
    assert kinds(Filters(), visible=((), ("fw",), False)) == ["secret.set", "secret.removed"]

    page, nxt = store.query(Filters(), limit=4)
    assert len(page) == 4 and nxt == json.loads(page[-1])["id"]
    rest, end = store.query(Filters(), after=nxt, limit=100)
    assert len(rest) == 6 and end is None
    newest, _ = store.query(Filters(), limit=2, newest=True)
    assert [json.loads(x)["details"]["i"] for x in newest] == [4, 3]

    # a deleted index: a new one fills from the files
    again = memory_store(d)
    assert again.refill() == []
    assert len(again.query(Filters(), limit=100)[0]) == 10
    # new lines arrive incrementally
    with audit.installed(FileSink(d)):
        audit.emit("config.changed", actor=SYSTEM)
    store.refill()
    assert kinds(Filters(kind="config.changed")) == ["config.changed"]


def test_the_index_notices_an_edit_under_it(tmp_path):
    d = tmp_path / "audit"
    _log(d)
    store = memory_store(d)
    store.refill()
    [f] = files(d)
    f.write_text(f.read_text().replace('"i":4', '"i":9'), newline="\n")
    assert [p.message for p in store.refill()] == ["lines already indexed changed"]
    # reindexed from the file: the edited line is what's indexed now
    found, _ = store.query(Filters(), newest=True, limit=1)
    assert json.loads(found[0])["details"]["i"] == 9


# ------------------------------------------------------------------ retention
def test_prune_deletes_old_months_and_says_so(tmp_path, monkeypatch):
    d = tmp_path / "audit"
    sink = FileSink(d, keep_days=0)
    for month in (1, 6, 12):
        at_month(monkeypatch, datetime(2026, month, 2, tzinfo=UTC))
        sink.write(audit.event("run.submitted", actor=SYSTEM), False)
    store = memory_store(d)
    store.refill()
    now = datetime(2026, 12, 13, tzinfo=UTC)
    assert prune(d, 0, sink=sink, store=store, now=now) == []  # 0 keeps everything
    assert prune(d, 300, sink=sink, store=store, now=now) == ["audit-2026-01.jsonl"]
    assert [p.name for p in files(d)] == ["audit-2026-06.jsonl", "audit-2026-12.jsonl"]
    [pruned] = [e for e in lines_of(d) if e["kind"] == "audit.pruned"]
    assert pruned["details"]["files"] == ["audit-2026-01.jsonl"]
    # the gap is explained: the chain still verifies, and the index lost the month's rows
    assert verify(d, store.tails()).problems == []
    assert store.refill() == []
    assert len(store.query(Filters(kind="run.submitted"))[0]) == 2
    # the newest file always stays, however old
    assert prune(d, 1, sink=sink, store=store, now=datetime(2030, 1, 1, tzinfo=UTC)) == [
        "audit-2026-06.jsonl"
    ]
    assert [p.name for p in files(d)] == ["audit-2026-12.jsonl"]


def test_a_new_month_prunes(tmp_path, monkeypatch):
    d = tmp_path / "audit"
    sink = FileSink(d, keep_days=30)
    at_month(monkeypatch, datetime(2020, 1, 2, tzinfo=UTC))
    sink.write(audit.event("run.submitted", actor=SYSTEM), False)
    at_month(monkeypatch, datetime(2026, 12, 2, tzinfo=UTC))
    sink.write(audit.event("run.submitted", actor=SYSTEM), False)
    assert [p.name for p in files(d)] == ["audit-2026-12.jsonl"]
    assert [e["kind"] for e in lines_of(d)] == ["run.submitted", "audit.pruned"]
    assert verify(d).problems == []


# ------------------------------------------------------------------ every kind has an emitter
# Kinds other streams emit (decision 0016; notes/plans/m4_plan.md): login (B) and secrets (D).
OTHER_STREAMS = {k for k in KINDS if k.startswith(("auth.", "secret."))}


def emitted_kinds() -> set[str]:
    """Kinds passed as a literal to ``emit(...)`` or ``event(...)`` anywhere in the source."""
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            first = node.args[0]
            if name in ("emit", "event", "_audit") and isinstance(first, ast.Constant):
                found.add(str(first.value))
            if name == "_audit" and len(node.args) > 1:  # cli/lab.py's: (home, kind, ...)
                second = node.args[1]
                if isinstance(second, ast.Constant):
                    found.add(str(second.value))
            if name == "_audit_lease" and isinstance(first, ast.Constant):
                found.add(str(first.value))
    return found


def test_every_kind_is_emitted_somewhere():
    found = emitted_kinds()
    missing = sorted(set(KINDS) - found - OTHER_STREAMS)
    assert not missing, f"no code emits {missing}"
    unknown = sorted(k for k in found if "." in k and k not in KINDS)
    assert not unknown, f"emitted but not in events.KINDS: {unknown}"


# ------------------------------------------------------------------ hillab audit
@pytest.mark.plugin("audit")
def test_the_cli_lists_filters_and_escapes(tmp_path):
    home = tmp_path / "home"
    d = home / "audit"
    with audit.installed(FileSink(d)):
        audit.emit("station.drained", actor=local("ann"), subject=audit.Subject("station", "b/x"))
        audit.emit(
            "station.returned",
            actor=local("ev\x1b[31mil"),
            subject=audit.Subject("station", "b/x"),
            reason="a\nb‮",
        )
        audit.emit("lease.granted", actor=SYSTEM, lab="b")
    runner = CliRunner()
    args = ["--home", str(home)]
    r = runner.invoke(cli, ["audit", *args])
    assert r.exit_code == 0, r.output
    out = r.stdout.splitlines()
    assert out[0].split() == ["TIME", "ACTOR", "KIND", "SUBJECT", "OUTCOME", "DETAIL"]
    assert len(out) == 4
    assert "\x1b" not in r.stdout and "‮" not in r.stdout
    assert "ev\\x1b[31mil" in r.stdout and "reason=a\\x0ab\\u202e" in r.stdout

    r = runner.invoke(cli, ["audit", "--kind", "station.*", "--json", *args])
    env = json.loads(r.stdout)
    assert env["schema"] == "hillab.cli.audit/1" and env["ok"]
    assert [e["kind"] for e in env["data"]["events"]] == ["station.drained", "station.returned"]

    r = runner.invoke(cli, ["audit", "--jsonl", "--limit", "2", *args])
    raw = [x for p in files(d) for x in p.read_text().splitlines()]
    assert r.stdout.splitlines() == raw[-2:]  # the newest two, as written

    assert runner.invoke(cli, ["audit", "--since", "yesterday", *args]).exit_code == 2

    r = runner.invoke(cli, ["audit", "verify", *args])
    assert r.exit_code == 0 and "ok: 3 events in 1 files" in r.stdout
    [f] = files(d)
    f.write_text(f.read_text().replace("ann", "bob"), newline="\n")
    r = runner.invoke(cli, ["audit", "verify", *args])
    assert r.exit_code == 1 and "BROKEN" in r.stdout


@pytest.mark.plugin("audit")
def test_offline_token_commands_are_audited_and_fail_closed(tmp_path):
    home = tmp_path / "home"
    runner = CliRunner()
    args = ["--home", str(home)]
    r = runner.invoke(cli, ["token", "create", "ci", "-s", "submit", *args])
    assert r.exit_code == 0, r.output
    r = runner.invoke(cli, ["token", "revoke", "ci", *args])
    assert r.exit_code == 0, r.output
    created, revoked = lines_of(home / "audit")
    assert (created["kind"], revoked["kind"]) == ("token.created", "token.revoked")
    assert created["subject"]["kind"] == "token" and created["details"]["name"] == "ci"
    assert created["details"]["scopes"] == ["submit"]
    assert created["actor"]["kind"] == "local"
    assert "hlt_" not in (home / "audit").joinpath(files(home / "audit")[0].name).read_text()

    # the audit log can't be written: no token is left behind
    shutil.rmtree(home / "audit")
    (home / "audit").write_text("in the way")
    r = runner.invoke(cli, ["token", "create", "ci2", "-s", "read", *args])
    assert r.exit_code == 1 and "token not created" in r.output
    from hillab.api.tokens import TokenRegistry

    assert TokenRegistry(home / "tokens.json").list() == []
    # a revocation still takes access away, and says it wasn't recorded
    os.remove(home / "audit")
    runner.invoke(cli, ["token", "create", "ci3", "-s", "read", *args])
    shutil.rmtree(home / "audit")
    (home / "audit").write_text("in the way")
    r = runner.invoke(cli, ["token", "revoke", "ci3", *args])
    assert r.exit_code == 1 and "isn't in the audit log" in r.output
    assert TokenRegistry(home / "tokens.json").list() == []
