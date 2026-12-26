"""Athlete profile: copy buttons and messenger links, the Telegram section, and a CSV of
one athlete or of a personal selection with chosen columns."""

from __future__ import annotations

import csv
import io

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.athletes.models import Athlete
from app.modules.telegram_hub.models import TgConversation, TgLinkCode
from tests.api.conftest_b import athlete
from tests.api.test_athletes import ADULT
from tests.conftest import Seed, page_csrf


def contact(db: Session, athlete_id: str) -> Athlete:
    a = db.get(Athlete, athlete_id)
    assert a is not None
    a.patronymic = "Іванович"
    a.phone, a.email = "+380671112233", "petro@example.com"
    a.emergency_name, a.emergency_phone = "Мама", "+380501112233"
    db.commit()
    return a


def header(csv: bytes) -> list[str]:
    return csv.decode("utf-8-sig").split("\r\n")[0].split(";")


def test_profile_has_copy_buttons_and_messenger_links(
    admin_client: TestClient, db: Session
) -> None:
    aid = athlete(admin_client, "Копієнко", None, first="Петро")
    contact(db, aid)
    page = admin_client.get(f"/athletes/{aid}").text
    assert 'data-copy="Копієнко Петро Іванович"' in page  # the whole name at once
    assert 'data-copy="+380671112233"' in page and 'data-copy="petro@example.com"' in page
    assert 'aria-label="Копіювати: Електронна пошта"' in page
    assert 'class="copy-value min-w-0 break-words text-accent-700' in page  # one click selects it
    assert 'href="https://t.me/+380671112233"' in page
    assert 'href="viber://chat?number=%2B380671112233"' in page
    assert 'href="https://t.me/+380501112233"' in page  # the guardian's number too
    assert 'data-copied-message="' in page


