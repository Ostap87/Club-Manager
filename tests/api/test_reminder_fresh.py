"""A reminder that waited in the queue (a retry, the quiet hours, the program off) says what
is true when it goes out: a new certificate, a returned thing, a cancelled departure send
nothing; a changed day, name or place is told as it is now; what got another day is told
once, by whoever comes first. The debt has tests of its own. Nothing leaves the test."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, update
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, Result, Tournament
from app.modules.equipment.models import EquipmentIssue
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership
from app.modules.notifications import delivery
from app.modules.notifications.models import (
    Delivery,
    NotificationDestination,
    NotificationPref,
    ReminderRule,
)
from app.modules.teams.models import Team
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_cabinet_reminders import (
    TODAY,
    _choose,
    _family,
    _membership,
    _now,
    _other_family,
    _plan,
    _rule,
    _set_email,
    _settings,
)
from tests.api.test_debt_reminder_fresh import Wire, _debt_rule, _go, _rows
from tests.api.test_membership_sessions import _mark
from tests.api.test_membership_sessions import _membership as _pass
from tests.api.test_membership_sessions import _plan as _pass_plan
from tests.api.test_reminders_dead_club import _occasion
from tests.conftest import Seed

MAIL = "office@example.com"
CABINETS = {
    "membership_expiring",
    "medical_expiring",
    "insurance_expiring",
    "equipment_return",
    "tournament_upcoming",
    "custom",
}
# Kind -> the row its day stands in, and the column.
DAY: dict[str, tuple[Any, str]] = {
    "membership_expiring": (Membership, "end_date"),
    "medical_expiring": (MedicalCertificate, "valid_until"),
    "insurance_expiring": (InsurancePolicy, "valid_until"),
    "equipment_return": (EquipmentIssue, "due_on"),
    "tournament_upcoming": (Tournament, "starts_on"),
    "team_departure": (Team, "starts_on"),
    "birthday": (Athlete, "birth_date"),
    "custom": (ReminderRule, "custom_date"),
}
KINDS = sorted(DAY)
AHEAD = 20


def _in(days: int) -> date:
    return TODAY + timedelta(days=days)


def _set(db: Session, model: Any, **values: Any) -> None:
    """Changed by somebody else: what this session has read already does not know of it."""
    db.execute(update(model).values(**values).execution_options(synchronize_session=False))
    db.commit()
    if model is ReminderRule:
        db.expire_all()  # the rules are read once for a run of the queue: this is the next one


def _shift(db: Session, kind: str, days: int) -> date:
    model, column = DAY[kind]
    day = db.query(getattr(model, column)).filter(getattr(model, column).is_not(None)).first()[0]
    _set(db, model, **{column: day + timedelta(days=days)})
    if kind == "birthday":
        return _in(days)
    return day + timedelta(days=days)


def _scan(db: Session, ahead: int = 0) -> int:
    db.expire_all()
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=_in(ahead)), settings=_settings())


def _send(db: Session, wire: Wire, ahead: int = 0) -> tuple[int, int]:
    stats = _go(db, wire, _now("10:30", _in(ahead)))
    assert stats["failed"] == 0
    return stats["sent"], stats["cancelled"]


def _told(db: Session) -> list[str]:
    return [f"{d.title}\n{d.body}" for d in _rows(db) if d.status == "sent"]


def _queued(
    app: FastAPI, admin: TestClient, db: Session, seed: Seed, kind: str, extra: int = 0, **kw: Any
) -> tuple[ReminderRule, int]:
    """A rule to an address, the administrator and, if the kind may, the cabinets; what is
    due today waits in the queue. ``extra``: so many recipients more."""
    _parent, kid, _user = _other_family(app, admin, db)
    home = club(admin, "Дім")
    _set(db, Athlete, member_club_id=home)
    values = _occasion(kind, admin, db, seed, [(home, kid)])
    values |= {"emails": [MAIL], "user_ids": [seed.admin.id], "to_cabinets": kind in CABINETS}
    rule = _rule(db, seed, kind=kind, **(values | kw))
    n = (3 if kind in CABINETS else 2) + extra
    assert _scan(db) == n
    return rule, n


# ---- nothing changed ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_the_same_words_when_nothing_changed(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _r, n = _queued(app, admin_client, db, seed, kind)
    before = sorted((d.title, d.body, d.dedup_key, d.last_day) for d in _rows(db))
    assert _send(db, Wire()) == (n, 0)
    assert sorted((d.title, d.body, d.dedup_key, d.last_day) for d in _rows(db)) == before
    assert _scan(db) == 0


# ---- the reason is gone ---------------------------------------------------------------------


def _undo(db: Session, seed: Seed, kind: str) -> None:
    kid = db.query(Athlete.id).filter(Athlete.last_name == "Чужий").scalar()
    now = _now()
    if kind == "membership_expiring":
        plan = db.query(Membership.plan_id).scalar()
        old = db.query(Membership).one()
        db.add(
            Membership(
                club_id=seed.club.id,
                athlete_id=kid,
                plan_id=plan,
                start_date=_in(4),
                end_date=_in(34),
                price=old.price,
                currency=old.currency,
            )
        )
    elif kind == "medical_expiring":
        db.add(
            MedicalCertificate(
                club_id=seed.club.id, athlete_id=kid, issued_on=TODAY, valid_until=_in(300)
            )
        )
    elif kind == "insurance_expiring":
        db.add(
            InsurancePolicy(
                club_id=seed.club.id, athlete_id=kid, provider="Новий", valid_until=_in(300)
            )
        )
    elif kind == "equipment_return":
        _set(db, EquipmentIssue, returned_on=TODAY)
    elif kind == "tournament_upcoming":
        _set(db, Tournament, deleted_at=now)
    elif kind == "team_departure":
        _set(db, Team, status="cancelled")
    elif kind == "birthday":
        _set(db, Athlete, status="left")
    else:
        _set(db, ReminderRule, custom_date=None)
    db.commit()


GONE = {
    "membership_expiring": "The membership is renewed or changed",
    "medical_expiring": "The certificate is replaced or deleted",
    "insurance_expiring": "The policy is replaced or deleted",
    "equipment_return": "The thing is returned",
    "tournament_upcoming": "The tournament is cancelled or the entry withdrawn",
    "team_departure": "The departure is cancelled or over",
}


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_to_remind_of_any_more(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _r, n = _queued(app, admin_client, db, seed, kind)
    _undo(db, seed, kind)
    wire = Wire()
    assert _send(db, wire) == (0, n) and wire.sent == []
    assert {d.last_error for d in _rows(db)} == {GONE.get(kind, "No longer relevant")}
    # Not queued and cancelled again and again.
    assert _scan(db) == 0 and len(_rows(db)) == n


def test_a_withdrawn_entry_tells_the_cabinet_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _queued(app, admin_client, db, seed, "tournament_upcoming")
    _set(db, Registration, status="withdrawn")
    assert _send(db, Wire()) == (2, 1)
    assert [d.kind for d in _rows(db) if d.status == "cancelled"] == ["my.tournament_upcoming"]


@pytest.mark.parametrize("kind", ["medical_expiring", "insurance_expiring", "membership_expiring"])
def test_whoever_left_the_club_is_not_reminded(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _r, n = _queued(app, admin_client, db, seed, kind)
    _set(db, Athlete, status="left")
    assert _send(db, Wire()) == (0, n)


def test_a_module_switched_off_and_a_day_that_is_over(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _r, n = _queued(app, admin_client, db, seed, "tournament_upcoming")
    disable_module(admin_client, "competitions")
    assert _send(db, Wire()) == (0, n)
    assert {d.last_error for d in _rows(db)} <= {"No longer relevant", "Access revoked"}


def test_a_day_that_is_over_is_not_told(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The occasion is still there and the same, only its day went by in the queue."""
    rule, n = _queued(app, admin_client, db, seed, "custom")
    wire = Wire()
    assert _send(db, wire, rule.days_before + 1) == (0, n) and wire.sent == []
    assert {d.last_error for d in _rows(db)} == {"No longer relevant"}


