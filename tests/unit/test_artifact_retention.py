"""Old build artifacts are removed by age and size, and what is needed stays (decision 0044)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hillab.build import retention
from hillab.build.artifacts import ArtifactBlobs, ArtifactGone
from hillab.cli import app
from hillab.home import ArtifactsConfig, Home
from hillab.records.models import JobSummary, RunRecord
from hillab.records.writer import ResultsTree
from hillab.remote.artifacts import Store
from hillab.util.fs import file_lock

MB = 1_000_000
OFF = ArtifactsConfig(keep_days=0, max_gb=0)


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path / "home").ensure()


@pytest.fixture
def build(home, tmp_path):
    """Store a build of these files (name -> content), last used ``days`` ago."""
    store = ArtifactBlobs(home.artifacts)

    def make(files: dict[str, bytes], days: float) -> str:
        src = tmp_path / "src"
        src.mkdir(exist_ok=True)
        paths = {}
        for name, data in files.items():
            paths[name] = src / name
            paths[name].write_bytes(data)
        artifact, manifest = store.put_build(paths)
        for d in [artifact, *manifest.values()]:
            age(store.path(d), days)
        return artifact

    return make


def age(path: Path, days: float) -> None:
    t = time.time() - days * 86400
    path.chmod(0o644)  # Windows sets no times on a read-only file
    os.utime(path, (t, t))
    path.chmod(0o444)


def here(home: Home, artifact: str) -> bool:
    return ArtifactBlobs(home.artifacts).path(artifact).exists()


def write_run(home, artifact, run_id="run_1", event="push", outcome="passed"):
    job = JobSummary(job_id="job_1", key="build:app", kind="build", target="b", artifact=artifact)
    ResultsTree(home.results).write_run(
        RunRecord(run_id=run_id, project="p", event=event, outcome=outcome, jobs=[job])
    )


def test_by_age_and_a_shared_file_stays_with_the_build_that_stays(home, build):
    old = build({"app.elf": b"old", "boot.bin": b"shared"}, 40)
    new = build({"app.elf": b"new", "boot.bin": b"shared"}, 10)
    p = retention.clean(home, ArtifactsConfig(keep_days=30, max_gb=0))
    assert [r.path.name for r in p.removals] == [old.removeprefix("sha256:")]
    assert not here(home, old)
    store = ArtifactBlobs(home.artifacts)
    assert store.file(new, "boot.bin").read_bytes() == b"shared"
    assert store.file(new, "app.elf").read_bytes() == b"new"
    # only the build that stayed: its manifest and two files
    assert len(list((home.artifacts / "sha256").glob("??/[!.]*"))) == 3
    with pytest.raises(ArtifactGone, match="hil repro"):
        store.manifest(old)


def test_by_size_the_least_recently_used_go_first(home, build):
    a, b, c = (build({"x": bytes([i]) * MB}, days) for i, days in ((1, 5), (2, 9), (3, 2)))
    p = retention.clean(home, ArtifactsConfig(keep_days=30, max_gb=0.0021))
    assert (here(home, a), here(home, b), here(home, c)) == (True, False, True)
    assert "over" in p.removals[0].why
    assert p.over == 0
    assert MB <= p.freed < 1.01 * MB


def test_both_limits_off_removes_nothing(home, build):
    a = build({"x": b"1"}, 4000)
    assert retention.clean(home, OFF).removals == []
    assert here(home, a)


def test_what_was_used_in_the_last_day_stays_even_over_the_size(home, build):
    a = build({"x": b"1" * MB}, 0.5)
    p = retention.clean(home, ArtifactsConfig(keep_days=0.1, max_gb=0.0001))
    assert here(home, a)
    assert p.over > 0


@pytest.mark.parametrize(
    "run",
    [{"outcome": "queued"}, {"outcome": "running"}, {"event": "tag"}],
    ids=["queued", "running", "release"],
)
def test_an_unfinished_run_and_a_release_keep_theirs(home, build, run):
    mine, other = build({"x": b"1"}, 90), build({"x": b"2"}, 90)
    write_run(home, mine, **run)
    retention.clean(home, ArtifactsConfig())
    assert here(home, mine)
    assert ArtifactBlobs(home.artifacts).file(mine, "x").read_bytes() == b"1"
    assert not here(home, other)


def test_a_new_use_makes_it_new_again(home, build, tmp_path):
    a = build({"x": b"1"}, 90)
    b = build({"x": b"2"}, 90)
    c = build({"x": b"3"}, 90)
    ArtifactBlobs(home.artifacts).materialize(a, tmp_path / "out")
    src = tmp_path / "again"
    src.write_bytes(b"2")  # the same build once more
    assert ArtifactBlobs(home.artifacts).put_build({"x": src})[0] == b
    retention.clean(home, ArtifactsConfig())
    assert (here(home, a), here(home, b), here(home, c)) == (True, True, False)


def test_used_between_the_plan_and_the_removal_stays(home, build, tmp_path):
    a = build({"x": b"1"}, 90)
    plan = retention.plan(home, ArtifactsConfig())
    assert len(plan.removals) == 1
    ArtifactBlobs(home.artifacts).materialize(a, tmp_path / "out")
    retention.remove(plan)
    assert ArtifactBlobs(home.artifacts).file(a, "x").read_bytes() == b"1"


def test_a_shared_file_a_new_build_took_since_the_plan_stays(home, build, tmp_path):
    build({"boot": b"shared", "x": b"1"}, 90)
    plan = retention.plan(home, ArtifactsConfig())
    for name, data in (("boot", b"shared"), ("y", b"2")):
        (tmp_path / name).write_bytes(data)
    store = ArtifactBlobs(home.artifacts)
    new, _ = store.put_build({"boot": tmp_path / "boot", "y": tmp_path / "y"})
    retention.remove(plan)
    assert store.file(new, "boot").read_bytes() == b"shared"


def test_builds_stored_while_cleaning_are_whole(home, build, tmp_path):
    """Builds of the same old files are stored again and again while a clean-up of everything
    removes them again and again: each is whole when it's done."""
    store = ArtifactBlobs(home.artifacts)
    src = tmp_path / "f"
    src.write_bytes(b"same")
    stop = threading.Event()

    def cleaner():
        while not stop.is_set():
            retention.remove(retention.plan(home, ArtifactsConfig()))

    t = threading.Thread(target=cleaner)
    t.start()
    try:
        for _ in range(200):
            artifact, manifest = store.put_build({"f": src})
            assert store.path(manifest["f"]).read_bytes() == b"same"
            for d in (artifact, manifest["f"]):
                p = store.path(d)
                old = time.time() - 90 * 86400
                os.utime(p, (old, old))
    finally:
        stop.set()
        t.join()


