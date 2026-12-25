"""«Давно не були» on «Потребує уваги»: an athlete with a valid membership who missed
several trainings in a row. What counts as missed, what begins the row anew, who sees it,
where the button leads."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import clock
from app.core.db import utcnow
from app.modules.absence.models import Absence
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.attendance.absent import LATELY, LOOK_BACK
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attention.models import AttentionMark
from app.modules.attention.service import sweep
from app.modules.groups.models import TrainingGroupMember
from app.modules.membership.models import Membership, MembershipFreeze
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from app.modules.restrictions.models import Restriction
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_attention import _all, _decide, _of, healthy_installation  # noqa: F401
from tests.api.test_filters_admin import queries
from tests.api.test_groups import _group, _slot
from tests.api.test_membership import _membership, _plan
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()
SOURCE = "attendance.absent"
P, A, E = "present", "absent", "excused"


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class Hall:
    """A member club of the coach with a group; Ганна comes to every training."""

    def __init__(self, admin: TestClient, db: Session, seed: Seed) -> None:
        self.admin, self.db, self.seed = admin, db, seed
        self.club = club(admin, "Клуб А", [seed.coach.id])
        self.plan = _plan(admin, price="900")
        self.group = self.make_group("Діти")
        self.kid = self.person("Перший")
        self.always = self.person("Ганна")

    def make_group(self, name: str, home: str = "") -> str:
        return str(_group(self.admin, home or self.club, name)["id"])

    def person(
        self, last: str, *, years: int = 10, group: str = "", joined: int = 60, term: int = 50
    ) -> str:
        """In the group since ``joined`` days ago, with a membership since ``term`` days
        ago (0: without one)."""
        who = _athlete(self.admin, last, _born(years), self.club)
        self.join(who, group or self.group, joined)
        if term:
            days = {"start_date": ago(term).isoformat(), "end_date": ago(-30).isoformat()}
            _membership(self.admin, who, self.plan, **days)
        return who

    def join(self, who: str, group: str, joined: int, left: int | None = None) -> None:
        self.db.add(
            TrainingGroupMember(
                club_id=self.seed.club.id,
                group_id=group,
                athlete_id=who,
                joined_on=ago(joined),
                left_on=None if left is None else ago(left),
            )
        )
        self.db.commit()

    def sheet(
        self, days: int, marks: dict[str, str], group: str | None = "", hour: int = 18, **over: Any
    ) -> AttendanceSession:
        """The training ``days`` ago; ``group`` None: a sheet of the member club."""
        held = AttendanceSession(
            club_id=self.seed.club.id,
            member_club_id=self.club,
            held_on=ago(days),
            start_time=time(hour),
            source=None if group is None else f"group:{group or self.group}",
            **over,
        )
        held.marks = [
            AttendanceMark(club_id=self.seed.club.id, athlete_id=a, status=s)
            for a, s in marks.items()
        ]
        self.db.add(held)
        self.db.commit()
        return held

    def missed(self, *days: int, who: str = "", group: str = "") -> None:
        for n in days:
            self.sheet(n, {who or self.kid: A, self.always: P}, group)

    def put(self, row: Any) -> Any:
        self.db.add(row)
        self.db.commit()
        return row

    def rows(self, client: TestClient | None = None) -> dict[str, str]:
        """athlete id -> the title of the row"""
        self.db.expire_all()
        return {i["key"]: i["title"] for i in _of(client or self.admin, SOURCE)}

    def one(self, client: TestClient | None = None) -> dict[str, Any]:
        self.db.expire_all()
        [item] = _of(client or self.admin, SOURCE)
        return item


@pytest.fixture
def hall(admin_client: TestClient, db: Session, seed: Seed) -> Hall:
    return Hall(admin_client, db, seed)


# ---- what is counted ---------------------------------------------------------------------


def test_exactly_three_in_a_row_until_a_visit(hall: Hall) -> None:
    hall.sheet(20, {hall.kid: P, hall.always: P})
    hall.missed(10, 8)
    assert hall.rows() == {}  # two: not yet
    hall.missed(6)
    item = hall.one()
    assert item["key"] == hall.kid and item["subject"] == "Перший Тест"
    assert item["title"] == "Пропущено 3 тренування поспіль"
    seen = f"Останнє відвідування {ago(20):%d.%m.%Y}"
    assert item["detail"] == f"{seen} · Діти" and item["since"] == ago(10).isoformat()
    hall.missed(5, 4)
    assert hall.one()["title"] == "Пропущено 5 тренувань поспіль"
    hall.sheet(2, {hall.kid: P})
    assert hall.rows() == {}


def test_a_visit_between_begins_the_row_anew(hall: Hall) -> None:
    hall.missed(12, 10)
    hall.sheet(8, {hall.kid: P})
    hall.missed(6, 4)
    assert hall.rows() == {}
    hall.missed(2)
    assert hall.one()["title"] == "Пропущено 3 тренування поспіль"


def test_never_came(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    assert hall.one()["detail"].startswith("Ще не було жодного відвідування")


def test_sheets_where_nobody_is_marked_absent(hall: Hall) -> None:
    for n in (10, 8):
        hall.sheet(n, {hall.always: P})
    # Neither says that this child was not there: nobody is marked, or some are absent
    # and the child was passed over.
    hall.sheet(7, {}, note="Прийшли всі")
    other = hall.person("Інша", joined=7)
    hall.sheet(6, {hall.always: P, other: A})
    assert hall.rows() == {}
    hall.sheet(5, {hall.always: P})
    assert hall.rows() == {hall.kid: "Пропущено 3 тренування поспіль"}


def test_a_training_of_today_that_is_still_being_marked(hall: Hall) -> None:
    hall.missed(4, 2)
    sheet = hall.sheet(0, {hall.always: P})
    assert hall.rows() == {}
    mark = AttendanceMark(club_id=hall.seed.club.id, session_id=sheet.id, athlete_id=hall.kid)
    mark.status = A
    hall.put(mark)
    assert set(hall.rows()) == {hall.kid}


@pytest.mark.parametrize(("hour", "shown"), [(21, False), (23, True)])
def test_the_day_is_the_clubs_day(
    hall: Hall, monkeypatch: pytest.MonkeyPatch, hour: int, shown: bool
) -> None:
    """The sheet of today turns into one of yesterday at the club's midnight, also in the
    weeks around the change of the clock (UTC+2 and UTC+3 both have 23:00 UTC tomorrow)."""
    hall.sheet(4, {hall.always: P})
    hall.sheet(2, {hall.always: P})
    hall.sheet(0, {hall.always: P})
    late = datetime(TODAY.year, TODAY.month, TODAY.day, hour, tzinfo=UTC)
    if not shown:
        late -= timedelta(hours=3)
    monkeypatch.setattr(clock, "_utcnow", lambda: late)
    assert bool(hall.rows()) is shown


def test_one_training_on_two_sheets_is_one(hall: Hall) -> None:
    hall.missed(6, 4)
    hall.sheet(4, {hall.kid: A, hall.always: P}, twin=True)
    assert hall.rows() == {}
    hall.sheet(4, {hall.kid: A, hall.always: P}, hour=20)  # another one of the same day
    assert set(hall.rows()) == {hall.kid}


def test_deleted_sheets_do_not_count(hall: Hall) -> None:
    hall.missed(6, 4)
    gone = hall.sheet(2, {hall.kid: A, hall.always: P})
    assert set(hall.rows()) == {hall.kid}
    gone.deleted_at = utcnow()
    hall.db.commit()
    assert hall.rows() == {}


def test_a_visit_anywhere_ends_it(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    assert set(hall.rows()) == {hall.kid}
    guest = hall.make_group("Дорослі")
    visit = hall.sheet(5, {hall.kid: P}, guest)  # a guest of another group
    assert hall.rows() == {}
    visit.deleted_at = utcnow()
    hall.sheet(5, {hall.kid: P}, None, hour=9)  # the entrance of the hall
    assert hall.rows() == {}


def test_a_private_training_ends_it_and_is_told_to_nobody_else(
    hall: Hall, coach_client: TestClient
) -> None:
    set_level(hall.admin, hall.seed, "attendance", "read")
    hall.sheet(30, {hall.kid: P})
    hall.missed(10, 8, 6)
    held = PrivateTraining(
        club_id=hall.seed.club.id,
        coach_user_id=hall.seed.admin.id,
        held_on=ago(12),
        starts_at="10:00",
        duration_min=60,
        status="held",
    )
    hall.put(held)
    taking = PrivateTrainingAthlete(
        club_id=hall.seed.club.id, training_id=held.id, athlete_id=hall.kid
    )
    hall.put(taking)
    assert f"{ago(12):%d.%m.%Y}" in hall.one()["detail"]
    # The coach did not hold it: neither its day nor a wrong one.
    assert "відвідування" not in hall.one(coach_client)["detail"]
    held.held_on = ago(5)
    hall.db.commit()
    assert hall.rows() == {} and hall.rows(coach_client) == {}


def test_the_last_trainings_of_all_the_groups(hall: Hall) -> None:
    second = hall.make_group("Сила")
    hall.join(hall.kid, second, 60)
    hall.missed(9, 7)
    hall.sheet(8, {hall.kid: P, hall.always: P}, second)
    hall.missed(3, group=second)
    assert hall.rows() == {}  # 7 and 3
    hall.missed(2)
    item = hall.one()
    assert item["title"] == "Пропущено 3 тренування поспіль"
    assert item["detail"].endswith(" · Діти · Сила")


def test_a_new_member_and_one_who_left(hall: Hall) -> None:
    # The trainings before joining, marked or not, are not theirs.
    new = hall.person("Новий", joined=7)
    for n in (12, 10, 8, 6, 4):
        hall.sheet(n, {hall.always: P, hall.kid: P})
    assert hall.rows() == {}
    hall.sheet(2, {hall.always: P, hall.kid: P})
    assert set(hall.rows()) == {new}
    hall.db.execute(
        update(TrainingGroupMember)
        .where(TrainingGroupMember.athlete_id == new)
        .values(left_on=ago(1))
    )
    hall.db.commit()
    assert hall.rows() == {}  # in no group: nobody expects them
    second = hall.make_group("Сила")
    hall.join(new, second, 1)
    assert set(hall.rows()) == {new}  # moved to another group: the row goes on


def test_a_club_without_groups_goes_by_the_absent_marks(hall: Hall) -> None:
    disable_module(hall.admin, "groups")
    for n in (9, 7, 5):
        hall.sheet(n, {hall.always: P}, None)
    assert hall.rows() == {}
    for n in (8, 6, 4):
        hall.sheet(n, {hall.kid: A, hall.always: P}, None)
    assert hall.one()["detail"] == "Ще не було жодного відвідування"


def test_trainings_of_long_ago(hall: Hall) -> None:
    beyond = LOOK_BACK.days + 1
    who = hall.person("Давній", joined=200, term=190)
    hall.missed(beyond, 30, 20, who=who)
    assert who not in hall.rows()
    hall.missed(LATELY.days, who=who)
    assert hall.rows()[who] == "Пропущено 3 тренування поспіль"


# ---- who is not shown --------------------------------------------------------------------


def test_only_with_a_valid_membership(hall: Hall) -> None:
    free = hall.person("Без", term=0)
    for n in (10, 8, 6):
        hall.sheet(n, {hall.always: P})
    assert set(hall.rows()) == {hall.kid}
    row = hall.db.scalars(select(Membership).where(Membership.athlete_id == hall.kid)).one()
    row.start_date = ago(9)  # one of the three was before it
    hall.db.commit()
    assert hall.rows() == {}
    row.start_date = ago(10)
    hall.db.commit()
    assert set(hall.rows()) == {hall.kid}
    for start, end in ((ago(50), ago(1)), (ago(-1), ago(-30))):  # over; not begun
        row.start_date, row.end_date = start, end
        hall.db.commit()
        assert hall.rows() == {}
    row.start_date, row.end_date = ago(50), TODAY  # its last day
    hall.db.commit()
    assert set(hall.rows()) == {hall.kid}
    row.sessions_total = row.sessions_before = 8  # used up
    hall.db.commit()
    assert hall.rows() == {}
    assert free not in hall.rows()


def test_a_freeze(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    row = hall.db.scalars(select(Membership).where(Membership.athlete_id == hall.kid)).one()
    freeze = hall.put(
        MembershipFreeze(club_id=hall.seed.club.id, membership_id=row.id, start_date=ago(2))
    )
    assert hall.rows() == {}  # frozen now
    freeze.start_date, freeze.end_date = ago(8), ago(7)
    hall.db.commit()
    assert hall.rows() == {}  # one of the misses is in it
    hall.missed(5, 4)
    assert hall.one()["title"] == "Пропущено 3 тренування поспіль"  # those after it
    freeze.start_date, freeze.end_date = ago(20), ago(11)
    hall.db.commit()
    assert hall.one()["title"] == "Пропущено 5 тренувань поспіль"


def test_a_health_restriction(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    row = hall.put(
        Restriction(
            club_id=hall.seed.club.id,
            athlete_id=hall.kid,
            title="Коліно",
            level="limited",
            since=ago(9),
        )
    )
    assert hall.rows() == {}
    row.closed_on = ago(6)  # trains again since that day
    hall.db.commit()
    assert hall.rows() == {}
    hall.missed(5, 4)
    assert hall.one()["title"] == "Пропущено 3 тренування поспіль"
    row.closed_on, row.until = None, ago(5)
    hall.db.commit()
    assert hall.rows() == {}
    disable_module(hall.admin, "restrictions")
    assert set(hall.rows()) == {hall.kid}


@pytest.mark.parametrize("status", ["paused", "left"])
def test_paused_left_and_deleted(hall: Hall, status: str) -> None:
    hall.missed(10, 8, 6)
    person = hall.db.get(Athlete, hall.kid)
    assert person is not None
    person.status = status
    hall.db.commit()
    assert hall.rows() == {}
    person.status = "active"
    person.deleted_at = utcnow()
    hall.db.commit()
    assert hall.rows() == {}


def test_excused_marks(hall: Hall) -> None:
    hall.missed(10, 8)
    hall.sheet(6, {hall.kid: E, hall.always: P})
    hall.missed(4, 2)
    assert hall.rows() == {}
    hall.missed(1)
    assert hall.one()["title"] == "Пропущено 3 тренування поспіль"


def _notice(hall: Hall, first: int, last: int, **over: Any) -> Absence:
    values: dict[str, Any] = {"created_at": utcnow() - timedelta(days=first + 1), **over}
    row = Absence(
        club_id=hall.seed.club.id,
        athlete_id=hall.kid,
        first_on=ago(first),
        last_on=ago(last),
        reason="illness",
        **values,
    )
    hall.put(row)
    return row


def test_absence_told_in_advance(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    ahead = _notice(hall, -2, -5)  # about days that have not come: says nothing of these
    assert set(hall.rows()) == {hall.kid}
    ahead.first_on = ago(1)  # and today
    hall.db.commit()
    assert hall.rows() == {}
    ahead.first_on, ahead.last_on = ago(8), ago(8)
    hall.db.commit()
    assert hall.rows() == {}  # 6 alone is left
    ahead.first_on, ahead.last_on = ago(20), ago(5)
    ahead.withdrawn_at = utcnow() - timedelta(days=11)  # came back before the first of them
    hall.db.commit()
    assert set(hall.rows()) == {hall.kid}
    disable_module(hall.admin, "absence")
    ahead.withdrawn_at = None
    hall.db.commit()
    assert set(hall.rows()) == {hall.kid}


def test_absence_told_about_one_training(hall: Hall) -> None:
    weekday = ago(8).isoweekday()
    slot = _slot(hall.admin, hall.group, weekday, started_on=ago(30).isoformat())["id"]
    hall.missed(10, 8, 6)
    row = _notice(hall, 8, 8, training=slot, group_id=hall.group, starts_at="18:00")
    assert hall.rows() == {}
    row.withdrawn_at = utcnow() - timedelta(days=8, hours=12)
    hall.db.commit()
    assert set(hall.rows()) == {hall.kid}


# ---- the club's choice -------------------------------------------------------------------


def _option(client: TestClient, value: str, expect: int = 200) -> None:
    body = {"key": "attendance.missed_in_a_row", "value": value}
    r = client.put("/api/v1/admin/options", json=body)
    assert r.status_code == expect, r.text


def test_the_club_chooses_the_number_or_none(hall: Hall) -> None:
    hall.missed(10, 8)
    assert hall.rows() == {}
    _option(hall.admin, "2")
    assert set(hall.rows()) == {hall.kid}
    _option(hall.admin, "10")
    hall.missed(*range(20, 27))
    assert hall.rows() == {}
    hall.missed(27)
    assert hall.rows() == {hall.kid: "Пропущено 10 тренувань поспіль"}
    _option(hall.admin, "0")
    assert hall.rows() == {}
    for wrong in ("1", "11", "багато"):
        _option(hall.admin, wrong, 422)


# ---- who sees it -------------------------------------------------------------------------


def test_the_coach_of_the_club_with_the_right_to_the_attendance(
    hall: Hall, coach_client: TestClient
) -> None:
    hall.missed(10, 8, 6)
    foreign_club = club(hall.admin, "Клуб Б")
    foreign = _athlete(hall.admin, "Чужий", _born(10), foreign_club)
    group = hall.make_group("Чужі", foreign_club)
    hall.join(foreign, group, 60)
    days = {"start_date": ago(50).isoformat(), "end_date": ago(-30).isoformat()}
    _membership(hall.admin, foreign, hall.plan, **days)
    for n in (10, 8, 6):
        hall.sheet(n, {foreign: A}, group)
    assert set(hall.rows()) == {hall.kid, foreign}
    for resource in ("attendance", "membership", "athlete.core", "athlete.contacts"):
        set_level(hall.admin, hall.seed, resource, "none")
    assert _all(coach_client) == []
    set_level(hall.admin, hall.seed, "attendance", "read")
    # The attendance alone: nothing of the membership, the phones or the group.
    item = hall.one(coach_client)
    text = str(item) + coach_client.get("/attention").text
    assert item["key"] == hall.kid and item["href"] == "" and item["action"] == "Відкрити"
    assert item["detail"] == "Ще не було жодного відвідування"
    assert "бонемент" not in str(item) and "+380" not in text and "Чужий" not in text
    set_level(hall.admin, hall.seed, "training.group", "read")
    assert hall.one(coach_client)["detail"].endswith(" · Діти")
    set_level(hall.admin, hall.seed, "athlete.core", "read")
    assert hall.one(coach_client)["href"] == f"/athletes/{hall.kid}"
    # Somebody else's row cannot be decided on.
    theirs = next(i for i in _of(hall.admin, SOURCE) if i["key"] == foreign)
    assert _decide(coach_client, "resolve", theirs).status_code == 404
    ui_set(hall.admin, "nav:/athletes", False)
    assert hall.one(coach_client)["href"] == ""
    ui_set(hall.admin, "nav:/attendance", False)
    assert _of(coach_client, SOURCE) == []


def test_modules_that_are_off(hall: Hall) -> None:
    hall.missed(10, 8, 6)
    assert set(hall.rows()) == {hall.kid}
    disable_module(hall.admin, "membership")  # no memberships, nobody with a valid one
    assert hall.rows() == {}
    r = hall.admin.put(
        "/api/v1/admin/modules", json={"module": "membership", "role": "*", "enabled": True}
    )
    assert r.status_code == 204
    assert set(hall.rows()) == {hall.kid}
    disable_module(hall.admin, "attendance")
    assert SOURCE not in {i["source"] for i in _all(hall.admin)}


# ---- put aside ---------------------------------------------------------------------------


def test_solved_until_a_new_row(hall: Hall) -> None:
    hall.missed(20, 18, 16)
    assert _decide(hall.admin, "resolve", hall.one()).status_code == 200
    hall.missed(14, 12)
    assert hall.rows() == {}  # the same row, only longer
    assert sweep(hall.db) == 0
    hall.sheet(10, {hall.kid: P})
    hall.missed(8, 6, 4)
    assert set(hall.rows()) == {hall.kid}  # another one
    assert sweep(hall.db) == 1
    assert set(hall.db.scalars(select(AttentionMark.state))) == {"cleared"}


# ---- the button --------------------------------------------------------------------------


def test_to_the_parents(hall: Hall, app: FastAPI, coach_client: TestClient) -> None:
    teen = _born(15)
    hall.db.execute(update(Athlete).where(Athlete.id == hall.kid).values(birth_date=teen))
    hall.missed(10, 8, 6)
    item = hall.one()
    assert item["action"] == "Написати батькам"
    assert item["href"] == f"/athletes/{hall.kid}#parents"
    page = hall.admin.get("/attention").text
    assert "Написати батькам" in page and "+380" not in page
    assert 'id="parents"' in hall.admin.get(f"/athletes/{hall.kid}").text
    # The child's own account: a message there would not reach the parents.
    _join(app, _invite(hall.admin, hall.kid, "self")["url"], "kid")
    assert hall.one()["href"] == f"/athletes/{hall.kid}#parents"
    _join(app, _invite(hall.admin, hall.kid, "parent")["url"], "mama")
    item = hall.one()
    assert (item["action"], item["href"]) == ("Написати батькам", f"/messages/{hall.kid}")
    assert hall.admin.get(item["href"]).status_code == 200
    # A coach who only reads the messages cannot write there.
    for resource in ("attendance", "message", "athlete.core", "athlete.contacts"):
        set_level(hall.admin, hall.seed, resource, "read")
    assert hall.one(coach_client)["href"] == f"/athletes/{hall.kid}#parents"
    set_level(hall.admin, hall.seed, "message", "write")
    assert hall.one(coach_client)["href"] == f"/messages/{hall.kid}"
    ui_set(hall.admin, "nav:/messages", False)
    assert hall.one(coach_client)["href"] == f"/athletes/{hall.kid}#parents"
    disable_module(hall.admin, "portal")  # nobody reads the cabinet
    assert hall.one()["href"] == f"/athletes/{hall.kid}#parents"


def test_to_an_adult(hall: Hall, app: FastAPI) -> None:
    adult = hall.person("Дорослий", years=30)
    hall.missed(10, 8, 6, who=adult)
    hall.db.execute(update(Athlete).where(Athlete.id == hall.kid).values(status="paused"))
    hall.db.commit()
    item = hall.one()
    assert item["action"] == "Написати спортсмену"
    assert item["href"] == f"/athletes/{adult}#contacts"
    assert 'id="contacts"' in hall.admin.get(f"/athletes/{adult}").text
    _join(app, _invite(hall.admin, adult, "self")["url"], "adult")
    assert hall.one()["href"] == f"/messages/{adult}"
    row = AthleteParent(club_id=hall.seed.club.id, athlete_id=adult, name="Мати", position=0)
    hall.put(row)
    item = hall.one()
    assert item["action"] == "Написати батькам" and item["href"] == f"/athletes/{adult}#parents"


# ---- the cost ----------------------------------------------------------------------------


def test_as_many_queries_for_many_as_for_two(hall: Hall) -> None:
    second = hall.make_group("Сила")

    def ask() -> Any:
        return hall.admin.get("/api/v1/attention", params={"source": SOURCE})

    counts = []
    for n in (2, 12):
        for i in range(n):
            who = hall.person(f"Людина{n}{i:02}")
            hall.join(who, second, 60)
        if n == 2:
            for day in (10, 8, 6):
                hall.sheet(day, {hall.always: P})
        ask()
        with queries() as seen:
            r = ask()
        assert r.status_code == 200
        counts.append(len(seen))
    assert len(hall.rows()) == 15
    assert counts[0] == counts[1]
