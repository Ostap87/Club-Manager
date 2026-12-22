"""Messengers next to a phone and "save to the phone" (.vcf, QR): who gets them, who is
refused, what is inside, what is logged. The people and the numbers are invented."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Club, Role
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.profiles.models import UserProfile
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_helpers import _helper, _share, _user_id, clients  # noqa: F401
from tests.api.test_portal import _athlete as _adult
from tests.api.test_portal import _born, _invite, _join
from tests.api.test_profiles import _assign
from tests.conftest import Seed, add_user, web_login
from tests.unit.test_contact_links import unfold

PHONE, MOTHER = "+380671112233", "+380501112233"


@pytest.fixture
def person(admin_client: TestClient, db: Session, seed: Seed) -> str:
    """An athlete of the coach's club with a phone, an address, notes and a mother."""
    home = club(admin_client, "Схід", [seed.coach.id])
    aid = athlete(admin_client, "Демченко", home, first="Петро")
    a = db.get(Athlete, aid)
    assert a is not None
    a.patronymic, a.phone, a.email = "Іванович", PHONE, "petro@example.com"
    a.address, a.notes = "вул. Прикладна, 1", "Секретна нотатка"
    a.parent_rows.append(
        AthleteParent(
            club_id=a.club_id,
            position=0,
            name="Олена Демо",
            relation="mother",
            phone=MOTHER,
            email="olena@example.com",
        )
    )
    db.commit()
    return aid


def parent_id(db: Session, aid: str) -> str:
    return db.scalars(select(AthleteParent.id).where(AthleteParent.athlete_id == aid)).one()


def paths(aid: str, pid: str) -> list[str]:
    own, parent = f"/athletes/{aid}/contact", f"/athletes/{aid}/parents/{pid}/contact"
    return [
        *(f"{p}{end}" for p in (own, parent) for end in ("", ".vcf")),
        *(f"/api/v1{p}{end}" for p in (own, parent) for end in (".vcf", ".svg")),
    ]


def exports(db: Session) -> list[tuple[str, str | None, str | None]]:
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "export")).all()
    assert all(not r.changes for r in rows)
    return [(r.entity_type, r.entity_id, r.summary) for r in rows]


