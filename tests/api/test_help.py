"""The user manual inside the application: who sees which chapter, the search, the page
for printing, the help links of the layout, and the JSON API."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.help.chapters import all_chapters
from app.core.models import User
from tests.api.conftest_b import disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _get_paths, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed

CHAPTER = re.compile(r'data-manual-chapter="([a-z0-9-]+)"')


def _toc(client: TestClient) -> set[str]:
    r = client.get("/help")
    assert r.status_code == 200, r.text
    return set(CHAPTER.findall(r.text))


def _preset(admin: TestClient, seed: Seed, preset: str) -> None:
    body = {"user_id": seed.coach.id, "preset": preset}
    assert admin.post("/api/v1/admin/permissions/preset", json=body).status_code == 200


def test_contents_follow_the_role(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    admin, coach = _toc(admin_client), _toc(coach_client)
    # Everybody: what the program is, the password, the phone. Writing to the
    # administrator: the coaches, who write, and the administrator of the installation
    # (this client), who reads the messages; not an ordinary administrator (see
    # tests/api/test_admin_contact.py).
    assert {"about", "account", "phone"} <= coach < admin
    assert "contact-admin" in coach
    # The staff: their sections, and what the cabinets see (to help the parents).
    assert {"first-steps", "attendance", "athletes", "my-cabinet", "change-requests"} <= coach
    # Only an administrator: access and settings.
    only_admin = {"users", "permissions", "modules-interface", "audit", "backups"}
    assert only_admin <= admin and not only_admin & coach
    for slug in only_admin:
        assert coach_client.get(f"/help/{slug}").status_code == 404
        assert coach_client.get(f"/api/v1/help/{slug}").status_code == 404

    aid = _athlete(admin_client, "Читач", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "reader")
    seen = _toc(cabinet)
    assert {"about", "account", "phone", "my-cabinet", "my-data"} <= seen
    assert not seen & (only_admin | {"first-steps", "attendance", "athletes", "faq"})
    assert cabinet.get("/help/my-cabinet").status_code == 200
    assert cabinet.get("/help/attendance").status_code == 404
    assert cabinet.get("/help/print").status_code == 200
    assert "data-manual-link" in cabinet.get("/my").text  # the entry in the menu


def test_a_module_takes_its_chapters_along(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    assert {"attendance", "membership", "shop"} <= _toc(coach_client)
    # Switched off for the club: nobody reads about it.
    disable_module(admin_client, "shop")
    assert "shop" not in _toc(coach_client) and "shop" not in _toc(admin_client)
    assert coach_client.get("/help/shop").status_code == 404
    # No access to the section: its menu entry is gone, and so is the chapter.
    assert set_level(admin_client, seed, "membership", "none") == 204
    assert set_level(admin_client, seed, "membership.payment", "none") in (204, 422)
    assert "membership" not in _toc(coach_client)
    assert "membership" in _toc(admin_client)
    # Hidden from the coaches in the interface settings.
    ui_set(admin_client, "nav:/attendance", False)
    assert "attendance" not in _toc(coach_client)
    assert "attendance" in _toc(admin_client)


def test_chapter_page(admin_client: TestClient) -> None:
    r = admin_client.get("/help/users")
    assert r.status_code == 200
    html = r.text
    assert "data-manual-article" in html and '<div class="manual mt-6">' in html
    # Rendered, not shown as Markdown; nothing of the header leaks into the page.
    assert '<h2 id="s1">' in html and "<strong>«" in html
    assert "audience:" not in html and "**«" not in html
    # "Open this page" leads to the page the chapter explains; neighbours are linked.
    assert 'href="/admin/users" data-manual-open' in html
    assert 'rel="next"' in html and 'aria-current="page">' in html
    assert admin_client.get("/help/no-such-chapter").status_code == 404
    assert admin_client.get("/help/..%2Fsecrets").status_code == 404


def test_cabinet_chapters_offer_no_page_to_the_staff(
    app: FastAPI, admin_client: TestClient
) -> None:
    assert "data-manual-open" not in admin_client.get("/help/my-cabinet").text
    aid = _athlete(admin_client, "Власник", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "owner")
    assert 'href="/my" data-manual-open' in cabinet.get("/help/my-cabinet").text


def test_search(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    _preset(admin_client, seed, "head")
    r = admin_client.get("/help", params={"q": "  резервні   КОПІЇ "})
    assert r.status_code == 200 and "data-manual-hits" in r.text
    assert 'href="/help/backups"' in r.text
    # The search knows only what the reader may open.
    r = coach_client.get("/help", params={"q": "резервні копії"})
    assert 'href="/help/backups"' not in r.text
    assert "data-manual-hits" in admin_client.get("/help", params={"q": "qqqzzz"}).text
    assert CHAPTER.findall(admin_client.get("/help", params={"q": "qqqzzz"}).text) == []
    assert admin_client.get("/help", params={"q": "x" * 101}).status_code == 400


def test_print_page_has_every_visible_chapter_once(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "coach")
    for client in (admin_client, coach_client):
        html = client.get("/help/print").text
        chapters = re.findall(
            r'<article class="card manual-chapter[^"]*" id="ch-([a-z0-9-]+)"', html
        )
        assert set(chapters) == _toc(client) and len(chapters) == len(set(chapters))
        # Headings of different chapters do not share anchors.
        anchors = re.findall(r'<h[23] id="([^"]+)"', html)
        assert len(anchors) == len(set(anchors)) > len(chapters)
        assert "data-print" in html
        # The cover is printed: not an element the print styles hide.
        assert (
            '<div class="card manual-cover' in html
            and "<header class=" not in html.split("data-manual-book")[1]
        )
        # A printer does not scroll: the pictures are not left for later.
        assert "<figure" in html and 'loading="lazy"' not in html
    assert 'id="ch-backups"' not in coach_client.get("/help/print").text


def test_help_button_leads_to_the_chapter_of_the_page(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    link = re.compile(r'href="([^"]+)" data-manual-here')
    assert link.search(admin_client.get("/admin/users").text).group(1) == "/help/users"  # type: ignore[union-attr]
    for path, chapter in (("/attendance", "today"), ("/attendance/day", "attendance")):
        page = coach_client.get(path).text
        assert link.search(page).group(1) == f"/help/{chapter}"  # type: ignore[union-attr]
    # A page nobody wrote about: the contents.
    assert link.search(admin_client.get("/help").text).group(1) == "/help"  # type: ignore[union-attr]
    # The menu has the manual for everybody.
    assert re.search(
        r'href="/help" role="menuitem" tabindex="-1" class="nav-link nav-link-active" '
        r'data-user-menu-item="manual" data-manual-link',
        admin_client.get("/help/about").text,
    )


def test_a_fault_of_the_manual_never_takes_a_page_away(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.web import help as web_help
    from app.core.web import templating

    def broken(*_args: object, **_kw: object) -> str:
        raise RuntimeError("manual broken")

    monkeypatch.setattr(templating, "page_help", broken)
    r = admin_client.get("/athletes")
    # The page keeps its tours; the whole manual stays in the user menu.
    assert (
        r.status_code == 200 and "data-manual-here" not in r.text and "data-manual-link" in r.text
    )
    # A chapter that cannot be shown leaves the others, and the print page, in place.
    monkeypatch.setattr(web_help, "render", broken)
    r = admin_client.get("/help/print")
    assert r.status_code == 200 and 'id="ch-about"' in r.text
    assert admin_client.get("/help/about").status_code == 200


def test_paths_of_chapters_are_pages_of_the_application(app: FastAPI) -> None:
    routes = [re.sub(r"\{[^}]+\}", "x", p) for p in _get_paths(app)]
    wrong = [
        f"{c.slug}: {p}"
        for c in all_chapters()
        for p in (x.replace("*", "x") for x in c.paths)
        if not any(r == p or r.startswith(p.rstrip("/") + "/") for r in routes)
    ]
    assert not wrong, wrong


def test_api(admin_client: TestClient, coach_client: TestClient, client: TestClient) -> None:
    assert client.get("/api/v1/help").status_code == 401
    rows = admin_client.get("/api/v1/help").json()
    assert {"slug", "title", "summary", "section", "audience", "module"} == set(rows[0])
    by_slug = {r["slug"]: r for r in rows}
    assert by_slug["users"]["audience"] == "admin" and by_slug["users"]["module"] is None
    assert by_slug["attendance"]["module"] == "attendance"
    assert "users" not in {r["slug"] for r in coach_client.get("/api/v1/help").json()}
    found = admin_client.get("/api/v1/help", params={"q": "двоетапний"}).json()
    assert "account" in {r["slug"] for r in found}
    one = admin_client.get("/api/v1/help/account").json()
    assert one["markdown"].lstrip().startswith(("У ", "## ")) and "<h2" in one["html"]
    assert "---" not in one["markdown"][:5]


CHAPTER_LINK = re.compile(r"""href=["']/help/([a-z0-9-]+)""")


