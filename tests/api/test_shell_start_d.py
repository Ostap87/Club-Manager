"""Where task D of stage 2 starts: the tiles of the home page and hints
(docs/development/design/shell-and-home.md, section 7).

The foundation task left the home page as it was, behind macros and a stub with the
final names. Task D replaces this file with its own tests when it builds the real
thing."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import hints
from app.core.context import Actor
from app.core.models import Role
from app.core.web.templating import templates
from tests.conftest import Seed


def test_hints_are_on_and_the_choice_is_not_kept_yet(
    db: Session, seed: Seed, admin_client: TestClient
) -> None:
    actor = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    assert hints.enabled(db, actor) is True
    hints.set_enabled(db, actor, False)
    db.commit()
    assert hints.enabled(db, actor) is True
    r = admin_client.get("/")
    assert r.context["hints_on"] is True
    assert "data-hint" not in r.text and "data-tile" not in r.text
    # The actions of the home page are still buttons in its first card.
    assert "data-home-actions" in r.text and "data-home-header" in r.text


def test_hint_and_tile_macros_draw_nothing() -> None:
    macros = templates().env.from_string(
        '{% from "core/partials/_hint.html" import hint with context %}'
        '{% from "core/partials/_tiles.html" import tile_grid with context %}'
        '[{{ hint("dashboard.hints.actions", about="x") }}{{ tile_grid([]) }}]'
    )
    assert macros.render(hints_on=True) == "[]"
