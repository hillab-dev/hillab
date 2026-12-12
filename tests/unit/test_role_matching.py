"""Matching a multi-node topology's roles to lab stations (one station per role)."""

from __future__ import annotations

from dataclasses import dataclass

from jigworks.sched.matcher import assign_in_one_lab, assignable, role_selectors


@dataclass(frozen=True)
class _St:
    qualified_id: str

    @property
    def lab(self) -> str:  # "lab/id"; a bare id is in lab ""
        return self.qualified_id.rpartition("/")[0]


@dataclass(frozen=True)
class _C:
    station: _St


def _by_role(**roles: list[str]):
    return {r: [_C(_St(s)) for s in sids] for r, sids in roles.items()}


def test_a_map_applies_to_every_role_a_list_names_roles():
    sel = role_selectors({"board": "nrf52840dk"}, ["central", "peripheral"])
    assert sel["central"] is sel["peripheral"]
    sel = role_selectors([{"role": "central", "board": "nrf52840dk"}], ["central", "peripheral"])
    assert sel["central"].describe() != "(any)"
    assert sel["peripheral"].describe() == "(any)" and sel["peripheral"].role == "peripheral"


def test_assignable_needs_a_distinct_station_per_role():
    assert assignable(_by_role(a=["s1", "s2"], b=["s1"]))  # a must take s2
    assert not assignable(_by_role(a=["s1"], b=["s1"]))
    assert not assignable(_by_role(a=["s1", "s2"], b=["s1", "s2"], c=["s2"]))
    assert not assignable(_by_role(a=[], b=["s1"]))
    # greedy would give s1 to a and fail b; matching finds a=s2, b=s1, c=s3
    assert assignable(_by_role(a=["s1", "s2"], b=["s1"], c=["s2", "s3"]))


def test_a_multi_node_job_takes_its_stations_from_one_lab():
    # decision 0014: a's best is in lab x, but b only has a station in y: both from y
    by_role = _by_role(a=["x/s1", "y/s2"], b=["y/s3"])
    got = assign_in_one_lab(by_role)
    assert got is not None
    assert {r: c.station.qualified_id for r, c in got.items()} == {"a": "y/s2", "b": "y/s3"}
    # one station per role in each lab, but not both in one: none
    assert not assignable(_by_role(a=["x/s1"], b=["y/s2"]))
    # both labs could: the one with the better candidates
    got = assign_in_one_lab(_by_role(a=["y/s1", "x/s2"], b=["y/s3", "x/s4"]))
    assert got is not None and {c.station.lab for c in got.values()} == {"y"}
