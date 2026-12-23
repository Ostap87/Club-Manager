"""The tiles of the home page and the "i" hints (stage 2, task D; see
docs/development/design/shell-and-home.md, sections 2.7 and 2.8)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import hints
from app.core.context import Actor
from app.core.models import Role, UserPref
from app.core.modules.registry import HomeAction
from app.core.web.templating import templates
from app.modules.dashboard.router import home_tiles
from tests.api.conftest_b import set_level
from tests.conftest import Seed, page_csrf

ROOT = Path(__file__).resolve().parents[2]
# Rows of the grid per number of tiles (section 2.7): below 768 px and from 768 px.
ROWS = {
    1: ([1], [1]),
    2: ([2], [2]),
    3: ([2, 1], [3]),
    4: ([2, 2], [4]),
    5: ([2, 2, 1], [3, 2]),
    6: ([2, 2, 2], [3, 3]),
    7: ([2, 2, 2, 1], [4, 3]),
    8: ([2, 2, 2, 2], [4, 4]),
}


def _(key: str, **kw: Any) -> str:
    """Stands in for the translator: the key and its values, to see what was asked."""
    return key + "".join(f"|{k}={v}" for k, v in sorted(kw.items()))


def _actions(n: int, **kw: Any) -> list[HomeAction]:
    return [HomeAction("nav.dashboard", f"/x{i}", "check", **kw) for i in range(n)]


def _grid(actions: list[Any]) -> str:
    tpl = templates().env.from_string(
        '{% from "core/partials/_tiles.html" import tile_grid with context %}'
        "{{ tile_grid(actions) }}"
    )
    return tpl.render(actions=actions, _=_)


def _columns(css: str, count: int) -> tuple[int, int]:
    """Columns of the grid with ``count`` tiles, below and from 768 px, read from the CSS."""
    narrow, wide = 0, 0
    rules = re.findall(
        r"(\.tile-grid(?:\[[^\]]+\])*(?:,\s*\.tile-grid\[[^\]]+\])*)\s*\{([^}]*)\}", css
    )
    for selector, body in rules:
        counts = re.findall(r'data-count="(\d)"', selector)
        if counts and str(count) not in counts:
            continue
        if not counts and "[" in selector:
            continue
        for found in re.findall(r"(?<![:\w-])grid-cols-(\d)", body):
            narrow = int(found)
        for found in re.findall(r"md:grid-cols-(\d)", body):
            wide = int(found)
    return narrow, wide


def _rows(count: int, columns: int) -> list[int]:
    return [min(columns, count - start) for start in range(0, count, columns)]


def test_the_grid_has_the_rows_of_the_table() -> None:
    css = (ROOT / "static" / "src" / "home.css").read_text(encoding="utf-8")
    assert "grid-auto-rows: 1fr" in css  # one height for every tile
    for count, (narrow, wide) in ROWS.items():
        html = _grid(_actions(count))
        assert f'data-count="{count}"' in html and html.count("<li") == count
        cols_narrow, cols_wide = _columns(css, count)
        assert _rows(count, cols_narrow) == narrow, count
        assert _rows(count, cols_wide) == wide, count
    # A ninth tile is not drawn.
    html = _grid(_actions(9))
    assert 'data-count="8"' in html and html.count("<li") == 8
    assert _grid([]) == ""


def test_tiles_once_per_target_with_their_number() -> None:
    actions = [
        HomeAction("nav.dashboard", "/a", "check", order=10, count=lambda db, ctx: 120),
        HomeAction("nav.dashboard", "/a", "wallet", order=20),  # the same target again
        HomeAction("nav.dashboard", "/b", "check", order=30, caption_key="nav.dashboard"),
        HomeAction("nav.dashboard", "/c", "check", count=lambda db, ctx: -3),
        *_actions(10),
    ]
    tiles = home_tiles(None, None, actions)  # type: ignore[arg-type]
    assert [t.href for t in tiles][:3] == ["/a", "/b", "/c"] and len(tiles) == 8
    assert [t.count for t in tiles[:3]] == [120, 0, 0]
    html = _grid(tiles)
    first = html[: html.index("</li>")]
    assert "99+" in first and 'aria-label="dashboard.tile.count|n=120|title=nav.dashboard"' in first
    assert "tile-icon-first" in first and html.count("tile-icon-first") == 1
    assert html.count("tile-caption") == 1 and html.count("tile-count") == 1


def _pref(db: Session, user_id: str) -> list[UserPref]:
    return list(db.scalars(select(UserPref).where(UserPref.user_id == user_id)))


def test_hints_on_and_off_for_one_user_only(
    db: Session, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    for resource in ("attendance", "athlete.core"):
        assert set_level(admin_client, seed, resource, "write") == 204
    admin = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    assert hints.enabled(db, admin) is True  # on for a new user, nothing stored
    assert not [p for p in _pref(db, seed.admin.id) if p.key == hints.PREF]
    html = admin_client.get("/").text
    assert 'data-hint="dashboard.hints.actions"' in html
    assert 'aria-controls="hint-dashboard-hints-actions"' in html

    hints.set_enabled(db, admin, False)
    db.commit()
    assert hints.enabled(db, admin) is False
    assert [p.value for p in _pref(db, seed.admin.id) if p.key == hints.PREF] == [False]
    r = admin_client.get("/")
    assert r.context["hints_on"] is False and "data-hint" not in r.text
    assert "data-hint" not in admin_client.get("/athletes").text
    # Another user of the same club keeps them.
    assert "data-hint" in coach_client.get("/?home=1").text

    hints.set_enabled(db, admin, True)
    db.commit()
    assert not [p for p in _pref(db, seed.admin.id) if p.key == hints.PREF]
    assert "data-hint" in admin_client.get("/").text


def test_the_settings_switch_takes_the_hints_away_and_back(
    admin_client: TestClient,
) -> None:
    assert "hint-btn" in admin_client.get("/").text
    token = page_csrf(admin_client, "/account/settings")  # the form's own token
    header = admin_client.headers.pop("X-CSRF-Token")
    try:
        for value, shown in (("0", False), (["0", "1"], True)):
            body = {"hints": value, "csrf_token": token}
            r = admin_client.post("/account/settings", data=body)
            assert r.status_code == 204, r.text
            html = admin_client.get("/").text
            assert ("hint-btn" in html) is shown and ("data-hint" in html) is shown
    finally:
        admin_client.headers["X-CSRF-Token"] = header


def test_the_hint_macro() -> None:
    tpl = templates().env.from_string(
        '{% from "core/partials/_hint.html" import hint with context %}'
        '[{{ hint("dashboard.hints.actions", about="Швидкі дії") }}]'
    )
    assert tpl.render(hints_on=False, _=_) == "[]"
    html = tpl.render(hints_on=True, _=_)
    assert 'type="button"' in html and 'aria-expanded="false"' in html
    assert 'aria-controls="hint-dashboard-hints-actions"' in html
    assert 'id="hint-dashboard-hints-actions"' in html and 'role="status"' in html
    assert 'aria-label="hint.open|about=Швидкі дії"' in html and " hidden" in html
    # The text is given to the popover only when it opens, so a reader announces it.
    assert 'data-text="dashboard.hints.actions"' in html
