"""Fair share between projects (decision 0017, section 1): the decaying ledger, station
arbitration, lease reuse yielding, admission, the usage seed, and criterion 7's simulation."""

from __future__ import annotations

import random
import time
from types import SimpleNamespace

import pytest

from hillab.home import Config, LabConfig, RepoConfig, SchedulingConfig
from hillab.records.index import Index
from hillab.sched import holds, picking
from hillab.sched.state import SchedState
from hillab.sched.stations import StationBook
from hillab.service.fairshare import LOCAL, FairShare, rank

A, B = "https://example.com/acme/a.git", "https://example.com/acme/b.git"
H = 3600.0


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _config(*, fair: bool = True, share_a: float = 1.0, labs=None) -> Config:
    return Config(
        scheduling=SchedulingConfig(fair_share=fair, half_life="1h"),
        repos=[RepoConfig(url=A, name="a", share=share_a), RepoConfig(url=B, name="b")],
        labs=labs or [],
    )


def _book(tmp_path, cfg: Config, clock: Clock, sids=("L/s1",)) -> StationBook:
    book = StationBook(None, tmp_path / "locks")
    for sid in sids:
        book.add(sid)
    book.fair = FairShare(cfg, clock=clock)
    return book


def _charge(fair: FairShare, clock: Clock, sid: str, project: str, seconds: float) -> None:
    fair.start(sid, sid.split("/")[0], project)
    clock.t += seconds
    fair.stop(sid)


# ------------------------------------------------------------------ the ledger
def test_usage_decays_with_the_half_life():
    clock = Clock()
    fair = FairShare(_config(), clock=clock)
    _charge(fair, clock, "L/s1", "a", 600)
    assert fair.usage("L", "a") == pytest.approx(600)
    clock.t += H
    assert fair.usage("L", "a") == pytest.approx(300)
    assert fair.usage("M", "a") == 0 and fair.usage("L", "b") == 0
    # what a project holds now counts too
    fair.start("L/s2", "L", "a")
    clock.t += 100
    assert fair.usage("L", "a") == pytest.approx(300 * 2 ** (-100 / H) + 100)
    assert fair.total("a") == pytest.approx(fair.usage("L", "a"))
    fair.stop("L/s2")
    fair.stop("L/s2")  # nothing open: nothing charged twice
    assert fair.usage("L", "a") == pytest.approx(300 * 2 ** (-100 / H) + 100)


def test_a_weight_divides_the_share():
    clock = Clock()
    fair = FairShare(_config(share_a=2), clock=clock)
    fair.start("L/s1", "L", "a")
    fair.start("L/s2", "L", "b")
    clock.t += 600
    fair.stop("L/s1")
    fair.stop("L/s2")
    assert fair.share("L", "a") == pytest.approx(300)
    assert fair.share("L", "b") == pytest.approx(600)
    assert fair.weight(LOCAL) == 1 and fair.weight(None) == 1


def test_the_snapshot_says_weight_usage_and_runs():
    clock = Clock()
    fair = FairShare(_config(share_a=2), clock=clock)
    _charge(fair, clock, "L/s1", "a", 60)
    snap = fair.snapshot({"b": 1}, {"a": 2})
    assert snap["half_life_s"] == H
    assert snap["projects"] == {
        "a": {"weight": 2.0, "usage_s": 60.0, "labs": {"L": 60.0}, "running": 0, "queued": 2},
        "b": {"weight": 1.0, "usage_s": 0.0, "labs": {}, "running": 1, "queued": 0},
    }