# ---- another day ----------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_put_off_it_is_told_on_its_new_day_and_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _r, n = _queued(app, admin_client, db, seed, kind)
    day = _shift(db, kind, AHEAD)
    wire = Wire()
    assert _send(db, wire) == (0, n) and wire.sent == []
    assert {d.last_error for d in _rows(db)} == {"It has another day now and a reminder of its own"}
    assert _scan(db) == 0 and _scan(db, AHEAD - 1) == 0
    assert _scan(db, AHEAD) == n and _send(db, wire, AHEAD) == (n, 0)
    assert all(f"{day:%d.%m.%Y}" in text for text in _told(db)) and len(wire.sent) == 1
    assert _scan(db, AHEAD) == 0


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "birthday"])
def test_brought_forward_it_is_told_at_once_and_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    """The scan would never tell it: its day to do so was yesterday."""
    _r, n = _queued(app, admin_client, db, seed, kind)
    old = _in(_r.days_before)
    day = _shift(db, kind, -1)
    assert _send(db, Wire()) == (n, 0)
    texts = _told(db)
    assert all(f"{day:%d.%m.%Y}" in t and f"{old:%d.%m.%Y}" not in t for t in texts)
    assert [_scan(db, i) for i in range(4)] == [0, 0, 0, 0]
    # Moved back to the old day: that one was not told.
    _shift(db, kind, 1)
    assert _scan(db) == n


