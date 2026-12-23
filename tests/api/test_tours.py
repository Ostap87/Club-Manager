"""Guided tours and the help dialog: which tour a page offers to whom, that it starts by
itself once, switching the automatic start off and on, and the hints of empty lists."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.tours import all_tours
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_medical import _cert
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()


def _auto(html: str) -> str:
    found = re.search(r'id="tour" hidden data-tour-auto="([^"]*)"', html)
    return found.group(1) if found else ""


def _offered(html: str) -> list[str]:
    return re.findall(r'data-tour-start="([^"]+)"', html)


def test_every_tour_is_translated_and_well_formed(app: FastAPI) -> None:
    t = get_translator("uk")
    tours = all_tours()
    keys = [tour.key for tour in tours]
    assert len(keys) == len(set(keys)) and len(keys) >= 6
    for tour in tours:
        assert tour.path.startswith("/") and tour.steps, tour.key
        assert t.has(tour.title_key), tour.title_key
        for step in tour.steps:
            assert t.has(step.title_key), step.title_key
            assert t.has(step.text_key), step.text_key
            # The texts go into data attributes and are shown as plain text.
            assert "<" not in t.gettext(step.text_key), step.text_key


def test_home_tour_starts_once(admin_client: TestClient) -> None:
    html = admin_client.get("/").text
    assert _auto(html) == "home.admin" and _offered(html) == ["home.admin"]
    # The help button is in the top bar and, for a phone, in the user menu.
    assert 'id="help-dialog"' in html and html.count('data-help-open data-guide="help"') == 2
    steps = html.split('<ol data-tour="home.admin">')[1].split("</ol>")[0]
    assert steps.count("<li ") == 8 and 'data-target="user-menu"' in steps
    assert "Вітаємо в Sport Club Manager" in steps

    # The page reports that the tour was shown: it does not start again, but stays on offer.
    assert admin_client.post("/tours/seen", data={"key": "home.admin"}).status_code == 204
    html = admin_client.get("/").text
    assert _auto(html) == "" and _offered(html) == ["home.admin"]
    assert admin_client.post("/tours/seen", data={"key": "nope"}).status_code == 404
    # Another page has its own tour, still unseen.
    assert _auto(admin_client.get("/athletes").text) == "athletes.list"
    assert _auto(admin_client.get("/admin/users").text) == "admin.users"
    # A page without tours: the dialog says so and leads to the welcome tour.
    page = admin_client.get("/account/password").text
    assert _offered(page) == [] and 'id="tour"' not in page
    assert "Для цієї сторінки огляду немає" in page and 'href="/?tour=1"' in page
    # Asked for by address: the dialog does not repeat the request.
    asked = admin_client.get("/?tour=1").text
    assert "tour=1" not in asked.split('id="help-dialog"')[1]


def test_switching_off_and_showing_again(admin_client: TestClient) -> None:
    token = page_csrf(admin_client, "/")
    form = {"csrf_token": token, "next": "/athletes?view=table"}
    off = admin_client.post("/account/settings", data={"tours": "0"})
    assert off.status_code == 204
    html = admin_client.get("/athletes").text
    assert _auto(html) == "" and _offered(html) == ["athletes.list"]  # still on offer
    assert "data-tours-toggle>" in admin_client.get("/account/settings").text
    on = admin_client.post("/account/settings", data={"tours": ["0", "1"]})
    assert on.status_code == 204
    assert _auto(admin_client.get("/athletes").text) == "athletes.list"

    admin_client.post("/tours/seen", data={"csrf_token": token, "key": "athletes.list"})
    assert _auto(admin_client.get("/athletes").text) == ""
    reset = admin_client.post("/tours/reset", data=form, follow_redirects=False)
    assert reset.status_code == 303
    assert _auto(admin_client.get("/athletes").text) == "athletes.list"
    # The return address is a local path only.
    away = admin_client.post(
        "/tours/reset", data={**form, "next": "https://example.com/"}, follow_redirects=False
    )
    assert away.headers["location"] == "/"


def test_tours_follow_the_role_and_access(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club(admin_client, "Північ", [seed.coach.id])
    html = coach_client.get("/?home=1").text
    assert _auto(html) == "home.coach" and _offered(html) == ["home.coach"]
    steps = html.split('<ol data-tour="home.coach">')[1].split("</ol>")[0]
    assert 'data-target="settings"' not in steps and 'data-target="user-menu"' in steps
    # What one user saw says nothing about another.
    token = page_csrf(admin_client, "/")
    admin_client.post("/tours/seen", data={"csrf_token": token, "key": "home.admin"})
    assert _auto(coach_client.get("/?home=1").text) == "home.coach"

    set_level(admin_client, seed, "attendance", "write")
    assert _auto(coach_client.get("/attendance").text) == "attendance.mark"
    set_level(admin_client, seed, "training.group", "read")
    assert _auto(coach_client.get("/schedule").text) == "groups.schedule"
    # A page of a module that is switched off has nothing to offer.
    # A section hidden from the coach, and a module that is switched off: their pages
    # answer 404 and offer no tour.
    ui_set(admin_client, "nav:/attendance", False, seed.coach.id)
    hidden = coach_client.get("/attendance")
    assert hidden.status_code == 404 and _auto(hidden.text) == "" and _offered(hidden.text) == []
    disable_module(admin_client, "groups")
    gone = admin_client.get("/schedule")
    assert gone.status_code == 404 and _auto(gone.text) == "" and _offered(gone.text) == []


def test_automatic_start_can_be_switched_off_for_the_installation(
    admin_client: TestClient, settings: Settings
) -> None:
    assert "data-tours-toggle" in admin_client.get("/account/settings").text
    settings.tours_auto = False
    html = admin_client.get("/").text
    assert _auto(html) == "" and _offered(html) == ["home.admin"]
    # Nothing starts by itself, so there is nothing to switch off; the tours can still be
    # shown again from the dialog of each page.
    mine = admin_client.get("/account/settings").text
    assert "data-tours-toggle" not in mine and "data-tours-reset" in mine


def test_who_gets_no_hints(client: TestClient, seed: Seed, db: Session) -> None:
    # Not signed in: the routes are not for them.
    assert client.post("/tours/seen", data={"key": "home.admin"}).status_code in (303, 401, 403)
    # Somebody who must change the password first sees no help button on that page.
    add_user(db, seed.club, "newbie", "Temporary-Pass-2026", Role.COACH, must_change=True)
    web_login(client, "newbie", "Temporary-Pass-2026")
    page = client.get("/account/password")
    assert page.status_code == 200
    assert "data-help-open" not in page.text and 'id="help-dialog"' not in page.text


def test_empty_lists_say_what_to_do(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    def actions(client: TestClient, url: str) -> str:
        html = client.get(url).text
        if "data-empty-actions" not in html:
            return ""
        start = html.index("data-empty-actions")
        return html[max(0, start - 300) : start + 600]

    def reset(client: TestClient, url: str) -> str:
        html = client.get(url).text
        return html[html.index("empty-state") :] if "data-filter-reset" in html else ""

    both = actions(admin_client, "/athletes")
    assert 'href="/athletes/new"' in both and 'href="/athletes/import"' in both
    assert actions(admin_client, "/athletes?q=nobody") == ""  # a search that found nothing
    assert 'href="#new-t"' in actions(admin_client, "/tournaments")
    assert 'href="/attendance"' in actions(admin_client, "/attendance/sessions")
    assert 'href="/membership/new"' in actions(admin_client, "/membership")
    # No athletes at all: certificates come after people.
    assert 'href="/athletes/new"' in actions(admin_client, "/medical")
    # A filter that found nothing is not "nothing yet": no first-record button there.
    assert actions(admin_client, "/membership?tab=debtors") == ""
    assert actions(admin_client, "/attendance/sessions?from=2020-01-01&to=2020-01-31") == ""
    assert actions(admin_client, "/attendance/sessions?deleted=1") == ""
    # ...it offers the way back to the whole list instead (audit ST-5).
    assert 'href="/attendance/sessions" data-filter-reset' in reset(
        admin_client, "/attendance/sessions?from=2020-01-01&to=2020-01-31"
    )
    assert 'href="/membership" data-filter-reset' in reset(admin_client, "/membership?tab=debtors")
    assert "на вкладці" in admin_client.get("/insurance").text
    assert "на сторінці турніру" in admin_client.get("/results").text
    # Somebody who may only read gets the explanation without the button.
    home = club(admin_client, "Північ", [seed.coach.id])
    filtered = reset(admin_client, f"/membership?club={home}")
    assert 'href="/membership?tab=active" data-filter-reset' in filtered
    assert "data-empty-actions" not in filtered
    # A coach who may only propose still marks: the sheet turns past days into requests.
    set_level(admin_client, seed, "attendance", "propose")
    assert 'href="/attendance"' in actions(coach_client, "/attendance/sessions")
    assert 'btn-primary" href="/attendance"' in coach_client.get("/attendance/sessions").text
    for resource in ("athlete.core", "tournament", "membership", "medical", "attendance"):
        set_level(admin_client, seed, resource, "read")
    for url in ("/athletes", "/tournaments", "/membership", "/medical", "/attendance/sessions"):
        assert coach_client.get(url).status_code == 200
        assert actions(coach_client, url) == "", url
    assert 'btn-primary" href="/attendance"' not in coach_client.get("/attendance/sessions").text
    # Everybody has a valid certificate: the list of expiring ones is simply empty.
    a = athlete(admin_client, "Здоровий", home)
    assert 'href="/medical/new"' in actions(admin_client, "/medical")  # nobody has one yet
    _cert(admin_client, a, TODAY + timedelta(days=300))
    # The default tab shows only expiring ones: the way out is the full list.
    rest = actions(admin_client, "/medical")
    assert 'href="/medical?tab=all' in rest and 'href="/medical/new"' not in rest


@pytest.mark.parametrize(
    ("url", "resource", "level", "create"),
    [
        ("/messages/announcements", "message", "read", 'href="#n-target"'),
        ("/shop?category=x", "shop.item", "read", 'href="/shop/items/new"'),
        ("/telegram/broadcasts", "telegram", "read", 'href="/telegram/broadcasts/new"'),
        ("/telegram/chats", "telegram", "write", 'id="f-chat"'),  # adding a chat: admins only
    ],
)
def test_empty_lists_offer_no_create_button_without_the_right(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    url: str,
    resource: str,
    level: str,
    create: str,
) -> None:
    own = admin_client.get(url).text
    assert "data-empty-actions" in own and create in own
    set_level(admin_client, seed, resource, level)
    page = coach_client.get(url)
    assert page.status_code == 200
    assert "data-empty-actions" not in page.text and create not in page.text
