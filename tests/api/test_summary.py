"""Monthly summary («Підсумок місяця», N3): the page, the API, the access rules and the
letter of the 1st. The club's clock is held at 08:30 of 1 March 2026 in Kyiv, so the
default month is February 2026; the rows are dated by hand around its borders."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from app.core import clock, options, timezones
from app.core.config import Settings
from app.core.db import get_db
from app.core.i18n import get_translator
from app.core.ids import new_id
from app.core.jobs import collect_jobs
from app.core.models import AuditLog, Club, Role, User
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.models import Athlete
from app.modules.notifications.models import Delivery, NotificationPref
from app.modules.notifications.outgoing import TEST_OUTBOX
from app.modules.notifications.settings import get_notify_settings
from app.modules.summary import delivery
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_membership import _membership, _plan
from tests.conftest import (
    COACH_PASSWORD,
    TEST_MODULES,
    Seed,
    add_user,
    make_settings,
    web_login,
)

SUMMARY_MODULE = "app.modules.summary"
# Until the module is in the default list, the tests of this file install it themselves.
MODULES = TEST_MODULES if SUMMARY_MODULE in TEST_MODULES else [*TEST_MODULES, SUMMARY_MODULE]
PUBLIC = "https://club.example"
APP_PASSWORD = "abcd efgh ijkl mnop"

# 08:30 of 1 March 2026 in Kyiv (UTC+2): February is the previous full month.
NOW = datetime(2026, 3, 1, 6, 30, tzinfo=UTC)
FEB = "2026-02"
JAN = "2026-01"
# Moments around the borders of February in Kyiv.
FEB_START = datetime(2026, 1, 31, 22, 0, tzinfo=UTC)  # 1 Feb 00:00 Kyiv
FEB_END = datetime(2026, 2, 28, 22, 0, tzinfo=UTC)  # 1 Mar 00:00 Kyiv
LONG_AGO = datetime(2025, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path: Path, template_db: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    return make_settings(data_dir, modules=MODULES, public_url=PUBLIC)


@pytest.fixture(autouse=True)
def _first_of_march(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The clock at 08:30 of 1 March in Kyiv, whatever the machine's own ``.env`` says."""
    monkeypatch.setattr(clock, "_utcnow", lambda: NOW)
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone="Europe/Kyiv"))
    options.reset_cache()
    TEST_OUTBOX.clear()
    get_notify_settings.cache_clear()
    yield
    TEST_OUTBOX.clear()
    get_notify_settings.cache_clear()
    options.reset_cache()


# ---- helpers --------------------------------------------------------------------------------


def _club_since(db: Session, club_id: str, moment: datetime = LONG_AGO) -> None:
    db.execute(update(Club).where(Club.id == club_id).values(created_at=moment))
    db.commit()


def _created(db: Session, athlete_id: str, moment: datetime) -> None:
    db.execute(update(Athlete).where(Athlete.id == athlete_id).values(created_at=moment))
    db.commit()


def _status(
    db: Session, club_id: str, athlete_id: str, before: str, after: str, moment: datetime
) -> None:
    """A change of the status, as the change log keeps it, at a moment of our choice."""
    db.add(
        AuditLog(
            id=new_id(),
            club_id=club_id,
            action="update",
            entity_type="athlete",
            entity_id=athlete_id,
            changes={"status": [before, after]},
            created_at=moment,
        )
    )
    db.execute(update(Athlete).where(Athlete.id == athlete_id).values(status=after))
    db.commit()


def _summary(client: TestClient, month: str = "") -> dict[str, Any]:
    r = client.get("/api/v1/summary", params={"month": month} if month else None)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _section(s: dict[str, Any], key: str) -> dict[str, Any] | None:
    found = [x["data"] for x in s["sections"] if x["key"] == key]
    return found[0] if found else None


def _keys(s: dict[str, Any]) -> list[str]:
    return [x["key"] for x in s["sections"]]


def _session_of(client: TestClient, member_club: str, day: date, marks: dict[str, str]) -> None:
    body = {
        "member_club_id": member_club,
        "held_on": day.isoformat(),
        "marks": [{"athlete_id": a, "status": st} for a, st in marks.items()],
    }
    r = client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code in (200, 201), r.text


def _pay(client: TestClient, membership_id: str, amount: str, on: date) -> None:
    body = {"amount": amount, "paid_on": on.isoformat(), "method": "cash"}
    r = client.post(f"/api/v1/membership/{membership_id}/payments", json=body)
    assert r.status_code == 201, r.text


def _world(admin: TestClient, db: Session, seed: Seed) -> dict[str, str]:
    """Two member clubs; the coach works with «Північ» only."""
    _club_since(db, seed.club.id)
    north = club(admin, "Північ", [seed.coach.id])
    south = club(admin, "Південь")
    ids = {"north": north, "south": south}
    for name, home in (("Андрієнко", north), ("Бойко", north), ("Василенко", south)):
        a = athlete(admin, name, home)
        _created(db, a, LONG_AGO)
        ids[name] = a
    return ids


