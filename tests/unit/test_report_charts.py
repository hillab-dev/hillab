"""The report's chart geometry (report/charts.py): scales, gaps and bins, as numbers."""

from __future__ import annotations

import itertools

import pytest

from hillab.report import charts as c


@pytest.mark.parametrize(
    ("hi", "top", "ticks"),
    [
        (0, 1, [0, 1]),
        (3, 3, [0, 1, 2, 3]),
        (7, 8, [0, 2, 4, 6, 8]),
        (48, 60, [0, 20, 40, 60]),
        (950, 1000, [0, 500, 1000]),
    ],
)
def test_the_axis_ends_on_a_round_number_past_the_data(hi, top, ticks):
    got_top, got = c.axis(hi, whole=True)
    assert got_top >= hi and got[0] == 0 and got[-1] == got_top
    assert (got_top, got) == (top, ticks)
    steps = {b - a for a, b in itertools.pairwise(got)}
    assert len(steps) == 1  # evenly spaced, by 1, 2 or 5 times a power of ten
    assert f"{steps.pop():g}".rstrip("0") in ("1", "2", "5")


def test_a_segmented_bar_splits_the_width_and_leaves_zeros_out():
    bar = c.segmented({"passed": 6, "failed": 2, "broken": 0, "skipped": 2}, w=600)
    assert [p["status"] for p in bar["parts"]] == ["failed", "passed", "skipped"]  # urgency first
    assert bar["total"] == 10 and bar["label"] == "2 failed, 6 passed, 2 skipped"
    widths = [p["w"] for p in bar["parts"]]
    assert sum(widths) == pytest.approx(600 - 2 * c.GAP, abs=0.2)
    assert widths[1] == pytest.approx(3 * widths[0], abs=0.2)
    first, second = bar["parts"][:2]
    assert second["x"] == pytest.approx(first["x"] + first["w"] + c.GAP, abs=0.2)
    assert c.segmented({})["parts"] == [] and c.segmented({})["label"] == "no jobs"


def test_stacked_columns_put_the_urgent_statuses_on_the_baseline():
    cols = [
        {"counts": {"passed": 8, "failed": 2}, "label": "a", "tip": "one", "href": "runs/a.html"},
        {"counts": {"passed": 10}, "label": "b", "tip": "two", "href": "runs/b.html"},
        {"counts": {}, "label": "c", "tip": "three", "href": "runs/c.html"},
    ]
    g = c.stacked_columns(cols, w=560, h=220)
    base = g["base_y"]
    one, two, three = g["columns"]
    failed, passed = one["segments"]
    assert failed["status"] == "failed" and failed["y"] + failed["h"] == pytest.approx(base)
    assert passed["y"] + passed["h"] == pytest.approx(failed["y"] - c.GAP, abs=0.2)  # the gap
    # the same total reaches the same height
    assert passed["y"] == pytest.approx(two["segments"][0]["y"], abs=0.2)
    assert three["segments"] == [] and three["total"] == 0
    assert all(col["w"] <= 24 for col in g["columns"])
    assert [x["anchor"] for x in g["xlabels"]] == ["start", "end"]
    assert g["grid"][0]["label"] == "0" and float(g["grid"][-1]["label"]) >= 10


def test_a_histogram_counts_every_value_once_in_round_bins():
    values = [0, 900, 1500, 9_000, 9_999, 10_000, 31_000]
    h = c.histogram(values, lambda v: f"{v:g}")
    assert sum(b["n"] for b in h["bins"]) == len(values)
    edges = [float(b["from"]) for b in h["bins"]]
    step = edges[1] - edges[0]
    assert edges[0] == 0 and all(b - a == step for a, b in itertools.pairwise(edges))
    assert float(h["bins"][-1]["to"]) > max(values)
    assert all(bar["h"] >= 0 and bar["w"] > 0 for bar in h["bars"])
    assert c.histogram([], str)["bars"] == []


def test_small_multiples_share_one_scale():
    a = c.mini_columns([0, 2, 4], 4, w=90, h=33)
    b = c.mini_columns([4, 0, 0], 4, w=90, h=33)
    assert a["bars"][0]["h"] == 0
    assert a["bars"][2]["h"] == pytest.approx(b["bars"][0]["h"]) == pytest.approx(32)
    assert a["bars"][1]["h"] == pytest.approx(16)


def test_a_horizontal_bar_scales_to_its_table():
    full = c.hbar({"failed": 3, "broken": 1}, 4, w=200)
    half = c.hbar({"failed": 2}, 4, w=200)
    assert [p["status"] for p in full["parts"]] == ["failed", "broken"]
    assert full["parts"][0]["w"] == pytest.approx(150) and half["parts"][0]["w"] == pytest.approx(
        100
    )
    assert full["parts"][1]["x"] == pytest.approx(150 + c.GAP)


def test_column_labels_name_a_day_once():
    cols = [{"counts": {"passed": 1}, "label": d} for d in ["Dec 01"] * 3 + ["Dec 02"] * 6]
    assert [x["label"] for x in c.stacked_columns(cols)["xlabels"]] == ["Dec 01", "Dec 02"]


def test_a_line_of_durations_keeps_its_axis_at_or_above_zero():
    from hillab.report.generate import line_chart

    rows = [{"run_id": str(i), "ms": v} for i, v in enumerate([0, 250_000, 260_000, 270_000])]
    chart = line_chart("Run time", "run time", rows, "ms", str)
    assert min(float(g["label"]) for g in chart["grid"]) == 0


def test_the_flaky_trend_has_its_weeks_and_each_point_a_tip():
    from hillab.report.generate import flaky_trend

    rows = [
        {
            "status": "passed",
            "started_at": f"2026-12-{d:02d}T10:00:00Z",
            "flaky": f,
            "retried_pass": f,
        }
        for d, f in ((14, True), (14, False), (7, False), (8, False))
    ]
    c = flaky_trend(rows)
    assert c is not None and c["title"] == "Flaky rate by week"
    assert [(w["week"], w["runs"], w["flaky"], w["rate"]) for w in c["weeks"]] == [
        ("2026-W50", 2, 0, "0%"),
        ("2026-W51", 2, 1, "50%"),
    ]
    assert c["points"][-1]["tip"] == "50% · week 2026-W51: 2 runs, 1 flaky, 1 passed on retry"
    # the marks tile the x axis between the plot's edges
    p = c["points"]
    assert p[0]["hit_x"] == c["left"] and p[-1]["hit_x"] + p[-1]["hit_w"] == c["w"] - c["right"]
