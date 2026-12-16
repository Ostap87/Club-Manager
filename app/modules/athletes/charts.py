"""Server-rendered SVG chart geometry (no JS charting library needed)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.core.numbers import fmt_number


@dataclass(frozen=True)
class ChartPoint:
    x: float
    y: float
    label: str
    value: str


@dataclass(frozen=True)
class LineChart:
    width: int
    height: int
    line: str
    area: str
    points: list[ChartPoint]
    ticks: list[tuple[float, str]]  # (y, label)
    first: str
    last: str


def line_chart(
    series: Sequence[tuple[date, Decimal]], *, width: int = 640, height: int = 180, pad: int = 28
) -> LineChart | None:
    if not series:
        return None
    values = [float(v) for _, v in series]
    lo, hi = min(values), max(values)
    if hi - lo < 2:
        lo, hi = lo - 1, hi + 1
    span = hi - lo
    lo, hi = lo - span * 0.1, hi + span * 0.1
    days = [d.toordinal() for d, _ in series]
    d0, d1 = min(days), max(days)
    inner_w, inner_h = width - pad * 2, height - pad * 2

    def px(d: int) -> float:
        return pad + (inner_w * (d - d0) / (d1 - d0) if d1 > d0 else inner_w / 2)

    def py(v: float) -> float:
        return pad + inner_h * (1 - (v - lo) / (hi - lo))

    pts = [
        ChartPoint(
            round(px(dd), 1),
            round(py(v), 1),
            d.strftime("%d.%m.%Y"),
            fmt_number(v),
        )
        for (d, _), dd, v in zip(series, days, values, strict=True)
    ]
    line = " ".join(f"{'M' if i == 0 else 'L'}{p.x},{p.y}" for i, p in enumerate(pts))
    base = height - pad
    area = f"{line} L{pts[-1].x},{base} L{pts[0].x},{base} Z"
    ticks = [(round(py(v), 1), f"{v:.0f}") for v in (lo + (hi - lo) * k / 3 for k in range(4))]
    return LineChart(width, height, line, area, pts, ticks, pts[0].label, pts[-1].label)
