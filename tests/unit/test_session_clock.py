"""The clock of the tests themselves (``tests/conftest.py``): the club's clock is held at
one moment for the whole run, and ``SCM_TEST_NOW`` chooses that moment."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.core import clock, timezones
from app.core.context import SYSTEM, ClubContext
from app.core.db import utcnow
from tests import conftest
from tests.conftest import SESSION_MOMENT, TEST_NOW_ENV, club_day, club_now


def test_the_clubs_clock_stands_still_and_club_day_reads_it() -> None:
    zone = timezones.installation_zone()
    assert clock._utcnow() == SESSION_MOMENT == clock._utcnow()
    assert SESSION_MOMENT.utcoffset() == timedelta(0)
    assert club_now() == clock.local_now_in(zone) and club_now().tzinfo == zone
    # What a test builds its dates from is what the application answers with.
    assert club_day() == ClubContext("club", SYSTEM, zone=zone).today()


def test_a_test_may_set_its_own_moment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2031, 5, 4, 21, 30, tzinfo=UTC))
    assert clock.local_now_in(UTC).isoformat() == "2031-05-04T21:30:00+00:00"
    assert club_day() == SESSION_MOMENT.astimezone(timezones.installation_zone()).date()


def test_a_stand_in_for_date_moves_the_clubs_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """T2.2 / follow-up: the membership tests still set the application's day by putting
    a stand-in for ``date`` into its modules; until they set ``clock._utcnow``, the held
    clock follows that stand-in, so the sections that ask the club's clock agree."""
    zone = timezones.installation_zone()

    class Tomorrow(date):
        @classmethod
        def today(cls) -> date:
            return club_day() + timedelta(days=1)

    monkeypatch.setattr(clock, "date", Tomorrow)
    assert clock.local_now_in(zone).date() == club_day() + timedelta(days=1)
    monkeypatch.setattr(clock, "date", date)
    assert clock._utcnow() == SESSION_MOMENT


@pytest.mark.parametrize(
    ("text", "moment"),
    [
        ("2026-12-16T23:58:00", datetime(2026, 12, 16, 23, 58, tzinfo=UTC)),  # no offset: UTC
        ("2026-12-16T22:30:00+00:00", datetime(2026, 12, 16, 22, 30, tzinfo=UTC)),
        ("2026-12-17T00:30:00+02:00", datetime(2026, 12, 16, 22, 30, tzinfo=UTC)),
        (" 2026-12-16 02:30 ", datetime(2026, 12, 16, 2, 30, tzinfo=UTC)),
    ],
)
def test_the_moment_of_the_run_can_be_chosen(
    monkeypatch: pytest.MonkeyPatch, text: str, moment: datetime
) -> None:
    monkeypatch.setenv(TEST_NOW_ENV, text)
    chosen = conftest._session_moment()
    assert chosen == moment and chosen.utcoffset() == timedelta(0)


def test_a_moment_that_is_not_one_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TEST_NOW_ENV, "midnight")
    with pytest.raises(pytest.UsageError, match=TEST_NOW_ENV):
        conftest._session_moment()


def test_without_a_chosen_moment_the_run_begins_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TEST_NOW_ENV, raising=False)
    began = conftest._session_moment()
    assert began.utcoffset() == timedelta(0)
    assert abs(utcnow() - began) < timedelta(minutes=1)  # the real clock, as stored moments
