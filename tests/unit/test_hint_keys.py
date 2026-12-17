"""Every "i" hint a template asks for has its text, and the text is short."""

from __future__ import annotations

import re
from pathlib import Path

from app.core.i18n import load_catalog

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIRS = [
    ROOT / "app" / "core" / "templates",
    *(ROOT / "app" / "modules").glob("*/templates"),
]
LOCALE_DIRS = [p.parent for p in (ROOT / "app").glob("*/*/locale/uk.json")]
HINT_CALL = re.compile(r"""\bhint\(\s*["']([a-z0-9_.]+)["']""")
MAX_LENGTH = 200


def test_every_hint_key_exists_and_is_short() -> None:
    catalog = load_catalog("uk", LOCALE_DIRS)
    used: dict[str, str] = {}
    for folder in TEMPLATE_DIRS:
        for path in folder.rglob("*.html"):
            for key in HINT_CALL.findall(path.read_text(encoding="utf-8")):
                used[key] = path.relative_to(ROOT).as_posix()
    # The home page, its blocks and the search dialog call it at least.
    assert {
        "dashboard.hints.actions",
        "dashboard.hints.facts",
        "athletes.hints.attention",
        "attendance.hints.absent",
        "search.hints.scope",
    } <= set(used)
    for key, where in used.items():
        text = catalog.get(key)
        assert isinstance(text, str) and text, f"{key} ({where}) has no text"
        assert len(text) <= MAX_LENGTH, f"{key}: {len(text)} characters"