def test_the_seed_decays_attempts_from_when_they_ended():
    clock = Clock()
    wall = time.time()
    fair = FairShare(_config(), clock=clock, wall=lambda: wall)
    from datetime import UTC, datetime

    from hillab.util.timefmt import iso

    def started(ago: float) -> str:
        return iso(datetime.fromtimestamp(wall - ago, UTC))

    fair.seed(
        [
            # ended exactly one half-life ago: 600 -> 300
            {"station_id": "L/s1", "started_at": started(H + 600), "duration_ms": 600_000,
             "project": "a"},
            {"station_id": "L/s1", "started_at": started(10), "duration_ms": 10_000,
             "project": None},
            {"station_id": None, "started_at": started(10), "duration_ms": 10_000,
             "project": "b"},
            {"station_id": "L/s1", "started_at": started(10), "duration_ms": None,
             "project": "b"},
        ]
    )  # fmt: skip
    assert fair.usage("L", "a") == pytest.approx(300, rel=1e-3)
    assert fair.usage("L", LOCAL) == pytest.approx(10, rel=1e-3)
    assert fair.usage("L", "b") == 0


# ------------------------------------------------------------------ station arbitration
def test_the_less_used_project_beats_an_older_waiter_in_its_class(tmp_path):
    clock = Clock()
    book = _book(tmp_path, _config(), clock)
    _charge(book.fair, clock, "L/s1", "a", 600)  # type: ignore[arg-type]
    book.want("ja", ["L/s1"], 20, since=1.0, project="a")
    book.want("jb", ["L/s1"], 20, since=2.0, project="b")
    assert not book.acquire("L/s1", "ja")
    assert book.held_back("ja") == "L/s1 goes to project b first (fair share)"
    assert book.held_back("ja") is None  # said once
    assert book.info["L/s1"].detail.endswith("(fair share)")
    assert book.acquire("L/s1", "jb")
    assert book.info["L/s1"].detail == ""
    clock.t += 30
    book.release("L/s1")
    assert book.fair.usage("L", "b") == pytest.approx(30)  # type: ignore[union-attr]


def test_without_fair_share_the_order_is_todays(tmp_path):
    """A regression guard: ``fair_share: false`` is priority, then oldest first."""
    clock = Clock()
    book = _book(tmp_path, _config(fair=False), clock)
    _charge(book.fair, clock, "L/s1", "a", 600)  # type: ignore[arg-type]
    book.want("ja", ["L/s1"], 20, since=1.0, project="a")
    book.want("jb", ["L/s1"], 20, since=2.0, project="b")
    assert not book.acquire("L/s1", "jb")
    assert book.held_back("jb") is None
    assert book.acquire("L/s1", "ja")
    # and with no ledger at all
    book2 = StationBook(None, tmp_path / "locks2")
    book2.add("L/s1")
    book2.want("ja", ["L/s1"], 20, since=1.0, project="a")
    book2.want("jb", ["L/s1"], 20, since=2.0, project="b")
    assert not book2.acquire("L/s1", "jb") and book2.acquire("L/s1", "ja")


def test_a_higher_class_goes_first_whatever_its_usage(tmp_path):
    clock = Clock()
    book = _book(tmp_path, _config(), clock)
    _charge(book.fair, clock, "L/s1", "a", 6000)  # type: ignore[arg-type]
    book.want("a-pr", ["L/s1"], 50, since=2.0, project="a")
    book.want("b-nightly", ["L/s1"], 20, since=1.0, project="b")
    assert not book.acquire("L/s1", "b-nightly")
    assert book.held_back("b-nightly") is None  # priority, not fair share
    assert book.acquire("L/s1", "a-pr")


def test_a_labs_own_project_goes_first_on_its_stations_only(tmp_path):
    clock = Clock()
    cfg = _config(labs=[LabConfig(id="L", own_projects=["a"])])
    book = _book(tmp_path, cfg, clock, sids=("L/s1", "M/s1"))
    fair = book.fair
    assert fair is not None
    _charge(fair, clock, "L/s1", "a", 600)
    _charge(fair, clock, "M/s1", "a", 600)
    for sid in ("L/s1", "M/s1"):
        book.want("ja", [sid], 20, since=2.0, project="a")
        book.want("jb", [sid], 20, since=1.0, project="b")
    # lab L: its own project, though it used more and is newer
    assert not book.acquire("L/s1", "jb")
    assert book.held_back("jb") == "L/s1 goes to project a first (lab L's own project)"
    assert book.acquire("L/s1", "ja")
    # lab M: the guest with less usage
    book.want("ja", ["M/s1"], 20, since=2.0, project="a")
    assert not book.acquire("M/s1", "ja")
    assert book.acquire("M/s1", "jb")
    # a higher class still beats a lab's own project
    book.release("L/s1")
    book.info["L/s1"].state = "ready"  # its lease over
    book.want("ja", ["L/s1"], 20, since=2.0, project="a")
    book.want("jb", ["L/s1"], 50, since=3.0, project="b")
    assert not book.acquire("L/s1", "ja") and book.acquire("L/s1", "jb")