# ---- athletes: active, new, left at the borders of the month in the club's zone -------------


def test_athletes_counted_at_month_borders_in_the_club_zone(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    north = w["north"]
    # New: the first minutes of February in Kyiv are still 31 January in UTC.
    early = athlete(admin_client, "Ранній", north)
    _created(db, early, datetime(2026, 1, 31, 22, 30, tzinfo=UTC))
    late = athlete(admin_client, "Пізній", north)
    _created(db, late, datetime(2026, 2, 28, 21, 30, tzinfo=UTC))  # 23:30 on 28 Feb
    march = athlete(admin_client, "Березневий", north)
    _created(db, march, datetime(2026, 2, 28, 22, 30, tzinfo=UTC))  # 00:30 on 1 March
    january = athlete(admin_client, "Січневий", north)
    _created(db, january, datetime(2026, 1, 31, 21, 30, tzinfo=UTC))  # 23:30 on 31 Jan
    # Left: 23:30 of 31 January in Kyiv is January; 00:30 of 1 February is February.
    _status(
        db,
        seed.club.id,
        w["Андрієнко"],
        "active",
        "left",
        datetime(2026, 1, 31, 21, 30, tzinfo=UTC),
    )
    _status(
        db, seed.club.id, w["Бойко"], "active", "left", datetime(2026, 1, 31, 22, 30, tzinfo=UTC)
    )
    # A pause in February: not active at its end, not "left" either.
    _status(
        db, seed.club.id, w["Василенко"], "active", "paused", datetime(2026, 2, 10, 9, tzinfo=UTC)
    )

    s = _summary(admin_client)
    assert s["month"] == FEB and s["previous"] == JAN and not s["empty"]
    a = _section(s, "athletes")
    assert a is not None
    assert a["new"] == {"value": 2, "previous": 1, "change": 1}
    assert a["left"] == {"value": 1, "previous": 1, "change": 0}
    # End of February: the early and the late newcomer, January's newcomer.
    assert a["active"]["value"] == 3
    # End of January: the three of long ago (one left at 23:30 of the last day) and the
    # January newcomer.
    assert a["active"]["previous"] == 3
    assert a["links"] == {
        "active": "/athletes?status=active",
        "new": "/athletes",
        "trial_new": "/trials?from=2026-02-01&to=2026-02-28&newcomers=1",
        "left": "/athletes?status=left&left=1",
    }
    # Nobody came through a trial: the second figure is 0, not hidden.
    assert a["trial_new"] == {"value": 0, "previous": 0, "change": 0}

    jan = _section(_summary(admin_client, JAN), "athletes")
    assert jan is not None and jan["new"]["value"] == 1 and jan["left"]["value"] == 1
    assert jan["links"]["trial_new"] == "/trials?from=2026-01-01&to=2026-01-31&newcomers=1"


def test_a_status_changed_back_later_is_read_from_the_change_log(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    # Left in February and came back in March: at the end of February not active.
    _status(db, seed.club.id, w["Бойко"], "active", "left", datetime(2026, 2, 5, 10, tzinfo=UTC))
    _status(db, seed.club.id, w["Бойко"], "left", "active", datetime(2026, 3, 1, 5, tzinfo=UTC))
    a = _section(_summary(admin_client), "athletes")
    assert a is not None
    assert a["active"] == {"value": 2, "previous": 3, "change": -1}
    assert a["left"]["value"] == 1


def test_another_club_is_never_counted(admin_client: TestClient, db: Session, seed: Seed) -> None:
    w = _world(admin_client, db, seed)
    other = Club(name="Інший клуб", slug="other-club", created_at=LONG_AGO)
    db.add(other)
    db.flush()
    stranger = Athlete(
        club_id=other.id,
        first_name="Чужий",
        last_name="Спортсмен",
        birth_date=date(2000, 1, 1),
        created_at=datetime(2026, 2, 10, tzinfo=UTC),
    )
    db.add(stranger)
    db.commit()
    _status(db, other.id, stranger.id, "active", "left", datetime(2026, 2, 11, tzinfo=UTC))
    # Even a change log row of our athlete written under the other club is not ours.
    db.add(
        AuditLog(
            id=new_id(),
            club_id=other.id,
            action="update",
            entity_type="athlete",
            entity_id=w["Бойко"],
            changes={"status": ["active", "left"]},
            created_at=datetime(2026, 2, 12, tzinfo=UTC),
        )
    )
    db.commit()
    a = _section(_summary(admin_client), "athletes")
    assert a is not None
    assert a["new"]["value"] == 0 and a["left"]["value"] == 0 and a["active"]["value"] == 3


# ---- the page --------------------------------------------------------------------------------


def test_page_month_picker_and_empty_state(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    page = admin_client.get("/summary")
    assert page.status_code == 200
    html = page.text
    assert 'data-summary-section="athletes"' in html and "data-summary-empty" not in html
    assert 'value="2026-02" selected' in html
    # The picker: the current month and the 24 before it, never a month to come.
    assert 'value="2026-03"' in html and 'value="2024-03"' in html
    assert 'value="2024-02"' not in html and 'value="2026-04"' not in html
    assert "data-summary-send" in html and "data-confirm-title" in html
    # A month the picker does not offer shows the default one; the API refuses it.
    assert 'value="2026-02" selected' in admin_client.get("/summary?month=2027-01").text
    for bad in ("2027-01", "2024-02", "2026-2", "abc", "2026-13"):
        r = admin_client.get("/api/v1/summary", params={"month": bad})
        assert r.status_code == 422, bad
    # A month before the club existed: nothing to show.
    _club_since(db, seed.club.id, datetime(2026, 1, 15, tzinfo=UTC))
    assert _summary(admin_client, "2025-12")["empty"] is True
    assert "data-summary-empty" in admin_client.get("/summary?month=2025-12").text


def test_an_empty_club_shows_the_empty_state(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _club_since(db, seed.club.id)
    s = _summary(admin_client)
    assert s["empty"] is True and s["sections"] == []
    assert "data-summary-empty" in admin_client.get("/summary").text


def test_nav_and_home_link(admin_client: TestClient, db: Session, seed: Seed) -> None:
    home = admin_client.get("/").text
    assert 'href="/summary"' in home


# ---- attendance ------------------------------------------------------------------------------


def test_attendance_section_and_switching_the_module_off(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    north, south = w["north"], w["south"]
    a, b, c = w["Андрієнко"], w["Бойко"], w["Василенко"]
    _session_of(admin_client, north, date(2026, 2, 3), {a: "present", b: "present"})
    _session_of(admin_client, north, date(2026, 2, 5), {a: "present", b: "absent"})
    _session_of(admin_client, south, date(2026, 2, 6), {c: "present"})
    _session_of(admin_client, north, date(2026, 1, 20), {a: "present"})
    _session_of(admin_client, north, date(2026, 3, 1), {a: "present"})  # not February
    at = _section(_summary(admin_client), "attendance")
    assert at is not None
    assert at["trainings"] == {"value": 3, "previous": 1, "change": 2}
    assert at["present"] == {"value": 4, "previous": 1, "change": 3}
    assert at["average"] == "1,3" and at["average_previous"] == "1"
    assert [(x["athlete_id"], x["count"]) for x in at["top"]] == [(a, 2), (b, 1), (c, 1)]
    assert "data-summary-top" in admin_client.get("/summary").text

    disable_module(admin_client, "attendance")
    assert "attendance" not in _keys(_summary(admin_client))


# ---- money -----------------------------------------------------------------------------------


def _money_world(admin: TestClient, w: dict[str, str]) -> None:
    plan = _plan(admin, "Місячний", "1000")
    m1 = _membership(admin, w["Андрієнко"], plan, start_date="2026-02-01")
    m3 = _membership(admin, w["Василенко"], plan, start_date="2026-02-01")
    _pay(admin, m1["id"], "1000", date(2026, 2, 3))
    _pay(admin, m3["id"], "400", date(2026, 2, 4))
    old = _membership(admin, w["Андрієнко"], plan, start_date="2026-01-01")
    _pay(admin, old["id"], "700", date(2026, 1, 10))


def test_money_is_the_payments_summary(admin_client: TestClient, db: Session, seed: Seed) -> None:
    w = _world(admin_client, db, seed)
    _money_world(admin_client, w)
    money = _section(_summary(admin_client), "money")
    assert money is not None
    payments = admin_client.get("/api/v1/membership/summary", params={"month": FEB}).json()
    assert Decimal(money["received"]) == Decimal(payments["received"]) == Decimal("1400")
    assert Decimal(money["previous"]) == Decimal(payments["previous"]) == Decimal("700")
    assert Decimal(money["debt"]) == Decimal(payments["debt"])
    assert money["link"] == f"/membership/summary?month={FEB}"
    disable_module(admin_client, "membership")
    assert "money" not in _keys(_summary(admin_client))


def test_coach_sees_only_his_clubs_and_money_only_with_the_payments_right(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    _money_world(admin_client, w)
    _session_of(admin_client, w["south"], date(2026, 2, 6), {w["Василенко"]: "present"})
    _session_of(admin_client, w["north"], date(2026, 2, 7), {w["Андрієнко"]: "present"})
    # Without the right: refused like every module (page and API).
    assert coach_client.get("/summary").status_code == 403
    assert coach_client.get("/api/v1/summary").status_code == 403
    assert set_level(admin_client, seed, "summary", "read") == 204
    s = _summary(coach_client)
    a = _section(s, "athletes")
    assert a is not None and a["active"]["value"] == 2  # the two of «Північ»
    assert "money" not in _keys(s) and "attendance" not in _keys(s)
    assert set_level(admin_client, seed, "attendance", "read") == 204
    at = _section(_summary(coach_client), "attendance")
    assert at is not None and at["trainings"]["value"] == 1 and at["present"]["value"] == 1
    assert [x["athlete_id"] for x in at["top"]] == [w["Андрієнко"]]
    # Payments without the membership data are not enough, as on «Оплати за місяць».
    assert set_level(admin_client, seed, "membership.payment", "read") == 204
    assert "money" not in _keys(_summary(coach_client))
    assert set_level(admin_client, seed, "membership", "read") == 204
    money = _section(_summary(coach_client), "money")
    assert money is not None
    assert Decimal(money["received"]) == Decimal("1000")  # «Південь» paid 400
    own = coach_client.get("/api/v1/membership/summary", params={"month": FEB}).json()
    assert Decimal(money["debt"]) == Decimal(own["debt"])
    # Sending is for administrators.
    assert coach_client.post("/api/v1/summary/send").status_code == 403
    assert "data-summary-send" not in coach_client.get("/summary").text


# ---- who is refused --------------------------------------------------------------------------


def test_cabinet_and_anonymous_are_refused(app: FastAPI, db: Session, seed: Seed) -> None:
    add_user(db, seed.club, "parent", COACH_PASSWORD, Role.ATHLETE)
    with TestClient(app) as cabinet:
        web_login(cabinet, "parent", COACH_PASSWORD)
        for path in ("/summary", "/api/v1/summary", f"/summary?month={FEB}"):
            assert cabinet.get(path).status_code in (403, 404), path
        assert cabinet.post("/api/v1/summary/send").status_code in (403, 404)
    with TestClient(app) as guest:
        assert guest.get("/api/v1/summary").status_code == 401
        r = guest.get("/summary", follow_redirects=False)
        assert r.status_code in (303, 401) and "/login" in r.headers.get("location", "/login")
        assert guest.post("/api/v1/summary/send").status_code in (401, 403)


def test_module_switched_off_for_the_club(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    disable_module(admin_client, "summary")
    assert admin_client.get("/summary").status_code == 404
    assert admin_client.get("/api/v1/summary").status_code == 404
    assert 'href="/summary"' not in admin_client.get("/").text


# ---- the letter --------------------------------------------------------------------------------


def _mail_on(admin: TestClient) -> None:
    data = {"preset": "gmail", "address": "Club@Example.com", "password": APP_PASSWORD}
    r = admin.post("/admin/club-mail", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text


def _option(admin: TestClient, key: str, value: object) -> None:
    r = admin.put("/api/v1/admin/options", json={"key": key, "value": value})
    assert r.status_code == 200, r.text


def _email(db: Session, user: User, address: str) -> None:
    db.execute(update(User).where(User.id == user.id).values(email=address))
    db.commit()


def _job(app: FastAPI, now: datetime = NOW) -> int:
    session = get_db().session()
    try:
        return delivery.monthly_job(session, app.state.settings, now=now)
    finally:
        session.close()


def _sent_marks(db: Session) -> list[str | None]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditLog.entity_id).where(
                AuditLog.entity_type == delivery.ENTITY, AuditLog.action == delivery.AUTO
            )
        )
    )


def test_the_job_is_registered(app: FastAPI) -> None:
    assert "summary.monthly" in {j.id for j in collect_jobs(registry)}


def test_job_sends_once_a_month_only_when_asked_and_with_mail(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    # Off by default: nothing.
    assert _job(app) == 0 and list(TEST_OUTBOX) == [] and _sent_marks(db) == []
    _option(admin_client, "summary.send", True)
    # No mail of the club: nothing sent, nothing marked (it goes once mail is set up).
    assert _job(app) == 0 and list(TEST_OUTBOX) == [] and _sent_marks(db) == []
    _mail_on(admin_client)
    # Before 08:00 of the 1st, and after the 7th: not yet / no more.
    assert _job(app, datetime(2026, 3, 1, 5, 30, tzinfo=UTC)) == 0  # 07:30 in Kyiv
    assert _job(app, datetime(2026, 3, 7, 22, 30, tzinfo=UTC)) == 0  # 00:30 of the 8th
    assert _job(app) == 1
    assert len(TEST_OUTBOX) == 1 and _sent_marks(db) == [FEB]
    to, subject, text = TEST_OUTBOX[0]
    assert to == "boss@example.com"
    assert "Лютий 2026" in subject and "Test Club" in subject
    assert f"{PUBLIC}/summary?month={FEB}" in text
    # A restart on the 1st, a second worker, a later run: never twice.
    assert _job(app) == 0 and _job(app, datetime(2026, 3, 1, 20, 0, tzinfo=UTC)) == 0
    assert len(TEST_OUTBOX) == 1
    # The letter has totals only: no names, phones or addresses of athletes.
    for name in ("Андрієнко", "Бойко", "Василенко"):
        assert name not in text
    assert "@" not in text and "+380" not in text
    assert w["Андрієнко"] not in text


def test_coaches_get_their_own_figures_and_telegram_is_queued(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    w = _world(admin_client, db, seed)
    _session_of(admin_client, w["north"], date(2026, 2, 7), {w["Андрієнко"]: "present"})
    _mail_on(admin_client)
    _option(admin_client, "summary.send", True)
    _option(admin_client, "summary.recipients", "admins_coaches")
    _email(db, seed.admin, "boss@example.com")
    _email(db, seed.coach, "coach@example.com")
    # The coach without the right gets nothing; with it, his own clubs.
    found = delivery.letters(db, app.state.settings, seed.club.id, date(2026, 2, 1))
    assert [x.recipient.user_id for x in found] == [seed.admin.id]
    assert set_level(admin_client, seed, "summary", "read") == 204
    db.add(
        NotificationPref(user_id=seed.coach.id, channels=["telegram"], telegram_chat_id="100200300")
    )
    db.commit()
    assert _job(app) == 3  # two letters and one Telegram message
    letters = {to: text for to, _subject, text in TEST_OUTBOX}
    assert "Активні на кінець місяця: 3" in letters["boss@example.com"]
    assert "Активні на кінець місяця: 2" in letters["coach@example.com"]
    # Attendance is in the coach's letter only with the right to read it.
    assert "Проведено тренувань" in letters["boss@example.com"]
    assert "Проведено тренувань" not in letters["coach@example.com"]
    queued = list(db.scalars(select(Delivery).where(Delivery.kind == delivery.KIND)))
    assert [(d.channel, d.recipient, d.recipient_user_id) for d in queued] == [
        ("telegram", "100200300", seed.coach.id)
    ]
    assert queued[0].link == f"/summary?month={FEB}" and "Андрієнко" not in queued[0].body


def test_send_now_is_for_administrators_and_audited(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    # Without mail: nothing goes, the page says so.
    r = admin_client.post("/api/v1/summary/send", params={"month": JAN})
    assert r.status_code == 200 and r.json() == {
        "month": JAN,
        "letters": 1,
        "emails": 0,
        "telegram": 0,
    }
    _mail_on(admin_client)
    page = admin_client.get("/summary").text
    assert "data-confirm-label" in page
    r = admin_client.post("/summary/send", data={"month": JAN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/summary?month={JAN}"
    assert len(TEST_OUTBOX) == 1 and "Січень 2026" in TEST_OUTBOX[0][1]
    # Pressed again: sent again (only the job keeps to once a month).
    assert admin_client.post("/api/v1/summary/send", params={"month": JAN}).json()["emails"] == 1
    db.expire_all()
    rows = list(
        db.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == delivery.ENTITY, AuditLog.action == delivery.MANUAL
            )
        )
    )
    assert len(rows) == 3 and {r.entity_id for r in rows} == {JAN}
    assert all(r.actor_id == seed.admin.id for r in rows)
    # The job's own mark is not set by a manual send.
    assert _sent_marks(db) == []
    assert admin_client.post("/api/v1/summary/send", params={"month": "2030-01"}).status_code == 422


# ---- the extension point ----------------------------------------------------------------------


def test_sections_of_a_switched_off_module_are_skipped(
    monkeypatch: pytest.MonkeyPatch, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.modules.registry import ModuleSpec
    from app.modules.summary.extensions import SUMMARY_SECTION, SummarySection

    calls: list[str] = []

    def probe(session: Session, ctx: Any, first: date) -> dict[str, Any]:
        calls.append(ctx.club_id)
        return {"value": 7}

    spec = ModuleSpec(
        name="probe",
        label_key="module.summary",
        package_dir=Path(__file__).parent,
        extensions={
            SUMMARY_SECTION: [
                SummarySection("probe", "summary.title", "summary/_athletes.html", probe, order=5)
            ]
        },
    )
    monkeypatch.setitem(registry._modules, "probe", spec)
    _club_since(db, seed.club.id)
    assert _keys(_summary(admin_client))[:1] == ["probe"]
    ModuleAccess(db, seed.club.id).set("probe", "*", False)
    db.commit()
    calls.clear()
    assert "probe" not in _keys(_summary(admin_client)) and calls == []


def test_options_are_listed_with_their_texts(admin_client: TestClient) -> None:
    listed = {o["key"]: o for o in admin_client.get("/api/v1/admin/options").json()}
    send, who = listed["summary.send"], listed["summary.recipients"]
    assert send["value"] is False
    assert who["value"] == "admins"
    for option in (send, who):
        assert not option["label"].startswith("summary.") and option["hint"], option


# ---- reviewer's additions ---------------------------------------------------------------------


def test_a_real_status_change_is_read_from_the_change_log(
    monkeypatch: pytest.MonkeyPatch, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The change log row the athletes module itself writes (not one made by hand) is the
    one the summary reads: entity ``athlete``, field ``status``."""
    from app.core.audit import service as audit

    w = _world(admin_client, db, seed)
    # The change log is append-only: the change is written in the middle of February.
    monkeypatch.setattr(audit, "utcnow", lambda: datetime(2026, 2, 14, 12, tzinfo=UTC))
    r = admin_client.patch(f"/api/v1/athletes/{w['Бойко']}", json={"status": "left"})
    assert r.status_code == 200, r.text
    db.expire_all()
    row = db.scalar(
        select(AuditLog).where(
            AuditLog.entity_type == "athlete",
            AuditLog.entity_id == w["Бойко"],
            AuditLog.action == "update",
        )
    )
    assert row is not None and row.changes is not None
    assert row.changes.get("status") == ["active", "left"]
    a = _section(_summary(admin_client), "athletes")
    assert a is not None
    assert a["left"]["value"] == 1
    assert a["active"] == {"value": 2, "previous": 3, "change": -1}


def test_the_letter_of_the_1st_follows_the_club_time_zone(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _option(admin_client, "core.timezone", "Asia/Tokyo")  # UTC+9
    options.reset_cache()
    club_id = seed.club.id
    # 07:30 of 1 March in Tokyo (still 28 February in Kyiv): not yet.
    assert delivery.due_month(db, club_id, datetime(2026, 2, 28, 22, 30, tzinfo=UTC)) is None
    # 08:30 of 1 March in Tokyo, while Kyiv is still on 28 February: February is due.
    feb = delivery.due_month(db, club_id, datetime(2026, 2, 28, 23, 30, tzinfo=UTC))
    assert feb == date(2026, 2, 1)
    # 00:30 of 8 March in Tokyo (17:30 of 7 March in Kyiv): too late.
    assert delivery.due_month(db, club_id, datetime(2026, 3, 7, 15, 30, tzinfo=UTC)) is None
    # 23:30 of 7 March in Tokyo: the last moment of the catch-up window.
    assert delivery.due_month(db, club_id, datetime(2026, 3, 7, 14, 30, tzinfo=UTC)) == feb


def test_a_machine_off_on_the_1st_catches_up_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    _option(admin_client, "summary.send", True)
    _mail_on(admin_client)
    # The program was not running on the 1st; it starts on the 3rd: February goes then.
    assert _job(app, datetime(2026, 3, 3, 10, 0, tzinfo=UTC)) == 1
    assert _sent_marks(db) == [FEB] and len(TEST_OUTBOX) == 1
    # Later runs of the window send nothing more.
    assert _job(app, datetime(2026, 3, 5, 10, 0, tzinfo=UTC)) == 0
    assert _job(app, datetime(2026, 3, 7, 20, 0, tzinfo=UTC)) == 0
    assert len(TEST_OUTBOX) == 1


def test_a_clock_that_was_ahead_does_not_take_a_later_letter(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    _option(admin_client, "summary.send", True)
    _mail_on(admin_client)
    april = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    assert _job(app, april) == 1  # it is still February
    # The clock is right again; the letters of both months go, each once.
    for _ in range(2):
        _job(app, datetime(2026, 2, 20, 10, 0, tzinfo=UTC))
    assert _job(app) == 1 and _job(app) == 0
    assert _job(app, april) == 1 and _job(app, april) == 0
    assert _sent_marks(db).count("2026-03") == 2
    assert len(TEST_OUTBOX) == 3
    # The same once more, from the middle of the month after.
    _job(app, datetime(2026, 4, 20, 10, 0, tzinfo=UTC))
    assert _job(app, datetime(2026, 4, 2, 10, 0, tzinfo=UTC)) == 0


def test_a_restored_copy_may_repeat_the_letter_but_never_loses_it(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The copy was made on the 1st before the letter went: nothing in it says that it did."""
    _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    _option(admin_client, "summary.send", True)
    _mail_on(admin_client)
    assert _job(app) == 1
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("ALTER TABLE audit_log DISABLE TRIGGER USER"))
    else:
        triggers = "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_log'"
        for name in db.scalars(text(triggers)).all():
            db.execute(text(f"DROP TRIGGER {name}"))
    db.execute(delete(AuditLog).where(AuditLog.action == delivery.AUTO))
    db.commit()
    assert _job(app, datetime(2026, 3, 3, 10, 0, tzinfo=UTC)) == 1
    assert _job(app, datetime(2026, 3, 4, 10, 0, tzinfo=UTC)) == 0


def test_the_delivery_log_names_the_monthly_kind(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    _option(admin_client, "summary.send", True)
    # The administrator limited his reminder kinds: the monthly letter is not one of them
    # (that choice does not offer it), and the club option decides who gets it.
    db.add(
        NotificationPref(
            user_id=seed.admin.id,
            channels=["telegram"],
            telegram_chat_id="100200300",
            kinds=["birthday"],
        )
    )
    db.commit()
    assert _job(app) == 1
    assert get_translator("uk").gettext(f"notifications.kind.{delivery.KIND}") == "Підсумок місяця"
    page = admin_client.get("/admin/notifications")
    assert page.status_code == 200
    assert f"notifications.kind.{delivery.KIND}" not in page.text


def test_send_now_on_the_page_is_refused_to_others(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    _mail_on(admin_client)
    _email(db, seed.admin, "boss@example.com")
    assert set_level(admin_client, seed, "summary", "read") == 204
    # A coach who may read the summary still may not send it (page form and API).
    r = coach_client.post("/summary/send", data={"month": FEB}, follow_redirects=False)
    assert r.status_code in (403, 404)
    assert coach_client.post("/api/v1/summary/send", params={"month": FEB}).status_code == 403
    add_user(db, seed.club, "parent2", COACH_PASSWORD, Role.ATHLETE)
    with TestClient(app) as cabinet:
        web_login(cabinet, "parent2", COACH_PASSWORD)
        r = cabinet.post("/summary/send", data={"month": FEB}, follow_redirects=False)
        assert r.status_code in (403, 404)
    with TestClient(app) as guest:
        r = guest.post("/summary/send", data={"month": FEB}, follow_redirects=False)
        assert r.status_code in (303, 401, 403)
    assert list(TEST_OUTBOX) == []
    db.expire_all()
    assert db.scalar(select(AuditLog.id).where(AuditLog.entity_type == delivery.ENTITY)) is None


def test_coach_with_the_right_but_module_off_for_coaches_is_refused(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _world(admin_client, db, seed)
    assert set_level(admin_client, seed, "summary", "read") == 204
    assert coach_client.get("/api/v1/summary").status_code == 200
    ModuleAccess(db, seed.club.id).set("summary", Role.COACH.value, False)
    db.commit()
    assert coach_client.get("/api/v1/summary").status_code in (403, 404)
    assert coach_client.get("/summary").status_code in (403, 404)


# ---- fixes after the review ---------------------------------------------------------------------


def test_a_drop_to_zero_keeps_the_athletes_card(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Every athlete paused in February: 0 active, 0 new, 0 left, but 3 active a month
    before. The card stays and shows the drop; the page is not empty."""
    w = _world(admin_client, db, seed)
    for name in ("Андрієнко", "Бойко", "Василенко"):
        _status(db, seed.club.id, w[name], "active", "paused", datetime(2026, 2, 10, tzinfo=UTC))
    s = _summary(admin_client)
    assert not s["empty"]
    a = _section(s, "athletes")
    assert a is not None
    assert a["active"] == {"value": 0, "previous": 3, "change": -3}
    assert a["new"]["value"] == 0 and a["left"]["value"] == 0


def test_one_club_failing_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    _world(admin_client, db, seed)
    _email(db, seed.admin, "boss@example.com")
    _mail_on(admin_client)
    _option(admin_client, "summary.send", True)
    # A club whose id sorts first, so the job meets it before ours.
    broken = Club(id="0" * 26, name="Зламаний клуб", slug="broken-club", created_at=LONG_AGO)
    db.add(broken)
    db.commit()
    assert broken.id < seed.club.id
    real = delivery.ModuleAccess

    def access(session: Session, club_id: str) -> ModuleAccess:
        if club_id == broken.id:
            raise RuntimeError("broken club")
        return real(session, club_id)

    monkeypatch.setattr(delivery, "ModuleAccess", access)
    assert _job(app) == 1
    assert [to for to, _subject, _text in TEST_OUTBOX] == ["boss@example.com"]
    assert _sent_marks(db) == [FEB]


def _trial(admin: TestClient, last: str, first_contact: date) -> str:
    """A trial of a new person (a new athlete card); returns the athlete's id."""
    r = admin.post(
        "/api/v1/trials",
        json={
            "person": {"first_name": "Тест", "last_name": last, "birth_date": "2000-01-01"},
            "first_contact_on": first_contact.isoformat(),
            "trial_date": first_contact.isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["athlete_id"])


def _trial_world(admin: TestClient, db: Session, seed: Seed) -> dict[str, str]:
    """February: a plain newcomer and a trial newcomer; a trial newcomer whose card was
    added in January (counted in January's «Нові», in February's trials list)."""
    w = _world(admin, db, seed)
    plain = athlete(admin, "Звичайний", w["north"])
    _created(db, plain, datetime(2026, 2, 5, 10, tzinfo=UTC))
    came = _trial(admin, "Пробний", date(2026, 2, 10))
    _created(db, came, datetime(2026, 2, 10, 10, tzinfo=UTC))
    earlier = _trial(admin, "Давній", date(2026, 2, 12))
    _created(db, earlier, datetime(2026, 1, 20, 10, tzinfo=UTC))
    return {**w, "plain": plain, "came": came, "earlier": earlier}


def test_two_figures_for_new_athletes(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _trial_world(admin_client, db, seed)
    feb_trials = "/trials?from=2026-02-01&to=2026-02-28&newcomers=1"
    a = _section(_summary(admin_client), "athletes")
    assert a is not None
    assert a["new"]["value"] == 2
    # «Давній» is in the trials list but his card was added in January: M <= N.
    assert a["trial_new"] == {"value": 1, "previous": 0, "change": 1}
    assert a["links"]["new"] == "/athletes" and a["links"]["trial_new"] == feb_trials
    listed = admin_client.get(
        "/api/v1/trials",
        params={"date_from": "2026-02-01", "date_to": "2026-02-28", "newcomers": "true"},
    ).json()
    assert len(listed) == 2
    jan = _section(_summary(admin_client, JAN), "athletes")
    assert jan is not None and jan["new"]["value"] == 1 and jan["trial_new"]["value"] == 0
    html = admin_client.get("/summary").text
    assert "з них із пробних: 1" in html
    assert f'href="{feb_trials.replace("&", "&amp;")}"' in html
    # A coach without the right to read trials sees «Нові» only.
    assert set_level(admin_client, seed, "summary", "read") == 204
    assert set_level(admin_client, seed, "trial", "none") == 204
    a = _section(_summary(coach_client), "athletes")
    assert a is not None and a["trial_new"] is None and a["links"]["trial_new"] is None
    assert "з них із пробних" not in coach_client.get("/summary").text
    assert set_level(admin_client, seed, "trial", "read") == 204
    a = _section(_summary(coach_client), "athletes")
    assert a is not None and a["trial_new"] is not None
    assert a["trial_new"]["value"] <= a["new"]["value"]
    assert a["links"]["trial_new"] == feb_trials
    # The trials module switched off for the club: «Нові» only, for anybody.
    disable_module(admin_client, "trials")
    a = _section(_summary(admin_client), "athletes")
    assert a is not None and a["trial_new"] is None and a["links"]["trial_new"] is None
    assert a["new"]["value"] == 2
    assert "з них із пробних" not in admin_client.get("/summary").text


def test_trial_newcomers_of_another_club_are_not_counted(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.trials.models import Trial

    _trial_world(admin_client, db, seed)
    other = Club(name="Інший клуб", slug="other-club", created_at=LONG_AGO)
    db.add(other)
    db.flush()
    stranger = Athlete(
        club_id=other.id,
        first_name="Чужий",
        last_name="Спортсмен",
        birth_date=date(2000, 1, 1),
        created_at=datetime(2026, 2, 10, tzinfo=UTC),
    )
    db.add(stranger)
    db.flush()
    db.add(Trial(club_id=other.id, athlete_id=stranger.id, first_contact_on=date(2026, 2, 10)))
    db.commit()
    a = _section(_summary(admin_client), "athletes")
    assert a is not None and a["new"]["value"] == 2 and a["trial_new"]["value"] == 1


def test_the_letter_and_telegram_carry_the_second_figure_by_the_trials_right(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _trial_world(admin_client, db, seed)
    _mail_on(admin_client)
    _option(admin_client, "summary.send", True)
    _option(admin_client, "summary.recipients", "admins_coaches")
    _email(db, seed.admin, "boss@example.com")
    assert set_level(admin_client, seed, "summary", "read") == 204
    assert set_level(admin_client, seed, "trial", "none") == 204
    db.add(
        NotificationPref(user_id=seed.coach.id, channels=["telegram"], telegram_chat_id="100200300")
    )
    db.commit()
    assert _job(app) == 2
    letters = {to: text for to, _subject, text in TEST_OUTBOX}
    assert "Нові за місяць: 2" in letters["boss@example.com"]
    assert "з них із пробних: 1" in letters["boss@example.com"]
    queued = list(db.scalars(select(Delivery).where(Delivery.kind == delivery.KIND)))
    assert len(queued) == 1 and "Нові за місяць" in queued[0].body
    assert "з них із пробних" not in queued[0].body
