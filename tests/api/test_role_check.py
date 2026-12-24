"""What the joint check of every role on a phone found (release 1.4.0): a link nobody may
follow, a journal of ten screens, words that promise what a person cannot do."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.web.paging import PAGE_ROWS
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_groups import _group, _slot
from tests.conftest import Seed, club_day

ROW = re.compile(r'href="(/attendance/sessions/[0-9A-Z]{26})"')
REPORT = "/reports?ds=athletes&amp;f.attendance_no_visits"


def _trainings(admin: TestClient, home: str, kid: str, count: int) -> None:
    for back in range(count):
        day = (club_day() - timedelta(days=back)).isoformat()
        marks = [{"athlete_id": kid, "status": "present"}]
        body = {"member_club_id": home, "held_on": day, "marks": marks}
        r = admin.post("/api/v1/attendance/sessions", json=body)
        assert r.status_code in (200, 201), r.text


def test_the_journal_comes_in_pages_and_keeps_the_filter(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    _trainings(admin_client, home, athlete(admin_client, "Журнальний", home), PAGE_ROWS + 3)
    first = admin_client.get(f"/attendance/sessions?club={home}").text
    second = admin_client.get(f"/attendance/sessions?club={home}&page=2").text
    assert len(ROW.findall(first)) == PAGE_ROWS and len(ROW.findall(second)) == 3
    assert not set(ROW.findall(first)) & set(ROW.findall(second))
    assert f"/attendance/sessions?club={home}&amp;page=2" in first
    everything = admin_client.get("/attendance/sessions?page=all").text
    assert len(ROW.findall(everything)) == PAGE_ROWS + 3


def test_the_home_block_links_to_a_report_only_who_may_open_it(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    helper_id = _staff(admin_client, db, "helper", "assistant")
    club(admin_client, "Північ", [helper_id, seed.coach.id])
    set_level(admin_client, seed, "attendance", "read")
    set_level(admin_client, seed, "report", "read")
    helper = _signed_in(app, "helper")
    page = helper.get("/?home=1").text
    assert "data-absent" in page and REPORT not in page
    assert helper.get("/reports").status_code == 403
    assert REPORT in coach_client.get("/?home=1").text
    # Hidden from the coaches by the administrator: the page answers 404, no link either.
    hide = {"element": "nav:/reports", "user_id": "*", "visible": False}
    assert admin_client.put("/api/v1/admin/interface", json=hide).status_code == 204
    page = coach_client.get("/?home=1").text
    assert "data-absent" in page and REPORT not in page
    assert REPORT in admin_client.get("/?home=1").text


def test_the_schedule_promises_the_marks_only_who_may_set_them(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    desk = _staff(admin_client, db, "desk", "reception")
    helper_id = _staff(admin_client, db, "helper", "assistant")
    home = club(admin_client, "Північ", [desk, helper_id])
    _slot(admin_client, _group(admin_client, home, "Діти")["id"])
    promise = "відкривається відмітка відвідуваності"
    page = _signed_in(app, "desk").get("/schedule").text
    assert "Діти" in page and "data-mark>" not in page and promise not in page
    page = _signed_in(app, "helper").get("/schedule").text
    assert "data-mark>" in page and promise in page


def test_a_coach_reads_no_words_about_the_server(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "telegram", "read")
    page = coach_client.get("/telegram")
    assert page.status_code == 200
    assert "data-tg-no-bot" in page.text and "змінних середовища" not in page.text
    assert "змінних середовища" in admin_client.get("/telegram").text


def test_no_menu_entry_for_a_page_that_only_refuses(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    entry = 'href="/exchange"'
    set_level(admin_client, seed, "exchange", "read")
    assert entry not in coach_client.get("/me").text
    # An old bookmark still opens and explains.
    assert "немає права" in coach_client.get("/exchange/import").text
    set_level(admin_client, seed, "exchange", "write")
    assert entry in coach_client.get("/me").text


def test_no_link_to_the_settings_an_administrator_may_not_open(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    link = 'href="/admin/options#'
    _staff(admin_client, db, "deputy", "admin")
    with _signed_in(app, "deputy") as deputy:
        assert deputy.get("/admin/options").status_code == 403
        for path in ("/admin/trash", "/club/edit"):
            page = deputy.get(path)
            assert page.status_code == 200, path
            assert link not in page.text, path
            assert link in admin_client.get(path).text, path


def test_a_refused_page_offers_no_help_that_is_refused_too(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    helper_id = _staff(admin_client, db, "helper", "assistant")
    kid = athlete(admin_client, "Закритий", club(admin_client, "Північ", [helper_id]))
    helper = _signed_in(app, "helper")
    page = helper.get(f"/messages/{kid}")
    assert page.status_code == 403 and helper.get("/help/messages").status_code == 404
    assert "/help/messages" not in page.text and 'href="/help"' in page.text


def test_the_delivery_log_names_the_notices_of_the_cabinet(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    db.add(
        Delivery(
            club_id=seed.club.id,
            kind="my.club_reply",
            channel="in_app",
            recipient=seed.coach.id,
            title="Відповідь",
            dedup_key="role-check",
        )
    )
    db.commit()
    page = admin_client.get("/admin/notifications").text
    assert "notifications.kind.my" not in page and "<p>Клуб відповів у повідомленнях</p>" in page


def _row(html: str, row_id: str) -> tuple[bool, bool]:
    """A row of the athlete form: is it open, does its line say that it holds something."""
    head = re.search(rf'<details id="{row_id}"([^>]*)>(.*?)</summary>', html, re.DOTALL)
    assert head, row_id
    mark = re.search(r"<span[^>]*data-fold-filled([^>]*)>", head[2])
    assert mark, row_id
    return head[1].endswith(" open") or " open " in head[1], "hidden" not in mark[1]


ROWS = ("g-emergency", "parents", "g-more", "g-docs", "g-identity", "g-notes")


def test_the_athlete_form_is_short_and_its_rows_say_what_they_hold(
    admin_client: TestClient,
) -> None:
    home = club(admin_client, "Дім")
    new = admin_client.get("/athletes/new").text
    assert {r: _row(new, r) for r in (*ROWS, "g-weight")} == dict.fromkeys(
        (*ROWS, "g-weight"), (False, False)
    )
    # The name, the birth date, the club and the contacts are not in a row.
    first = new.split("data-form-parts", 1)[0]
    for field in ("last_name", "first_name", "birth_date", "member_club", "phone", "email"):
        assert f'id="f-{field}"' in first, field
    kid = athlete(admin_client, "Заповнений", home)
    body = {"notes": "Лівша", "id_doc_number": "000111222", "status": "paused"}
    assert admin_client.patch(f"/api/v1/athletes/{kid}", json=body).status_code == 200
    edit = admin_client.get(f"/athletes/{kid}/edit").text
    assert {r for r in ROWS if _row(edit, r)[1]} == {"g-more", "g-identity", "g-notes"}
    assert not any(_row(edit, r)[0] for r in ROWS)


def test_a_row_of_the_athlete_form_with_an_error_or_a_required_field_is_open(
    admin_client: TestClient,
) -> None:
    body = {"last_name": "Рядковий", "first_name": "Тест", "birth_date": "1995-05-05"}
    r = admin_client.post(
        "/athletes/new", data=body | {"id_doc_number": "1" * 40, "notes": "Лівша"}
    )
    assert r.status_code == 422
    assert [row for row in ROWS if _row(r.text, row)[0]] == ["g-identity"]
    assert _row(r.text, "g-notes") == (False, True) and ">Лівша</textarea>" in r.text
    # A minor: whom to call and the parents are required, so both stand open.
    minor = body | {"birth_date": (club_day() - timedelta(days=3650)).isoformat()}
    r = admin_client.post("/athletes/new", data=minor)
    assert r.status_code == 422
    assert [row for row in ROWS if _row(r.text, row)[0]] == ["g-emergency", "parents"]


def test_the_form_of_a_new_tournament_waits_folded_and_opens_with_its_errors(
    admin_client: TestClient,
) -> None:
    row = re.compile(r'<details id="new-t"[^>]*>')
    # Nothing is listed yet: the form is what the page is for.
    assert row.findall(admin_client.get("/tournaments").text)[0].count(" open") == 1
    day = (club_day() + timedelta(days=9)).isoformat()
    made = admin_client.post("/api/v1/tournaments", json={"name": "Кубок", "starts_on": day})
    assert made.status_code == 201, made.text
    page = admin_client.get("/tournaments").text
    assert " open" not in row.findall(page)[0] and 'href="#new-t"' in page
    r = admin_client.post("/tournaments", data={"name": "Без дати", "starts_on": ""})
    assert r.status_code == 422 and " open" in row.findall(r.text)[0]
    assert 'value="Без дати"' in r.text and 'href="#new-start"' in r.text


def test_one_state_has_one_word(admin_client: TestClient) -> None:
    """The insurance said «Спливає» where the certificates and memberships say «Закінчується»."""
    app_dir = Path(__file__).parents[2] / "app"
    texts = [*app_dir.rglob("locale/uk.json"), *app_dir.rglob("help/**/*.md")]
    assert len(texts) > 30
    assert [p.name for p in texts if "сплива" in p.read_text(encoding="utf-8").lower()] == []
    assert "Закінчуються" in admin_client.get("/insurance").text


def test_a_row_of_the_team_stays_open_after_a_change_and_its_boxes_fill_the_cell(
    admin_client: TestClient,
) -> None:
    kid = athlete(admin_client, "Командний", club(admin_client, "Дім"))
    day = (club_day() + timedelta(days=9)).isoformat()
    team = admin_client.post("/api/v1/teams", json={"name": "Виїзд", "starts_on": day}).json()["id"]
    added = admin_client.post(f"/api/v1/teams/{team}/members", json={"athlete_ids": [kid]}).json()
    member = added["roster"]["members"][0]["id"]
    toggle = re.compile(r'<details class="row-toggle"[^>]*>')
    page = admin_client.get(f"/teams/{team}").text
    assert toggle.findall(page) == ['<details class="row-toggle">']
    assert page.count("data-cell-box") == 2
    r = admin_client.post(
        f"/teams/{team}/members/{member}",
        data={"flags": "1", "travels": "1"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200 and toggle.findall(r.text) == ['<details class="row-toggle" open>']