def test_maintenance_and_interactive_owners_are_charged_to_nobody(tmp_path):
    clock = Clock()
    book = _book(tmp_path, _config(), clock)
    assert book.acquire("L/s1", "canary", lease=False)
    clock.t += 100
    book.release("L/s1")
    assert book.fair.snapshot({}, {})["projects"] == {}  # type: ignore[union-attr]


def test_a_hold_counts_for_the_project_until_release(tmp_path):
    clock = Clock()
    book = _book(tmp_path, _config(), clock)
    book.want("j1", ["L/s1"], 20, since=1.0, project="a")
    assert book.acquire("L/s1", "j1")
    clock.t += 10
    book.hold("L/s1", "hold:r1")
    clock.t += 5
    book.hand_over("L/s1", "j2")
    clock.t += 10
    book.release("L/s1")
    assert book.fair.usage("L", "a") == pytest.approx(25)  # type: ignore[union-attr]
    assert book._charged == {}


def test_lease_reuse_yields_when_another_project_is_waiting(tmp_path):
    clock = Clock()
    book = _book(tmp_path, _config(), clock)
    fair = book.fair
    assert fair is not None
    book.want("a1", ["L/s1"], 20, since=1.0, project="a")
    assert book.acquire("L/s1", "a1")
    clock.t += 60
    book.hold("L/s1", "hold:ra")
    # nobody else waiting: the run's next job may take it
    assert not book.contested("L/s1", 20, "a", since=2.0)
    book.want("b1", ["L/s1"], 20, since=3.0, project="b")
    assert book.contested("L/s1", 20, "a", since=2.0)
    # a waiter of the same project never contests; a lower class doesn't either
    assert not book.contested("L/s1", 50, "a", since=2.0)
    book.unwant("b1")
    book.want("a9", ["L/s1"], 20, since=0.5, project="a")
    assert not book.contested("L/s1", 20, "a", since=2.0)
    # without fair share lease reuse skips arbitration, as before
    off = _book(tmp_path / "off", _config(fair=False), clock)
    off.want("b1", ["L/s1"], 80, since=0.0, project="b")
    assert not off.contested("L/s1", 20, "a", since=2.0)


# ------------------------------------------------------------------ the engine's picks
NRF_A, NRF_B = "fake-bench/nrf-a", "fake-bench/nrf-b"
PAIR = [{"role": "central", "board": "nrf52840dk"}, {"role": "peripheral", "board": "nrf52840dk"}]


def _picker(book: StationBook, cfg: Config, inventory, monkeypatch) -> SimpleNamespace:
    """What ``picking.pick_station(s)`` uses of the engine (no lab rules, no holds)."""
    monkeypatch.setattr(picking, "allowed", lambda eng, p, cands: cands)
    monkeypatch.setattr(holds, "take", lambda eng, p, js, cands: None)
    monkeypatch.setattr(picking, "unrecoverable", lambda eng, js, cands: False)
    return SimpleNamespace(
        inventory=inventory,
        stations=book,
        config=cfg,
        listener=lambda *a: None,
        recoverable_states=(),
        _finish=lambda *a, **k: None,
    )


def _waiting(job_id: str, repo: str, priority: str, requires, since: float = 1.0):
    p = SimpleNamespace(
        request=SimpleNamespace(priority=priority, repo=repo, station=None),
        plan=SimpleNamespace(test_by_id=lambda test_id: None),
    )
    js = SimpleNamespace(
        job=SimpleNamespace(
            key=f"test:{job_id}",
            requires=requires,
            target=None,
            timeout_s=60,
            kind="test",
            provider="lab",
            test_id=job_id,
        ),
        job_id=job_id,
        queued_at=since,
        excluded_stations=set(),
        waiting_since=None,
        attempts=[],
    )
    return p, js


