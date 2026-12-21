"""Chart geometry for the static report, computed at build time: plain data the templates draw
as inline SVG. No chart library, nothing fetched.

Each function returns coordinates in its own ``viewBox`` (the SVG scales to its card) plus a
``tip`` per mark, which the page shows on hover and keyboard focus. The numbers are always
also in a table on the page: a chart never holds a value nothing else shows.

Status marks are tape (DESIGN.md: one colour, one meaning, with glyph and word in the
legend); everything that isn't a status (durations, counts of retries, diagnosis codes) is
drawn in ink. Corners are square.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

# Stacking order, bottom up: the urgent statuses sit on the baseline, where runs compare
# best. Legends list them in the same order (DESIGN.md: failed, broken, then the rest).
STATUSES = ("failed", "broken", "passed", "skipped")
GAP = 2  # the surface gap between touching marks


def _r(v: float) -> float:
    return round(v, 1)


def nice_step(hi: float, ticks: int = 4) -> float:
    """A round step (1, 2 or 5 times a power of ten) that covers ``hi`` in at most ``ticks``
    steps."""
    if hi <= 0:
        return 1.0
    raw = hi / ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag  # pragma: no cover - the loop always returns


def axis(hi: float, ticks: int = 4, *, whole: bool = False) -> tuple[float, list[float]]:
    """The axis top and its tick values from 0, for data up to ``hi``. ``whole``: counts, so
    the step is at least 1."""
    step = nice_step(hi, ticks)
    if whole:
        step = max(1.0, math.ceil(step))
    n = max(1, math.ceil(hi / step)) if hi > 0 else 1
    top = step * n
    return top, [step * k for k in range(n + 1)]


def _count(v: float) -> str:
    return f"{v:,.0f}"


def segmented(
    counts: Mapping[str, int], *, order: Sequence[str] = STATUSES, w: int = 600, h: int = 28
) -> dict[str, Any]:
    """One whole split into its parts: a run's jobs by status, widths proportional, a 2-unit
    gap between parts. A part at zero draws nothing."""
    parts = [(s, counts.get(s, 0)) for s in order if counts.get(s, 0) > 0]
    total = sum(n for _, n in parts)
    gaps = GAP * max(0, len(parts) - 1)
    x = 0.0
    out = []
    for s, n in parts:
        width = (w - gaps) * n / total
        out.append(
            {
                "status": s,
                "n": n,
                "x": _r(x),
                "w": _r(width),
                "share": f"{n / total:.0%}",
                "tip": f"{n} {s} ({n / total:.0%})",
            }
        )
        x += width + GAP
    return {
        "w": w,
        "h": h,
        "total": total,
        "parts": out,
        "label": ", ".join(f"{n} {s}" for s, n in parts) or "no jobs",
    }


def stacked_columns(
    columns: Sequence[Mapping[str, Any]],
    *,
    order: Sequence[str] = STATUSES,
    w: int = 560,
    h: int = 220,
) -> dict[str, Any]:
    """Counts per run, stacked by status: a column per entry of ``columns`` (oldest first),
    each ``{"counts": {status: n}, "label": x-axis text, "tip": str, "href": str | None}``.

    Columns are at most 24 units wide and leave the rest of their slot as air; each segment
    above another gives up 2 units to the gap."""
    left, right, top, bottom = 40, 8, 12, 28
    plot_w, plot_h = w - left - right, h - top - bottom
    totals = [sum(c["counts"].get(s, 0) for s in order) for c in columns]
    hi, ticks = axis(max(totals, default=0), whole=True)
    slot = plot_w / max(1, len(columns))
    bar = min(24.0, max(2.0, slot * 0.7))

    def y_of(v: float) -> float:
        return top + plot_h * (1 - v / hi)

    out = []
    for i, c in enumerate(columns):
        x = left + slot * i + (slot - bar) / 2
        base = 0
        segs = []
        for s in order:
            n = c["counts"].get(s, 0)
            if n <= 0:
                continue
            y0, y1 = y_of(base), y_of(base + n)
            height = y0 - y1 - (GAP if base else 0)
            if height > 0:
                segs.append({"status": s, "n": n, "y": _r(y1), "h": _r(height)})
            base += n
        out.append(
            {
                "x": _r(x),
                "w": _r(bar),
                "segments": segs,
                "hit_x": _r(left + slot * i),
                "hit_w": _r(slot),
                "tip": c.get("tip", ""),
                "href": c.get("href"),
                "total": totals[i],
            }
        )
    # x labels: the first and the last, and the middle when there's room
    labels = []
    n = len(columns)
    for i in sorted({0, n - 1} | ({n // 2} if n > 4 else set())) if n else []:
        x, anchor = left + slot * i + slot / 2, "middle"
        if n > 1 and i == 0:  # the end labels line up with their columns' outer edges
            x, anchor = left + (slot - bar) / 2, "start"
        elif n > 1 and i == n - 1:
            x, anchor = left + slot * i + (slot + bar) / 2, "end"
        text = columns[i].get("label", "")
        if labels and labels[-1]["label"] == text:
            if i == n - 1:  # the same day twice: keep it under the newest column
                labels[-1] = {"x": _r(x), "label": text, "anchor": anchor}
            continue
        labels.append({"x": _r(x), "label": text, "anchor": anchor})
    return {
        "w": w,
        "h": h,
        "left": left,
        "right": right,
        "top": top,
        "bottom": bottom,
        "base_y": _r(y_of(0)),
        "grid": [{"y": _r(y_of(t)), "label": _count(t)} for t in ticks],
        "columns": out,
        "xlabels": labels,
    }


def histogram(
    values: Sequence[float],
    fmt: Callable[[float], str],
    *,
    w: int = 560,
    h: int = 200,
    max_bins: int = 12,
) -> dict[str, Any]:
    """How many values fall in each of a few equal, round-edged bins from 0: a job-duration
    distribution. Bars touch their neighbours but for the 2-unit gap."""
    left, right, top, bottom = 40, 8, 12, 28
    plot_w, plot_h = w - left - right, h - top - bottom
    vals = [v for v in values if v is not None and v >= 0]
    if not vals:
        return {"w": w, "h": h, "bars": [], "grid": [], "xlabels": [], "bins": []}
    n_bins = max(5, min(max_bins, 2 * math.ceil(math.sqrt(len(vals)))))
    width = nice_step(max(vals) or 1.0, n_bins)
    n_bins = max(1, math.floor(max(vals) / width) + 1)
    counts = [0] * n_bins
    for v in vals:
        counts[min(n_bins - 1, int(v // width))] += 1
    hi, ticks = axis(max(counts), whole=True)
    slot = plot_w / n_bins

    def y_of(v: float) -> float:
        return top + plot_h * (1 - v / hi)

    bars, bins = [], []
    for i, n in enumerate(counts):
        lo, up = width * i, width * (i + 1)
        tip = f"{n} job{'s' * (n != 1)} from {fmt(lo)} to {fmt(up)}"
        bins.append({"from": fmt(lo), "to": fmt(up), "n": n})
        bars.append(
            {
                "x": _r(left + slot * i + GAP / 2),
                "w": _r(max(1.0, slot - GAP)),
                "y": _r(y_of(n)),
                "h": _r(y_of(0) - y_of(n)),
                "hit_x": _r(left + slot * i),
                "hit_w": _r(slot),
                "n": n,
                "tip": tip,
            }
        )
    step = max(1, math.ceil(n_bins / 4))
    xlabels = [
        {"x": _r(left + slot * i), "label": fmt(width * i)} for i in range(0, n_bins + 1, step)
    ]
    return {
        "w": w,
        "h": h,
        "left": left,
        "right": right,
        "top": top,
        "bottom": bottom,
        "base_y": _r(y_of(0)),
        "grid": [{"y": _r(y_of(t)), "label": _count(t)} for t in ticks],
        "bars": bars,
        "xlabels": xlabels,
        "bins": bins,
    }


def mini_columns(
    values: Sequence[float],
    hi: float,
    tips: Sequence[str] | None = None,
    *,
    w: int = 160,
    h: int = 32,
) -> dict[str, Any]:
    """A small multiple: one ink column per value on a shared scale ``hi`` (so the rows of a
    set compare), with a hairline baseline. A zero draws no column."""
    slot = w / max(1, len(values))
    bar = max(1.0, min(8.0, slot - GAP))
    hi = hi or 1
    bars = []
    for i, v in enumerate(values):
        height = (h - 1) * v / hi
        bars.append(
            {
                "x": _r(slot * i + (slot - bar) / 2),
                "w": _r(bar),
                "y": _r(h - 1 - height),
                "h": _r(height),
                "n": v,
                "tip": tips[i] if tips else _count(v),
            }
        )
    return {"w": w, "h": h, "bars": bars, "base_y": h - 0.5}


def hbar(
    counts: Mapping[str, int], hi: float, *, order: Sequence[str] = STATUSES, w: int = 240
) -> dict[str, Any]:
    """One row's horizontal bar, stacked by status, on a scale shared with its table
    (``hi``): failing and broken jobs for one label value."""
    h = 14
    x = 0.0
    parts = []
    for s in order:
        n = counts.get(s, 0)
        if n <= 0:
            continue
        width = w * n / (hi or 1) - (GAP if x else 0)
        parts.append({"status": s, "n": n, "x": _r(x + (GAP if x else 0)), "w": _r(width)})
        x += w * n / (hi or 1)
    return {"w": w, "h": h, "parts": parts}
