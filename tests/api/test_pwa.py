"""The application on a phone: manifest, service worker, offline page, the bar at the
bottom of a narrow screen and the pages rearranged for it."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from app.core.models import Club
from app.core.web.templating import STATIC_DIR, NavEntry, bottom_nav
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, make_settings, page_csrf

BAR = re.compile(r'<nav class="bottom-nav".*?</nav>', re.S)
# Its menu link without JavaScript ("#sidebar") opens the menu, as the button does: not a place.
BAR_LINK = re.compile(r'<a href="([^"#][^"]*)" class="bottom-nav-item( bottom-nav-active)?"')


def _bar(client: TestClient, path: str = "/") -> list[str]:
    """The addresses in the bar. The tests' own module puts "/sample" into the menu of
    the staff; it takes a place here and is left out of the answer."""
    found = BAR.search(client.get(path).text)
    hrefs = [m.group(1) for m in BAR_LINK.finditer(found.group(0))] if found else []
    assert len(hrefs) <= 4 and len(hrefs) == len(set(hrefs))
    return [h for h in hrefs if h != "/sample"]


def _current(client: TestClient, path: str) -> list[str]:
    found = BAR.search(client.get(path).text)
    assert found
    return [m.group(1) for m in BAR_LINK.finditer(found.group(0)) if m.group(2)]


# ---- Manifest, service worker, offline page ----------------------------------------------


def test_manifest_needs_no_session_and_names_the_club(client: TestClient, seed: Seed) -> None:
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    assert r.headers["cache-control"] == "no-cache"
    body = r.json()
    # One club in the installation: the icon carries its name.
    assert body["name"] == body["short_name"] == "Test Club"
    assert (body["start_url"], body["scope"], body["display"]) == ("/", "/", "standalone")
    assert body["lang"] == "uk"
    # The program's icon (scripts/make_icons.py), never a club's logo.
    listed = sorted((i["sizes"], i["purpose"]) for i in body["icons"])
    assert listed == [
        ("192x192", "any"),
        ("512x512", "any"),
        ("512x512", "maskable"),
        ("512x512", "monochrome"),
    ]
    for icon in body["icons"]:
        path = icon["src"].split("?")[0].removeprefix("/static/")
        assert (STATIC_DIR / path).is_file(), icon["src"]
        assert "?v=" in icon["src"]  # a new picture is taken again
        assert "/branding/" not in icon["src"]
        assert client.get(icon["src"]).headers["content-type"] == "image/png"
        with Image.open(STATIC_DIR / path) as img:
            side = int(icon["sizes"].split("x")[0])
            assert img.size == (side, side), path
            # A maskable icon fills its square: a launcher cuts its own shape.
            if icon["purpose"] == "maskable":
                assert img.mode == "RGB", path


def test_tab_icon_is_the_program_mark_on_the_brand_gradient() -> None:
    svg = (STATIC_DIR / "img" / "favicon.svg").read_text(encoding="utf-8")
    # The brand gradient of bg-brand, not the green shield of before.
    assert "#059669" not in svg and "M16 6 8 9v6" not in svg
    assert all(c in svg for c in ("#3b82f6", "#7c3aed", "#ec4899"))
    assert 'rx="8"' in svg and "M12.17 6.76" in svg and "M11.2 16.4" in svg
    with Image.open(STATIC_DIR / "img" / "favicon-32.png") as img:
        assert img.size == (32, 32)
        # Rounded corners: the very corner is transparent, the middle of an edge is not.
        assert img.convert("RGBA").getpixel((0, 0))[3] == 0
        assert img.convert("RGBA").getpixel((16, 1))[3] == 255
    with Image.open(STATIC_DIR / "img" / "apple-touch-icon.png") as img:
        assert img.size == (180, 180) and img.mode == "RGB"


def test_manifest_name_with_several_clubs_and_from_settings(
    client: TestClient, db: Session, seed: Seed
) -> None:
    db.add(Club(name="Second", slug="second"))
    db.commit()
    # Which club would it be? The application's own name.
    assert client.get("/manifest.webmanifest").json()["name"] == "Sport Club Manager"


@pytest.fixture
def named_app(tmp_path: Path, template_db: Path) -> Iterator[FastAPI]:
    import shutil

    from app.core.db import get_db
    from app.main import create_app

    data_dir = tmp_path / "named"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    yield create_app(make_settings(data_dir, app_name="Garda"))
    get_db().engine.dispose()


def test_app_name_setting_wins(named_app: FastAPI) -> None:
    with TestClient(named_app) as c:
        # Even before the first club exists (the first-run setup).
        assert c.get("/manifest.webmanifest").json()["short_name"] == "Garda"


def test_service_worker_is_served_from_the_root(client: TestClient, seed: Seed) -> None:
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    # A browser must ask for a new worker every time, never take it from its cache.
    assert r.headers["cache-control"] == "no-cache"
    assert re.match(r'const VERSION = "[0-9a-f]{12}";\n', r.text)
    # Pages and API answers are private: only /static and the offline page are kept.
    assert 'url.pathname.startsWith("/static/")' in r.text
    assert "/api/" not in r.text
    assert r.text == client.get("/sw.js").text


def test_offline_page_stands_alone(client: TestClient, seed: Seed) -> None:
    r = client.get("/offline")
    assert r.status_code == 200
    # Kept on the device: no scripts, no files of the application, nothing personal.
    assert "<script" not in r.text and "/static/" not in r.text
    assert "csrf" not in r.text and "set-cookie" not in r.headers
    assert "Немає зв'язку" in r.text or "Немає зв&#39;язку" in r.text
    assert 'href=""' in r.text  # "try again" opens the page the user wanted


def test_first_run_setup_does_not_swallow_them(client: TestClient) -> None:
    """No club yet: every page goes to /setup, but a browser must still get these."""
    assert client.get("/login", follow_redirects=False).headers["location"] == "/setup"
    for path in ("/manifest.webmanifest", "/sw.js", "/offline"):
        assert client.get(path, follow_redirects=False).status_code == 200, path


def test_pages_point_to_the_manifest_and_the_installer(client: TestClient, seed: Seed) -> None:
    html = client.get("/login").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in html
    assert 'rel="apple-touch-icon" href="/static/img/apple-touch-icon.png?v=' in html
    assert 'name="theme-color"' in html and "viewport-fit=cover" in html
    # htmx keeps no copies of pages in the browser's storage.
    assert '"historyCacheSize": 0, "refreshOnHistoryMiss": true' in html
    assert re.search(r'<script src="/static/js/pwa\.js\?v=[^"]+" defer>', html)
    # The offer to install is a part of the layout: not on the sign-in page.
    assert "data-install" not in html


def test_layout_carries_the_install_offer_hidden(admin_client: TestClient) -> None:
    html = admin_client.get("/").text
    card = html[html.index("data-install hidden") :]
    assert {"prompt", "ios", "android"} == set(re.findall(r'data-install-text="(\w+)"', card))
    assert "data-install-go hidden" in card
    # The menu entry appears only when the browser can install (static/js/pwa.js).
    assert "data-install-open hidden" in html


def test_security_headers_stay_on_the_new_routes(client: TestClient, seed: Seed) -> None:
    for path in ("/manifest.webmanifest", "/sw.js", "/offline"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff", path
        assert "default-src 'self'" in h["content-security-policy"], path


# ---- The bar at the bottom of a phone screen ---------------------------------------------


def test_bottom_nav_takes_the_first_entries_without_repeats() -> None:
    def e(href: str, *children: NavEntry) -> NavEntry:
        return NavEntry(href, href, "home", False, children=list(children))

    nav = [e("/"), e("/b"), e("", e("/a"), e("/b"), e("/c")), e("", e("/d"), e("/e"))]
    # "/b" is pinned: once, at the place of the pin.
    assert [x.href for x in bottom_nav(nav)] == ["/", "/b", "/a", "/c"]
    assert bottom_nav([]) == []
    # The groups share the places by the order of what they hold.
    people, plans, trials, today = e("/people"), e("/plans"), e("/trials"), e("/plan-of-day")
    people.order, today.order, plans.order, trials.order = 10, 20, 30, 40
    nav = [e("/"), e("", people, plans, trials), e("", today, e("/b"))]
    nav[2].children[1].order = 50
    assert [x.href for x in bottom_nav(nav)] == ["/", "/people", "/plan-of-day", "/plans"]
    assert [x.href for x in bottom_nav([e("/only")])] == ["/only"]


def test_bar_follows_the_role(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    body = {"user_id": seed.coach.id, "preset": "head"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    admin, coach = _bar(admin_client), _bar(coach_client)
    # An administrator: the list and the payments. A coach: today's trainings first.
    assert admin == ["/", "/athletes", "/membership"]
    assert coach[:2] == ["/?home=1", "/attendance"] and "/schedule" in coach
    assert "/membership" not in coach
    # The entry of a group is named in full here ("Athletes", not "List").
    html = admin_client.get("/").text
    bar = BAR.search(html)
    assert bar and ">Спортсмени<" in bar.group(0) and ">Список<" not in bar.group(0)
    assert "data-bottom-menu" in bar.group(0)
    # The current page is marked once.
    assert _current(admin_client, "/athletes") == ["/athletes"]
    assert _current(admin_client, "/tournaments") == []


def test_pin_brings_an_entry_into_the_bar(admin_client: TestClient) -> None:
    assert "/tournaments" not in _bar(admin_client)
    token = page_csrf(admin_client, "/")
    data = {"href": "/tournaments", "next": "/", "csrf_token": token}
    assert admin_client.post("/nav/pin", data=data, follow_redirects=False).status_code == 303
    bar = _bar(admin_client)
    assert bar == ["/", "/tournaments", "/athletes"]
    assert _current(admin_client, "/tournaments") == ["/tournaments"]


def test_bar_shows_only_what_the_coach_may_open(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "attendance", "read") == 204
    bar = _bar(coach_client)
    assert "/attendance" in bar and "/athletes" not in bar and "/membership" not in bar


def test_cabinet_has_its_own_bar(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Телефонний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "phone")
    bar = _bar(c, "/my")
    assert bar[0] == "/my" and "/athletes" not in bar and "/" not in bar
    assert _current(c, "/my") == ["/my"]


def test_sign_in_page_has_no_bar(client: TestClient, seed: Seed) -> None:
    assert _bar(client, "/login") == []


# ---- Pages rearranged for a narrow screen ------------------------------------------------


def test_athlete_filters_open_as_a_sheet_on_a_phone(admin_client: TestClient) -> None:
    html = admin_client.get("/athletes").text
    # A link opens the panel without a script; static/js/athletes-list.js makes it a
    # sheet on a narrow screen. Nothing chosen: the count is hidden, no chips.
    assert re.search(r'href="/athletes\?[^"]*panel=1[^"]*"[^>]*data-filter-toggle', html)
    assert not re.search(r'id="filter-panel" class="[^"]*is-open', html)
    assert re.search(r'id="filter-count-all"[^>]* hidden>', html)
    assert "data-filter-remove" not in html
    html = admin_client.get("/athletes?status=active&minor=yes").text
    assert re.search(r'id="filter-count-all"[^>]*><span aria-hidden="true">2<', html)
    assert html.count("data-filter-remove") == 2


def test_filter_count_and_desk_actions_follow_a_filter_change(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """The list answers a filter change with the list only; what stands outside it (the
    counts on the filter button, the export link) comes along out of band."""
    headers = {"HX-Request": "true", "HX-Target": "results"}
    part = admin_client.get("/athletes?status=active", headers=headers).text
    assert "<html" not in part
    assert re.search(
        r'id="filter-count-all"[^>]*hx-swap-oob="true"><span aria-hidden="true">1<', part
    )
    assert "data-filter-chips" in part and "data-filter-reset" in part
    # The export link stays a desktop thing after the swap.
    assert re.search(r'class="btn btn-secondary max-sm:hidden" id="export-link"', part)
    part = admin_client.get("/athletes", headers=headers).text
    assert re.search(r'id="filter-count-all"[^>]*hx-swap-oob="true" hidden>', part)
    # A coach without the panel gets nothing to swap into it.
    ui_set(admin_client, "ui:athletes.filters", False)
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    part = coach_client.get("/athletes", headers=headers).text
    assert (
        "filter-count" not in part and "data-filter-panel" not in coach_client.get("/athletes").text
    )


def test_athlete_profile_keeps_desk_actions_off_a_phone(admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Вузький", _born(20))
    html = admin_client.get(f"/athletes/{aid}").text
    assert "data-profile-photo" in html
    # Print and export wait in the "more" fold; the edit button stays in sight.
    fold = html.split('<details class="fold">')[1].split("</details>")[0]
    assert f'href="/athletes/{aid}/sheet"' in fold and "data-csv-one" in fold
    edit = html[html.index(f'href="/athletes/{aid}/edit"') - 60 :][:60]
    assert "max-sm:hidden" not in edit