@pytest.mark.parametrize("fair", [True, False])
def test_a_multi_station_job_is_arbitrated_on_every_station(tmp_path, fake_lab, fair, monkeypatch):
    """The review's probe: a two-node nightly J would take nrf-a, then (no longer a waiter)
    nrf-b, past a PR job Y waiting on nrf-b. All or nothing: it takes neither."""

    cfg = _config(fair=fair)
    book = StationBook(fake_lab, tmp_path / "locks")
    book.fair = FairShare(cfg, clock=Clock())
    eng = _picker(book, cfg, fake_lab, monkeypatch)
    book.want("Y", [NRF_B], 50, since=2.0, project="b")
    p, js = _waiting("J", A, "nightly", PAIR)
    assert picking.pick_stations(eng, p, js, ["central", "peripheral"]) is None  # type: ignore[arg-type]
    assert book.info[NRF_A].owner is None and book.info[NRF_B].owner is None
    assert book.state(NRF_A) == "ready" and book.fair.snapshot({}, {})["projects"] == {}
    assert book.acquire(NRF_B, "Y")
    # once nothing outranks it: both, leased together
    book.release(NRF_B)
    book.info[NRF_B].state = "ready"  # Y's lease over
    got = picking.pick_stations(eng, p, js, ["central", "peripheral"])  # type: ignore[arg-type]
    assert got is not None and {c.station.qualified_id for c in got.values()} == {NRF_A, NRF_B}
    assert {book.info[s].owner for s in (NRF_A, NRF_B)} == {"J"}
    assert book.state(NRF_A) == book.state(NRF_B) == "leased"


def test_acquire_all_takes_none_when_one_is_busy(tmp_path):
    book = _book(tmp_path, _config(), Clock(), sids=("L/s1", "L/s2"))
    assert book.acquire("L/s2", "other", lease=False)
    book.want("J", ["L/s1", "L/s2"], 20, since=1.0, project="a")
    assert not book.acquire_all(["L/s1", "L/s2"], "J")
    assert book.info["L/s1"].owner is None and book.info["L/s1"].lock is None
    assert book.acquire("L/s1", "x", lease=False)  # its OS lock went back too


def test_a_job_waits_only_on_the_stations_it_would_take(tmp_path, fake_lab, monkeypatch):
    """A job that failed on nrf-a waits for nrf-b while nrf-b can free up: no waiter on
    nrf-a, so another run's hold there isn't ended for a job that won't take it."""

    cfg = _config()
    book = StationBook(fake_lab, tmp_path / "locks")
    book.fair = FairShare(cfg, clock=Clock())
    eng = _picker(book, cfg, fake_lab, monkeypatch)
    book.want("a1", [NRF_A], 20, since=0.5, project="a")
    assert book.acquire(NRF_A, "a1")
    book.hold(NRF_A, "hold:ra")  # run a's next job may follow on it
    assert book.acquire(NRF_B, "other")  # nrf-b busy, but it will free up
    p, js = _waiting("jb", B, "nightly", {"board": "nrf52840dk"})
    assert picking.pick_station(eng, p, js) is None  # type: ignore[arg-type]
    assert book.contested(NRF_A, 20, "a", since=2.0)  # nrf-a is one it would take
    js.excluded_stations.add(NRF_A)  # it failed there
    assert picking.pick_station(eng, p, js) is None  # type: ignore[arg-type]
    assert not book.contested(NRF_A, 20, "a", since=2.0)
    assert "jb" in book._waiters[NRF_B]


