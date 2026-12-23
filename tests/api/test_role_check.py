"""What the joint check of every role on a phone found (release 1.4.0): a link nobody may
follow, a journal of ten screens, words that promise what a person cannot do."""

from __future__ import annotations

import re
from datetime import timedelta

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
