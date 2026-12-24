"""Every section takes "today" from the club's clock (requirement 2.4, second part).

Two clubs' evenings are played through every section: a club in Kyiv at 22:30 UTC on
30 June (already 1 July there) and a club in New York at 02:30 UTC on 1 July (still
30 June there). In both a server that kept its own date would be a day off, in opposite
directions, so each check has a record on either side of the club's midnight. Then the
nights when the clocks change, two clubs side by side, the times printed on pages, and
the cost of asking.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core import clock, options, timezones
from app.core.audit import service as audit_service
from app.core.audit.service import record
from app.core.auth.reset import PasswordResetService
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.events.bus import bus
from app.core.i18n import get_translator
from app.core.models import AuditLog, Club, Role, User
from app.core.options import ClubOptions
from app.core.web.templating import PageDep
from app.modules.athletes import widgets as athlete_widgets
from app.modules.athletes.models import Athlete
from app.modules.attendance import widgets as attendance_widgets
from app.modules.competitions.router import home_tournaments
from app.modules.competitions.router import upcoming_widget as tournaments_widget
from app.modules.groups.router import home_today
from app.modules.insurance.router import expiry_widget
from app.modules.medical import widgets as medical_widgets
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.jobs import daily_check
from app.modules.membership.events import MembershipExpiring
from app.modules.membership.jobs import daily_check as membership_daily_check
from app.modules.notifications import cabinet, delivery
from app.modules.notifications.models import Delivery
from app.modules.teams.router import upcoming_widget as teams_widget
from app.modules.telegram_hub import service as hub_service
from app.modules.telegram_hub.service import HubService
from tests.api.conftest_b import athlete, club
from tests.api.test_groups import _me
from tests.api.test_notifications import _rule, _set_birthday
from tests.api.test_portal import _account, _invite, _join, _link
from tests.api.test_telegram_hub import FakeTelegram, poll, tg  # noqa: F401
from tests.api.test_telegram_requests import group, group_msg, last_text
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, web_login

ZONE = options.TIMEZONE
API = "/api/v1/admin/options"
KYIV = "Europe/Kyiv"
NEW_YORK = "America/New_York"
LOS_ANGELES = "America/Los_Angeles"


def T(key: str) -> str:
    """The interface text of a key (the modules' texts are there once the app is)."""
    return get_translator("uk").gettext(key)


SetClock = Callable[[datetime], None]


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


@dataclass(frozen=True)
class Evening:
    zone: str
    moment: datetime
    today: date  # in the club
    wrong: date  # what a server that kept UTC would call today

    def day(self, days: int = 0) -> date:
        return self.today + timedelta(days=days)

    def iso(self, days: int = 0) -> str:
        return self.day(days).isoformat()

    def years_ago(self, years: int, days: int = 0) -> date:
        """The birth date of somebody who turns ``years`` in ``days`` days."""
        d = self.day(days)
        return d.replace(year=d.year - years)


EVENINGS = (
    Evening(KYIV, _utc(2025, 6, 30, 22, 30), date(2025, 7, 1), date(2025, 6, 30)),
    Evening(NEW_YORK, _utc(2025, 7, 1, 2, 30), date(2025, 6, 30), date(2025, 7, 1)),
)


@pytest.fixture(autouse=True)
def installation(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The installation in Kyiv, whatever the machine's own ``.env`` says."""
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone=KYIV))
    options.reset_cache()
    yield
    options.reset_cache()


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch) -> SetClock:
    def set_clock(moment: datetime) -> None:
        monkeypatch.setattr(clock, "_utcnow", lambda: moment)

    return set_clock


@pytest.fixture(params=EVENINGS, ids=["kyiv-past-midnight", "new-york-before-midnight"])
def eve(request: pytest.FixtureRequest, admin_client: TestClient, at: SetClock) -> Evening:
    """The club lives in the zone and it is that evening."""
    evening: Evening = request.param
    r = admin_client.put(API, json={"key": ZONE, "value": evening.zone})
    assert r.status_code == 200, r.text
    at(evening.moment)
    assert evening.wrong != evening.today == clock.local_now_in(ZoneInfo(evening.zone)).date()
    return evening


def _ctx(db: Session, seed: Seed) -> ClubContext:
    actor = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    return clock.club_context(db, seed.club.id, actor)


def _set_zone(db: Session, club_id: str, admin_id: str, zone: str) -> None:
    ClubOptions(db, club_id).set(ZONE, zone, Actor(admin_id, "Admin", club_id, Role.ADMIN))
    db.commit()


def _born(admin: TestClient, last: str, born: date, member_club: str | None = None) -> str:
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": born.isoformat(),
        "member_club": member_club,
        "phone": "+380501112233",
        "emergency_name": "Олена",
        "emergency_phone": "+380671112233",
        "consent_given": True,
    }
    # One family phone for everybody here, so the duplicate warning is answered.
    r = admin.post("/api/v1/athletes", json=body, params={"confirm_duplicate": "true"})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _group(admin: TestClient, home: str, name: str, weekday: int, start: str, since: date) -> str:
    body = {"name": name, "member_club_id": home, "coach_user_id": _me(admin)}  # K1
    r = admin.post("/api/v1/groups", json=body)
    assert r.status_code == 201, r.text
    group_id = str(r.json()["id"])
    slot = {
        "weekday": weekday,
        "starts_at": start,
        "ends_at": "20:00",
        "started_on": since.isoformat(),
    }
    r = admin.post(f"/api/v1/groups/{group_id}/slots", json=slot)
    assert r.status_code == 201, r.text
    return group_id


def _run(admin: TestClient, dataset: str, columns: list[str], **filters: str) -> list[list[Any]]:
    body = {"dataset": dataset, "filters": filters, "columns": columns}
    r = admin.post("/api/v1/reports/run", json=body)
    assert r.status_code == 200, r.text
    return [row["cells"] for row in r.json()["rows"]]


# ---- attendance and the schedule ----------------------------------------------------------


def test_attendance_is_marked_on_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    home = club(admin_client, "Північ")
    a = athlete(admin_client, "Перший", home)
    since = eve.day(-14)
    today_group = _group(admin_client, home, "Вечірня", eve.today.isoweekday(), "18:00", since)
    _group(admin_client, home, "Ранкова", eve.wrong.isoweekday(), "07:00", since)
    r = admin_client.post(f"/api/v1/groups/{today_group}/members", json={"athlete_ids": [a]})
    assert r.status_code == 200, r.text

    # The sheet opens on the club's day, and no later day can be chosen.
    html = admin_client.get("/attendance/day?date=2999-01-01").text
    assert f'name="date" value="{eve.iso()}" max="{eve.iso()}"' in html
    # "Today by the schedule": the training of the club's weekday, not of the server's.
    assert T("attendance.trainings.today") in html
    assert html.count('data-training="') == 1 and "Вечірня" in html and "Ранкова" not in html
    source = {"source": f"group:{today_group}"}
    roster = admin_client.get("/api/v1/attendance/roster", params=source)
    assert roster.status_code == 200, roster.text
    assert [x["id"] for x in roster.json()["athletes"]] == [a]

    def save(day: date, expect: int) -> None:
        body = {
            "member_club_id": home,
            "held_on": day.isoformat(),
            "marks": [{"athlete_id": a, "status": "present"}],
        }
        r = admin_client.post("/api/v1/attendance/sessions", json=body)
        assert r.status_code == expect, r.text

    save(eve.day(), 201)  # today in the club, also when it is tomorrow on the server
    save(eve.day(-1), 201)
    save(eve.day(1), 422)  # the future, also when the server already has that day

    ctx = _ctx(db, seed)
    assert attendance_widgets.sessions_today(db, ctx) == 1
    overview = attendance_widgets.overview(db, ctx)
    assert overview["today"] == 1 and overview["week_start"] == "2025-06-30"
    stats = admin_client.get(f"/api/v1/attendance/athletes/{a}").json()
    assert stats["present"] == 2, stats


