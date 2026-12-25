"""Which worker a job goes to (issue #146): the least busy that can take it, a retry to another."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from hillab.build import yocto
from hillab.plan.models import Build
from hillab.remote.workerclient import WorkerClient
from hillab.sched import attempt_secrets, builds, job_attempts
from hillab.sched.engine import Engine
from hillab.sched.load import BUILD, STEP, TEST, WorkerLoad

ALL = ["command", "zephyr", "yocto"]


def workers(*names: str, **kw: Any) -> list[WorkerClient]:
    return [WorkerClient(n, "", "", ALL, [], ["tests", "sims"], **kw) for n in names]


def engine(ws: list[Any]) -> Engine:
    e = Engine.__new__(Engine)
    e.connected_workers = lambda: ws
    e.load = WorkerLoad()
    return e


@pytest.fixture(autouse=True)
def no_secrets(monkeypatch):
    monkeypatch.setattr(attempt_secrets, "takes", lambda eng, p, js, w: True)


def prepared(tmp_path, *, system: str = "zephyr", built_on: str | None = "a") -> Any:
    build = Build(id="app", system=system, targets=["t"], command="make")  # type: ignore[arg-type]
    job = SimpleNamespace(kind="build", build_id="app", target="t")
    return SimpleNamespace(
        request=SimpleNamespace(trust="trusted", repo="https://x/fw.git"),
        loaded=SimpleNamespace(root=tmp_path),
        plan=SimpleNamespace(build_by_id=lambda i: build),
        jobs={"build:app": SimpleNamespace(job=job, agent=built_on)},
        build=build,
    )


def a_test(runner: str = "pytest", failed: tuple[str, ...] = ()) -> Any:
    return SimpleNamespace(
        job=SimpleNamespace(depends_on=["build:app"], runner=runner), failed_workers=set(failed)
    )


BOARD: Any = [SimpleNamespace(lab="l", agent=None)]


def names(e: Engine, p: Any, n: int, *, js: Any = None, leased: Any = BOARD) -> str:
    js = js or a_test()
    return "".join(job_attempts.worker_for(e, p, js, leased, True).name for _ in range(n))


def test_a_small_run_stays_where_it_was_built_and_a_busy_one_goes_on(tmp_path):
    e = engine(workers("a", "b", "c"))
    p = prepared(tmp_path, built_on="b")
    assert names(e, p, 3 * STEP) == "b" * STEP + "a" * STEP + "c" * STEP
    assert names(e, p, 1) == "b"  # all equal again


def test_a_job_that_ends_makes_room(tmp_path):
    e = engine(workers("a", "b"))
    p = prepared(tmp_path)
    assert names(e, p, STEP + 1) == "a" * STEP + "b"
    e.load.done("a", TEST)
    assert names(e, p, 1) == "a"
    for name, n in e.load.jobs().items():
        for _ in range(n):
            e.load.done(name, TEST)
    assert e.load.jobs() == {}


@pytest.mark.parametrize(
    ("runner", "leased", "system"),
    [
        ("pytest", [], "zephyr"),  # a simulation: BabbleSim, the workspace
        ("twister", BOARD, "zephyr"),  # Zephyr's own tools
        ("pytest", BOARD, "yocto"),  # a whole disk image
    ],
)
def test_what_needs_its_builds_worker_stays_there(tmp_path, runner, leased, system):
    e = engine(workers("a", "b"))
    p = prepared(tmp_path, system=system, built_on="b")
    assert names(e, p, 3 * STEP, js=a_test(runner), leased=leased) == "b" * 3 * STEP


def test_a_simulation_built_here_goes_to_the_least_busy(tmp_path):
    e = engine(workers("a", "b"))
    p = prepared(tmp_path, built_on=None)
    assert names(e, p, 2 * STEP, leased=[]) == "a" * STEP + "b" * STEP


def test_a_retry_goes_to_another_worker(tmp_path):
    """One that breaks its jobs at once is always the least busy: it must not get them back."""
    p = prepared(tmp_path)
    assert names(engine(workers("a", "b")), p, 1, js=a_test(failed=("a",))) == "b"
    assert names(engine(workers("a")), p, 1, js=a_test(failed=("a",))) == "a"  # there's no other
    e = engine(workers("a", "b"))
    assert builds.worker_for_build(e, p, p.build, "t", {"a"}).name == "b"


def test_builds_go_where_none_runs(tmp_path):
    e = engine(workers("a", "b"))
    p = prepared(tmp_path)

    def build() -> str:
        return builds.worker_for_build(e, p, p.build, "t").name

    assert build() == "a"
    e.load.done("a", BUILD)
    assert build() == "a"  # idle again: the same one, its caches are warm
    assert build() == "b"
    assert names(e, p, 1) == "a"  # equally busy: where it was built
    e.load.done("b", BUILD)
    assert names(e, p, 1) == "b"  # a worker that builds is busy


def test_a_yocto_build_waits_for_the_worker_that_has_its_work_dir(tmp_path):
    e = engine(workers("a", "b"))
    p = prepared(tmp_path, system="yocto")
    p.build.command = None
    wd = yocto.work_dir(tmp_path, tmp_path, "app", "t", builds.source_name(e, p)).name
    e.connected_workers()[1].holds = [wd]
    assert [builds.worker_for_build(e, p, p.build, "t").name for _ in range(3)] == ["b"] * 3


def test_asking_whether_a_build_could_run_counts_nothing(tmp_path):
    e = engine(workers("a"))
    p = prepared(tmp_path)
    assert [w.name for w in builds.builders(e, p, p.build, "t")] == ["a"]
    assert e.load.jobs() == {}


def test_only_workers_that_may_take_a_job_are_counted(tmp_path):
    ws = workers("a", untrusted_only=True) + workers("b")
    assert names(engine(ws), prepared(tmp_path), 2 * STEP) == "b" * 2 * STEP


def test_jobs_that_start_together_see_each_other(tmp_path):
    e = engine(workers("a", "b", "c", "d"))
    p = prepared(tmp_path)
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda _: names(e, p, 1), range(16)))
    assert e.load.jobs() == dict.fromkeys("abcd", 4)
