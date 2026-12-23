"""Club page: everyone signed in reads it, only administrators edit it; links are
normalised and only http(s) is accepted; the club can be renamed; module gate."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Club
from tests.api.conftest_b import disable_module, nav_hrefs
from tests.conftest import Seed, page_csrf

FULL = {
    "name": "Гарда",
    "about": "Клуб єдиноборств.\nММА і грепплінг.",
    "history": "Заснований 2015 року.",
    "address": "м. Львів, вул. Спортивна, 5",
    "phone": "+380 (67) 123-45-67",
    "phone2": "",
    "email": "club@example.org",
    "website": "garda.example.org",
    "telegram": "@garda_club",
    "instagram": "@garda.club",
    "facebook": "https://facebook.com/garda",
    "youtube": "",
    "viber": "+380671234567",
    "contacts": [
        {"name": "Олег", "role": "Запис у клуб", "phone": "+380501112233"},
        {"name": "", "role": "", "phone": ""},
    ],
}


def test_page_is_empty_until_an_admin_fills_it(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    assert "/club" in nav_hrefs(coach_client)
    page = coach_client.get("/club")
    assert page.status_code == 200 and "data-club-edit" not in page.text
    assert "data-club-row" not in page.text
    assert "data-club-edit" in admin_client.get("/club").text
    out = coach_client.get("/api/v1/club").json()
    assert out["about"] == "" and out["contacts"] == [] and out["can_edit"] is False


def test_admin_saves_and_everyone_reads(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    r = admin_client.put("/api/v1/club", json=FULL)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["website"] == "https://garda.example.org"
    assert out["telegram"] == "https://t.me/garda_club"
    assert out["instagram"] == "https://www.instagram.com/garda.club"
    # A dotted handle without "@" is still a profile, not somebody else's site.
    dotted = admin_client.put("/api/v1/club", json={**FULL, "instagram": "garda.club"}).json()
    assert dotted["instagram"] == "https://www.instagram.com/garda.club"
    assert out["contacts"] == [{"name": "Олег", "role": "Запис у клуб", "phone": "+380501112233"}]
    assert out["name"] == "Гарда" and out["can_edit"] is True
    db.expire_all()
    assert db.get(Club, seed.club.id).name == "Гарда"  # type: ignore[union-attr]
    renamed = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "club", AuditLog.action == "update")
    ).all()
    assert len(renamed) == 1 and renamed[0].changes["name"][1] == "Гарда"

    html = coach_client.get("/club").text
    assert "Клуб єдиноборств." in html and "Заснований 2015 року." in html
    assert 'href="tel:+380671234567"' in html
    assert 'data-copy="+380671234567"' in html
    assert 'data-copy="+380501112233"' in html
    assert 'href="mailto:club@example.org"' in html
    assert 'href="https://t.me/garda_club"' in html
    assert 'href="viber://chat?number=%2B380671234567"' in html
    assert html.count("data-club-person") == 1
    # The sidebar shows the new name too.
    assert "Гарда" in coach_client.get("/").text
    # Saving the same data again changes nothing and renames nothing.
    assert admin_client.put("/api/v1/club", json=FULL).status_code == 200
    db.expire_all()
    again = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "club", AuditLog.action == "update")
    ).all()
    assert len(again) == 1
    page_rows = db.scalars(select(AuditLog).where(AuditLog.entity_type == "club_info")).all()
    assert [a.action for a in page_rows] == ["create"]


def test_the_club_numbers_are_dialled_in_the_international_form(admin_client: TestClient) -> None:
    body = {**FULL, "phone": "+380 (0) 67 123 45 67", "viber": "067 123 45 67"}
    assert admin_client.put("/api/v1/club", json=body).status_code == 200
    html = admin_client.get("/club").text
    assert 'href="tel:+380671234567"' in html and "+3800" not in html
    assert 'href="viber://chat?number=%2B380671234567"' in html


def test_only_admins_edit(coach_client: TestClient) -> None:
    assert coach_client.put("/api/v1/club", json=FULL).status_code == 403
    assert coach_client.get("/club/edit").status_code == 403
    token = page_csrf(coach_client, "/club")
    r = coach_client.post("/club/edit", data={"name": "X", "csrf_token": token})
    assert r.status_code == 403


def test_validation(admin_client: TestClient) -> None:
    def errors(**over: object) -> dict[str, str]:
        r = admin_client.put("/api/v1/club", json={**FULL, **over})
        assert r.status_code == 422, r.text
        body = r.json()
        return dict(body.get("errors") or body["detail"]["errors"])

    assert errors(name="  ") == {"name": "clubinfo.error.name"}
    assert errors(email="not-an-email") == {"email": "clubinfo.error.email"}
    assert errors(email='a"b<script>@x.com') == {"email": "clubinfo.error.email"}
    assert errors(phone="call me") == {"phone": "clubinfo.error.phone"}
    # Only http(s) links are stored: nothing that could run as a script.
    for bad in (
        "javascript:alert(1)",
        "javascript:alert(document.domain)",
        "JaVaScRiPt://a.b/%0aalert(1)",
        "vbscript:msgbox(1).x",
        "mailto:club@example.org",
        "data:text/html,x",
        "ftp://example.org/x",
        "https://garda.example.org@evil.example/x",
        "https://exa mple.org",
        "no dots",
    ):
        assert errors(website=bad) == {"website": "clubinfo.error.link"}, bad
    assert errors(instagram="instagram.com") == {"instagram": "clubinfo.error.link"}
    assert errors(viber="(((((") == {"viber": "clubinfo.error.phone"}
    assert errors(contacts=[{"name": "", "role": "Запис", "phone": ""}]) == {
        "contacts": "clubinfo.error.contact"
    }
    many = [{"name": f"P{i}", "role": "", "phone": ""} for i in range(9)]
    assert errors(contacts=many) == {"contacts": "clubinfo.error.contacts_many"}
    # Nothing was saved by the rejected requests.
    assert admin_client.get("/api/v1/club").json()["about"] == ""


def test_web_form_roundtrip(admin_client: TestClient) -> None:
    form = admin_client.get("/club/edit")
    assert form.status_code == 200
    assert form.text.count("data-club-contact-row") == 2  # two empty rows to start with
    token = page_csrf(admin_client, "/club/edit")
    data = {
        "csrf_token": token,
        "name": "Гарда",
        "about": "Про нас",
        "website": "javascript:alert(1)",
        "contact_name": ["Олег", ""],
        "contact_role": ["Запис", ""],
        "contact_phone": ["+380501112233", ""],
    }
    bad = admin_client.post("/club/edit", data=data)
    assert bad.status_code == 422
    assert 'value="javascript:alert(1)"' in bad.text and "field-error" in bad.text
    assert 'href="javascript:' not in bad.text
    data["website"] = "garda.example.org"
    ok = admin_client.post("/club/edit", data=data, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/club"
    page = admin_client.get("/club").text
    assert 'href="https://garda.example.org"' in page and "Олег" in page
    # One filled row + two empty ones on the next edit.
    assert admin_client.get("/club/edit").text.count("data-club-contact-row") == 3


def test_module_can_be_switched_off(admin_client: TestClient, coach_client: TestClient) -> None:
    disable_module(admin_client, "clubinfo")
    assert "/club" not in nav_hrefs(coach_client)
    assert coach_client.get("/club").status_code == 404
    assert coach_client.get("/api/v1/club").status_code == 404


def test_only_people_to_contact_and_a_revived_row(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.db import utcnow
    from app.modules.clubinfo.models import ClubInfo

    only_people = {"name": "Garda", "contacts": [{"name": "Олег", "role": "", "phone": ""}]}
    assert admin_client.put("/api/v1/club", json=only_people).status_code == 200
    html = admin_client.get("/club").text
    assert "data-club-person" in html and "club-contacts" not in html
    # A soft-deleted row is hidden, and saving revives it instead of inserting a second one.
    row = db.scalar(select(ClubInfo).where(ClubInfo.club_id == seed.club.id))
    assert row is not None
    row.deleted_at = utcnow()
    db.commit()
    assert admin_client.get("/api/v1/club").json()["contacts"] == []
    assert admin_client.put("/api/v1/club", json=only_people).status_code == 200
    assert len(admin_client.get("/api/v1/club").json()["contacts"]) == 1
