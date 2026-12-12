"""Bar chart geometry for the profile section.

``app/modules/athletes/charts.py`` only offers a line chart and the athletes module is
off limits for this change, so the bar geometry lives here, in the same server-rendered
SVG style (no JS charting library).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.modules.attendance.service import MonthBar


@dataclass(frozen=True)
class Bar:
    x: float
    y: float
    width: float
    height: float
    label: str
    value: int
    total: int


@dataclass(frozen=True)
class BarChart:
    width: int
    height: int
    baseline: float
    bars: list[Bar]


def bar_chart(
    months: Sequence[MonthBar], *, width: int = 360, height: int = 140, pad: int = 22
) -> BarChart | None:
    if not months:
        return None
    top = max(max(m.present for m in months), 1)
    inner_w, inner_h = width - pad * 2, height - pad * 2
    slot = inner_w / len(months)
    bar_w = min(48.0, slot * 0.6)
    bars = []
    for i, m in enumerate(months):
        h = inner_h * m.present / top
        x = pad + slot * i + (slot - bar_w) / 2
        bars.append(
            Bar(
                round(x, 1),
                round(pad + inner_h - h, 1),
                round(bar_w, 1),
                round(h, 1),
                m.label,
                m.present,
                m.total,
            )
        )
    return BarChart(width, height, float(pad + inner_h), bars)