def test_what_the_coordinator_sent_goes_too_and_counts_once(home, tmp_path):
    """On a worker: an image sent to it and the store's are one file with two names."""
    sent = Store(home.root / "agent" / "artifacts")
    store = ArtifactBlobs(home.artifacts)
    src = tmp_path / "img"
    src.write_bytes(b"i" * MB)
    digest = store.put_file(src).removeprefix("sha256:")
    store.path(digest).unlink()
    sent.path(digest).parent.mkdir(parents=True)
    sent.path(digest).write_bytes(b"i" * MB)
    store.put_file(sent.path(digest), link=True)
    assert os.path.samefile(store.path(digest), sent.path(digest))
    assert retention.plan(home, OFF).total == MB

    age(store.path(digest), 90)
    assert sent.offset(digest) is None  # the coordinator asks for it: it's about to be used
    assert retention.clean(home, ArtifactsConfig()).removals == []

    age(store.path(digest), 90)
    p = retention.clean(home, ArtifactsConfig())
    assert p.freed == MB
    assert not sent.path(digest).exists()
    assert not store.path(digest).exists()


def test_an_upload_under_way_is_left(home):
    part = home.root / "agent" / "artifacts" / "ab" / ("ab" * 32 + ".part")
    part.parent.mkdir(parents=True)
    part.write_bytes(b"x")
    os.utime(part, (1, 1))
    retention.clean(home, ArtifactsConfig())
    assert part.exists()


