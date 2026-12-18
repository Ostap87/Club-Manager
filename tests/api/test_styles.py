"""Interface styles through the web: the club option, the personal choice of the staff,
the athletes' cabinet and the signed-out pages (``app.core.styles``)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import options, styles, timezones
from app.core.models import AuditLog, Club, User
from app.core.prefs import get_pref, set_pref
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, page_csrf

API = "/api/v1/admin/options"
OPTIONS = "/admin/options"
SETTINGS = "/account/settings"
ALL = ("classic", "minimal", "business", "contrast")


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone="Europe/Kyiv"))
    options.reset_cache()
    yield
    options.reset_cache()


@pytest.fixture
def every_style(monkeypatch: pytest.MonkeyPatch) -> None:
    """As after stage 2: every style has its CSS and may be chosen."""
    monkeypatch.setattr(styles, "OFFERED", ALL)


def _style(html: str) -> str:
    match = re.search(r'<html[^>]* data-style="([^"]*)"', html)
    assert match, "no data-style on <html>"
    return match.group(1)


def _bar(html: str) -> str:
    match = re.search(r'<meta name="theme-color" content="([^"]+)"', html)
    assert match, "no theme-color"
    return match.group(1)


def _club_style(admin: TestClient, value: str) -> None:
    r = admin.put(API, json={"key": styles.OPTION, "value": value})
    assert r.status_code == 200, r.text


def _save_own(client: TestClient, value: str, **headers: str) -> httpx.Response:
    token = page_csrf(client, SETTINGS)
    r: httpx.Response = client.post(
        f"{SETTINGS}/style",
        data={"style": value, "csrf_token": token},
        headers=headers,
        follow_redirects=False,
    )
    return r


def test_every_style_is_offered(admin_client: TestClient, coach_client: TestClient) -> None:
    """Stage 3: classic until the club chooses, and every style can be chosen."""
    html = admin_client.get("/").text
    assert _style(html) == "classic" and _bar(html) == "#f5f5f7"
    listed = {o["key"]: o for o in admin_client.get(API).json()}[styles.OPTION]
    assert listed["value"] == "classic" and listed["is_default"] is True
    assert [c["value"] for c in listed["choices"]] == list(ALL)
    assert admin_client.put(API, json={"key": styles.OPTION, "value": "neon"}).status_code == 422
    assert _save_own(coach_client, "neon").status_code == 422
    page = coach_client.get(SETTINGS).text
    assert "Стиль інтерфейсу" in page and "Як у клубі (Класичний)" in page


def test_one_style_offered(
    admin_client: TestClient, coach_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one style offered (as in stage 1) no other can be chosen."""
    monkeypatch.setattr(styles, "OFFERED", ("classic",))
    r = admin_client.put(API, json={"key": styles.OPTION, "value": "business"})
    assert r.status_code == 422
    assert _save_own(coach_client, "minimal").status_code == 422


