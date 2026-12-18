"""A scroll region pulled to the card edges with a negative margin must drop
`.table-scroll`'s `max-w-full`: otherwise the region keeps the content width, moves
left by the margin and clips the last column (the weigh-in button on the tournament
page)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLASS_ATTR = re.compile(r'class="([^"]*)"')


def test_bleeding_scroll_regions_are_not_capped_at_the_content_width() -> None:
    offenders = []
    for path in sorted((ROOT / "app").rglob("*.html")):
        for value in CLASS_ATTR.findall(path.read_text(encoding="utf-8")):
            classes = value.split()
            bleeds = any(re.fullmatch(r"-m[xr]-\S+", name) for name in classes)
            if "table-scroll" in classes and bleeds and "max-w-none" not in classes:
                offenders.append(f"{path.relative_to(ROOT)}: {value}")
    assert not offenders, "\n".join(offenders)