def test_the_athletes_contact(admin_client: TestClient, db: Session, person: str) -> None:
    r = admin_client.get(f"/api/v1/athletes/{person}/contact.vcf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/vcard; charset=utf-8"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-disposition"] == 'attachment; filename="contact.vcf"'
    # Only the name, the phone and the e-mail; no address, birth date or notes.
    assert unfold(r.content.decode("utf-8")) == [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "N:Демченко;Петро;Іванович;;",
        "FN:Демченко Петро Іванович",
        f"TEL;TYPE=CELL:{PHONE}",
        "EMAIL;TYPE=INTERNET:petro@example.com",
        "END:VCARD",
    ]
    assert admin_client.get(f"/athletes/{person}/contact.vcf").content == r.content
    svg = admin_client.get(f"/api/v1/athletes/{person}/contact.svg")
    assert svg.status_code == 200 and svg.headers["content-type"] == "image/svg+xml"
    assert svg.headers["cache-control"] == "no-store"
    page = admin_client.get(f"/athletes/{person}/contact")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "data-contact-qr" in page.text and f'href="/athletes/{person}/contact.vcf"' in page.text
    assert "Секретна нотатка" not in page.text and "Прикладна" not in page.text
    assert exports(db) == [
        ("athlete", person, "contact vcf"),
        ("athlete", person, "contact vcf"),
        ("athlete", person, "contact qr"),
        ("athlete", person, "contact qr"),
    ]
    assert admin_client.get(f"/api/v1/athletes/{person}/contact.pdf").status_code == 422


def test_a_parents_contact_does_not_name_the_child(
    admin_client: TestClient, db: Session, person: str
) -> None:
    pid = parent_id(db, person)
    card = admin_client.get(f"/api/v1/athletes/{person}/parents/{pid}/contact.vcf").text
    assert "FN:Олена Демо" in card and f"TEL;TYPE=CELL:{MOTHER}" in card
    assert "Демченко" not in card
    assert exports(db) == [("athlete_parent", pid, "contact vcf")]
    # A parent of another athlete is not found under this one.
    other = athlete(admin_client, "Інший", None)
    assert admin_client.get(f"/athletes/{other}/parents/{pid}/contact.vcf").status_code == 404


def test_the_profile_and_the_list_link_to_the_messengers(
    admin_client: TestClient, db: Session, person: str
) -> None:
    page = admin_client.get(f"/athletes/{person}").text
    for number in (PHONE, MOTHER):
        digits = number[1:]
        assert f'href="https://t.me/+{digits}"' in page
        assert f'href="https://wa.me/{digits}"' in page
        assert f'href="viber://chat?number=%2B{digits}"' in page
    assert f'href="/athletes/{person}/contact"' in page
    assert f'href="/athletes/{person}/parents/{parent_id(db, person)}/contact"' in page
    r = admin_client.get("/athletes?view=table")
    assert f'href="https://wa.me/{PHONE[1:]}"' in r.text
    # The browser sends no address of the page to another site, whatever the link says.
    assert r.headers["referrer-policy"] == "same-origin"


def test_without_the_right_to_contacts_nothing_is_given(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, person: str
) -> None:
    pid = parent_id(db, person)
    set_level(admin_client, seed, "athlete.core", "write")
    for path in paths(person, pid):
        assert coach_client.get(path).status_code == 403, path
    page, listing = (
        coach_client.get(f"/athletes/{person}"),
        coach_client.get("/athletes?view=table"),
    )
    for html in (page.text, listing.text):
        assert "Демченко" in html
        assert PHONE[1:] not in html and MOTHER[1:] not in html
        assert "data-messenger" not in html and "data-save-contact" not in html
    assert exports(db) == []
    # With the right to read them everything opens.
    set_level(admin_client, seed, "athlete.contacts", "read")
    for path in paths(person, pid):
        assert coach_client.get(path).status_code == 200, path


def test_an_athlete_the_viewer_does_not_see_is_not_found(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, person: str
) -> None:
    pid = parent_id(db, person)
    for resource in ("athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "read")
    a = db.get(Athlete, person)
    assert a is not None
    a.member_club_id = club(admin_client, "Захід")
    db.commit()
    for path in paths(person, pid):
        assert coach_client.get(path).status_code == 404, path
    # A deleted athlete is not handed out either, not even to an administrator.
    assert admin_client.delete(f"/api/v1/athletes/{person}").status_code == 204
    for path in paths(person, pid):
        assert admin_client.get(path).status_code == 404, path
    assert "data-save-contact" not in admin_client.get(f"/athletes/{person}").text


def test_another_club_and_a_stranger_get_nothing(
    app: FastAPI, admin_client: TestClient, client: TestClient, db: Session, person: str
) -> None:
    pid = parent_id(db, person)
    other = Club(name="Інший клуб", slug="other-club")
    db.add(other)
    db.flush()
    add_user(db, other, "foreign", "Other-Pass-2026!", Role.ADMIN)
    with TestClient(app) as foreign:
        web_login(foreign, "foreign", "Other-Pass-2026!")
        for path in paths(person, pid):
            assert foreign.get(path).status_code == 404, path
    client.cookies.clear()
    for path in paths(person, pid):
        assert client.get(path, follow_redirects=False).status_code in (303, 401), path
    assert exports(db) == []


def test_a_cabinet_account_gets_no_contact_not_even_its_own(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, person: str
) -> None:
    own = _adult(admin_client, "Власний", _born(20))
    inv = _invite(admin_client, own, "self")
    helper = _helper(admin_client)
    every = [*paths(person, parent_id(db, person)), *paths(own, "none")]
    for base in (f"/coaches/{seed.admin.id}", f"/helpers/{helper['id']}"):
        every += [f"{base}/contact", f"{base}/contact.vcf"]
        every += [f"/api/v1{base}/contact.vcf", f"/api/v1{base}/contact.svg"]
    with _join(app, inv["url"], "cabinet") as cabinet:
        for path in every:
            r = cabinet.get(path, follow_redirects=False)
            assert r.status_code in (303, 403, 404), (path, r.status_code)
            assert "VCARD" not in r.text and "data-contact-qr" not in r.text, path
    assert exports(db) == []


def test_the_change_log_says_what_was_saved(
    admin_client: TestClient, db: Session, person: str
) -> None:
    assert admin_client.get(f"/athletes/{person}/contact").status_code == 200
    assert admin_client.get(f"/athletes/{person}/contact.vcf").status_code == 200
    helper = _helper(admin_client)
    admin_client.get(f"/helpers/{helper['id']}/contact.vcf")
    admin_client.get(f"/athletes/{person}/parents/{parent_id(db, person)}/contact.vcf")
    page = admin_client.get("/admin/audit?action=export").text
    assert "Відкрито контакт із QR-кодом для телефона" in page
    assert page.count("Завантажено контакт для телефона (.vcf)") >= 3
    assert "contact vcf" not in page and "contact qr" not in page


def test_no_phone_no_contact(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Безномерний", None)
    assert admin_client.get(f"/athletes/{aid}/contact").status_code == 404
    page = admin_client.get(f"/athletes/{aid}").text
    assert "data-messenger" not in page and "data-save-contact" not in page


def test_a_coachs_contact(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Схід", [seed.coach.id])
    _assign(admin_client, seed.admin.id, home)
    admin_client.patch(
        "/api/v1/profiles/me", json={"phone": PHONE, "public_email": "public@example.com"}
    )
    base = f"/coaches/{seed.admin.id}"
    every = [f"{base}/contact", f"{base}/contact.vcf"]
    every += [f"/api/v1{base}/contact.vcf", f"/api/v1{base}/contact.svg"]
    card = admin_client.get(every[2]).text
    assert f"TEL;TYPE=CELL:{PHONE}" in card and "public@example.com" in card
    profile = db.scalars(select(UserProfile).where(UserProfile.user_id == seed.admin.id)).one()
    assert exports(db) == [("user_profile", profile.id, "contact vcf")]
    page = admin_client.get(base).text
    assert f'href="https://wa.me/{PHONE[1:]}"' in page and f'href="{base}/contact"' in page
    # A coach who sees the coaches but not their contacts.
    set_level(admin_client, seed, "coach", "read")
    page = coach_client.get(base).text
    assert "data-messenger" not in page and "data-save-contact" not in page
    for path in every:
        assert coach_client.get(path).status_code == 403, path
    set_level(admin_client, seed, "profile", "read")
    for path in every:
        assert coach_client.get(path).status_code == 200, path
    disable_module(admin_client, "profiles")
    for path in every:
        assert admin_client.get(path).status_code == 404, path


@pytest.fixture
def lists(clients: dict[str, TestClient]) -> Iterator[dict[str, TestClient]]:  # noqa: F811
    yield clients


def test_a_contact_of_a_private_list(lists: dict[str, TestClient], db: Session) -> None:
    h = _helper(lists["coach"], organization="Зал «Схід»", position="Лікар", notes="Таємно")
    base = f"/helpers/{h['id']}"
    every = [f"{base}/contact", f"{base}/contact.vcf"]
    every += [f"/api/v1{base}/contact.vcf", f"/api/v1{base}/contact.svg"]
    card = lists["coach"].get(every[2]).text
    assert "N:Коваль;Олена;;;" in card and "ORG:Зал «Схід»" in card and "TITLE:Лікар" in card
    assert "Таємно" not in card
    assert exports(db) == [("helper", h["id"], "contact vcf")]
    for page in ("/helpers", base):
        assert 'href="https://wa.me/380671234567"' in lists["coach"].get(page).text
    # The list is private: other coaches and both administrators do not find the entry.
    for who in ("coach2", "admin", "admin2"):
        for path in every:
            assert lists[who].get(path).status_code == 404, (who, path)
    _share(lists["coach"], _user_id(lists["coach2"]), "read")
    for path in every:
        assert lists["coach2"].get(path).status_code == 200, path
    lists["coach"].post(f"/api/v1/helpers/{h['id']}/archive")
    for path in every:
        assert lists["coach"].get(path).status_code == 404, path