@pytest.mark.parametrize("who", ["admin", "coach"])
def test_chapters_link_only_to_chapters_the_reader_has(
    who: str, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """With modules switched off, no chapter leads to a page that is not there; the words
    of the link stay."""
    target = {c.slug: c.module for c in all_chapters()}
    linked = {
        target[slug]
        for c in all_chapters()
        for slug in re.findall(r"\]\(/help/([a-z0-9-]+)", c.body)
        if slug in target
    }
    # Those that may be switched off and that no other module needs.
    off = [
        f["name"]
        for f in admin_client.get("/api/v1/admin/modules").json()
        if f["name"] in linked and not f["base"] and not f["dependents"]
    ]
    assert len(off) > 2
    client = admin_client if who == "admin" else coach_client
    before = {c["slug"] for c in client.get("/api/v1/help").json()}
    for name in off:
        disable_module(admin_client, name)
    after = {c["slug"] for c in client.get("/api/v1/help").json()}
    assert after < before

    kept = lost = 0
    for slug in sorted(after):
        body = client.get(f"/api/v1/help/{slug}").json()
        found = set(CHAPTER_LINK.findall(body["html"]))
        assert found <= after, (slug, found - after)
        written = set(re.findall(r"\]\(/help/([a-z0-9-]+)", body["markdown"]))
        kept += len(found)
        lost += len(written - after)
    assert kept and lost  # the check has something to look at on both sides
    printed = set(CHAPTER_LINK.findall(client.get("/help/print").text)) - {"print"}
    assert printed <= after, printed - after


CABINET_LINK = re.compile(r'href="([^"]+)" data-cabinet-help')


def test_a_cabinet_page_leads_to_its_chapter(app: FastAPI, admin_client: TestClient) -> None:
    child = _athlete(admin_client, "Довідкова", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "help.parent")
    pages = [(p, c.slug) for c in all_chapters() if c.audience == "cabinet" for p in c.paths]
    assert len({slug for _, slug in pages}) >= 13
    linked = set()
    for path, slug in pages:
        r = parent.get(path)
        if r.status_code != 200:  # a module that is not part of the tests
            continue
        assert CABINET_LINK.findall(r.text) == [f"/help/{slug}"], path
        assert "Довідка про цю сторінку" in r.text
        assert "data-tour" not in r.text and "data-help-open" not in r.text
        assert parent.get(f"/help/{slug}").status_code == 200, slug
        linked.add(slug)
    assert len(linked) >= 10, linked
    # The manual itself, and an error: there is no chapter about them.
    assert not CABINET_LINK.search(parent.get("/help").text)
    refused = parent.get("/athletes")
    assert refused.status_code in (403, 404) and not CABINET_LINK.search(refused.text)
    # The staff have the "?" button instead.
    assert "data-cabinet-help" not in admin_client.get("/athletes").text


def test_no_link_to_the_chapter_of_a_module_switched_off(
    app: FastAPI, admin_client: TestClient
) -> None:
    child = _athlete(admin_client, "Вимкнена", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "help.off")
    assert CABINET_LINK.findall(parent.get("/my/payment").text) == ["/help/my-payment"]
    disable_module(admin_client, "membership", role="athlete")
    page = parent.get("/my/payment")  # the page is the cabinet's own and stays
    assert page.status_code == 200
    assert CABINET_LINK.findall(page.text) == ["/help/my-cabinet"]
    assert parent.get("/help/my-payment").status_code == 404
    assert parent.get("/help/my-cabinet").status_code == 200


def test_no_chapter_link_while_the_password_must_be_changed(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    child = _athlete(admin_client, "Тимчасова", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "help.temporary")
    assert CABINET_LINK.search(parent.get("/account/password").text)
    user = db.scalars(select(User).where(User.username == "help.temporary")).one()
    user.must_change_password = True
    db.commit()
    page = parent.get("/account/password")
    assert page.status_code == 200 and "data-cabinet-help" not in page.text


@pytest.mark.parametrize(
    ("path", "slug"),
    [
        ("/admin/member-clubs", "reference-lists"),
        ("/admin/disciplines", "reference-lists"),
        ("/admin/age-groups", "reference-lists"),
        ("/admin/federations", "reference-lists"),
        ("/admin/ranks", "reference-lists"),
        ("/admin/weight-categories", "reference-lists"),
        ("/admin/coaches", "coaches"),
        ("/admin/telegram", "telegram"),
        ("/admin/notifications", "notifications"),
        ("/admin/exchange", "exchange"),
        ("/admin/membership-plans", "membership"),
        ("/admin/admin-rights", "club-options"),
        # As before.
        ("/admin/club-mail", "club-mail"),
        ("/admin/membership-discounts", "membership-discounts"),
        ("/admin/options", "club-options"),
        ("/shop/orders", "shop-orders"),
        ("/shop/import", "shop-import"),
        ("/athletes/import", "athletes-import"),
    ],
)
def test_pages_that_have_a_chapter_lead_to_it(
    path: str, slug: str, admin_client: TestClient
) -> None:
    r = admin_client.get(path)
    if r.status_code == 404:
        pytest.skip("the module is not part of the tests")
    assert r.status_code == 200
    assert re.findall(r'href="([^"]+)" data-manual-here', r.text) == [f"/help/{slug}"]
    assert admin_client.get(f"/help/{slug}").status_code == 200


def test_pages_of_one_record_have_a_chapter_too(admin_client: TestClient) -> None:
    link = re.compile(r'href="([^"]+)" data-manual-here')
    aid = _athlete(admin_client, "Родинна", _born(20))
    assert link.findall(admin_client.get(f"/athletes/{aid}/family").text) == ["/help/family"]
    assert link.findall(admin_client.get(f"/athletes/{aid}").text) == ["/help/athletes"]
    item = {"name": "Рукавиці", "category": "protection", "sizes": ["M"]}
    r = admin_client.post("/api/v1/shop/items", json=item)
    assert r.status_code == 201, r.text
    page = admin_client.get(f"/shop/items/{r.json()['id']}/stock")
    assert page.status_code == 200 and link.findall(page.text) == ["/help/shop-stock"]
    # "Open this page" is offered only for a page with one address.
    for slug in ("family", "shop-stock"):
        assert "data-manual-open" not in admin_client.get(f"/help/{slug}").text
