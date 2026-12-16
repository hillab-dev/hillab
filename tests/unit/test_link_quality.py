"""Decision 0022, section 4: link quality from the coordinator's pings on an agent's tunnel."""

from __future__ import annotations

import time

from jigworks.records.models import TestRecord
from jigworks.remote.link import LinkStats, jitter_note
from jigworks.station.inventory import AgentRef, Inventory
from tests.conftest import FIXTURES
from tests.helpers.agent import loopback_agent


def test_rtt_jitter_and_loss_from_echoes():
    s = LinkStats()
    assert s.to_json(0) == {"measured": False}
    t = 0.0
    for rtt in (0.010, 0.030, 0.010, 0.030):  # 20 ms swings
        seq = s.sent(t)
        s.echoed(seq, t + rtt)
        t += 2
    s.sent(t)  # never echoed
    t += 6
    got = s.to_json(t)
    assert got["measured"] and got["rtt_ms"] == 30.0 and got["rtt_max_ms"] == 30.0
    assert 0 < got["jitter_ms"] < 20  # an EWMA with gain 1/16: climbing toward 20
    assert got["loss"] == 0.2  # one of five, past the 5 s limit
    since = s.since(2.0, t)
    assert since is not None and since["pings"] == 4 and since["rtt_max_ms"] == 30.0
    assert s.since(t, t) is None


def test_jitter_note_only_past_the_playout_buffer():
    assert jitter_note({"jitter_max_ms": 100.0}, 0.25) is None
    note = jitter_note({"jitter_max_ms": 400.0}, 0.25)
    assert note is not None and "400 ms" in note and "250 ms" in note
    assert jitter_note(None, 0.25) is None


def test_an_attempt_gets_its_agents_link_and_a_jitter_note(fake_lab):
    from types import SimpleNamespace

    from jigworks.sched.job_attempts import stamp_link

    s = LinkStats()
    now = time.monotonic()
    for i in range(12):  # a dreadful link: 900 ms swings, every second
        seq = s.sent(now - 13 + i)
        s.echoed(seq, now - 13 + i + (0.9 if i % 2 else 0.01))
    station = Inventory.load(FIXTURES / "fake_lab").get("nrf-a")
    leased = [station.with_agent(AgentRef(name="bench1", url="http://x", key="k"))]
    rec = TestRecord(
        test_id="p/t", job_id="j", run_id="r", status="passed", started_at="t", duration_ms=20000
    )
    eng = SimpleNamespace(links=lambda name: s if name == "bench1" else None)
    assert stamp_link(eng, rec, leased)  # type: ignore[arg-type]
    assert rec.environment["link"]["bench1"]["pings"] == 12
    assert [d.code for d in rec.diagnoses] == ["link_jitter"] and rec.diagnoses[0].kind == "info"
    assert rec.status == "passed"  # a note: the verdict stands

    plain = TestRecord(
        test_id="p/t", job_id="j", run_id="r", status="passed", started_at="t", duration_ms=1
    )
    assert not stamp_link(SimpleNamespace(links=lambda n: None), plain, leased)  # type: ignore[arg-type]
    assert "link" not in plain.environment


def test_the_tunnel_measures_its_link(fake_lab, tmp_path):
    local = Inventory.load(FIXTURES / "fake_lab")
    with loopback_agent(local, tmp_path, tunnel=True) as lb:
        assert lb.hub is not None
        deadline = time.monotonic() + 10
        while not (q := lb.hub.link("bench1").to_json())["measured"]:
            assert time.monotonic() < deadline, "no echo in 10 s"
            time.sleep(0.1)
        assert q["rtt_ms"] < 500 and q["loss"] == 0.0
        assert lb.hub.link("nobody") is None
