"""The mirror to S3-compatible storage and ``store pull`` (decision 0017, sections 2.9, 2.11),
against an in-process fake S3."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from jigworks.home import Home, MirrorConfig
from jigworks.records.index import Index
from jigworks.records.models import RunRecord, TestRecord
from jigworks.records.writer import ResultsTree
from jigworks.sched.state import SchedState
from jigworks.service.store.mirror import (
    MANIFEST,
    MANIFEST_NEXT,
    MARKER,
    RunHeld,
    S3Mirror,
    pending_runs,
    upload_run,
)
from jigworks.service.store.pull import PullRefused, pull
from jigworks.service.store.s3 import S3
from tests.helpers.fake_s3 import FakeS3, fake_s3


def make_run(home: Home, run_id: str, outcome: str = "passed", *, leftovers: bool = False) -> Path:
    tree = ResultsTree(home.results)
    tree.write_run(RunRecord(run_id=run_id, project="demo", event="push", outcome=outcome))
    rec = TestRecord(
        test_id="demo/smoke",
        job_id=f"j_{run_id}",
        run_id=run_id,
        status="passed",
        started_at="2026-12-13T10:00:00Z",
    )
    path = tree.write_record(rec)
    (path.parent / "attachments").mkdir()
    (path.parent / "attachments" / "console.log").write_bytes(os.urandom(2048))
    if leftovers:  # attempt 2 had secrets and isn't redacted yet
        job = tree.job_dir(run_id, rec.job_id)
        (job / ".record-2").mkdir()
        (job / ".record-2" / "record.json").write_text("{}")  # pending, not yet redacted
        (job / ".secrets-2").write_text('{"names": ["k"]}')
        (job / "attempts" / "2").mkdir(parents=True)
        (job / "attempts" / "2" / "stdout.log").write_text("token=SUPERSECRET\n")
    return tree.run_dir(run_id)


def client(s3: FakeS3) -> S3:
    return S3(
        f"s3://{s3.bucket}/lab1", access_key="a", secret_key="b", endpoint=s3.url, backoff_s=0.01
    )


def cfg(s3: FakeS3) -> MirrorConfig:
    return MirrorConfig(
        url=f"s3://{s3.bucket}/lab1", endpoint=s3.url, access_key="env:K", secret_key="env:S"
    )


def run_keys(s3: FakeS3, run_id: str) -> list[str]:
    return [k for k in s3.puts() if f"/runs/{run_id}/" in k]


def test_a_finished_run_goes_up_with_its_manifest_last(home):
    run_dir = make_run(home, "r_1")
    make_run(home, "r_2", outcome="running")
    assert pending_runs(home.results) == ["r_1"]
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        assert m.sweep(histories=True)
        keys = run_keys(s3, "r_1")
        assert keys[-1] == f"lab1/results/runs/r_1/{MANIFEST}"
        assert not run_keys(s3, "r_2"), "an unfinished run waits"
        rel = {k.split("/r_1/", 1)[1] for k in keys}
        assert rel == {
            "run.json",
            "jobs/j_r_1/attempts/1/record.json",
            "jobs/j_r_1/attempts/1/attachments/console.log",
            MANIFEST,
        }, "no marker"
        manifest = json.loads(s3.objects[f"lab1/results/runs/r_1/{MANIFEST}"])
        assert set(manifest["files"]) == rel - {MANIFEST}
        assert s3.objects["lab1/store-id"].decode().strip() == home.ensure_store_id()
        assert (run_dir / MARKER).exists() and pending_runs(home.results) == []
        assert m.status()["last_success"] and m.status()["runs_pending"] == 0

        # nothing changed: nothing goes up again
        before = len(s3.puts())
        assert m.sweep(histories=False)
        assert len(s3.puts()) == before


def test_a_run_with_unredacted_attempts_goes_up_only_once_they_are_redacted(home):
    run_dir = make_run(home, "r_1", leftovers=True)
    make_run(home, "r_2")
    assert pending_runs(home.results) == ["r_2"]
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        assert m.sweep(histories=False)
        assert not run_keys(s3, "r_1"), "nothing of a run holding an unredacted attempt"
        assert not any(b"SUPERSECRET" in v for v in s3.objects.values())
        with pytest.raises(RunHeld):
            upload_run(client(s3), run_dir)
        assert not run_keys(s3, "r_1")
        # the daemon's start redacts it and removes the markers: then it goes up
        job = run_dir / "jobs" / "j_r_1"
        (job / "attempts" / "2" / "stdout.log").write_text("token=[REDACTED]\n")
        (job / ".secrets-2").unlink()
        assert pending_runs(home.results) == [], "still held: the pending record"
        (job / ".record-2" / "record.json").unlink()
        (job / ".record-2").rmdir()
        assert pending_runs(home.results) == ["r_1"]
        assert m.sweep(histories=False)
        assert "lab1/results/runs/r_1/jobs/j_r_1/attempts/2/stdout.log" in s3.objects
        assert not any(b"SUPERSECRET" in v for v in s3.objects.values())


@pytest.mark.plugin("mirror")
def test_the_daemon_starts_the_mirror_after_redacting_leftovers(home, monkeypatch):
    from jigworks.home import Config
    from jigworks.sched.daemon import Daemon
    from jigworks.secrets import leftovers

    order: list[str] = []
    real_recover = leftovers.recover
    monkeypatch.setattr(
        leftovers, "recover", lambda *a: (order.append("recover"), real_recover(*a))[1]
    )
    monkeypatch.setattr(S3Mirror, "start", lambda self: (order.append("mirror"), self)[1])
    monkeypatch.setattr(S3Mirror, "stop", lambda self, timeout=30.0: None)
    monkeypatch.setenv("K", "a")
    monkeypatch.setenv("S", "b")
    config = Config.model_validate(
        {
            "store": {
                "mirror": {
                    "url": "s3://bkt/lab1",
                    "endpoint": "http://127.0.0.1:9",
                    "access_key": "env:K",
                    "secret_key": "env:S",
                }
            }
        }
    )
    d = Daemon(home, config, None, poll=False)
    d.start()
    try:
        assert order == ["recover", "mirror"]
    finally:
        d.stop()


def test_an_override_uploads_run_json_again_only(home):
    run_dir = make_run(home, "r_1")
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        m.sweep()
        s3.log.clear()
        time.sleep(0.01)
        run = ResultsTree(home.results).read_run("r_1")
        run.override = {"by": "me", "reason": "flaky rig"}
        ResultsTree(home.results).write_run(run)
        assert pending_runs(home.results) == ["r_1"]
        m.sweep(histories=False)
        # the new manifest first as MANIFEST.next.json: a restore can check run.json by it
        assert [k.split("/r_1/", 1)[1] for k in s3.puts()] == [MANIFEST_NEXT, "run.json", MANIFEST]
        assert b"flaky rig" in s3.objects["lab1/results/runs/r_1/run.json"]
        assert json.loads((run_dir / MARKER).read_text())["complete"] is True


def test_a_failure_half_way_leaves_no_manifest_and_the_next_sweep_finishes(home):
    make_run(home, "r_1")
    with fake_s3() as s3:
        c = S3(f"s3://{s3.bucket}/lab1", access_key="a", secret_key="b", endpoint=s3.url, retries=0)
        m = S3Mirror(home, cfg(s3), c)
        s3.fail = lambda method, key: 500 if key.endswith("/run.json") else None
        assert not m.sweep(histories=False)
        assert f"lab1/results/runs/r_1/{MANIFEST}" not in s3.objects
        assert "run.json" in (m.status()["last_error"] or "")
        assert pending_runs(home.results) == ["r_1"]
        s3.fail = lambda method, key: None
        s3.log.clear()
        assert m.sweep(histories=False)
        assert f"lab1/results/runs/r_1/{MANIFEST}" in s3.objects
        # what went up the first time isn't sent again
        assert [k.split("/r_1/", 1)[1] for k in s3.puts()] == ["run.json", MANIFEST]


def test_histories_and_audit_files_go_up_when_they_change(home):
    tree = ResultsTree(home.results)
    tree.append_station_event(
        "lab/a", {"at": "t", "kind": "lease", "from": "ready", "to": "leased"}
    )
    home.audit.mkdir()
    (home.audit / "audit-2026-12.jsonl").write_text('{"id": "e1"}\n')
    (home.audit / "digest.key").write_bytes(b"k" * 32)
    for p in (home.tokens, home.secrets / "x", home.agents / "a.yaml", home.config_path):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("secret")
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        m.sweep(histories=True)
        assert set(s3.objects) == {
            "lab1/store-id",
            "lab1/results/stations/lab__a/history.jsonl",
            "lab1/audit/audit-2026-12.jsonl",
        }, "never the audit key, tokens, secrets, agents or config"
        s3.log.clear()
        m.sweep(histories=True)
        assert s3.puts() == []
        tree.append_station_event(
            "lab/a", {"at": "t2", "kind": "x", "from": "leased", "to": "ready"}
        )
        m.sweep(histories=True)
        assert s3.puts() == ["lab1/results/stations/lab__a/history.jsonl"]


def test_the_thread_starts_and_stops(home):
    make_run(home, "r_1")
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3)).start()
        deadline = time.monotonic() + 10
        while m.status()["last_success"] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert m.status()["running"]
        m.stop()
        assert not m.status()["running"] and m.status()["last_success"]


# ------------------------------------------------------------------ pull
def all_files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
        and p.name != MARKER
        and ".record-" not in str(p)
        and ".secrets-" not in p.name
    }


def test_mirror_then_pull_into_an_empty_home_gives_the_same_runs(home, tmp_path):
    for i in range(3):
        make_run(home, f"r_{i}")
    ResultsTree(home.results).append_station_event(
        "lab/a", {"at": "t", "kind": "quarantine", "from": "ready", "to": "quarantined"}
    )
    home.audit.mkdir()
    (home.audit / "audit-2026-12.jsonl").write_text('{"id": "e1"}\n')
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep(histories=True)
        other = Home.resolve(tmp_path / "restored").ensure()
        assert other.ensure_store_id() != home.ensure_store_id()
        report = pull(other, client(s3))
    assert report.runs == ["r_0", "r_1", "r_2"] and not report.skipped
    assert report.stations == 1 and report.audit_files == 1
    assert other.ensure_store_id() == home.ensure_store_id()
    assert all_files(other.runs) == all_files(home.runs)
    assert (other.stations / "lab__a" / "history.jsonl").read_bytes() == (
        home.stations / "lab__a" / "history.jsonl"
    ).read_bytes()
    assert pending_runs(other.results) == [], "pulled runs needn't go up again"
    a = Index.rebuild(tmp_path / "a.db", home.results).counts()
    b = Index.rebuild(tmp_path / "b.db", other.results).counts()
    assert a == b and a["run"] == 3
    st = SchedState(Index(tmp_path / "b.db")).station_states()
    assert st["lab/a"]["state"] == "quarantined"


def test_a_corrupt_object_skips_its_run(home, tmp_path):
    make_run(home, "r_1")
    make_run(home, "r_2")
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep()
        key = "lab1/results/runs/r_1/jobs/j_r_1/attempts/1/attachments/console.log"
        s3.objects[key] = b"tampered"
        s3.objects["lab1/results/runs/r_3/run.json"] = b"{}"  # an upload that never finished
        other = Home.resolve(tmp_path / "restored").ensure()
        report = pull(other, client(s3))
    assert report.runs == ["r_2"]
    whys = {s["run"]: s["why"] for s in report.skipped}
    assert "console.log" in whys["r_1"] and "manifest" in whys["r_3"]
    assert not (other.runs / "r_1").exists() and not (other.runs / "r_3").exists()
    assert [p.name for p in other.runs.iterdir()] == ["r_2"], "no scratch left behind"


def test_a_home_with_runs_is_refused_without_merge(home, tmp_path):
    make_run(home, "r_1")
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep()
        other = Home.resolve(tmp_path / "restored").ensure()
        make_run(other, "r_local")
        own_id = other.ensure_store_id()
        with pytest.raises(PullRefused, match="--merge"):
            pull(other, client(s3))
        report = pull(other, client(s3), merge=True)
        assert report.runs == ["r_1"]
        assert other.ensure_store_id() == own_id, "a merge keeps the home's store id"
        assert pull(other, client(s3), merge=True).kept == ["r_1"]


@pytest.mark.plugin("mirror")
def test_store_pull_cli(home, tmp_path, monkeypatch):
    from jigworks.cli import app

    make_run(home, "r_1")
    monkeypatch.setenv("K", "a")
    monkeypatch.setenv("S", "b")
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep()
        other = Home.resolve(tmp_path / "restored").ensure()
        other.config_path.write_text(
            f"store:\n  mirror:\n    url: s3://{s3.bucket}/lab1\n    endpoint: {s3.url}\n"
            "    access_key: env:K\n    secret_key: env:S\n"
        )
        r = CliRunner().invoke(app, ["store", "pull", "--home", str(other.root), "--json"])
        assert r.exit_code == 0, r.output
        assert json.loads(r.output)["data"]["runs"] == ["r_1"]
        r = CliRunner().invoke(app, ["store", "pull", "--home", str(other.root)])
        assert r.exit_code == 2 and "--merge" in r.output


def test_upload_run_counts(home):
    run_dir = make_run(home, "r_1")
    with fake_s3() as s3:
        assert upload_run(client(s3), run_dir) == {"uploaded": 3, "unchanged": 0, "skipped": 0}
        assert upload_run(client(s3), run_dir) == {"uploaded": 0, "unchanged": 3, "skipped": 0}
        os.utime(run_dir / "run.json")  # touched, same bytes: hashed, not sent
        assert upload_run(client(s3), run_dir) == {"uploaded": 0, "unchanged": 3, "skipped": 0}


# ------------------------------------------------------------------ M5 review
def test_a_run_the_bucket_refuses_doesnt_block_newer_ones(home):
    make_run(home, "r_1")
    make_run(home, "r_2")
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        s3.fail = lambda method, key: 400 if "/r_1/" in key else None
        assert not m.sweep(histories=False)
        assert f"lab1/results/runs/r_2/{MANIFEST}" in s3.objects, "r_2 went up past r_1"
        st = m.status()
        assert list(st["run_errors"]) == ["r_1"] and "400" in st["run_errors"]["r_1"]
        assert pending_runs(home.results) == ["r_1"]
        # a server error still stops the sweep (the bucket is likely down)
        make_run(home, "r_3")
        s3.fail = lambda method, key: 503
        m.client.retries = 0
        assert not m.sweep(histories=False)
        assert f"lab1/results/runs/r_3/{MANIFEST}" not in s3.objects
        s3.fail = lambda method, key: None
        assert m.sweep(histories=False)
        assert m.status()["run_errors"] == {} and pending_runs(home.results) == []


def test_a_file_name_that_isnt_utf8_is_encoded_as_its_bytes(home, tmp_path):
    from jigworks.service.store.s3 import uri_encode

    name = os.fsdecode(b"log-\xff.txt")
    assert uri_encode(name) == "log-%FF.txt"
    run_dir = make_run(home, "r_1")
    try:
        (run_dir / name).write_bytes(b"x")
    except OSError:
        pytest.skip("this file system takes UTF-8 names only")
    with fake_s3() as s3:
        assert S3Mirror(home, cfg(s3), client(s3)).sweep(histories=False)
        assert f"lab1/results/runs/r_1/{MANIFEST}" in s3.objects


def test_a_file_over_the_put_limit_is_listed_as_skipped(home, tmp_path, monkeypatch):
    from jigworks.service.store import mirror

    run_dir = make_run(home, "r_1")
    (run_dir / "big.bin").write_bytes(b"b" * 5000)
    monkeypatch.setattr(mirror, "MAX_PUT", 4096)
    with fake_s3() as s3:
        assert upload_run(client(s3), run_dir)["skipped"] == 1
        manifest = json.loads(s3.objects[f"lab1/results/runs/r_1/{MANIFEST}"])
        assert manifest["skipped"] == ["big.bin"] and "big.bin" not in manifest["files"]
        other = Home.resolve(tmp_path / "restored").ensure()
        report = pull(other, client(s3))
    assert report.runs == ["r_1"] and report.not_mirrored == {"r_1": ["big.bin"]}
    assert report.as_dict()["not_mirrored"] == {"r_1": ["big.bin"]}


def test_pull_refuses_a_home_with_histories_or_an_audit_log(home, tmp_path):
    make_run(home, "r_1")
    ResultsTree(home.results).append_station_event(
        "lab/a", {"at": "t", "kind": "quarantine", "from": "ready", "to": "quarantined"}
    )
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep(histories=True)
        other = Home.resolve(tmp_path / "restored").ensure()
        other.audit.mkdir()
        mine = '{"kind": "audit.started"}\n'
        (other.audit / "audit-2026-12.jsonl").write_text(mine)
        s3.objects["lab1/audit/audit-2026-12.jsonl"] = b'{"kind": "theirs"}\n'
        with pytest.raises(PullRefused, match=r"audit.*--merge"):
            pull(other, client(s3))
        (other.audit / "audit-2026-12.jsonl").unlink()
        local = other.stations / "lab__a" / "history.jsonl"
        local.parent.mkdir(parents=True)
        local.write_text("mine\n")
        with pytest.raises(PullRefused, match="stations"):
            pull(other, client(s3))
        (other.audit / "audit-2026-12.jsonl").write_text(mine)
        report = pull(other, client(s3), merge=True)
    assert report.runs == ["r_1"] and report.stations == 0 and report.audit_files == 0
    assert local.read_text() == "mine\n", "never overwritten"
    assert (other.audit / "audit-2026-12.jsonl").read_text() == mine


def _bucket_with(s3: FakeS3, files: Any, extra: dict[str, bytes] | None = None) -> None:
    import hashlib

    rj = b'{"run_id": "r_1"}'
    s3.objects["lab1/results/runs/r_1/run.json"] = rj
    if files is None:
        files = {"run.json": {"size": len(rj), "sha256": hashlib.sha256(rj).hexdigest()}}
    s3.objects[f"lab1/results/runs/r_1/{MANIFEST}"] = json.dumps({"files": files}).encode()
    s3.objects.update(extra or {})


@pytest.mark.parametrize(
    "case",
    ["no sha256", "file and dir", "not a dict", "files a list", "bad size", "skipped not a list"],
)
def test_a_malformed_manifest_skips_its_run_only(home, tmp_path, case):
    import hashlib

    make_run(home, "r_2")
    e = hashlib.sha256(b"").hexdigest()
    rj = b'{"run_id": "r_1"}'
    good = {"size": len(rj), "sha256": hashlib.sha256(rj).hexdigest()}
    files: Any = {
        "no sha256": {"run.json": {"size": len(rj)}},
        "file and dir": {
            "run.json": good,
            "a": {"size": 0, "sha256": e},
            "a/b": {"size": 0, "sha256": e},
        },
        "not a dict": {"run.json": good, "x": "nope"},
        "files a list": ["run.json"],
        "bad size": {"run.json": {"size": "17", "sha256": good["sha256"]}},
        "skipped not a list": None,
    }[case]
    with fake_s3() as s3:
        S3Mirror(home, cfg(s3), client(s3)).sweep()
        _bucket_with(
            s3,
            files,
            {"lab1/results/runs/r_1/a": b"", "lab1/results/runs/r_1/a/b": b""},
        )
        if case == "skipped not a list":
            m = json.loads(s3.objects[f"lab1/results/runs/r_1/{MANIFEST}"])
            m["skipped"] = "big.bin"
            s3.objects[f"lab1/results/runs/r_1/{MANIFEST}"] = json.dumps(m).encode()
        other = Home.resolve(tmp_path / "restored").ensure()
        report = pull(other, client(s3))
    assert report.runs == ["r_2"]
    assert [s["run"] for s in report.skipped] == ["r_1"], report.skipped
    assert not (other.runs / "r_1").exists()
    assert sorted(p.name for p in other.runs.iterdir()) == ["r_2"], "no scratch left behind"


def test_an_audit_name_with_a_trailing_newline_isnt_pulled(home, tmp_path):
    from jigworks.service.audit.chain import FILE_RE

    assert FILE_RE.match("audit-2026-12.jsonl\n") is None
    with fake_s3() as s3:
        _bucket_with(s3, None, {"lab1/audit/audit-2026-12.jsonl\n": b"x\n"})
        other = Home.resolve(tmp_path / "restored").ensure()
        report = pull(other, client(s3))
    assert report.audit_files == 0
    assert not other.audit.exists() or not any(other.audit.iterdir())


def test_an_override_cut_short_still_restores(home, tmp_path):
    make_run(home, "r_1")
    with fake_s3() as s3:
        m = S3Mirror(home, cfg(s3), client(s3))
        assert m.sweep(histories=False)
        time.sleep(0.01)
        run = ResultsTree(home.results).read_run("r_1")
        run.override = {"by": "me", "reason": "flaky rig"}
        ResultsTree(home.results).write_run(run)
        # run.json goes up, then the coordinator is lost before the new manifest
        s3.fail = lambda method, key: 403 if key.endswith(f"/r_1/{MANIFEST}") else None
        assert not m.sweep(histories=False)
        assert b"flaky rig" in s3.objects["lab1/results/runs/r_1/run.json"]
        s3.fail = lambda method, key: None
        other = Home.resolve(tmp_path / "restored").ensure()
        report = pull(other, client(s3))
        assert report.runs == ["r_1"], report.skipped
        assert b"flaky rig" in (other.runs / "r_1" / "run.json").read_bytes()
        # the restored home's mirror sends the manifest the bucket missed, nothing else
        assert pending_runs(other.results) == ["r_1"]
        s3.log.clear()
        o = S3Mirror(other, cfg(s3), client(s3))
        assert o.sweep(histories=False)
        assert [k for k in s3.puts() if "/runs/" in k] == [f"lab1/results/runs/r_1/{MANIFEST}"]


def test_the_mirror_never_overwrites_another_trees_store_id(home):
    make_run(home, "r_1")
    with fake_s3() as s3:
        s3.objects["lab1/store-id"] = b"01OTHERTREE0000000000000000\n"
        m = S3Mirror(home, cfg(s3), client(s3))
        assert not m.sweep(histories=True)
        assert s3.objects["lab1/store-id"] == b"01OTHERTREE0000000000000000\n"
        assert "belongs to another results tree" in (m.status()["last_error"] or "")
        assert not run_keys(s3, "r_1")
        s3.objects["lab1/store-id"] = (home.ensure_store_id() + "\n").encode()
        assert m.sweep(histories=True) and run_keys(s3, "r_1")


def test_store_status_reads_the_store_id_without_making_it(tmp_path):
    from jigworks.home import Config
    from jigworks.store import status

    h = Home.resolve(tmp_path / "h")
    idx = Index(tmp_path / "i.db")
    assert status(h, idx, Config())["results_store_id"] is None
    assert not h.store_id_file.exists()


def test_daemon_no_mirror_drops_the_mirror_and_keeps_the_rest():
    from jigworks.cli.daemon import without_mirror
    from jigworks.home import Config

    config = Config.model_validate(
        {
            "api": {"listen": "127.0.0.1:8470"},
            "store": {
                "pool_size": 3,
                "mirror": {"url": "s3://b/p", "access_key": "file:/k", "secret_key": "file:/s"},
            },
        }
    )
    got = without_mirror(config)
    assert got.store.mirror is None
    assert got.store.pool_size == 3
    assert got.api.listen == "127.0.0.1:8470"
    assert config.store.mirror is not None  # the original is untouched