def test_postponed_while_the_program_was_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The old day is over; the new one is nearer than the days of the rule."""
    _r, n = _queued(app, admin_client, db, seed, "tournament_upcoming")
    _shift(db, "tournament_upcoming", 4)
    assert _send(db, Wire(), 7) == (n, 0)
    assert all("через 2 дні" in t for t in _told(db))
    assert {d.last_day for d in _rows(db)} == {_in(9)}


@pytest.mark.parametrize("kind", ["medical_expiring", "insurance_expiring"])
def test_a_new_paper_that_ends_soon_as_well(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _r, n = _queued(app, admin_client, db, seed, kind)
    model = DAY[kind][0]
    kid = db.query(model.athlete_id).scalar()
    extra = {"issued_on": TODAY} if model is MedicalCertificate else {"provider": "Другий"}
    db.add(model(club_id=seed.club.id, athlete_id=kid, valid_until=_in(16), **extra))
    db.commit()
    assert _send(db, Wire(), 3) == (n, 0)
    assert all(f"{_in(16):%d.%m.%Y}" in t for t in _told(db))
    assert [_scan(db, i) for i in range(3, 6)] == [0, 0, 0]


def test_a_thing_put_off_after_it_was_overdue(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _r, n = _queued(app, admin_client, db, seed, "equipment_return")
    # Nobody sent it for a week: it is overdue by now, and that is what is said, once.
    wire = Wire()
    assert _send(db, wire, 7) == (n, 0)
    assert "не повернено вчасно" in wire.texts()[0]
    assert _scan(db, 7) == 0
    # An overdue one waits, and the return is put off.
    _set(db, EquipmentIssue, due_on=_in(6))
    assert _scan(db, 7) == n
    _set(db, EquipmentIssue, due_on=_in(30))
    assert _send(db, wire, 7) == (0, n)
    assert _scan(db, 7) == 0 and _scan(db, 26) == n


# ---- the words ------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_changed_name_is_the_current_one(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    _queued(app, admin_client, db, seed, kind)
    if kind == "tournament_upcoming":
        _set(db, Tournament, name="Виправлена")
    elif kind == "team_departure":
        _set(db, Team, name="Виправлена")
    elif kind == "custom":
        _set(db, ReminderRule, custom_text="Виправлена")
    else:
        _set(db, Athlete, last_name="Виправлена")
    wire = Wire()
    _send(db, wire)
    assert "Виправлена" in wire.texts()[0]


def test_the_days_are_counted_on_the_day_it_goes(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _queued(app, admin_client, db, seed, "medical_expiring")
    _send(db, wire := Wire(), 1)
    assert "через 13 днів" in wire.texts()[0]
    assert "Це повідомлення від" not in wire.texts()[0]


def test_what_ended_meanwhile_says_so(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _r, n = _queued(app, admin_client, db, seed, "medical_expiring")
    assert _send(db, Wire(), 16) == (n, 0)
    assert all("2 дні тому" in t for t in _told(db))


def test_a_letter_that_failed_is_made_again(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _queued(app, admin_client, db, seed, "tournament_upcoming")
    wire = Wire()
    wire.down = True
    assert _go(db, wire)["failed"] == 1
    wire.down = False
    _set(db, Tournament, location="Львів")
    assert _go(db, wire, _now("12:00"))["sent"] == 1
    assert "Львів" in wire.texts()[0]


def test_the_cabinet_after_the_quiet_hours(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, kid, user = _other_family(app, admin_client, db)
    _set_email(db, user, "mum@example.com")
    _choose(parent, "in_app", "email", email="mum@example.com")
    home = club(admin_client, "Дім")
    _set(db, Athlete, member_club_id=home)
    values = _occasion("medical_expiring", admin_client, db, seed, [(home, kid)])
    _rule(db, seed, kind="medical_expiring", to_cabinets=True, **values)
    assert _scan(db) == 2
    wire = Wire()
    late = _go(db, wire, _now("22:30"))
    assert (late["sent"], late["deferred"]) == (1, 1)
    _undo(db, seed, "medical_expiring")
    assert _send(db, wire, 1) == (0, 1) and wire.sent == []


# ---- changed while the queue is being sent --------------------------------------------------


def _change_between(db: Session, wire: Wire, change: Any, *models: Any) -> list[Any]:
    """``change`` comes after the first letter was made and before the second; the session
    has the old rows in memory, as they are while somebody holds them."""
    done: list[bool] = []

    def before(_message: Any) -> None:
        if not done:
            done.append(True)
            change()

    wire.before = before
    return [row for model in models for row in db.query(model)]


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "custom"])
def test_the_second_letter_knows_what_changed_after_the_first(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    two = {"emails": [MAIL, "second@example.com"], "user_ids": [], "to_cabinets": False}
    _parent, kid, _user = _other_family(app, admin_client, db)
    home = club(admin_client, "Дім")
    _set(db, Athlete, member_club_id=home)
    _rule(db, seed, kind=kind, **(_occasion(kind, admin_client, db, seed, [(home, kid)]) | two))
    assert _scan(db) == 2
    wire = Wire()
    model = DAY[kind][0]
    held = _change_between(db, wire, lambda: _shift(db, kind, AHEAD), model, Athlete)
    assert _send(db, wire) == (1, 1) and len(wire.sent) == 1
    assert held


@pytest.mark.parametrize("kind", ["result_added", "membership_debt"])
def test_the_second_letter_has_the_present_facts(
    admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    two = {"emails": [MAIL, "second@example.com"], "to_cabinets": False}
    kid = athlete(admin_client, "Призер", None)
    wire = Wire()
    if kind == "result_added":
        _rule(db, seed, kind=kind, days_before=0, **two)
        assert _medal(db, seed, kid) == 2
        held = _change_between(db, wire, lambda: _set(db, Result, place=1), Result, Athlete)
    else:
        _debt_rule(db, seed, destination_ids=[], **two)
        _membership(admin_client, _plan(admin_client), kid, _in(-3), _in(27))
        assert _scan(db) == 2
        held = _change_between(db, wire, lambda: _set(db, Membership, price=777), Membership)
    assert _send(db, wire) == (2, 0)
    first, second = wire.texts()
    new = "777" if kind == "membership_debt" else "1 місце"
    assert new not in first and new in second, (first, second)
    assert held


# ---- who is told ----------------------------------------------------------------------------

NOT_ASKED = "Not a recipient of this reminder any more"


def _pref(db: Session, seed: Seed, **values: Any) -> None:
    db.query(NotificationPref).filter_by(user_id=seed.admin.id).delete()
    db.add(NotificationPref(user_id=seed.admin.id, **values))
    db.commit()


@pytest.mark.parametrize(
    "who", ["address", "user", "group", "group off", "kind", "channel", "own address"]
)
def test_whoever_is_not_a_recipient_any_more(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, who: str
) -> None:
    """Taken out of the rule, or switched off by the person: what waits is not sent, the
    others get theirs; back again, they are told if the scan finds it due."""
    group = NotificationDestination(
        club_id=seed.club.id, name="Група", kind="telegram", address="-100200", is_active=True
    )
    db.add(group)
    db.commit()
    if who == "own address":
        _pref(db, seed, channels=["email"], email="old@example.com")
    _r, n = _queued(
        app, admin_client, db, seed, "medical_expiring", destination_ids=[group.id], extra=1
    )
    if who == "address":
        _set(db, ReminderRule, emails=[])
    elif who == "user":
        _set(db, ReminderRule, user_ids=[])
    elif who == "group":
        _set(db, ReminderRule, destination_ids=[])
    elif who == "group off":
        _set(db, NotificationDestination, is_active=False)
    elif who == "kind":
        _pref(db, seed, channels=["in_app"], kinds=["birthday"])
    elif who == "channel":
        _pref(db, seed, channels=["email"], email="new@example.com")
    else:
        _pref(db, seed, channels=["email"], email="new@example.com")
    assert _send(db, Wire()) == (n - 1, 1)
    gone = [d for d in _rows(db) if d.status == "cancelled"]
    assert [d.last_error for d in gone] == [NOT_ASKED]
    moved = who in ("channel", "own address")  # the scan tells the person where they are now
    assert _scan(db) == (1 if moved else 0)
    if moved:
        assert {d.recipient for d in _rows(db) if d.status == "queued"} == {"new@example.com"}
        return
    _set(db, ReminderRule, emails=[MAIL], user_ids=[seed.admin.id], destination_ids=[group.id])
    _set(db, NotificationDestination, is_active=True)
    _pref(db, seed, channels=["in_app"])
    assert _scan(db) == 1 and _send(db, Wire()) == (1, 0) and _scan(db) == 0


def test_the_cabinet_does_not_depend_on_the_other_recipients(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _r, n = _queued(app, admin_client, db, seed, "medical_expiring")
    _set(db, ReminderRule, emails=[], user_ids=[])
    assert _send(db, Wire()) == (1, n - 1)
    assert [d.kind for d in _rows(db) if d.status == "sent"] == ["my.medical_expiring"]


def test_the_same_address_by_another_way_is_still_a_recipient(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The scan compares the channel and the address, and so does the queue."""
    _r, n = _queued(app, admin_client, db, seed, "medical_expiring")
    office = NotificationDestination(
        club_id=seed.club.id, name="Офіс", kind="email", address=MAIL, is_active=True
    )
    db.add(office)
    db.commit()
    _set(db, ReminderRule, emails=[], destination_ids=[office.id])
    assert _send(db, Wire()) == (n, 0) and _scan(db) == 0


