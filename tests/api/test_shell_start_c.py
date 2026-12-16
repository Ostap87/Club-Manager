"""Where task C of stage 2 starts: the club's logo, the standard mark, the icon of the
program (docs/development/design/shell-and-home.md, section 7).

The foundation task left today's shield in place, behind macros and a stub with the
final names. Task C replaces this file with its own tests when it builds the real
thing."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import branding
from app.core.web.templating import templates
from tests.conftest import Seed

CLUB_MARK = re.compile(r'<span[^>]*data-club-mark="generated"[^>]*>\s*<svg')
APP_MARK = re.compile(r"<span[^>]*data-app-mark[^>]*>\s*<svg")


def test_brand_is_only_the_name_of_the_club(
    db: Session, seed: Seed, admin_client: TestClient, client: TestClient
) -> None:
    assert branding.brand_for(db, seed.club) == branding.Brand(name="Test Club")
    # Nobody signed in: no club's mark yet, also with a single club in the installation.
    assert branding.brand_for(db, None) is None
    assert admin_client.get("/").context["brand"] == branding.Brand(name="Test Club")
    r = client.get("/login")
    assert r.context["brand"] is None and "data-club-mark" not in r.text


def test_marks_are_the_shield(admin_client: TestClient) -> None:
    # A page of the staff shows both marks, each as its own element, wherever the layout
    # puts them: the club's and the program's.
    html = admin_client.get("/").text
    assert CLUB_MARK.search(html) and APP_MARK.search(html)
    marks = templates().env.from_string(
        '{% from "core/partials/_brand.html" import club_mark, app_mark with context %}'
        '{{ club_mark("sm") }}|{{ club_mark("md") }}|{{ club_mark("lg") }}|'
        '{{ app_mark("xs") }}|{{ app_mark("md") }}|{{ app_mark("lg") }}'
    )
    drawn = marks.render().split("|")
    sizes = ("size-8", "size-10", "size-14", "size-4", "size-10", "size-14")
    for mark, size in zip(drawn, sizes, strict=True):
        assert mark.startswith(f'<span class="bg-brand grid {size} ') and "<svg" in mark, mark
