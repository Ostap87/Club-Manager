"""The club's clock: "now" and "today" by the club's time zone, in services, jobs, on the
home page and in the notifications."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core import clock, options, timezones
from app.core.auth.deps import ActorDep, ClubCtx
from app.core.clock import club_local_now, club_timezone, club_today
from app.core.context import SYSTEM, Actor, ClubContext
from app.core.db import get_db, utcnow
from app.core.ids import new_id
from app.core.models import Club, ClubOptionValue, Role
from app.core.options import ClubOptions
from app.core.web.templating import PageDep, templates
from app.modules.notifications import delivery, jobs
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete
from tests.api.test_cabinet_reminders import _announce, _family, _link_telegram, _mine, _settings
from tests.api.test_notifications import _rule, _set_birthday
from tests.conftest import ADMIN_PASSWORD, Seed, add_user

ZONE = options.TIMEZONE
API = "/api/v1/admin/options"
KYIV = ZoneInfo("Europe/Kyiv")
NEW_YORK = ZoneInfo("America/New_York")

SetClock = Callable[[datetime], None]


@pytest.fixture(autouse=True)
def installation(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """The installation in Kyiv (whatever the machine's own ``.env`` says) unless a test
    moves it, and nothing cached from another test."""

    def move(name: str) -> None:
        monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone=name))
        options.reset_cache()

    move("Europe/Kyiv")
    yield move
    options.reset_cache()


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch) -> SetClock:
    """Set the clock: ``at(datetime(..., tzinfo=UTC))``."""

    def set_clock(moment: datetime) -> None:
        monkeypatch.setattr(clock, "_utcnow", lambda: moment)

    return set_clock


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


def _set_zone(db: Session, club_id: str, admin_id: str, zone: str) -> None:
    ClubOptions(db, club_id).set(ZONE, zone, Actor(admin_id, "Admin", club_id, Role.ADMIN))
    db.commit()


def _club_in(db: Session, slug: str, zone: str) -> Club:
    other = Club(name=slug.title(), slug=slug)
    db.add(other)
    db.flush()
    admin = add_user(db, other, f"admin-{slug}", ADMIN_PASSWORD, Role.ADMIN)
    _set_zone(db, other.id, admin.id, zone)
    return other


def _fresh_today(club_id: str) -> date:
    """As a background job asks: a session of its own, no request."""
    with get_db().session() as session:
        return club_today(session, club_id)


# ---- today ----------------------------------------------------------------------------------


def test_today_is_each_clubs_own_around_midnight(
    app: FastAPI, seed: Seed, db: Session, at: SetClock
) -> None:
    kyiv = seed.club.id  # did not choose: the installation's zone
    new_york = _club_in(db, "new-york", "America/New_York").id
    assert club_timezone(db, kyiv) == KYIV and club_timezone(db, new_york) == NEW_YORK

    # 15 December, a second before midnight in Kyiv (UTC+2): afternoon in New York.
    at(_utc(2025, 12, 15, 21, 59, 59))
    assert club_today(db, kyiv) == date(2025, 12, 15)
    assert club_local_now(db, kyiv).isoformat() == "2025-12-15T23:59:59+02:00"
    assert club_today(db, new_york) == date(2025, 12, 15)
    assert club_local_now(db, new_york).isoformat() == "2025-12-15T16:59:59-05:00"
    # Midnight in Kyiv: a new day there, the same day in New York.
    at(_utc(2025, 12, 15, 22, 0, 0))
    assert club_today(db, kyiv) == date(2025, 12, 16)
    assert club_local_now(db, kyiv).isoformat() == "2025-12-16T00:00:00+02:00"
    assert club_today(db, new_york) == date(2025, 12, 15)
    # A second before midnight in New York (UTC-5), then midnight.
    at(_utc(2025, 12, 16, 4, 59, 59))
    assert club_today(db, new_york) == date(2025, 12, 15)
    assert club_today(db, kyiv) == date(2025, 12, 16)
    at(_utc(2025, 12, 16, 5, 0, 0))
    assert club_today(db, new_york) == date(2025, 12, 16)
    assert club_local_now(db, new_york).isoformat() == "2025-12-16T00:00:00-05:00"

    # The same for a background job (its own session) and for a context built by hand,
    # which has no session at all.
    at(_utc(2025, 12, 15, 23, 0, 0))
    assert _fresh_today(kyiv) == date(2025, 12, 16)
    assert _fresh_today(new_york) == date(2025, 12, 15)
    assert ClubContext(kyiv, SYSTEM).today() == date(2025, 12, 16)
    assert ClubContext(new_york, SYSTEM).today() == date(2025, 12, 15)
    assert ClubContext(new_york, SYSTEM).local_now().isoformat() == "2025-12-15T18:00:00-05:00"


def test_a_context_built_by_hand_finds_the_zone_itself(
    app: FastAPI, seed: Seed, db: Session, at: SetClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_york = _club_in(db, "new-york", "America/New_York").id
    at(_utc(2025, 12, 15, 23, 0, 0))
    # Nothing is cached about the club: the zone is read through a short session.
    options.reset_cache()
    assert options.cached_value(new_york, ZONE) is None
    assert ClubContext(new_york, SYSTEM).today() == date(2025, 12, 15)
    # From then on the cache answers; no database is asked.
    assert options.cached_value(new_york, ZONE) == "America/New_York"
    monkeypatch.setattr(clock, "get_db", lambda: pytest.fail("the cache answers"))
    assert ClubContext(new_york, SYSTEM).today() == date(2025, 12, 15)
    assert ClubContext(seed.club.id, SYSTEM, zone=KYIV).today() == date(2025, 12, 16)
    # Without a database at all (a unit test) the installation's zone answers.
    options.reset_cache()

    def no_database() -> None:
        raise RuntimeError("Database not initialised")

    monkeypatch.setattr(clock, "get_db", no_database)
    assert ClubContext(new_york, SYSTEM).today() == date(2025, 12, 16)


def test_a_request_gets_the_clubs_clock_in_its_context(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, at: SetClock
) -> None:
    @app.get("/probe-clock")
    def probe(ctx: ClubCtx) -> dict[str, str]:
        return {
            "zone": str(ctx.zone),
            "today": ctx.today().isoformat(),
            "now": ctx.local_now().isoformat(),
        }

    @app.get("/probe-page-clock")  # the same from the page helper, in a route and a template
    def page_probe(page: PageDep, actor: ActorDep) -> HTMLResponse:
        source = "{{ page.today().isoformat() }}|{{ page.local_now().isoformat() }}"
        html = templates().env.from_string(source).render(page.context())
        return HTMLResponse(f"{html}|{page.today().isoformat()}")

    at(_utc(2024, 7, 1, 22, 30))
    assert admin_client.get("/probe-clock").json() == {
        "zone": "Europe/Kyiv",
        "today": "2024-07-02",
        "now": "2024-07-02T01:30:00+03:00",
    }
    shown = "2024-07-02|2024-07-02T01:30:00+03:00|2024-07-02"
    assert admin_client.get("/probe-page-clock").text == shown
    r = admin_client.put(API, json={"key": ZONE, "value": "America/New_York"})
    assert r.status_code == 200, r.text
    # The next request of anybody in the club has the new zone.
    assert coach_client.get("/probe-clock").json() == {
        "zone": "America/New_York",
        "today": "2024-07-01",
        "now": "2024-07-01T18:30:00-04:00",
    }
    shown = "2024-07-01|2024-07-01T18:30:00-04:00|2024-07-01"
    assert coach_client.get("/probe-page-clock").text == shown


def test_kyiv_daylight_saving_changes(app: FastAPI, seed: Seed, db: Session, at: SetClock) -> None:
    """The last Sunday of March and of October: the offset changes at 01:00 UTC, and the
    day begins an hour earlier (or later) in UTC from then on."""
    club = seed.club.id

    def shown(moment: datetime) -> str:
        at(moment)
        assert club_today(db, club) == club_local_now(db, club).date()
        return club_local_now(db, club).isoformat()

    # 31 March 2024: 03:00 becomes 04:00 (UTC+2 -> UTC+3).
    assert shown(_utc(2024, 3, 30, 21, 59, 59)) == "2024-03-30T23:59:59+02:00"
    assert shown(_utc(2024, 3, 30, 22, 0, 0)) == "2024-03-31T00:00:00+02:00"
    assert shown(_utc(2024, 3, 31, 0, 59, 59)) == "2024-03-31T02:59:59+02:00"
    assert shown(_utc(2024, 3, 31, 1, 0, 0)) == "2024-03-31T04:00:00+03:00"
    # That evening midnight comes at 21:00 UTC, not at 22:00.
    assert shown(_utc(2024, 3, 31, 20, 59, 59)) == "2024-03-31T23:59:59+03:00"
    assert shown(_utc(2024, 3, 31, 21, 0, 0)) == "2024-04-01T00:00:00+03:00"

    # 27 October 2024: 04:00 becomes 03:00 (UTC+3 -> UTC+2).
    assert shown(_utc(2024, 10, 26, 20, 59, 59)) == "2024-10-26T23:59:59+03:00"
    assert shown(_utc(2024, 10, 26, 21, 0, 0)) == "2024-10-27T00:00:00+03:00"
    assert shown(_utc(2024, 10, 27, 0, 59, 59)) == "2024-10-27T03:59:59+03:00"
    assert shown(_utc(2024, 10, 27, 1, 0, 0)) == "2024-10-27T03:00:00+02:00"
    # The day is 25 hours long: at 21:00 UTC it is still the 27th, midnight is at 22:00.
    assert shown(_utc(2024, 10, 27, 21, 0, 0)) == "2024-10-27T23:00:00+02:00"
    assert shown(_utc(2024, 10, 27, 21, 59, 59)) == "2024-10-27T23:59:59+02:00"
    assert shown(_utc(2024, 10, 27, 22, 0, 0)) == "2024-10-28T00:00:00+02:00"


def test_a_stored_zone_that_is_no_zone_falls_back_and_warns(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    at: SetClock,
    installation: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Somebody edited the table by hand: the pages keep working on the installation's
    zone, and the log says what is wrong."""
    club = seed.club.id
    installation("America/New_York")
    row = {"id": new_id(), "club_id": club, "key": ZONE, "value": "Mars/Olympus"}
    db.execute(insert(ClubOptionValue).values(updated_at=utcnow(), **row))
    db.commit()
    at(_utc(2024, 7, 1, 22, 30))  # 1 July in New York, 2 July in Kyiv
    with caplog.at_level(logging.WARNING, logger="app.core.options"):
        assert club_timezone(db, club) == NEW_YORK
        assert club_today(db, club) == date(2024, 7, 1)
        assert ClubContext(club, SYSTEM).today() == date(2024, 7, 1)
        home = admin_client.get("/")
        assert home.status_code == 200 and '<time datetime="2024-07-01">' in home.text
        assert admin_client.get("/admin/options").status_code == 200
    warned = [r.getMessage() for r in caplog.records if "is not valid" in r.getMessage()]
    assert len(warned) == 1 and "Mars/Olympus" in warned[0] and ZONE in warned[0]
    # The administrator chooses a zone on the page and the bad value is gone.
    r = admin_client.put(API, json={"key": ZONE, "value": "Europe/Kyiv"})
    assert r.status_code == 200, r.text
    assert club_today(db, club) == date(2024, 7, 2)
    stored = db.scalars(select(ClubOptionValue.value).where(ClubOptionValue.club_id == club))
    assert list(stored) == ["Europe/Kyiv"]


# ---- the home page --------------------------------------------------------------------------


def test_the_home_page_shows_the_clubs_date(
    admin_client: TestClient, coach_client: TestClient, at: SetClock
) -> None:
    at(_utc(2024, 7, 1, 22, 30))  # already 2 July in Kyiv, still 1 July in New York
    for member in (admin_client, coach_client):
        html = member.get("/").text
        assert '<time datetime="2024-07-02">' in html and "2 липня" in html
    r = admin_client.put(API, json={"key": ZONE, "value": "America/New_York"})
    assert r.status_code == 200, r.text
    for member in (admin_client, coach_client):
        html = member.get("/").text
        assert '<time datetime="2024-07-01">' in html and "1 липня" in html


# ---- notifications --------------------------------------------------------------------------


def _birthday_rule(admin: TestClient, db: Session, seed: Seed, born: date) -> None:
    _set_birthday(db, athlete(admin, "Іменинник", None), born)
    _rule(db, seed, user_ids=[seed.admin.id])  # every birthday, at 09:00


def test_reminders_are_sent_by_the_clubs_clock(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """The send time and "today" of the daily scan are the club's."""
    _birthday_rule(admin_client, db, seed, date(2010, 6, 10))
    _set_zone(db, seed.club.id, seed.admin.id, "America/New_York")
    # 10 June, 10:30 in Kyiv (the installation) but 03:30 in New York: too early.
    assert delivery.daily_scan(db, now=_utc(2024, 6, 10, 7, 30)) == 0
    assert delivery.daily_scan(db, now=_utc(2024, 6, 10, 12, 59)) == 0  # 08:59
    assert delivery.daily_scan(db, now=_utc(2024, 6, 10, 13, 0)) == 1  # 09:00 in New York
    assert delivery.daily_scan(db, now=_utc(2024, 6, 10, 18, 0)) == 0  # once

    # 11 June, 02:00 in Kyiv is still the evening of the 10th in New York: the birthday
    # of the 11th has not come, although 09:00 of "some" day has passed.
    _set_birthday(db, athlete(admin_client, "Завтрашній", None), date(2011, 6, 11))
    assert delivery.daily_scan(db, now=_utc(2024, 6, 10, 23, 0)) == 0
    assert delivery.daily_scan(db, now=_utc(2024, 6, 11, 13, 0)) == 1
    # A club on the other side of the ocean has its own morning.
    _set_zone(db, seed.club.id, seed.admin.id, "Europe/Kyiv")
    _set_birthday(db, athlete(admin_client, "Київський", None), date(2012, 6, 12))
    assert delivery.daily_scan(db, now=_utc(2024, 6, 12, 5, 59)) == 0  # 08:59 in Kyiv
    assert delivery.daily_scan(db, now=_utc(2024, 6, 12, 6, 0)) == 1


def test_quiet_hours_are_the_clubs_night(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """21:00-08:00 by the club's clock: a cabinet's Telegram waits for the club's morning."""
    parent, _first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7100)
    evening = _utc(2024, 12, 10, 19, 30)  # 21:30 in Kyiv, 14:30 in New York
    morning = datetime(2024, 12, 11, 8, 0, tzinfo=KYIV)  # the end of that night in Kyiv

    _set_zone(db, seed.club.id, seed.admin.id, "America/New_York")  # the afternoon there
    _announce(admin_client, "Удень")
    stats = delivery.dispatch(db, _settings(), "dev", now=evening)
    assert stats["sent"] == 4 and "deferred" not in stats  # two children: in-app and Telegram
    assert {d.status for d in _mine(db, user, channel="telegram")} == {"sent"}

    _set_zone(db, seed.club.id, seed.admin.id, "Europe/Kyiv")  # the evening here
    db.execute(Delivery.__table__.delete())
    db.commit()
    _announce(admin_client, "Увечері")
    stats = delivery.dispatch(db, _settings(), "dev", now=evening)
    assert stats["sent"] == 2 and stats["deferred"] == 2
    waiting = _mine(db, user, channel="telegram")
    assert {d.status for d in waiting} == {"queued"}
    assert {d.next_attempt_at.replace(tzinfo=UTC) for d in waiting if d.next_attempt_at} == {
        morning.astimezone(UTC)
    }
    stats = delivery.dispatch(db, _settings(), "dev", now=morning.astimezone(UTC))
    assert stats["sent"] == 2


def test_the_jobs_ask_each_club_and_no_installation_zone(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    installation: Callable[[str], None],
    at: SetClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduled jobs themselves (no request, a session of their own). The
    installation is in Pago Pago (UTC-11) and the club on Kiritimati (UTC+14): the 2nd
    of July on the island while the server still has the 1st."""
    at(_utc(2024, 7, 1, 22, 30))
    # The queue reads the moment itself, not the day of a club: the same moment here, or
    # the birthday would be long over when it is sent.
    monkeypatch.setattr(delivery, "utcnow", lambda: _utc(2024, 7, 1, 22, 30))
    installation("Pacific/Pago_Pago")
    server = SimpleNamespace(timezone="Pacific/Pago_Pago", env="test", default_locale="uk")
    monkeypatch.setattr(jobs, "get_settings", lambda: server)
    _set_zone(db, seed.club.id, seed.admin.id, "Pacific/Kiritimati")
    today = club_today(db, seed.club.id)
    assert today == date(2024, 7, 2)
    assert clock.local_now_in(ZoneInfo("Pacific/Pago_Pago")).date() == date(2024, 7, 1)
    _set_birthday(db, athlete(admin_client, "Іменинник", None), today.replace(year=2012))
    _rule(db, seed, user_ids=[seed.admin.id], send_time="00:00")
    jobs.scan_job()
    db.expire_all()
    queued = list(db.scalars(select(Delivery)))
    assert len(queued) == 1 and queued[0].status == "queued"
    jobs.dispatch_job()
    db.expire_all()
    assert [d.status for d in db.scalars(select(Delivery))] == ["sent"]