def test_a_pre_lease_canary_is_charged_to_nobody(project, home, fake_lab, monkeypatch):
    from hillab.plan.compile import Filters
    from hillab.sched.engine import Engine, RunRequest

    cfg = _config()
    engine = Engine(home, cfg, inventory=fake_lab)
    skew = [0.0]
    engine.stations.fair = FairShare(cfg, clock=lambda: time.monotonic() + skew[0])
    assert engine.health is not None
    real = engine.health.pre_lease_canary
    ran: list[str] = []

    def slow_canary(sid: str):
        ran.append(sid)
        skew[0] += 1000  # a canary that took 1000 s
        return real(sid)

    monkeypatch.setattr(engine.health, "pre_lease_canary", slow_canary)
    p = engine.prepare(
        RunRequest(plan_root=project, repo=A, filters=Filters(kinds=["hardware"], tests=["smoke"]))
    )
    engine.execute(p)
    assert ran, "the station was idle: a canary before the lease"
    used = engine.stations.fair.usage("fake-bench", "a")
    assert 0 < used < 500, used  # the job's seconds, not the canary's


# ------------------------------------------------------------------ admission
def _daemon(cfg: Config, fair: FairShare, running=()) -> SimpleNamespace:
    return SimpleNamespace(
        config=cfg, stations=SimpleNamespace(fair=fair), running={r: None for r in running}
    )


def test_admission_counts_running_runs_then_usage(index_location):
    cfg = _config()
    fair = FairShare(cfg, clock=Clock())
    idx = Index(index_location)
    d = _daemon(cfg, fair)
    for r in ("a1", "a2"):
        SchedState(idx).enqueue(r, 20, {"repo": A}, project="a")
        got = SchedState(idx).claim_next(rank=rank(d))
        assert got is not None and got[0] == r
        d.running[r] = None
    for r in ("a3", "a4", "a5"):
        SchedState(idx).enqueue(r, 20, {"repo": A}, project="a")
    # a row queued before schema 3 has no project: from its request's repo
    SchedState(idx).enqueue("b1", 20, {"repo": B}, project=None)
    claimed = SchedState(idx).claim_next(rank=rank(d))
    assert claimed is not None and claimed[0] == "b1"
    assert fair.runs["b1"] == "b"
    d.running["b1"] = None
    # a higher class first, whatever its project's count
    SchedState(idx).enqueue("a6", 80, {"repo": A}, project="a")
    assert SchedState(idx).claim_next(rank=rank(d))[0] == "a6"  # type: ignore[index]
    # without a rank: today's order (oldest first)
    assert SchedState(idx).claim_next()[0] == "a3"  # type: ignore[index]


def test_admission_breaks_ties_by_usage_then_age(index_location):
    cfg = _config()
    clock = Clock()
    fair = FairShare(cfg, clock=clock)
    _charge(fair, clock, "L/s1", "a", 600)
    idx = Index(index_location)
    SchedState(idx).enqueue("a1", 20, {"repo": A}, project="a")
    SchedState(idx).enqueue("b1", 20, {"repo": B}, project="b")
    SchedState(idx).enqueue("l1", 20, {"plan_root": "/x"}, project=None)
    d = _daemon(cfg, fair)
    assert SchedState(idx).claim_next(rank=rank(d))[0] == "b1"  # type: ignore[index]
    assert fair.runs["l1"] == LOCAL
    d.running["b1"] = None
    assert SchedState(idx).claim_next(rank=rank(d))[0] == "l1"  # type: ignore[index]
    # fair share off: no rank
    assert rank(_daemon(_config(fair=False), FairShare(_config(fair=False)))) is None
    assert rank(SimpleNamespace(stations=SimpleNamespace(fair=None), running={})) is None


def test_a_run_claimed_in_between_is_not_claimed_twice(index_location):
    """Another daemon on the same index claims the run picked here before this claim lands:
    the claim misses, and the pick is made again."""
    idx, other = Index(index_location), Index(index_location)
    SchedState(idx).enqueue("a1", 20, {"repo": A}, project="a")
    SchedState(idx).enqueue("a2", 20, {"repo": A}, project="a")
    stolen: list[str] = []

    def racing(row):
        if not stolen:
            got = SchedState(other).claim_next()
            assert got is not None
            stolen.append(got[0])
        return (0,)

    got = SchedState(idx).claim_next(rank=racing)
    assert stolen == ["a1"]
    assert got is not None and got[0] == "a2"
    assert SchedState(idx).claim_next(rank=racing) is None
    assert {q["run_id"]: q["state"] for q in SchedState(idx).queue()} == {
        "a1": "running",
        "a2": "running",
    }