@pytest.mark.parametrize("kind", ["result_added", "membership_debt"])
def test_an_address_taken_out_of_the_other_rules(
    admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    two = {"emails": [MAIL, "second@example.com"], "to_cabinets": False}
    kid = athlete(admin_client, "Призер", None)
    if kind == "result_added":
        _rule(db, seed, kind=kind, days_before=0, **two)
        assert _medal(db, seed, kid) == 2
    else:
        _debt_rule(db, seed, destination_ids=[], **two)
        _membership(admin_client, _plan(admin_client), kid, _in(-3), _in(27))
        assert _scan(db) == 2
    _set(db, ReminderRule, emails=[MAIL])
    wire = Wire()
    assert _send(db, wire) == (1, 1)
    assert [m.to for m in wire.sent] == [MAIL]


def test_an_account_of_a_cabinet_is_no_recipient_among_the_staff(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """It hears by its cabinet. Named among the users of a rule it got a reminder that was
    cancelled at once, and another at the next scan, and so on."""
    db.add(Tournament(club_id=seed.club.id, name="Кубок", starts_on=_in(5)))
    db.commit()
    _parent, _kid, user = _other_family(app, admin_client, db)
    ids = [seed.admin.id, user.id]
    _rule(db, seed, kind="tournament_upcoming", days_before=5, user_ids=ids, to_cabinets=False)
    assert _scan(db) == 1
    assert _send(db, Wire()) == (1, 0)
    assert _scan(db) == 0 and _send(db, Wire()) == (0, 0) and len(_rows(db)) == 1


# ---- results --------------------------------------------------------------------------------


def _medal(db: Session, seed: Seed, kid: str) -> int:
    r = Result(
        club_id=seed.club.id, athlete_id=kid, event_name="Кубок", event_date=_in(-1), place=2
    )
    db.add(r)
    db.commit()
    return delivery.on_result_added(db, seed.club.id, kid, r.id, 2, _in(-1), "Кубок")


@pytest.mark.parametrize("change", ["place", "no medal", "deleted", "day"])
def test_a_corrected_result(admin_client: TestClient, db: Session, seed: Seed, change: str) -> None:
    kid = athlete(admin_client, "Призер", None)
    _rule(db, seed, kind="result_added", days_before=0, emails=[MAIL], to_cabinets=False)
    assert _medal(db, seed, kid) == 1
    values: dict[str, Any] = {
        "place": {"place": 1},
        "no medal": {"place": 0},
        "deleted": {"deleted_at": _now()},
        "day": {"event_date": _in(-3)},
    }[change]
    _set(db, Result, **values)
    wire = Wire()
    assert _send(db, wire) == ((0, 1) if change in ("no medal", "deleted") else (1, 0))
    if change == "place":
        assert "1" in wire.texts()[0] and "2 місце" not in wire.texts()[0]
    if change == "day":
        assert f"{_in(-3):%d.%m.%Y}" in wire.texts()[0]


# ---- trainings ------------------------------------------------------------------------------


def test_the_trainings_left_are_counted_again(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """One more used while it waited: the number of today. All used: "used up" and only
    that, also after days when the scan would not begin with it any more."""
    _parent, first, second, _user = _family(app, admin_client, db)
    hall = club(admin_client, "Зал")
    plan = _pass_plan(admin_client, 4, "4 тренування")
    _pass(admin_client, first, plan)
    _pass(admin_client, second, plan)
    _rule(db, seed, user_ids=[seed.admin.id])
    for back in (3, 2):
        _mark(db, seed, hall, first, back)
        _mark(db, seed, hall, second, back)
    assert _scan(db) == 4  # two children, the administrator and the parent
    _mark(db, seed, hall, first, 1)
    for back in (1, 0):
        _mark(db, seed, hall, second, back)
    assert _send(db, Wire(), 6) == (4, 0)
    texts = _told(db)
    assert sum("залишилось 1 тренування" in t for t in texts) == 2
    assert sum("вичерпано" in t for t in texts) == 2
    assert _scan(db) == 0


def test_a_freeze_without_an_end_hides_the_last_day(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _r, n = _queued(app, admin_client, db, seed, "membership_expiring")
    m = db.query(Membership.id).scalar()
    r = admin_client.post(f"/api/v1/membership/{m}/freezes", json={"start_date": TODAY.isoformat()})
    assert r.status_code in (200, 201), r.text
    assert _send(db, Wire()) == (0, n)


# ---- keys -----------------------------------------------------------------------------------


def test_off_and_on_the_same_day_loses_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    rule, n = _queued(app, admin_client, db, seed, "medical_expiring")
    _set(db, ReminderRule, enabled=False)
    assert _send(db, Wire()) == (0, n)
    # Tried by hand while the rule is off, twice: still nothing, and it is still known.
    for _ in range(2):
        for d in _rows(db):
            delivery.retry_now(d, _now())
        db.commit()
        assert _send(db, Wire()) == (0, n)
    _set(db, ReminderRule, enabled=True)
    for d in _rows(db)[:1]:
        delivery.retry_now(d, _now())
    db.commit()
    assert _send(db, Wire()) == (1, 0)
    assert _scan(db) == n - 1 and _send(db, Wire()) == (n - 1, 0) and _scan(db) == 0
    for d in [x for x in _rows(db) if x.status == "cancelled"]:
        delivery.retry_now(d, _now())
    db.commit()
    assert _send(db, Wire()) == (0, n - 1)
    assert rule.id


def test_two_reminders_do_not_become_one_and_the_same(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Moved to another day, told there, and an old one still waits."""
    db.add(Tournament(club_id=seed.club.id, name="Кубок", starts_on=_in(5)))
    db.commit()
    _rule(db, seed, kind="tournament_upcoming", days_before=5, emails=[MAIL], to_cabinets=False)
    assert _scan(db) == 1
    _set(db, Tournament, starts_on=_in(6))
    assert _scan(db, 1) == 1
    wire = Wire()
    assert _send(db, wire, 1) == (1, 1) and len(wire.sent) == 1
    assert _send(db, wire, 1) == (0, 0) and _scan(db, 1) == 0


# ---- the price ------------------------------------------------------------------------------


def test_the_queue_stays_quick(admin_client: TestClient, db: Session, seed: Seed) -> None:
    home = club(admin_client, "Дім")
    people = [Athlete(club_id=seed.club.id, last_name=f"Ч{i}", first_name="Т") for i in range(40)]
    for p in people:
        p.birth_date, p.member_club_id = date(2010, 1, 1), home
    db.add_all(people)
    db.commit()
    n = 0
    for kind in ("medical_expiring", "insurance_expiring", "membership_expiring"):
        members = [(home, p.id) for p in people]
        values = _occasion(kind, admin_client, db, seed, members)
        _rule(db, seed, kind=kind, emails=[MAIL], to_cabinets=False, **values)
        n += 40
    assert _scan(db) == n
    asked: dict[str, int] = {}

    def record(_c: Any, _cur: Any, statement: str, *_rest: Any) -> None:
        word = statement.split(None, 1)[0]
        asked[word] = asked.get(word, 0) + 1

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    sent = 0
    try:
        while (part := _send(db, Wire())[0]) > 0:
            sent += part
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert sent == n
    assert asked["SELECT"] <= 12 * n + 60, asked
    assert not db.query(Delivery).filter(Delivery.status != "sent").count()
