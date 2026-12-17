"""Task C of stage 2 is built: its tests are in tests/api/test_branding.py (the club's
logo, the standard mark, the program's mark), tests/unit/test_images.py (``logo()``) and
the icon lines of tests/api/test_pwa.py. What is left here: the context key and the
macros the other tasks of the shell use (the contract table of
docs/development/design/shell-and-home.md, section 7)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import branding
from tests.conftest import Seed

CLUB_MARK = re.compile(r'<span class="club-mark [^"]*" data-club-mark="(logo|generated)"')
APP_MARK = re.compile(r"<span[^>]*data-app-mark[^>]*>\s*<svg")


def test_every_page_has_the_brand_of_its_club(
    db: Session, seed: Seed, admin_client: TestClient, coach_client: TestClient
) -> None:
    expected = branding.describe(seed.club)
    assert expected.letters == "T" and expected.color in branding.COLORS
    for c in (admin_client, coach_client):
        r = c.get("/")
        assert r.context["brand"] == expected
        assert CLUB_MARK.search(r.text), "the club's mark in the shell"


def test_layout_shows_the_program_mark_on_the_install_card(admin_client: TestClient) -> None:
    html = admin_client.get("/").text
    card = html[html.index('class="install-card"') :]
    assert APP_MARK.search(card[:2000])