def test_telegram_section_says_whether_the_bot_can_write(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    aid = athlete(admin_client, "Зв'язко", None)
    contact(db, aid)
    page = admin_client.get(f"/athletes/{aid}").text
    assert page.count("data-tg-not-linked") == 2 and page.count("data-tg-code") == 2
    assert "data-tg-write" not in page
    conv = TgConversation(
        club_id=seed.club.id, chat_id="901", name="Мама", entity_type="guardian", entity_id=aid
    )
    db.add(conv)
    db.commit()
    page = admin_client.get(f"/athletes/{aid}").text
    assert f'href="/telegram?c={conv.id}"' in page
    assert page.count("data-tg-not-linked") == 1  # the athlete is still not linked
    token = page_csrf(admin_client, f"/athletes/{aid}")
    r = admin_client.post(
        "/telegram/link-codes",
        data={"csrf_token": token, "entity_type": "athlete", "entity_id": aid},
    )
    code = db.scalars(select(TgLinkCode.code)).one()
    shown = "-".join(code[i : i + 4] for i in range(0, 16, 4))
    assert r.status_code == 200 and f"/start {shown}" in r.text
    assert f'data-copy="/start {code}"' in r.text  # the code is copied with its command


def test_csv_of_one_athlete_with_chosen_columns(admin_client: TestClient, db: Session) -> None:
    aid = athlete(admin_client, "Одинак", None, first="Олег")
    contact(db, aid)
    athlete(admin_client, "Інший", None)
    page = admin_client.get(f"/athletes/csv?a={aid}")
    assert page.status_code == 200 and "Одинак" in page.text and "Інший" not in page.text
    token = page_csrf(admin_client, f"/athletes/csv?a={aid}")
    r = admin_client.post(
        "/athletes/csv",
        data={"csrf_token": token, "a": aid, "columns": ["last_name", "phone", "nope"]},
    )
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
    assert "athlete-" in r.headers["content-disposition"]
    lines = r.content.decode("utf-8-sig").strip().split("\r\n")
    assert len(header(r.content)) == 2 and len(lines) == 2
    assert "Одинак" in lines[1] and "Олег" not in lines[1] and "380" in lines[1]
    # The choice is remembered for the next file.
    again = admin_client.get(f"/athletes/csv?a={aid}").text
    assert 'value="phone" checked' in again and 'value="first_name" checked' not in again
    log = db.scalars(select(AuditLog).where(AuditLog.action == "export")).one()
    assert log.entity_id == aid and "rows=1 columns=2" in (log.summary or "")
    # Nothing chosen: the page comes back with an error instead of an empty file.
    r = admin_client.post("/athletes/csv", data={"csrf_token": token, "a": aid})
    assert r.status_code == 422


def test_selection_collects_athletes_from_profiles(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    first = athlete(admin_client, "Яковенко", None)
    second = athlete(admin_client, "Абрамов", None)
    athlete(admin_client, "Зайвий", None)
    profile = admin_client.get(f"/athletes/{first}").text
    assert "data-csv-add" in profile and "data-csv-selection" not in profile
    token = page_csrf(admin_client, f"/athletes/{first}")
    for aid in (first, second, first):  # adding twice keeps one row
        r = admin_client.post(
            f"/athletes/{aid}/csv-selection", data={"csrf_token": token}, follow_redirects=False
        )
        assert r.status_code == 303 and r.headers["location"] == f"/athletes/{aid}"
    profile = admin_client.get(f"/athletes/{first}").text
    assert "data-csv-remove" in profile and "data-csv-selection" in profile

    page = admin_client.get("/athletes/csv").text
    assert "Яковенко" in page and "Абрамов" in page and "Зайвий" not in page
    r = admin_client.post(
        "/athletes/csv", data={"csrf_token": token, "columns": ["last_name", "first_name"]}
    )
    assert "athletes-selection-" in r.headers["content-disposition"]
    lines = r.content.decode("utf-8-sig").strip().split("\r\n")
    assert [x.split(";")[0] for x in lines[1:]] == ["Яковенко", "Абрамов"]  # as picked

    # The selection is personal, and needs the export permission.
    assert coach_client.get("/api/v1/athletes/selection").status_code == 403
    assert coach_client.get("/athletes/csv").status_code == 403
    assert "data-csv-add" not in coach_client.get(f"/athletes/{first}").text
    api = admin_client.get("/api/v1/athletes/selection").json()
    assert api["count"] == 2 and [a["id"] for a in api["athletes"]] == [first, second]
    keys = {c["key"] for c in admin_client.get("/api/v1/athletes/selection/columns").json()}
    assert {"last_name", "phone"} <= keys
    r = admin_client.get("/api/v1/athletes/selection/export.csv", params={"columns": ["last_name"]})
    assert r.status_code == 200 and len(r.content.decode("utf-8-sig").strip().split("\r\n")) == 3
    assert admin_client.get("/api/v1/athletes/selection/export.csv").status_code == 422
    assert admin_client.put("/api/v1/athletes/selection/nope").status_code == 404

    # A deleted athlete leaves the selection; removing and clearing work.
    admin_client.delete(f"/api/v1/athletes/{second}")
    assert admin_client.get("/api/v1/athletes/selection").json()["count"] == 1
    r = admin_client.post(
        f"/athletes/{first}/csv-selection/remove",
        data={"csrf_token": token, "next": "csv"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/athletes/csv"
    assert "data-csv-empty" in admin_client.get("/athletes/csv").text
    r = admin_client.post("/athletes/csv", data={"csrf_token": token, "columns": ["last_name"]})
    assert r.status_code == 422
    admin_client.put(f"/api/v1/athletes/selection/{first}")
    assert admin_client.delete("/api/v1/athletes/selection").json()["count"] == 0


def test_consent_for_adults_and_the_printable_form(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    """One consent for records and publications: adults can record it too, and the form
    is printed with the athlete (and for a minor the guardian) filled in."""
    adult = athlete(admin_client, "Дорослий", None, first="Андрій")
    assert 'name="consent_given"' in admin_client.get(f"/athletes/{adult}/edit").text
    r = admin_client.patch(f"/api/v1/athletes/{adult}", json={"consent_given": True})
    assert r.status_code == 200 and r.json()["consent_given"] is True, r.text
    page = admin_client.get(f"/athletes/{adult}").text
    assert "data-consent-form" in page and "Згода: наявна" in page
    form = admin_client.get(f"/athletes/{adult}/consent-form")
    assert form.status_code == 200 and "Дорослий Андрій" in form.text
    assert "Я, спортсмен, зазначений вище," in form.text and "публікацію імені" in form.text

    minor = athlete(admin_client, "Малий", None)
    a = contact(db, minor)
    a.birth_date = a.birth_date.replace(year=2015)
    a.emergency_relationship = "мати"
    db.commit()
    form = admin_client.get(f"/athletes/{minor}/consent-form").text
    assert "Я, Мама, законний представник (мати)" in form
    # Documents are hidden from a coach by default: no form either.
    assert coach_client.get(f"/athletes/{minor}/consent-form").status_code == 403


def test_parents_phones_column_keeps_the_places(admin_client: TestClient) -> None:
    parents = [
        {"name": "Олена", "relation": "mother"},
        {"name": "Петро", "relation": "father", "phone": "067 111 22 33"},
    ]
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": parents}).json()["id"]
    token = page_csrf(admin_client, f"/athletes/csv?a={aid}")
    r = admin_client.post(
        "/athletes/csv",
        data={"csrf_token": token, "a": aid, "columns": ["parents", "parents_phone"]},
    )
    assert r.status_code == 200, r.text
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))
    names, phones = rows[1][:2]
    assert names == "Олена (Мати); Петро (Батько)"
    assert phones.startswith(", ") and phones.endswith("67 111 2233")