def test_leftovers_of_a_killed_write_go_after_a_day(home):
    d = home.artifacts / "sha256" / "ab"
    d.mkdir(parents=True)
    old, new = d / ".x.tmp", d / ".y.tmp"
    old.write_bytes(b"")
    new.write_bytes(b"")
    os.utime(old, (1, 1))
    retention.clean(home, ArtifactsConfig())
    assert not old.exists()
    assert new.exists()


def test_daily_and_one_at_a_time(home, build):
    cfg = ArtifactsConfig()
    assert retention.clean(home, cfg, daily=True) is not None
    a = build({"x": b"1"}, 90)
    assert retention.clean(home, cfg, daily=True) is None
    with file_lock(home.artifacts / ".clean.lock"):
        assert retention.clean(home, cfg) is None
    assert here(home, a)
    retention.clean(home, cfg)
    assert not here(home, a)


def test_cli_keep_status_and_prune(home, build):
    run = CliRunner().invoke
    at = ["--home", str(home.root)]
    mine, other = build({"x": b"1"}, 90), build({"x": b"2"}, 90)
    write_run(home, mine)
    assert run(app, ["artifacts", "keep", "run_nope", *at]).exit_code == 2
    assert run(app, ["artifacts", "keep", "run_1", *at]).exit_code == 0

    res = run(app, ["artifacts", "prune", "--dry-run", "--json", *at])
    assert [r["digest"] for r in json.loads(res.stdout)["data"]["removed"]] == [
        other.removeprefix("sha256:")
    ]
    assert here(home, other)
    status = json.loads(run(app, ["artifacts", "status", "--json", *at]).stdout)["data"]
    assert (status["builds"], [k["run_id"] for k in status["kept"]]) == (2, ["run_1"])

    assert "freed" in run(app, ["artifacts", "prune", *at]).output
    assert (here(home, mine), here(home, other)) == (True, False)

    assert run(app, ["artifacts", "keep", "run_1", "--undo", *at]).exit_code == 0
    run(app, ["artifacts", "prune", *at])
    assert not here(home, mine)
    res = run(app, ["artifacts", "keep", "run_1", *at])
    assert res.exit_code == 1
    assert "removed already" in res.output
    assert retention.kept(home) == {}


def test_the_loop_survives_an_error_and_stops(home, monkeypatch):
    stop = threading.Event()

    def boom(*a, **k):
        stop.set()
        raise OSError("disk")

    monkeypatch.setattr(retention, "clean", boom)
    retention.loop(home, ArtifactsConfig(), stop)


@pytest.mark.skipif(os.name == "nt", reason="workers don't run on Windows")
@pytest.mark.parametrize("built_here", [True, False], ids=["built here", "built elsewhere"])
def test_a_worker_stores_an_image_once(home, build, built_here):
    """The coordinator sends a test's images even to the worker that built them (found in the
    lab: 25 of 27 files sent were second copies)."""
    from hillab.service.workers.jobs import AgentJobs

    store = ArtifactBlobs(home.artifacts)
    sent = Store(home.root / "agent" / "artifacts")
    artifact = build({"app.elf": b"e" * MB, "app.bin": b"b" * MB}, 0)
    digests = [
        d.removeprefix("sha256:") for d in [artifact, *store.manifest(artifact)["files"].values()]
    ]
    for d in digests:
        sent.path(d).parent.mkdir(parents=True, exist_ok=True)
        sent.path(d).write_bytes(store.path(d).read_bytes())
        if not built_here:
            store.path(d).unlink()
    jobs = AgentJobs(home, [], sent.path)
    for _ in range(2):  # the next test of the same build finds them
        jobs._import_artifact(store, artifact)
        for d in digests:
            assert os.path.samefile(store.path(d), sent.path(d))
    assert store.file(artifact, "app.elf").read_bytes() == b"e" * MB
    assert retention.plan(home, OFF).total < 2.01 * MB
    assert not list(home.root.rglob(".share.*"))