def test_the_schedule_marks_the_clubs_today(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    home = club(admin_client, "Північ")
    since = eve.day(-14)
    _group(admin_client, home, "Вечірня", eve.today.isoweekday(), "18:00", since)
    _group(admin_client, home, "Ранкова", eve.wrong.isoweekday(), "07:00", since)
    # A slot that starts tomorrow is not on today's list yet.
    _group(admin_client, home, "Завтрашня", eve.day(1).isoweekday(), "09:00", eve.day(1))

    html = admin_client.get("/schedule").text
    assert html.count('aria-current="date"') == 1
    assert f'data-day="{eve.iso()}" aria-current="date"' in html
    week = admin_client.get("/api/v1/schedule").json()
    assert {c["date"] for c in week} <= {eve.day(d).isoformat() for d in range(-6, 7)}
    assert {c["date"] for c in week if c["group_name"] == "Вечірня"} == {eve.iso()}

    titles = [fact.text for fact in home_today(db, _ctx(db, seed))]
    assert len(titles) == 1 and "Вечірня" in titles[0] and "18:00" in titles[0]
    # The page of a group says which slots are still to come by the same day.
    groups = admin_client.get("/api/v1/groups").json()
    later = next(g for g in groups if g["name"] == "Завтрашня")
    assert [s["started_on"] for s in later["slots"]] == [eve.iso(1)]
    page = admin_client.get(f"/schedule/groups/{later['id']}")
    assert page.status_code == 200, page.text
    assert "data-slot-later" in page.text
    assert f'name="started_on" value="{eve.iso()}"' in page.text


# ---- ages ------------------------------------------------------------------------------------


def test_an_age_changes_on_the_birthday_in_the_club(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    """Eighteen today is an adult, eighteen tomorrow is still a minor: by the club's day,
    on the card, in the lists, in the reports and in the rule of the cabinets."""
    adult = _born(admin_client, "Сьогоденний", eve.years_ago(18))
    minor = _born(admin_client, "Завтра", eve.years_ago(18, days=1))

    def card(athlete_id: str) -> tuple[int, bool]:
        got = admin_client.get(f"/api/v1/athletes/{athlete_id}").json()
        return got["age"], got["minor"]

    assert card(adult) == (18, False)
    assert card(minor) == (17, True)
    listed = {
        a["id"]: (a["age"], a["minor"])
        for a in admin_client.get("/api/v1/athletes").json()["items"]
    }
    assert listed == {adult: (18, False), minor: (17, True)}
    assert [a["id"] for a in admin_client.get("/api/v1/athletes?minor=yes").json()["items"]] == [
        minor
    ]
    quick = admin_client.get("/search?scope=athletes&q=Сьогоденний").text
    # The age as written ("18 років"), not a bare number: a ULID in the link may hold "17".
    assert ">18 років<" in quick and ">17 років<" not in quick

    # Reports: the age column and the "minor" filter.
    assert _run(admin_client, "athletes", ["last_name", "age"], minor="yes") == [["Завтра", "17"]]
    assert _run(admin_client, "athletes", ["last_name", "age"], minor="no") == [
        ["Сьогоденний", "18"]
    ]
    # The home page counts minors the same way.
    ctx = _ctx(db, seed)
    assert athlete_widgets.roster(db, ctx)["minors"] == 1
    # The form offers the club's today as the latest date and the adults' cut-off.
    form = admin_client.get("/athletes/new").text
    assert f'max="{eve.iso()}"' in form and 'name="joined_date"' in form
    assert eve.years_ago(18).isoformat() in form

    # A parent's cabinet is for a minor only; an adult opens the own one.
    assert _account(admin_client, adult)["relations"] == ["self"]
    assert _account(admin_client, minor)["relations"] == ["self", "parent"]
    assert "relation" in _invite(admin_client, adult, "parent", expect=422)["errors"]
    _invite(admin_client, minor, "parent")

    # A date "not in the future" is checked against the club's day.
    def weigh(day: date) -> int:
        body = {"measured_on": day.isoformat(), "weight_kg": "61.5"}
        return admin_client.post(f"/api/v1/athletes/{adult}/weights", json=body).status_code

    assert weigh(eve.day()) in (200, 201)
    assert weigh(eve.day(1)) == 422
    # Born today is a date of birth; born tomorrow is not, whatever the server's day.
    newborn = admin_client.get(f"/api/v1/athletes/{_born(admin_client, 'Немовля', eve.day())}")
    assert (newborn.json()["age"], newborn.json()["joined_date"]) == (0, eve.iso())  # joined today
    r = admin_client.patch(f"/api/v1/athletes/{adult}", json={"birth_date": eve.iso(1)})
    assert r.status_code == 422 and "birth_date" in r.json()["errors"], r.text


def test_birthdays_are_of_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    today = _born(admin_client, "Іменинник", eve.years_ago(12))
    tomorrow = _born(admin_client, "Завтрашній", eve.years_ago(13, days=1))
    _born(admin_client, "Учорашній", eve.years_ago(14, days=-1))

    ctx = _ctx(db, seed)
    assert athlete_widgets.birthdays_today(db, ctx) == [
        ("Іменинник Тест (12)", f"/athletes/{today}")
    ]
    events = admin_client.get("/api/v1/notifications/upcoming").json()["events"]
    birthdays = {e["href"]: e["days"] for e in events if e["kind"] == "birthday"}
    assert birthdays == {f"/athletes/{today}": 0, f"/athletes/{tomorrow}": 1}
    home = admin_client.get("/").text
    assert f'<time datetime="{eve.iso()}">' in home


# ---- documents with a term -------------------------------------------------------------------


def test_a_certificate_and_a_policy_expire_with_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    home = club(admin_client, "Північ")
    names = ("Учора", "Сьогоденний", "Згодом", "Нескоро")
    ended, last_day, soon, far = (athlete(admin_client, name, home) for name in names)

    def cert(athlete_id: str, until: date, issued: date | None = None, expect: int = 201) -> Any:
        data = {
            "athlete_id": athlete_id,
            "issued_on": (issued or eve.day(-60)).isoformat(),
            "valid_until": until.isoformat(),
        }
        r = admin_client.post("/api/v1/medical/certificates", data=data)
        assert r.status_code == expect, r.text
        return r.json()

    assert cert(ended, eve.day(-1))["status"] == "expired"
    assert cert(last_day, eve.day())["status"] == "expiring"  # valid through its last day
    assert cert(soon, eve.day(30))["status"] == "expiring"
    assert cert(far, eve.day(31), issued=eve.day())["status"] == "valid"  # issued today
    assert "issued_on" in cert(far, eve.day(90), issued=eve.day(1), expect=422)["errors"]

    rows = {r["athlete_id"]: r["status"] for r in admin_client.get("/api/v1/medical").json()}
    expected = {ended: "expired", last_day: "expiring", soon: "expiring", far: "valid"}
    assert rows == expected
    listed = admin_client.get("/api/v1/medical?tab=expired").json()
    assert [r["athlete_id"] for r in listed] == [ended]
    ctx = _ctx(db, seed)
    assert medical_widgets.overview(db, ctx)["expired"] == 1
    assert medical_widgets.overview(db, ctx)["expiring"] == 2
    form = admin_client.get(f"/medical/new?athlete={far}").text
    assert f'name="issued_on" max="{eve.iso()}"' in form
    expired = _run(admin_client, "athletes", ["last_name"], medical_status="expired")
    assert expired == [["Учора"]]

    # The daily job: thirty days before the end, counted from the club's day.
    seen: list[str] = []
    bus.subscribe(MedicalCertExpiring, lambda e: seen.append(e.athlete_id))
    assert daily_check(db) == 1 and seen == [soon]

    def policy(athlete_id: str, until: date, since: date | None = None) -> str:
        body = {
            "provider": "ARX",
            "policy_number": "A-1",
            "valid_from": (since or eve.day(-300)).isoformat(),
            "valid_until": until.isoformat(),
        }
        r = admin_client.post(f"/api/v1/athletes/{athlete_id}/insurance", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["status"])

    assert policy(ended, eve.day(-1)) == "expired"
    assert policy(last_day, eve.day()) == "expiring"
    assert policy(soon, eve.day(200), since=eve.day()) == "valid"  # begins today
    assert policy(far, eve.day(200), since=eve.day(1)) == "upcoming"
    got = admin_client.get(f"/api/v1/athletes/{last_day}/insurance").json()
    assert [p["status"] for p in got] == ["expiring"]
    page = admin_client.get("/insurance?status=expiring").text
    assert "Сьогоденний" in page and "Учора" not in page
    widget = expiry_widget(db, ctx)
    assert [r["a"].last_name for r in widget["rows"]] == ["Сьогоденний", "Учора"]
    assert [r["days"] for r in widget["rows"]] == [0, -1]
    insured = _run(admin_client, "athletes", ["last_name"], insurance="insured")
    assert sorted(insured) == [["Згодом"], ["Сьогоденний"]]


def test_a_membership_ends_with_the_clubs_day(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    """A membership whose last day was yesterday in the club is over, one whose last day
    is today is not: the API, the staff's tab, the home page, the report, the cabinet,
    the daily check and the latest date of a payment agree, whichever day the server
    has."""
    home = club(admin_client, "Північ")
    r = admin_client.post(
        "/api/v1/membership/plans", json={"name": "Місячний", "price": "1200", "duration_months": 1}
    )
    assert r.status_code == 201, r.text
    plan = r.json()["id"]

    def issue(last: str, end: date) -> tuple[str, str]:
        athlete_id = _born(admin_client, last, eve.years_ago(20), home)
        body = {
            "athlete_id": athlete_id,
            "plan_id": plan,
            "start_date": (end - timedelta(days=29)).isoformat(),
            "end_date": end.isoformat(),
        }
        r = admin_client.post("/api/v1/membership", json=body)
        assert r.status_code == 201, r.text
        return athlete_id, str(r.json()["id"])

    over_athlete, over = issue("Учора", eve.day(-1))
    last_athlete, last_day = issue("Сьогоденний", eve.day())
    week_athlete, _week = issue("Тиждень", eve.day(7))

    def status(membership_id: str) -> str:
        return str(admin_client.get(f"/api/v1/membership/{membership_id}").json()["status"])

    assert (status(over), status(last_day)) == ("expired", "expiring")
    listed = admin_client.get("/api/v1/membership", params={"tab": "expired"}).json()
    assert [m["id"] for m in listed] == [over]
    tab = admin_client.get("/membership?tab=expired").text
    assert "Учора" in tab and "Сьогоденний" not in tab
    columns = ["last_name", "membership_status"]
    expired, expiring = T("membership.status.expired"), T("membership.status.expiring")
    assert _run(admin_client, "athletes", columns, membership_state="expired") == [
        ["Учора", expired]
    ]
    assert sorted(_run(admin_client, "athletes", columns, membership_state="expiring")) == [
        ["Сьогоденний", expiring],
        ["Тиждень", expiring],
    ]
    # The cabinets of the two athletes say the same.
    ended = _join(app, _invite(admin_client, over_athlete, "self")["url"], "uchora").get(
        "/my/payment"
    )
    assert expired in ended.text
    running = _join(app, _invite(admin_client, last_athlete, "self")["url"], "sohodni").get(
        "/my/payment"
    )
    assert expiring in running.text and expired not in running.text

    # A payment is dated today at the latest, and today when no date is given; a
    # membership issued without a date begins today.
    def pay(**extra: str) -> Any:
        body = {"amount": "100", **extra}
        return admin_client.post(f"/api/v1/membership/{last_day}/payments", json=body)

    assert pay(paid_on=eve.iso()).status_code == 201
    assert pay(paid_on=eve.iso(1)).status_code == 422
    # (Another sum: the same sum on the same day is asked about first.)
    assert pay(amount="150").json()["paid_on"] == eve.iso()
    fresh = admin_client.post(
        "/api/v1/membership",
        json={"athlete_id": _born(admin_client, "Новий", eve.years_ago(20), home), "plan_id": plan},
    )
    assert fresh.status_code == 201 and fresh.json()["start_date"] == eve.iso(), fresh.text
    assert f'name="start_date" value="{eve.iso()}"' in admin_client.get("/membership/new").text

    # The daily check: a week before the last day, counted from the club's day.
    told: list[str] = []
    bus.subscribe(MembershipExpiring, lambda e: told.append(e.athlete_id))
    assert membership_daily_check(db) == 1 and told == [week_athlete]


def test_a_report_counts_its_period_from_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    """ "In the last thirty days" ends on the club's today: a training thirty days ago
    is inside, one thirty-one days ago is not, whichever day the server has."""
    home = club(admin_client, "Північ")
    inside, outside = athlete(admin_client, "Місяць", home), athlete(admin_client, "Давно", home)
    for athlete_id, ago in ((inside, 30), (outside, 31)):
        body = {
            "member_club_id": home,
            "held_on": eve.iso(-ago),
            "marks": [{"athlete_id": athlete_id, "status": "present"}],
        }
        r = admin_client.post("/api/v1/attendance/sessions", json=body)
        assert r.status_code == 201, r.text

    columns = ["last_name", "attendance_visits_30", "attendance_last_visit"]
    rows = sorted(_run(admin_client, "athletes", columns))
    assert rows == [
        ["Давно", "0", f"{eve.day(-31):%d.%m.%Y}"],
        ["Місяць", "1", f"{eve.day(-30):%d.%m.%Y}"],
    ]
    assert _run(admin_client, "athletes", ["last_name"], attendance_no_visits="30") == [["Давно"]]
    assert _run(admin_client, "athletes", ["last_name"], attendance_no_visits="60") == []
    # The downloaded file is named by the club's day.
    r = admin_client.get("/reports/export.csv", params=[("ds", "athletes"), ("c", "last_name")])
    assert r.status_code == 200, r.text
    assert f"{eve.today:%Y%m%d}.csv" in r.headers["content-disposition"]


def test_records_of_the_card_are_dated_by_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    """The sections of an athlete's card: a title and a federation fee are dated today
    at the latest, a membership of a federation is paid until its last day, a restriction
    begins and is closed today. "Today" is the club's in each of them."""
    a = athlete(admin_client, "Картковий", None)
    base = f"/api/v1/athletes/{a}"

    def title(day: date) -> int:
        body = {"kind": "title", "name": "Чемпіон", "awarded_on": day.isoformat()}
        return admin_client.post(f"{base}/titles", json=body).status_code

    assert title(eve.day()) == 201
    assert title(eve.day(1)) == 422

    feds = {f["short_name"]: f["id"] for f in admin_client.get("/api/v1/federations").json()}

    def fee(short: str, paid_on: date, until: date) -> Any:
        body = {
            "federation_id": feds[short],
            "fee_paid": "1",
            "fee_paid_on": paid_on.isoformat(),
            "valid_until": until.isoformat(),
        }
        return admin_client.post(f"{base}/federations", json=body)

    paid = fee("UFBJJ", eve.day(), eve.day())  # paid today, valid through today
    assert paid.status_code == 201, paid.text
    assert (paid.json()["season"], paid.json()["fee_state"]) == (eve.today.year, "paid")
    over = fee("IBJJF", eve.day(-30), eve.day(-1))
    assert over.status_code == 201 and over.json()["fee_state"] == "expired", over.text
    late = fee("UWW", eve.day(1), eve.day(300))
    assert late.status_code == 422 and "fee_paid_on" in late.json()["errors"], late.text
    states = {
        m["federation_id"]: m["fee_state"] for m in admin_client.get(f"{base}/federations").json()
    }
    assert states == {feds["UFBJJ"]: "paid", feds["IBJJF"]: "expired"}

    r = admin_client.post(f"{base}/restrictions", json={"title": "Коліно", "level": "limited"})
    assert r.status_code == 201, r.text
    assert (r.json()["since"], r.json()["active"]) == (eve.iso(), True)
    ended = admin_client.post(
        f"{base}/restrictions",
        json={"title": "Плече", "level": "limited", "since": eve.iso(-9), "until": eve.iso(-1)},
    )
    assert ended.status_code == 201 and ended.json()["active"] is False, ended.text
    active = admin_client.get("/api/v1/restrictions/active").json()
    assert [x["title"] for x in active] == ["Коліно"]
    closed = admin_client.post(f"{base}/restrictions/{r.json()['id']}/close")
    assert closed.status_code == 200, closed.text
    assert (closed.json()["closed_on"], closed.json()["active"]) == (eve.iso(), False)


# ---- competitions and trips --------------------------------------------------------------------


def test_a_tournament_is_upcoming_through_its_last_day_in_the_club(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    def tournament(name: str, day: date) -> str:
        body = {"name": name, "starts_on": day.isoformat(), "location": "Київ"}
        r = admin_client.post("/api/v1/tournaments", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    over = tournament("Перший", eve.day(-1))
    now = tournament("Другий", eve.day())
    tournament("Третій", eve.day(1))

    def names(upcoming: str) -> list[str]:
        got = admin_client.get(f"/api/v1/tournaments?upcoming={upcoming}").json()
        return [t["name"] for t in got]

    assert names("true") == ["Другий", "Третій"]
    assert names("false") == ["Перший"]
    ctx = _ctx(db, seed)
    assert [name for name, _href in home_tournaments(db, ctx)] == ["Другий", "Третій"]
    days = {row["t"].name: row["days"] for row in tournaments_widget(db, ctx)["tournaments"]}
    assert days == {"Другий": 0, "Третій": 1}
    html = admin_client.get("/tournaments").text
    assert html.index("Другий") < html.index("Третій") < html.index("Перший")  # past ones last

    # A result is dated today at the latest; the registration is still open today.
    a = athlete(admin_client, "Боєць", None)

    def result(tournament_id: str, day: date) -> int:
        body = {"tournament_id": tournament_id, "event_date": day.isoformat(), "place": 1}
        return admin_client.post(f"/api/v1/athletes/{a}/results", json=body).status_code

    assert result(over, eve.day(-1)) == 201
    assert result(now, eve.day()) == 201
    assert result(now, eve.day(1)) == 422
    # The athlete's card lists the tournaments that are not over in the club.
    r = admin_client.post(f"/api/v1/athletes/{a}/registrations", json={"tournament_id": now})
    assert r.status_code == 201, r.text
    card = admin_client.get(f"/athletes/{a}?tab=sport").text
    assert "Другий" in card

    # A trip: over yesterday or still on today.
    def team(name: str, day: date) -> None:
        body = {"name": name, "member_club_id": None, "starts_on": day.isoformat()}
        r = admin_client.post("/api/v1/teams", json=body)
        assert r.status_code == 201, r.text

    team("Поїздка вчора", eve.day(-1))
    team("Поїздка сьогодні", eve.day())
    coming = admin_client.get("/api/v1/teams?when=upcoming").json()
    assert [t["name"] for t in coming] == ["Поїздка сьогодні"]
    past = admin_client.get("/api/v1/teams?when=past").json()
    assert [t["name"] for t in past] == ["Поїздка вчора"]
    assert [c.team.name for c in teams_widget(db, ctx)["cards"]] == ["Поїздка сьогодні"]


# ---- the cabinets ------------------------------------------------------------------------------


def test_the_cabinet_lives_by_the_clubs_day(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session, eve: Evening, at: SetClock
) -> None:
    home = club(admin_client, "Північ")
    me = _born(admin_client, "Власний", eve.years_ago(18, days=1), home)  # 17 until tomorrow
    since = eve.day(-14)
    mine = _group(admin_client, home, "Вечірня", eve.today.isoweekday(), "18:00", since)
    other = _group(admin_client, home, "Ранкова", eve.wrong.isoweekday(), "07:00", since)
    for group_id in (mine, other):
        r = admin_client.post(f"/api/v1/groups/{group_id}/members", json={"athlete_ids": [me]})
        assert r.status_code == 200, r.text
    r = admin_client.post(
        "/api/v1/medical/certificates",
        data={"athlete_id": me, "issued_on": eve.iso(-300), "valid_until": eve.iso(-1)},
    )
    assert r.status_code == 201, r.text

    own = _join(app, _invite(admin_client, me, "self")["url"], "vlasnyi")
    parent = _join(app, _invite(admin_client, me, "parent")["url"], "mama", "Олена Мама")
    for cabinet_client in (own, parent):
        got = cabinet_client.get("/api/v1/my/athletes").json()
        assert [(a["id"], a["age"]) for a in got] == [(me, 17)]
    page = own.get("/my/training").text + own.get("/my/documents").text
    # One training is today: the one of the club's weekday.
    assert page.count(T("groups.portal.today")) == 1
    assert T("medical.status.expired") in page
    pages = ("/my/messages", "/my/lessons", f"/my/edit?a={me}", "/my/notifications", "/my/shop")
    for path in pages:
        assert own.get(path).status_code == 200, path

    # The next day in the club the athlete is an adult: the parent's cabinet is closed.
    at(eve.moment + timedelta(days=1))
    assert parent.get("/api/v1/my/athletes").json() == []
    assert [a["age"] for a in own.get("/api/v1/my/athletes").json()] == [18]
    assert parent.get(f"/my/messages?a={me}", follow_redirects=False).status_code in (303, 403, 404)
    user = db.scalar(select(User).where(User.username == "mama"))
    assert user is not None
    assert _link(admin_client, me, expect=422, user_id=user.id, relation="parent")


def test_cabinet_notices_ask_the_clubs_day(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session, eve: Evening, at: SetClock
) -> None:
    """A parent hears about the child while the child is a minor in the club: a notice
    is queued, and one that waits is dropped once the child is eighteen there."""
    child = _born(admin_client, "Мала", eve.years_ago(18, days=1))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama", "Олена Мама")
    user = db.scalar(select(User).where(User.username == "mama"))
    assert user is not None

    def told() -> list[Delivery]:
        db.expire_all()
        stmt = select(Delivery).where(
            Delivery.recipient_user_id == user.id, Delivery.kind == "my.change_decided"
        )
        return list(db.scalars(stmt))

    # The parent asks for a change and the administrator rejects it: the parent is told.
    r = parent.post(f"/api/v1/my/athletes/{child}/changes", json={"phone": "+380509998877"})
    assert r.status_code == 200 and r.json(), r.text
    change_id = r.json()[0]["id"]
    assert told() == []
    at(eve.moment + timedelta(days=1))  # eighteen in the club: the parent's cabinet is closed
    r = admin_client.post(f"/api/v1/changes/{change_id}/reject", json={"note": "Ні"})
    assert r.status_code == 200, r.text
    assert told() == []  # decided a day later: the author no longer has the cabinet

    # The same a day earlier: told, and the notice that waits is dropped the next day.
    at(eve.moment)
    r = parent.post(f"/api/v1/my/athletes/{child}/changes", json={"phone": "+380501234567"})
    assert r.status_code == 200 and r.json(), r.text
    r = admin_client.post(f"/api/v1/changes/{r.json()[0]['id']}/reject", json={"note": "Ні"})
    assert r.status_code == 200, r.text
    queued = told()
    assert len(queued) >= 1 and all(cabinet.still_allowed(db, d) for d in queued)
    at(eve.moment + timedelta(days=1))
    assert not any(cabinet.still_allowed(db, d) for d in queued)


# ---- reminders ---------------------------------------------------------------------------------


def _occasion(admin: TestClient, db: Session, seed: Seed, kind: str, day: date, name: str) -> None:
    """Something a rule of ``kind`` reports, falling on ``day``."""
    if kind == "birthday":
        _set_birthday(db, athlete(admin, name, None), day.replace(year=day.year - 10))
    elif kind == "tournament_upcoming":
        body = {"name": name, "starts_on": day.isoformat(), "location": "Київ"}
        assert admin.post("/api/v1/tournaments", json=body).status_code == 201
    elif kind == "medical_expiring":
        data = {
            "athlete_id": athlete(admin, name, None),
            "issued_on": (day - timedelta(days=300)).isoformat(),
            "valid_until": day.isoformat(),
        }
        assert admin.post("/api/v1/medical/certificates", data=data).status_code == 201
    elif kind == "insurance_expiring":
        body = {"provider": "ARX", "policy_number": name, "valid_until": day.isoformat()}
        url = f"/api/v1/athletes/{athlete(admin, name, None)}/insurance"
        assert admin.post(url, json=body).status_code == 201
    elif kind == "team_departure":
        body = {"name": name, "member_club_id": None, "starts_on": day.isoformat()}
        assert admin.post("/api/v1/teams", json=body).status_code == 201
    elif kind == "equipment_return":
        r = admin.post("/api/v1/equipment/items", json={"name": name})
        assert r.status_code == 201, r.text
        body = {
            "item_id": r.json()["id"],
            "athlete_id": athlete(admin, name, None),
            "due_on": day.isoformat(),
        }
        assert admin.post("/api/v1/equipment/issues", json=body).status_code == 201
    elif kind in ("membership_expiring", "membership_debt"):
        plan = {"name": name, "price": "1200", "duration_months": 1}
        r = admin.post("/api/v1/membership/plans", json=plan)
        assert r.status_code == 201, r.text
        # It ends on the day; or, for a debt, it began six days before it: that rule
        # counts its three days from the start of the membership.
        start = day - timedelta(days=27 if kind == "membership_expiring" else 6)
        end = day if kind == "membership_expiring" else start + timedelta(days=30)
        body = {
            "athlete_id": athlete(admin, name, None),
            "plan_id": r.json()["id"],
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        assert admin.post("/api/v1/membership", json=body).status_code == 201
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    [
        "birthday",
        "tournament_upcoming",
        "medical_expiring",
        "insurance_expiring",
        "team_departure",
        "equipment_return",
        "membership_expiring",
        "membership_debt",
    ],
)
def test_a_reminder_counts_its_days_from_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening, kind: str
) -> None:
    """ "In three days" by the club's calendar, for every kind of reminder: the scan run
    by the scheduler (its own clock, no time handed in)."""
    _occasion(admin_client, db, seed, kind, eve.day(3), "Вчасно")
    other = eve.wrong
    if kind == "membership_debt" and other < eve.today:
        # A debt is told on its day and, when that day was missed, on the days after:
        # "not today" is a day that has not come yet.
        other = eve.day(1)
    _occasion(admin_client, db, seed, kind, other + timedelta(days=3), "Не сьогодні")
    _rule(db, seed, kind=kind, days_before=3, send_time="00:00", user_ids=[seed.admin.id])
    assert delivery.daily_scan(db) == 1
    queued = db.scalars(select(Delivery)).all()
    assert len(queued) == 1 and "Вчасно" in f"{queued[0].title} {queued[0].body}"
    assert delivery.daily_scan(db) == 0  # once


def test_a_custom_reminder_and_the_widget_use_the_clubs_day(
    admin_client: TestClient, seed: Seed, db: Session, eve: Evening
) -> None:
    common = {"kind": "custom", "days_before": 0, "send_time": "00:00", "user_ids": [seed.admin.id]}
    _rule(db, seed, name="today", custom_text="Сьогодні", custom_date=eve.day(), **common)
    _rule(db, seed, name="wrong", custom_text="Не сьогодні", custom_date=eve.wrong, **common)
    assert delivery.daily_scan(db) == 1
    sent = db.scalars(select(Delivery)).all()
    assert [d.title for d in sent] == ["Сьогодні"]
    assert f"{eve.today:%d.%m.%Y}" in sent[0].body


# ---- two clubs in one installation --------------------------------------------------------


def _second_club(db: Session, slug: str, zone: str) -> Club:
    other = Club(name=slug.title(), slug=slug)
    db.add(other)
    db.flush()
    admin = add_user(db, other, f"admin-{slug}", ADMIN_PASSWORD, Role.ADMIN)
    _set_zone(db, other.id, admin.id, zone)
    return other


def test_two_clubs_have_their_own_day_at_the_same_moment(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session, at: SetClock
) -> None:
    _second_club(db, "new-york", NEW_YORK)
    at(_utc(2025, 6, 30, 22, 30))  # 1 July 01:30 in Kyiv, 30 June 18:30 in New York
    with TestClient(app) as ny_client:
        web_login(ny_client, "admin-new-york", ADMIN_PASSWORD)
        shown: dict[str, tuple[int, bool, str, str]] = {}
        for name, member in (("kyiv", admin_client), ("new-york", ny_client)):
            born = _born(member, "Ювіляр", date(2007, 7, 1))
            got = member.get(f"/api/v1/athletes/{born}").json()
            club(member, "Північ")
            html = member.get("/attendance/day?date=2999-01-01").text
            day = html.split('name="date" value="', 1)[1][:10]
            home = member.get("/").text.split('<time datetime="', 1)[1][:10]
            shown[name] = (got["age"], got["minor"], day, home)
    assert shown == {
        "kyiv": (18, False, "2025-07-01", "2025-07-01"),
        "new-york": (17, True, "2025-06-30", "2025-06-30"),
    }


# ---- the nights when the clocks change -----------------------------------------------------


@pytest.mark.parametrize(
    ("night", "hours"),
    [(date(2025, 3, 30), 23), (date(2025, 10, 26), 25)],
    ids=["spring", "autumn"],
)
def test_no_day_is_skipped_or_repeated_when_the_clocks_change(
    admin_client: TestClient, seed: Seed, db: Session, at: SetClock, night: date, hours: int
) -> None:
    """Kyiv, the last Sunday of March and of October: every quarter of an hour from the
    noon before to the noon after. The date only goes forward, a day at a time, each
    new day begins at 00:00 on the club's clock, and the night itself is one day."""
    zone = ZoneInfo(KYIV)
    start = datetime.combine(night - timedelta(days=1), datetime.min.time(), zone) + timedelta(
        hours=12
    )
    moment = start.astimezone(UTC)
    seen: list[date] = []
    midnights: dict[date, datetime] = {}
    while len(seen) < 4 * 48:
        at(moment)
        today = clock.club_today(db, seed.club.id)
        local = clock.club_local_now(db, seed.club.id)
        assert today == local.date() == _ctx(db, seed).today()
        if seen and today != seen[-1]:
            assert today == seen[-1] + timedelta(days=1)
            assert (local.hour, local.minute) == (0, 0)
            midnights[today] = moment
        seen.append(today)
        moment += timedelta(minutes=15)
    assert sorted(set(seen)) == [night - timedelta(days=1), night, night + timedelta(days=1)]
    length = midnights[night + timedelta(days=1)] - midnights[night]
    assert length == timedelta(hours=hours)
    club(admin_client, "Північ")
    # 00:00-04:00 on the club's clock that night, the hour that is skipped or comes
    # twice included: the pages show the same day.
    for minutes in range(0, 5 * 60, 30):
        at(midnights[night] + timedelta(minutes=minutes))
        if clock.club_today(db, seed.club.id) != night:
            continue
        html = admin_client.get("/attendance/day?date=2999-01-01").text
        assert f'name="date" value="{night.isoformat()}"' in html


def test_a_send_time_in_the_hour_that_is_skipped_or_repeated(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """A reminder set for 03:30. In spring the clock goes from 02:59 to 04:00: it is
    sent at 04:00, the first moment the clock is past 03:30. In autumn 03:30 comes
    twice: it is sent the first time and not again."""
    _set_birthday(db, athlete(admin_client, "Весняний", None), date(2010, 3, 30))
    _set_birthday(db, athlete(admin_client, "Осінній", None), date(2010, 10, 26))
    _rule(db, seed, send_time="03:30", user_ids=[seed.admin.id])

    assert delivery.daily_scan(db, now=_utc(2025, 3, 30, 0, 45)) == 0  # 02:45
    assert delivery.daily_scan(db, now=_utc(2025, 3, 30, 1, 0)) == 1  # 04:00, no 03:30 today
    assert delivery.daily_scan(db, now=_utc(2025, 3, 30, 1, 30)) == 0

    assert delivery.daily_scan(db, now=_utc(2025, 10, 26, 0, 15)) == 0  # 03:15, summer time
    assert delivery.daily_scan(db, now=_utc(2025, 10, 26, 0, 30)) == 1  # 03:30, the first one
    assert delivery.daily_scan(db, now=_utc(2025, 10, 26, 1, 15)) == 0  # 03:15 again
    assert delivery.daily_scan(db, now=_utc(2025, 10, 26, 1, 30)) == 0  # 03:30 again: once a day


def test_a_send_time_after_the_last_scan_of_the_day_is_sent_at_it(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """The scan runs every 15 minutes, the last one at 23:45. A reminder set for 23:50
    goes out at that scan, on its own day, instead of never."""
    from app.modules.notifications.jobs import JOBS

    scan_job = next(j for j in JOBS if j.id == "notifications.daily_scan")
    assert scan_job.cron == {"minute": "*/15"} and delivery.LAST_SCAN == "23:45"
    _set_birthday(db, athlete(admin_client, "Пізній", None), date(2010, 12, 16))
    _rule(db, seed, send_time="23:50", user_ids=[seed.admin.id])

    assert delivery.daily_scan(db, now=_utc(2026, 12, 16, 21, 30)) == 0  # 23:30 in Kyiv
    assert delivery.daily_scan(db, now=_utc(2026, 12, 16, 21, 45)) == 1  # 23:45
    assert delivery.daily_scan(db, now=_utc(2026, 12, 16, 22, 0)) == 0  # 00:00: once


def test_a_day_the_zone_change_jumped_over_is_caught_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """The club's zone is moved east across midnight while the send time of the old day
    has not come: in the new zone that day is over. Its reminders are sent at once,
    nothing is sent twice, and a rule nobody looked at for days brings no old news."""
    _set_zone(db, seed.club.id, seed.admin.id, LOS_ANGELES)
    born = {"Чотирнадцятий": 14, "Пятнадцятий": 15, "Шістнадцятий": 16, "Двадцятий": 20}
    for last, day in born.items():
        _set_birthday(db, athlete(admin_client, last, None), date(2010, 12, day))
    _rule(db, seed, send_time="20:00", user_ids=[seed.admin.id])

    def scan(*moment: int) -> int:
        return delivery.daily_scan(db, now=_utc(2026, 12, *moment))

    def told() -> list[str]:
        db.expire_all()
        sent = db.scalars(select(Delivery).order_by(Delivery.created_at, Delivery.id)).all()
        return [last for d in sent for last in born if last in f"{d.title} {d.body}"]

    assert scan(15, 4, 0) == 1  # 20:00 on the 14th in Los Angeles: its own day
    assert scan(16, 3, 0) == 0  # 19:00 on the 15th: an hour before the send time
    # The club moves to Kyiv, where it is 05:00 on the 16th: the 15th never had its time.
    _set_zone(db, seed.club.id, seed.admin.id, KYIV)
    assert scan(16, 3, 5) == 1 and told() == ["Чотирнадцятий", "Пятнадцятий"]
    assert scan(16, 3, 20) == 0  # once
    assert scan(16, 18, 0) == 1 and told()[-1] == "Шістнадцятий"  # 20:00 in Kyiv
    # West again (10:30 on the 16th there) and back: the 16th is not told a second time.
    _set_zone(db, seed.club.id, seed.admin.id, LOS_ANGELES)
    assert scan(16, 18, 30) == 0
    _set_zone(db, seed.club.id, seed.admin.id, KYIV)
    assert scan(16, 18, 45) == 0
    # Nobody looked at the rule from the 17th to the 20th (the server was off): on the
    # 21st the birthday of the 20th is old news and stays untold.
    assert scan(21, 3, 0) == 0 and scan(21, 18, 0) == 0
    assert told() == ["Чотирнадцятий", "Пятнадцятий", "Шістнадцятий"]


def test_quiet_hours_on_the_nights_when_the_clocks_change() -> None:
    """Quiet while the club's wall clock is inside the quiet hours; the end a notice
    waits for is a moment, and a moment in a skipped hour is an hour later."""
    quiet = cabinet.quiet_until
    # The usual night, 21:00-08:00: the morning comes at 08:00 on the new clock.
    assert quiet(_utc(2025, 3, 30, 0, 30), KYIV, "21:00", "08:00") == _utc(2025, 3, 30, 5, 0)
    assert quiet(_utc(2025, 10, 26, 0, 30), KYIV, "21:00", "08:00") == _utc(2025, 10, 26, 6, 0)
    assert quiet(_utc(2025, 10, 26, 1, 30), KYIV, "21:00", "08:00") == _utc(2025, 10, 26, 6, 0)
    assert quiet(_utc(2025, 3, 30, 5, 0), KYIV, "21:00", "08:00") is None  # 08:00
    assert quiet(_utc(2025, 10, 26, 6, 0), KYIV, "21:00", "08:00") is None  # 08:00
    # Quiet hours that end at 03:30. Spring: there is no 03:30; at 02:45 the end is an
    # hour later (04:30), and at 04:00 the clock is past 03:30: not quiet.
    assert quiet(_utc(2025, 3, 30, 0, 45), KYIV, "21:00", "03:30") == _utc(2025, 3, 30, 1, 30)
    assert quiet(_utc(2025, 3, 30, 1, 0), KYIV, "21:00", "03:30") is None
    # Autumn: quiet until the first 03:30, and again while the clock shows 03:00-03:29
    # the second time (a notice is tried again every two minutes and goes out at 03:30).
    assert quiet(_utc(2025, 10, 26, 0, 15), KYIV, "21:00", "03:30") == _utc(2025, 10, 26, 0, 30)
    assert quiet(_utc(2025, 10, 26, 0, 30), KYIV, "21:00", "03:30") is None  # the first 03:30
    assert quiet(_utc(2025, 10, 26, 1, 15), KYIV, "21:00", "03:30") == _utc(2025, 10, 26, 0, 30)
    assert quiet(_utc(2025, 10, 26, 1, 30), KYIV, "21:00", "03:30") is None  # the second 03:30


def test_a_post_scheduled_for_local_time_is_the_clubs_time(
    admin_client: TestClient, seed: Seed, db: Session, settings: Settings
) -> None:
    """The time typed on the Telegram page is the club's wall clock. An hour that does
    not exist is taken an hour later, of an hour that comes twice the first."""

    def scheduled(text: str) -> datetime | None:
        errors: dict[str, str] = {}
        svc = HubService(db, _ctx(db, seed), settings, get_translator("uk"))
        when = svc._schedule(text, errors)
        assert not errors
        return when

    assert scheduled("2027-07-01T10:00") == _utc(2027, 7, 1, 7, 0)  # Kyiv, UTC+3
    assert scheduled("2027-03-28T03:30") == _utc(2027, 3, 28, 1, 30)  # no such hour: 04:30
    assert scheduled("2027-10-31T03:30") == _utc(2027, 10, 31, 0, 30)  # the first 03:30
    _set_zone(db, seed.club.id, seed.admin.id, NEW_YORK)
    assert scheduled("2027-07-01T10:00") == _utc(2027, 7, 1, 14, 0)


def test_a_post_scheduled_inside_the_repeated_hour_is_the_one_ahead(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kyiv, 31 October 2027: the clock shows 03:00-03:59 twice (00:00-00:59 and
    01:00-01:59 UTC). "03:30" typed after the first 03:30 has passed is the second one;
    typed after both, it is the past: the post goes out at once."""

    def scheduled(now: datetime, text: str) -> datetime | None:
        monkeypatch.setattr(hub_service, "utcnow", lambda: now)
        errors: dict[str, str] = {}
        svc = HubService(db, _ctx(db, seed), settings, get_translator("uk"))
        when = svc._schedule(text, errors)
        assert not errors
        return when

    autumn = "2027-10-31T03:30"
    assert scheduled(_utc(2027, 10, 30, 23, 45), autumn) == _utc(2027, 10, 31, 0, 30)  # 02:45
    assert scheduled(_utc(2027, 10, 31, 0, 15), autumn) == _utc(2027, 10, 31, 0, 30)  # 03:15
    assert scheduled(_utc(2027, 10, 31, 0, 45), autumn) == _utc(2027, 10, 31, 1, 30)  # 03:45
    assert scheduled(_utc(2027, 10, 31, 1, 15), autumn) == _utc(2027, 10, 31, 1, 30)  # 03:15 again
    assert scheduled(_utc(2027, 10, 31, 1, 45), autumn) is None  # both are behind
    # An ordinary time and the hour that does not exist are what they were.
    assert scheduled(_utc(2027, 10, 31, 0, 45), "2027-10-31T05:00") == _utc(2027, 10, 31, 3, 0)
    assert scheduled(_utc(2027, 10, 31, 3, 30), "2027-10-31T05:00") is None
    spring = "2027-03-28T03:30"
    assert scheduled(_utc(2027, 3, 28, 0, 30), spring) == _utc(2027, 3, 28, 1, 30)  # 04:30
    assert scheduled(_utc(2027, 3, 28, 2, 0), spring) is None


def test_the_bot_lists_competitions_from_the_clubs_day(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    eve: Evening,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    """``/events`` in a group: a tournament that is on today in the club is listed, one
    that ended there yesterday is not, whichever day the server has."""
    for name, day in (("Сьогоднішній", eve.day()), ("Учорашній", eve.day(-1))):
        body = {"name": name, "starts_on": day.isoformat(), "location": "Київ"}
        assert admin_client.post("/api/v1/tournaments", json=body).status_code == 201
    chat = group(db, seed)
    r = admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"schedule_mode": "events"})
    assert r.status_code == 200, r.text
    tg.updates = [group_msg(1, "/events")]
    poll(db, tg)
    assert "Сьогоднішній" in last_text(tg) and "Учорашній" not in last_text(tg)


def test_the_next_leg_of_a_trip_is_found_by_the_clubs_wall_clock(
    admin_client: TestClient, seed: Seed, db: Session, at: SetClock
) -> None:
    """A departure is kept the way it is said, "on the 5th at 07:30" in the club's time,
    and it is behind when the club's clock is past it."""
    r = admin_client.put(API, json={"key": ZONE, "value": NEW_YORK})
    assert r.status_code == 200, r.text
    at(_utc(2025, 7, 5, 11, 0))  # 07:00 in New York, 14:00 in Kyiv
    body = {"name": "Кубок", "member_club_id": None, "starts_on": "2025-07-05"}
    team = admin_client.post("/api/v1/teams", json=body).json()
    for title, when in (("Автобус", "2025-07-05T07:30"), ("Зважування", "2025-07-05T12:00")):
        leg = {"kind": "departure", "title": title, "starts_at": when}
        r = admin_client.post(f"/api/v1/teams/{team['id']}/legs", json=leg)
        assert r.status_code == 201, r.text

    def next_leg() -> str | None:
        cards = teams_widget(db, _ctx(db, seed))["cards"]
        return cards[0].next_leg.title if cards[0].next_leg else None

    assert next_leg() == "Автобус"  # 07:00: the bus has not left
    at(_utc(2025, 7, 5, 11, 45))  # 07:45
    assert next_leg() == "Зважування"
    at(_utc(2025, 7, 5, 16, 30))  # 12:30
    assert next_leg() is None


# ---- times on pages ----------------------------------------------------------------------------


def test_stored_moments_are_printed_in_the_clubs_zone(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A moment is stored in UTC and shown as the club's wall clock read it."""
    with monkeypatch.context() as patch:
        patch.setattr(audit_service, "utcnow", lambda: _utc(2025, 6, 30, 22, 30))
        with get_db().session() as session:
            record(session, "probe", "club", seed.club.id, club_id=seed.club.id, summary="probe")
            session.commit()
    row = db.scalar(select(AuditLog).where(AuditLog.summary == "probe"))
    assert row is not None and row.created_at.replace(tzinfo=None) == datetime(2025, 6, 30, 22, 30)

    assert "01.07.2025 01:30" in admin_client.get("/admin/audit").text  # Kyiv, the next day

    def listed(**days: str) -> bool:
        """Is the record found by the dates of the audit log's filter?"""
        got = admin_client.get("/api/v1/admin/audit", params={"action": "probe", **days})
        assert got.status_code == 200, got.text
        return [r["summary"] for r in got.json()] == ["probe"]

    # The dates of the filter are the club's days, like the times on the page.
    assert listed(date_from="2025-07-01", date_to="2025-07-01")
    assert not listed(date_to="2025-06-30")
    r = admin_client.put(API, json={"key": ZONE, "value": NEW_YORK})
    assert r.status_code == 200, r.text
    assert "30.06.2025 18:30" in admin_client.get("/admin/audit").text
    assert listed(date_from="2025-06-30", date_to="2025-06-30")
    assert not listed(date_from="2025-07-01")
    assert "30.06.2025 18:30" not in admin_client.get("/admin/audit?date_from=2025-07-01").text

    # A letter says the time of the club it is sent for.
    reset = PasswordResetService(db, settings)
    assert reset._local_time(_utc(2025, 6, 30, 22, 30), seed.club.id) == "30.06.2025 18:30"
    _set_zone(db, seed.club.id, seed.admin.id, KYIV)
    assert reset._local_time(_utc(2025, 6, 30, 22, 30), seed.club.id) == "01.07.2025 01:30"


def test_a_page_without_a_club_has_the_installations_day(
    app: FastAPI, client: TestClient, at: SetClock, db: Session
) -> None:
    """Nobody is signed in (the setup wizard, the sign-in page): no club, so the
    installation's zone, never the server's own date."""
    at(_utc(2025, 6, 30, 22, 30))
    assert client.get("/setup").status_code == 200  # the first run: there is no club yet
    home = Club(name="Test Club", slug="test-club")
    db.add(home)
    db.flush()
    add_user(db, home, "admin", ADMIN_PASSWORD, Role.ADMIN, superadmin=True)

    @app.get("/probe-anonymous-clock")
    def probe(page: PageDep) -> dict[str, str]:
        moment = datetime(2025, 6, 30, 22, 30)
        return {
            "zone": str(page.zone()),
            "today": page.today().isoformat(),
            "at": page.fmt_dt(moment),
            "on": page.fmt_date(moment),
            "day": page.fmt_date(date(2025, 6, 30)),
            "text": page.fmt_iso("2025-06-30T22:30:00+00:00"),
            "junk": page.fmt_iso("not a moment"),
        }

    assert client.get("/probe-anonymous-clock").json() == {
        "zone": KYIV,
        "today": "2025-07-01",
        "at": "01.07.2025 01:30",
        "on": "01.07.2025",
        "day": "30.06.2025",
        "text": "01.07.2025 01:30",
        "junk": "not a moment",
    }
    assert client.get("/login").status_code == 200


# ---- the cost ------------------------------------------------------------------------------------


def test_a_long_list_finds_the_zone_once(
    admin_client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ages of every athlete on a page, the day of every row: the zone is found once a
    request and the options are not read from the database again, with three athletes
    in the club or with five hundred more."""
    lookups: list[str] = []
    statements: list[str] = []
    real_zone, real_zone_of = clock.club_timezone, clock.zone_of

    def counted_zone(session: Session, club_id: str) -> ZoneInfo:
        lookups.append("club_timezone")
        return real_zone(session, club_id)

    def counted_zone_of(club_id: str) -> ZoneInfo:
        lookups.append("zone_of")
        return real_zone_of(club_id)

    monkeypatch.setattr(clock, "club_timezone", counted_zone)
    monkeypatch.setattr(clock, "zone_of", counted_zone_of)

    def on_execute(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "club_option" in statement:
            statements.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        home = club(admin_client, "Північ")

        def cost(path: str) -> tuple[int, int]:
            lookups.clear()
            statements.clear()
            r = admin_client.get(path)
            assert r.status_code == 200, r.text
            return len(lookups), len(statements)

        paths = ("/api/v1/athletes?size=200", "/athletes", "/api/v1/medical", "/insurance")
        for i in range(3):
            athlete(admin_client, f"Перший{i}", home)
        few = {path: cost(path) for path in paths}
        db.add_all(
            Athlete(
                club_id=seed.club.id,
                member_club_id=home,
                last_name=f"Другий{i:03}",
                first_name="Тест",
                birth_date=date(2008, 1, 1) + timedelta(days=i),
                sort_name=f"другий{i:03} тест",
            )
            for i in range(500)
        )
        db.commit()
        listed = admin_client.get("/api/v1/athletes?size=200").json()
        assert (listed["total"], len(listed["items"])) == (503, 200)
        assert len(admin_client.get("/api/v1/medical").json()) == 503
        many = {path: cost(path) for path in paths}
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    assert many == few
    # The request's context found the zone once; the API asks nothing more.
    assert few["/api/v1/athletes?size=200"] == (1, 0)
    assert all(queries == 0 for _lookups, queries in few.values())