def test_station_usage_round_trips_through_rebuild(project, home, fake_lab):
    from hillab.sched.engine import Engine, RunRequest

    idx = Index(home.index_location)
    engine = Engine(home, inventory=fake_lab, index=idx)
    engine.execute(engine.prepare(RunRequest(plan_root=project, repo=A)))
    live = SchedState(idx).station_usage("2000-01-01T00:00:00.000Z")
    assert live and all(r["station_id"] and r["repo"] == A for r in live)
    assert all(r["duration_ms"] is not None for r in live)
    assert SchedState(idx).station_usage("2999-01-01T00:00:00.000Z") == []
    rebuilt = Index.rebuild(home.root / "rebuilt.db", home.results)
    assert SchedState(rebuilt).station_usage("2000-01-01T00:00:00.000Z") == live


# ------------------------------------------------------------------ criterion 7
def _simulate(tmp_path, cfg: Config, seconds: int = 200, n: int = 20) -> dict[str, float]:
    """Two stations, projects a and b with ``n`` (20) queued 10-second jobs each (a's registered
    first). Each fake second, every waiter tries each free station in a seeded random order.
    Station-seconds per project after ``seconds``."""
    clock = Clock()
    book = _book(tmp_path, cfg, clock, sids=("L/s1", "L/s2"))
    rng = random.Random(7)
    sids = ["L/s1", "L/s2"]
    jobs = [(f"{p}{k}", p, float(i)) for i, (p, k) in enumerate(
        [("a", i) for i in range(n)] + [("b", i) for i in range(n)]
    )]  # fmt: skip
    for job, p, since in jobs:
        book.want(job, sids, 20, since=since, project=p)
    waiting = {job: p for job, p, _ in jobs}
    busy: dict[str, tuple[str, str, float]] = {}  # sid -> job, project, ends
    held: dict[str, float] = {"a": 0.0, "b": 0.0}
    for _ in range(seconds):
        for sid, (_job, _p, ends) in list(busy.items()):
            if clock.t >= ends:
                book.release(sid)
                del busy[sid]
        progress = True
        while progress:  # until no one takes a station (engines loop when one frees)
            progress = False
            order = list(waiting)
            rng.shuffle(order)
            for job in order:
                free = [s for s in sids if s not in busy]
                rng.shuffle(free)
                for sid in free:
                    if book.acquire(sid, job, lease=False):
                        busy[sid] = (job, waiting.pop(job), clock.t + 10)
                        progress = True
                        break
        for _job, p, _ends in busy.values():
            held[p] += 1
        clock.t += 1
    return held


def test_criterion_7_two_projects_share_the_stations_evenly(tmp_path):
    held = _simulate(tmp_path, _config())
    assert held["a"] + held["b"] == 400
    assert abs(held["a"] - held["b"]) <= 10, held


def test_criterion_7_a_weight_of_2_gets_twice_the_time(tmp_path):
    held = _simulate(tmp_path, _config(share_a=2), n=40)  # a's 20 would run out by 150 s
    # 2:1 within one job (10 station-seconds)
    assert held["a"] + held["b"] == 400
    assert abs(held["a"] - 400 * 2 / 3) <= 10, held


def test_criterion_7_without_fair_share_b_waits_for_all_of_a(tmp_path):
    """Today's behaviour, documented: oldest first, so b gets nothing until a's queue is
    empty (20 jobs of 10 s on 2 stations: 100 s)."""
    held = _simulate(tmp_path, _config(fair=False), seconds=100)
    assert held == {"a": 200, "b": 0}
    held = _simulate(tmp_path / "again", _config(fair=False), seconds=200)
    assert held == {"a": 200, "b": 200}
