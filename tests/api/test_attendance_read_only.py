"""Attendance pages for a coach who only reads attendance, and the restore button
(owner's decision Q8-8 of 18.12.2026, roles.md §10.7): at "read" the pages show the
marks as text without any editing control and every save is refused; at "propose" and
"write" they stay as they were; the restore button follows ``may_restore()``."""

from __future__ import annotations

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_admin_rights_followups import _LAYOUT_POSTS, _give, _post_targets
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()
API = "/api/v1/attendance"


def _record(admin: TestClient, member_club: str, marks: dict[str, str]) -> str:
    r = admin.post(
        f"{API}/sessions",
        json={
            "member_club_id": member_club,
            "held_on": TODAY.isoformat(),
            "marks": [{"athlete_id": a, "status": s} for a, s in marks.items()],
            "note": "Тестова нотатка",
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _editing_controls(html: str) -> list[str]:
    """What lets a person change attendance on a page (the layout's own forms aside)."""
    found = [t for t in _post_targets(html) - _LAYOUT_POSTS if "/attendance" in t]
    # The menu's own forms carry the page's address back ("pin" an entry): not a control.
    html = re.sub(r'<input type="hidden" name="next" value="[^"]*">', "", html)
    if re.search(r'<input\b[^>]*type="checkbox"(?![^>]*\bdisabled\b)', html):
        found.append("checkbox")
    for marker in (
        "data-save-bar",
        'name="mark.',
        "/attendance?session=",
        'data-mark="',
        "data-sheet-rest",
    ):
        if marker in html:
            found.append(marker)
    return found


def test_read_coach_sees_the_marks_as_text_and_cannot_save(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Домашній", [seed.coach.id])
    a1 = athlete(admin_client, "Перший", home)
    a2 = athlete(admin_client, "Другий", home)
    sid = _record(admin_client, home, {a1: "present", a2: "excused"})
    set_level(admin_client, seed, "attendance", "read")

    sheet = coach_client.get("/attendance", params={"session": sid})
    assert sheet.status_code == 200, sheet.text
    assert "data-sheet-read-only" in sheet.text and "data-read-only" in sheet.text
    assert _editing_controls(sheet.text) == []
    assert "Перший" in sheet.text and "Поважна причина" in sheet.text
    assert "Тестова нотатка" in sheet.text
    # The count is on the page without a script, and the reader is not told to mark.
    assert "<span data-count-present>1</span> / <span data-count-all>2</span>" in sheet.text
    assert "лише переглядати" in sheet.text and "data-legend" not in sheet.text
    # The sheet of the club and the day shows the same session the same way.
    by_day = coach_client.get("/attendance", params={"club": home})
    assert "data-sheet-read-only" in by_day.text and _editing_controls(by_day.text) == []

    listed = coach_client.get("/attendance/sessions")
    assert listed.status_code == 200
    assert 'class="btn btn-primary" href="/attendance"' not in listed.text
    assert "data-empty-actions" not in listed.text
    detail = coach_client.get(f"/attendance/sessions/{sid}")
    assert detail.status_code == 200
    assert _editing_controls(detail.text) == []
    assert "Перший" in detail.text

    # Every way to save is refused, and nothing changes.
    token = page_csrf(coach_client, "/attendance")
    for path, field in (
        ("mark", {"athlete_id": a1, "status": "absent"}),
        ("mark", {"athlete_id": a1, "status": "none"}),
        ("rest", {"status": "present"}),
        ("note", {"note": "Інша"}),
    ):
        form = {"csrf_token": token, "session": sid, **field}
        r = coach_client.post(f"/attendance/{path}", data=form, follow_redirects=False)
        assert r.status_code == 403, (path, r.text)
    tap = {"day": TODAY.isoformat(), "session": sid, "athlete_id": a1, "status": None}
    assert coach_client.post(f"{API}/marks", json=tap).status_code == 403
    rest = {"day": TODAY.isoformat(), "session": sid, "status": "present"}
    assert coach_client.post(f"{API}/rest", json=rest).status_code == 403
    r = coach_client.post(
        "/attendance",
        data={
            "csrf_token": token,
            "member_club_id": home,
            "held_on": TODAY.isoformat(),
            "session_id": sid,
            f"mark.{a1}": "absent",
        },
        follow_redirects=False,
    )
    assert r.status_code == 403, r.text
    body = {"marks": [{"athlete_id": a1, "status": "absent"}]}
    assert coach_client.patch(f"{API}/sessions/{sid}", json=body).status_code == 403
    new = {"member_club_id": home, "held_on": TODAY.isoformat(), "marks": []}
    assert coach_client.post(f"{API}/sessions", json=new).status_code == 403
    marks = {
        m["athlete_id"]: m["status"]
        for m in admin_client.get(f"{API}/sessions/{sid}").json()["marks"]
    }
    assert marks == {a1: "present", a2: "excused"}


def test_read_coach_sees_no_made_up_marks_before_the_training_is_marked(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Домашній", [seed.coach.id])
    athlete(admin_client, "Перший", home)
    set_level(admin_client, seed, "attendance", "read")
    page = coach_client.get("/attendance", params={"club": home})
    assert page.status_code == 200
    assert "data-row-unmarked" in page.text and "Присутній" not in page.text
    assert "<span data-count-present>0</span> / <span data-count-all>1</span>" in page.text
    assert _editing_controls(page.text) == []


def test_propose_and_write_keep_the_controls(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Домашній", [seed.coach.id])
    a1 = athlete(admin_client, "Перший", home)
    sid = _record(admin_client, home, {a1: "present"})
    for level in ("propose", "write"):
        set_level(admin_client, seed, "attendance", level)
        sheet = coach_client.get("/attendance", params={"session": sid}).text
        assert "data-sheet-read-only" not in sheet and "data-read-only" not in sheet
        assert "/attendance/mark" in _post_targets(sheet)
        assert f'id="m-absent-{a1}"' in sheet  # today's marks need no approval
        detail = coach_client.get(f"/attendance/sessions/{sid}").text
        assert f'href="/attendance?session={sid}"' in detail
        # A coach never deletes, whatever the level.
        assert f"/attendance/sessions/{sid}/delete" not in detail


def test_delete_and_restore_follow_the_rights(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Домашній")
    a1 = athlete(admin_client, "Перший", home)
    sid = _record(admin_client, home, {a1: "present"})
    page = admin_client.get(f"/attendance/sessions/{sid}").text
    assert f"/attendance/sessions/{sid}/delete" in _post_targets(page)
    assert admin_client.delete(f"{API}/sessions/{sid}").status_code == 204

    # The super-administrator restores.
    gone = admin_client.get(f"/attendance/sessions/{sid}").text
    assert "data-session-restore" in gone
    assert f"/attendance/sessions/{sid}/delete" not in gone

    # An administrator whose trash right is "read": no button, and the route refuses.
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    _give(admin_client, deputy_id, "admin.trash", "read")
    deputy = _signed_in(app, "deputy")
    seen = deputy.get(f"/attendance/sessions/{sid}")
    assert seen.status_code == 200
    assert "data-session-restore" not in seen.text
    assert _editing_controls(seen.text) == []
    assert 'id="danger-h"' not in seen.text
    token = page_csrf(deputy, "/attendance")
    r = deputy.post(
        f"/attendance/sessions/{sid}/restore", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 403
    # With "write" the button is there and works.
    _give(admin_client, deputy_id, "admin.trash", "write")
    assert "data-session-restore" in deputy.get(f"/attendance/sessions/{sid}").text
    r = deputy.post(
        f"/attendance/sessions/{sid}/restore", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert admin_client.get(f"{API}/sessions/{sid}").json()["deleted"] is False


def test_the_code_card_offers_renewal_only_to_whoever_may_renew(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Домашній", [seed.coach.id])
    aid = portal_athlete(admin_client, "Картковий", _born(20), home)
    set_level(admin_client, seed, "athlete.contacts", "read")
    for level, renews in (("read", False), ("propose", False), ("write", True)):
        set_level(admin_client, seed, "attendance", level)
        card = coach_client.get(f"/attendance/codes/{aid}")
        assert card.status_code == 200, (level, card.text)
        assert ("data-code-renew" in card.text) is renews, level
        expected = 200 if renews else 403
        assert coach_client.post(f"{API}/codes/{aid}/renew").status_code == expected, level