@pytest.mark.usefixtures("every_style")
def test_the_club_option(admin_client: TestClient, seed: Seed, db: Session) -> None:
    page = admin_client.get(OPTIONS).text
    assert 'data-option="core.ui_style"' in page and "Стиль інтерфейсу" in page
    assert re.findall(r'data-style-choice="([^"]+)"', page) == list(ALL)
    assert "бачить свій" in page  # who else it acts on
    # A plain form: saved, then the whole page again, at the option, in the new style.
    token = page_csrf(admin_client, OPTIONS)
    form = {"key": styles.OPTION, "value": "business", "csrf_token": token}
    r = admin_client.post(OPTIONS, data=form, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"{OPTIONS}?focus=core.ui_style"
    html = admin_client.get(r.headers["location"]).text
    assert _style(html) == "business" and _bar(html) == "#F6F9FC"
    assert "Стиль клубу збережено." in html
    assert re.search(r'value="business" class="[^"]*"[^>]* checked autofocus', html)
    # Through htmx too: a full load, never a swapped row.
    form["value"] = "contrast"
    r = admin_client.post(OPTIONS, data=form, headers={"HX-Request": "true"})
    assert r.status_code == 204
    assert r.headers["HX-Redirect"] == f"{OPTIONS}?focus=core.ui_style"
    # An unknown style is refused; saving is audited like every option.
    assert admin_client.put(API, json={"key": styles.OPTION, "value": "neon"}).status_code == 422
    rows = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "club_option", AuditLog.club_id == seed.club.id
        )
    ).all()
    assert [r.action for r in rows] == ["create", "update"]
    # Back to the default.
    r = admin_client.post(f"{OPTIONS}/reset", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert _style(admin_client.get("/").text) == "classic"


@pytest.mark.usefixtures("every_style")
def test_the_personal_choice_of_the_staff(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """With the club on «Діловий», a coach who chose «Мінімал» sees it; the others see
    the club's style."""
    _club_style(admin_client, "business")
    page = coach_client.get(SETTINGS).text
    assert "Як у клубі (Діловий)" in page and "Діє на: лише вас." in page
    assert re.findall(r'data-style-choice="([^"]+)"', page) == ["club", *ALL]
    assert re.search(r'value="club" class="[^"]*"[^>]* checked', page)

    r = _save_own(coach_client, "minimal")
    assert r.status_code == 303
    assert r.headers["location"] == f"{SETTINGS}?focus=style"
    html = coach_client.get(r.headers["location"]).text
    assert _style(html) == "minimal" and _bar(html) == "#F2F2F7"
    assert "Стиль інтерфейсу збережено." in html
    assert re.search(r'value="minimal" class="[^"]*"[^>]* checked autofocus', html)
    assert _style(coach_client.get("/").text) == "minimal"
    assert _style(admin_client.get("/").text) == "business"

    # Through htmx: the page is loaded again in full.
    r = _save_own(coach_client, "contrast", **{"HX-Request": "true"})
    assert r.status_code == 204 and r.headers["HX-Redirect"] == f"{SETTINGS}?focus=style"
    assert _style(coach_client.get("/").text) == "contrast"

    # An unknown value: the page again with the reason, nothing changed.
    r = _save_own(coach_client, "neon")
    assert r.status_code == 422
    assert "Оберіть значення зі списку." in r.text and "<html" in r.text
    # Through htmx: the form alone, to be swapped in; anything too long is refused alike.
    for bad in ("neon", "x" * 40):
        r = _save_own(coach_client, bad, **{"HX-Request": "true"})
        assert r.status_code == 422 and "<html" not in r.text
        assert r.text.lstrip().startswith("<form") and 'id="style-error"' in r.text
    assert _save_own(coach_client, "x" * 40).status_code == 422
    assert get_pref(db, seed.coach.id, seed.club.id, styles.PREF) == "contrast"

    # "As the club" forgets the choice, and the coach follows the club again.
    assert _save_own(coach_client, "club").status_code == 303
    db.expire_all()
    assert get_pref(db, seed.coach.id, seed.club.id, styles.PREF) is None
    assert _style(coach_client.get("/").text) == "business"


def test_my_settings_go_without_the_band(admin_client: TestClient) -> None:
    """«Мої налаштування» have no band of «Діловий»; an ordinary header has it."""
    assert "data-band" in admin_client.get("/").text
    for path in (SETTINGS, "/account/password"):
        page = admin_client.get(path)
        assert page.status_code == 200 and 'class="page-head' in page.text
        assert "data-band" not in page.text, path


def test_the_settings_pages_go_without_the_band(admin_client: TestClient) -> None:
    """The pages with the admin tabs opt out in layout.html; /account/2fa sets band = false."""
    for path in ("/admin/options", "/admin/modules", "/account/2fa"):
        page = admin_client.get(path)
        assert page.status_code == 200 and 'class="page-head' in page.text, path
        assert "data-band" not in page.text, path
    assert "data-admin-groups" in admin_client.get("/admin/options").text


@pytest.mark.usefixtures("every_style")
def test_a_stored_value_that_is_not_offered_never_breaks_a_page(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    _club_style(admin_client, "business")
    set_pref(db, seed.coach.id, seed.club.id, styles.PREF, "neon")
    db.commit()
    assert _style(coach_client.get("/").text) == "business"


@pytest.mark.usefixtures("every_style")
def test_the_cabinet_and_the_signed_out_pages_show_the_club_style(
    app: FastAPI, admin_client: TestClient, client: TestClient, seed: Seed, db: Session
) -> None:
    _club_style(admin_client, "contrast")
    kid = _athlete(admin_client, "Стильний", _born(20))
    cabinet = _join(app, _invite(admin_client, kid, "self")["url"], "stylish")
    page = cabinet.get(SETTINGS)
    assert page.status_code == 200 and "Стиль інтерфейсу" not in page.text
    assert _style(page.text) == "contrast"
    # An athlete has no style of their own, even one stored by hand.
    token = page_csrf(cabinet, SETTINGS)
    r = cabinet.post(f"{SETTINGS}/style", data={"style": "minimal", "csrf_token": token})
    assert r.status_code == 404
    athlete = db.scalars(select(User).where(User.username == "stylish")).one()
    set_pref(db, athlete.id, seed.club.id, styles.PREF, "minimal")
    db.commit()
    assert _style(cabinet.get("/").text) == "contrast"
    assert _style(cabinet.get(SETTINGS).text) == "contrast"
    # The installation's only club: the sign-in page is in its style too.
    assert _style(client.get("/login").text) == "contrast"


@pytest.mark.usefixtures("every_style")
def test_an_invitation_shows_its_club_style_among_several_clubs(
    admin_client: TestClient, client: TestClient, seed: Seed, db: Session
) -> None:
    db.add(Club(name="Друга Академія", slug="second"))
    db.commit()
    _club_style(admin_client, "business")
    kid = _athlete(admin_client, "Запрошений", _born(20))
    url = _invite(admin_client, kid, "self")["url"]
    page = client.get(url)
    assert page.status_code == 200 and _style(page.text) == "business"
    assert _bar(page.text) == "#F6F9FC"
    # Which club a sign-in page belongs to is not known: the default.
    assert _style(client.get("/login").text) == "classic"
