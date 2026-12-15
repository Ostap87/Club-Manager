"""Reminders of a deleted or switched-off member club (requirement 2.5).

A member club that lies in the trash or has "Активний" unticked produces no scheduled
reminders: a rule limited to it queues nothing, its group or address receives nothing, a
rule for all clubs skips the athletes of a switched-off club, and what was queued before
is cancelled right before sending, with the reason in the delivery log. Restoring the
club or switching it on again brings the reminders back from the next scan. Notices of
an event (the club's answer, a decision, a test message) do not depend on it.

Real ``Delivery`` rows are asserted; the clock is the ``now`` given to the scan and the
dispatch. Nothing leaves the test."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.notifications import cabinet, delivery
from app.modules.notifications.models import Delivery, NotificationDestination, ReminderRule
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_cabinet_reminders import (
    TODAY,
    _all,
    _announce,
    _membership,
    _mine,
    _now,
    _plan,
    _scan,
    _settings,
    _user,
)
from tests.api.test_notifications import DESTS, FAKE_TOKEN, RULES, FakeBot, _live
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed

TRASH = "/api/v1/admin/trash"
KINDS = (
    "birthday",
    "medical_expiring",
    "insurance_expiring",
    "membership_expiring",
    "membership_debt",
    "tournament_upcoming",
    "team_departure",
    "custom",
)
# Kinds whose occasion belongs to one athlete or one team, and so to one member club. A
# tournament and a custom date are the same occasion for every club.
OF_A_CLUB = frozenset(KINDS) - {"tournament_upcoming", "custom"}
DELETED = "Member club deleted"
OFF = "Member club switched off"
OFF_NOTE = "Клуб вимкнено: нагадування не надсилаються"
DELETED_NOTE = "Клуб видалено: нагадування не надсилаються"
NOTHING = {"sent": 0, "failed": 0, "cancelled": 0}


# ---- the member club dies and comes back ---------------------------------------------------


def _delete(admin: TestClient, club_id: str) -> None:
    r = admin.post(f"/admin/member-clubs/{club_id}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text


def _restore(admin: TestClient, club_id: str) -> None:
    r = admin.post(f"{TRASH}/member_club/{club_id}/restore")
    assert r.status_code == 204, r.text


def _switch(
    admin: TestClient, club_id: str, name: str, *, on: bool, coaches: tuple[str, ...] = ()
) -> None:
    """The club's own form on Settings: "Активний" ticked or not."""
    data: dict[str, Any] = {"name": name, "color": "blue", "sort_order": "1"}
    data["coaches"] = list(coaches)
    if on:
        data["is_active"] = "true"
    r = admin.post(f"/admin/member-clubs/{club_id}", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text


def _kill(admin: TestClient, club_id: str, name: str, how: str) -> None:
    if how == "delete":
        _delete(admin, club_id)
    else:
        _switch(admin, club_id, name, on=False)


def _revive(admin: TestClient, club_id: str, name: str, how: str) -> None:
    if how == "delete":
        _restore(admin, club_id)
    else:
        _switch(admin, club_id, name, on=True)


# ---- rules, occasions, what was queued -----------------------------------------------------


def _rule(db: Session, seed: Seed, **kw: Any) -> ReminderRule:
    values: dict[str, Any] = {
        "club_id": seed.club.id,
        "name": "Rule",
        "kind": "birthday",
        "days_before": 0,
        "send_time": "09:00",
        "enabled": True,
        "destination_ids": [],
        "user_ids": [],
        "emails": [],
        "to_cabinets": False,
        **kw,
    }
    rule = ReminderRule(**values)
    db.add(rule)
    db.commit()
    return rule


def _destination(
    admin: TestClient, name: str, kind: str, address: str, member_club: str | None
) -> str:
    body = {"name": name, "kind": kind, "address": address, "member_club_id": member_club}
    r = admin.post(DESTS, json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _forget(db: Session) -> None:
    """Empty the queue, so that the next scan may queue the same occasions again."""
    db.execute(Delivery.__table__.delete())
    db.commit()


def _birthday_today(db: Session, athlete_id: str) -> None:
    try:
        born = TODAY.replace(year=TODAY.year - 10)
    except ValueError:  # 29 February
        born = TODAY.replace(year=TODAY.year - 12)
    db.execute(update(Athlete).where(Athlete.id == athlete_id).values(birth_date=born))
    db.commit()


def _in(days: int) -> date:
    return TODAY + timedelta(days=days)


def _occasion(
    kind: str, admin: TestClient, db: Session, seed: Seed, members: list[tuple[str, str]]
) -> dict[str, Any]:
    """Make today the day a rule of ``kind`` reports on every (member club, athlete) of
    ``members``. Returns the fields of such a rule."""
    if kind == "birthday":
        for _club, a in members:
            _birthday_today(db, a)
        return {"days_before": 0}
    if kind == "medical_expiring":
        from app.modules.medical.models import MedicalCertificate

        for _club, a in members:
            db.add(
                MedicalCertificate(
                    club_id=seed.club.id, athlete_id=a, issued_on=_in(-300), valid_until=_in(14)
                )
            )
        db.commit()
        return {"days_before": 14}
    if kind == "insurance_expiring":
        from app.modules.insurance.models import InsurancePolicy

        for _club, a in members:
            db.add(
                InsurancePolicy(
                    club_id=seed.club.id, athlete_id=a, provider="Поліс", valid_until=_in(14)
                )
            )
        db.commit()
        return {"days_before": 14}
    if kind in ("membership_expiring", "membership_debt"):
        plan = _plan(admin)
        expiring = kind == "membership_expiring"
        for _club, a in members:
            # Ends in three days; or begins today and is not paid for.
            _membership(admin, plan, a, _in(-27 if expiring else 0), _in(3 if expiring else 30))
        return {"days_before": 3 if expiring else 0}
    if kind == "tournament_upcoming":
        body = {"name": "Кубок Дніпра", "starts_on": _in(5).isoformat(), "location": "Дніпро"}
        r = admin.post("/api/v1/tournaments", json=body)
        assert r.status_code == 201, r.text
        for _club, a in members:
            entry = {"tournament_id": r.json()["id"]}
            r2 = admin.post(f"/api/v1/athletes/{a}/registrations", json=entry)
            assert r2.status_code == 201, r2.text
        return {"days_before": 5}
    if kind == "team_departure":
        for member_club, a in members:
            who = db.get(Athlete, a)
            assert who is not None
            body = {
                "name": f"Збірна {who.last_name}",
                "member_club_id": member_club,
                "starts_on": _in(3).isoformat(),
            }
            r = admin.post("/api/v1/teams", json=body)
            assert r.status_code == 201, r.text
        return {"days_before": 3}
    assert kind == "custom"
    return {"days_before": 2, "custom_text": "Збори батьків", "custom_date": _in(2)}


def _dispatch(db: Session, hhmm: str = "10:05") -> dict[str, int]:
    return delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now(hhmm))


# ---- the scan: a rule limited to the member club -------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_rule_limited_to_a_dead_member_club_queues_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    """Every scheduled kind, for the staff and for the cabinet: nothing while the club is
    deleted, nothing while it is switched off, and the same reminder again once the club
    is restored or switched on."""
    south = club(admin_client, "Південь")
    kid = _athlete(admin_client, "Південний", _born(10), member_club=south)
    _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    parent = _user(db, "parent1")
    to_cabinets = kind in cabinet.RULE_KINDS
    rule = _rule(
        db,
        seed,
        kind=kind,
        member_club_id=south,
        user_ids=[seed.admin.id],
        to_cabinets=to_cabinets,
        **_occasion(kind, admin_client, db, seed, [(south, kid)]),
    )
    told = (1, int(to_cabinets))  # the administrator, the parent's cabinet

    def scan() -> tuple[int, int]:
        _scan(db)
        return len(_mine(db, seed.admin)), len(_mine(db, parent))

    _delete(admin_client, south)
    assert scan() == (0, 0) and _all(db) == []
    assert cabinet.reach_today(db, rule, TODAY) == 0
    _restore(admin_client, south)
    assert scan() == told
    _forget(db)
    _switch(admin_client, south, "Південь", on=False)
    assert scan() == (0, 0) and _all(db) == []
    assert cabinet.reach_today(db, rule, TODAY) == 0
    _switch(admin_client, south, "Південь", on=True)
    assert scan() == told
    assert cabinet.reach_today(db, rule, TODAY) == int(to_cabinets)


# ---- the scan: a rule for all clubs ----------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_rule_for_all_clubs_skips_a_switched_off_member_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, kind: str
) -> None:
    """Two member clubs side by side, one switched off: the staff hears only about the
    other one, and the cabinets of the switched-off club get nothing."""
    loud_club, quiet_club = club(admin_client, "Гучний клуб"), club(admin_client, "Тихий клуб")
    loud = _athlete(admin_client, "Гучний", _born(10), member_club=loud_club)
    quiet = _athlete(admin_client, "Тихий", _born(11), member_club=quiet_club)
    _join(app, _invite(admin_client, loud, "parent")["url"], "loud")
    _join(app, _invite(admin_client, quiet, "parent")["url"], "quiet")
    heard, unheard = _user(db, "loud"), _user(db, "quiet")
    cabinets = int(kind in cabinet.RULE_KINDS)
    rule = _rule(
        db,
        seed,
        kind=kind,
        user_ids=[seed.admin.id],
        to_cabinets=bool(cabinets),
        **_occasion(kind, admin_client, db, seed, [(loud_club, loud), (quiet_club, quiet)]),
    )

    def told() -> tuple[int, int, int]:
        _scan(db)
        return len(_mine(db, seed.admin)), len(_mine(db, heard)), len(_mine(db, unheard))

    _switch(admin_client, quiet_club, "Тихий клуб", on=False)
    assert told() == (1, cabinets, 0)
    assert cabinet.reach_today(db, rule, TODAY) == cabinets
    if kind in OF_A_CLUB:
        assert not any("Тихий" in d.title + d.body for d in _all(db))
    _switch(admin_client, quiet_club, "Тихий клуб", on=True)
    # The next scan: what the switched-off club missed is queued, nothing twice.
    assert told() == (2 if kind in OF_A_CLUB else 1, cabinets, cabinets)
    assert cabinet.reach_today(db, rule, TODAY) == 2 * cabinets


# ---- destinations ------------------------------------------------------------------------------


def test_a_destination_of_a_dead_member_club_receives_nothing(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    for last, member_club in (("Сирота", south), ("Вільний", None)):
        _birthday_today(db, athlete(admin_client, last, member_club))
    group = _destination(admin_client, "Група Півдня", "telegram", "-100123", south)
    common = _destination(admin_client, "Спільна пошта", "email", "all@example.com", None)
    _rule(db, seed, destination_ids=[group, common])

    def scan() -> list[tuple[str, str]]:
        _forget(db)
        _scan(db)
        return sorted(
            (d.recipient, "Сирота" if "Сирота" in d.title else "Вільний") for d in _all(db)
        )

    everything = [
        ("-100123", "Вільний"),
        ("-100123", "Сирота"),
        ("all@example.com", "Вільний"),
        ("all@example.com", "Сирота"),
    ]
    assert scan() == everything
    _delete(admin_client, south)
    # The athlete of a deleted club is "without a club": the rule still reports on him,
    # but not to the group of the deleted club.
    assert scan() == [("all@example.com", "Вільний"), ("all@example.com", "Сирота")]
    _restore(admin_client, south)
    assert scan() == everything
    _switch(admin_client, south, "Південь", on=False)
    # Switched off: neither its group nor anything about its athlete.
    assert scan() == [("all@example.com", "Вільний")]
    _switch(admin_client, south, "Південь", on=True)
    assert scan() == everything


# ---- the medal: a rule that fires on an event --------------------------------------------------


def test_a_medal_in_a_dead_member_club_is_not_congratulated(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    champion = athlete(admin_client, "Чемпіон", south)
    _rule(db, seed, kind="result_added", member_club_id=south, emails=["south@example.com"])
    _rule(db, seed, kind="result_added", user_ids=[seed.admin.id])

    def medal(result_id: str) -> list[str]:
        _forget(db)
        delivery.on_result_added(
            db,
            club_id=seed.club.id,
            athlete_id=champion,
            result_id=result_id,
            place=1,
            event_date=TODAY,
            event_name="Кубок міста",
        )
        return sorted(d.recipient for d in _all(db))

    both = sorted([seed.admin.id, "south@example.com"])
    assert medal("r1") == both
    _delete(admin_client, south)
    # Without a club now: the club's own rule is silent, the rule for all clubs is not.
    assert medal("r2") == [seed.admin.id]
    _restore(admin_client, south)
    assert medal("r3") == both
    _switch(admin_client, south, "Південь", on=False)
    assert medal("r4") == []
    _switch(admin_client, south, "Південь", on=True)
    assert medal("r5") == both


# ---- right before sending ----------------------------------------------------------------------


@pytest.mark.parametrize(("how", "reason"), [("delete", DELETED), ("off", OFF)])
def test_what_is_queued_is_cancelled_when_the_member_club_dies(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, how: str, reason: str
) -> None:
    """Queued while the club was alive: the staff recipient and the cabinet of the club's
    own rule, the club's address in a rule for all clubs, and the cabinet in a rule for
    all clubs. Then the club dies, before the dispatch."""
    from app.modules.medical.models import MedicalCertificate

    south = club(admin_client, "Південь")
    kid = _athlete(admin_client, "Південний", _born(10), member_club=south)
    _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    parent = _user(db, "parent1")
    plan = _plan(admin_client)
    _membership(admin_client, plan, kid, _in(-27), _in(3))
    db.add(
        MedicalCertificate(
            club_id=seed.club.id, athlete_id=kid, issued_on=_in(-300), valid_until=_in(14)
        )
    )
    _birthday_today(db, athlete(admin_client, "Вільний", None))
    address = _destination(admin_client, "Пошта Півдня", "email", "south@example.com", south)
    own = _rule(
        db,
        seed,
        kind="membership_expiring",
        days_before=3,
        member_club_id=south,
        user_ids=[seed.admin.id],
        to_cabinets=True,
    )
    shared = _rule(db, seed, destination_ids=[address], emails=["all@example.com"])
    for_all = _rule(db, seed, kind="medical_expiring", days_before=14, to_cabinets=True)
    assert _scan(db) == 5

    def status(rule: ReminderRule, **where: Any) -> tuple[str, str | None]:
        (d,) = [
            d
            for d in _all(db)
            if d.rule_id == rule.id and all(getattr(d, k) == v for k, v in where.items())
        ]
        return d.status, d.last_error

    _kill(admin_client, south, "Південь", how)
    stats = _dispatch(db)
    assert status(own, recipient_user_id=seed.admin.id) == ("cancelled", reason)
    assert status(own, recipient_user_id=parent.id) == ("cancelled", reason)
    assert status(shared, recipient="south@example.com") == ("cancelled", reason)
    assert status(shared, recipient="all@example.com") == ("sent", None)
    if how == "delete":
        # The athlete is "without a club" now: a rule for all clubs still reminds.
        assert status(for_all, recipient_user_id=parent.id) == ("sent", None)
        assert stats == {"sent": 2, "failed": 0, "cancelled": 3}
    else:
        assert status(for_all, recipient_user_id=parent.id) == ("cancelled", reason)
        assert stats == {"sent": 1, "failed": 0, "cancelled": 4}
    # Not sent and not tried again: nothing reached the cabinet's page, no attempt made.
    cancelled = [d for d in _all(db) if d.status == "cancelled"]
    assert all((d.attempts, d.next_attempt_at, d.sent_at) == (0, None, None) for d in cancelled)
    assert _dispatch(db, "10:20") == NOTHING
    # The delivery log says why.
    log = admin_client.get("/api/v1/notifications/deliveries?status=cancelled").json()
    assert len(log) == len(cancelled) and {row["last_error"] for row in log} == {reason}
    assert reason in admin_client.get("/admin/notifications?status=cancelled").text

    # The club is back: nothing that was cancelled goes out, the same day or later...
    _revive(admin_client, south, "Південь", how)
    assert _scan(db) == 0 and _dispatch(db, "10:40") == NOTHING
    assert {d.status for d in _all(db) if d.last_error == reason} == {"cancelled"}
    # ...and a new occasion is queued and sent as usual.
    _membership(admin_client, plan, athlete(admin_client, "Новенький", south), _in(-27), _in(3))
    assert _scan(db) == 1
    assert _dispatch(db, "10:50") == {"sent": 1, "failed": 0, "cancelled": 0}


def test_a_failed_delivery_is_not_retried_once_the_member_club_is_switched_off(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    group = _destination(admin_client, "Група Півдня", "telegram", "-100123", south)
    _rule(db, seed, kind="custom", custom_text="Збори", custom_date=TODAY, destination_ids=[group])
    assert _scan(db) == 1
    bot = FakeBot([(429, {"ok": False, "description": "Too Many Requests"})])
    live = _live(telegram_bot_token=FAKE_TOKEN)
    channels = {"telegram": bot.channel()}
    first = _now("10:05")
    assert delivery.dispatch(db, live, "prod", channels=channels, now=first) == {
        "sent": 0,
        "failed": 1,
        "cancelled": 0,
    }
    (d,) = _all(db)
    assert d.status == "failed" and d.next_attempt_at is not None  # a retry is due
    _switch(admin_client, south, "Південь", on=False)
    retry = first + timedelta(minutes=2)
    assert delivery.dispatch(db, live, "prod", channels=channels, now=retry) == {
        "sent": 0,
        "failed": 0,
        "cancelled": 1,
    }
    (d,) = _all(db)
    assert (d.status, d.last_error, d.next_attempt_at, d.attempts) == ("cancelled", OFF, None, 1)
    _switch(admin_client, south, "Південь", on=True)
    tomorrow = retry + timedelta(days=1)
    assert delivery.dispatch(db, live, "prod", channels=channels, now=tomorrow) == NOTHING
    assert len(bot.sent()) == 1  # the one attempt made while the club was alive


# ---- notices of an event are not scheduled reminders -------------------------------------------


@pytest.mark.parametrize("how", ["delete", "off"])
def test_notices_of_an_event_still_arrive_for_a_dead_member_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, how: str
) -> None:
    south = club(admin_client, "Південь")
    kid = _athlete(admin_client, "Південний", _born(10), member_club=south)
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    user = _user(db, "parent1")
    address = _destination(admin_client, "Пошта Півдня", "email", "south@example.com", south)
    _kill(admin_client, south, "Південь", how)

    # The club answers in the cabinet's messages.
    r = admin_client.post(f"/api/v1/messages/threads/{kid}", json={"body": "Відповідь клубу"})
    assert r.status_code == 201, r.text
    # A decision on the account's own change request.
    r = parent.post(f"/api/v1/my/athletes/{kid}/changes", json={"phone": "+380509998877"})
    assert r.status_code == 200 and r.json(), r.text
    r = admin_client.post(f"/api/v1/changes/{r.json()[0]['id']}/reject", json={"note": "Ні"})
    assert r.status_code == 200, r.text
    # The test message of the club's own address.
    assert admin_client.post(f"{DESTS}/{address}/test").status_code == 202
    # An announcement to everybody.
    _announce(admin_client, "Для всіх")

    mine = ["my.announcement", "my.change_decided", "my.club_reply"]
    assert sorted(d.kind for d in _mine(db, user)) == mine
    stats = _dispatch(db)
    assert stats["cancelled"] == 0 and stats["failed"] == 0
    assert sorted((d.kind, d.status) for d in _mine(db, user)) == [(k, "sent") for k in mine]
    assert [(d.recipient, d.status) for d in _all(db) if d.kind == "test"] == [
        ("south@example.com", "sent")
    ]
    assert parent.get("/api/v1/my/notifications").json() != []


def test_an_announcement_to_a_switched_off_member_club_reaches_no_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.messages.models import CabinetAnnouncement

    south = club(admin_client, "Південь")
    in_club = _athlete(admin_client, "Південний", _born(11), member_club=south)
    _join(app, _invite(admin_client, in_club, "parent")["url"], "south1")
    user = _user(db, "south1")

    def announce(title: str) -> int:
        news = CabinetAnnouncement(
            club_id=seed.club.id, title=title, body="Т", audience="club", audience_id=south
        )
        db.add(news)
        db.commit()
        return cabinet.on_announcement(db, seed.club.id, news.id, cap=10, timezone="Europe/Kyiv")

    # Published while the club was switched on: queued for its cabinet.
    assert announce("Збори клубу") == 1
    _switch(admin_client, south, "Південь", on=False)
    # What was queued is not sent, and a new one to the club reaches nobody...
    stats = _dispatch(db)
    assert stats["cancelled"] == 1 and stats["sent"] == 0
    assert announce("Після") == 0
    # ...while an announcement to everybody still does.
    _announce(admin_client, "Для всіх")
    assert [d.title for d in _mine(db, user, status="queued")] != []
    _forget(db)
    _switch(admin_client, south, "Південь", on=True)
    assert announce("Знову") == 1


# ---- the settings pages do not hide it ---------------------------------------------------------


def _chosen(page: str, club_id: str) -> bool:
    """The member club is the selected option of the form's "Клуб"."""
    return re.search(rf'<option value="{club_id}"\s+selected', page) is not None


def test_the_settings_pages_say_that_the_member_club_is_dead(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    set_level(admin_client, seed, "notification", "read")
    south = club(admin_client, "Південь", [seed.coach.id])
    group = _destination(admin_client, "Група Півдня", "telegram", "-100123", south)
    rule = _rule(
        db,
        seed,
        name="Правило Півдня",
        kind="custom",
        custom_text="Збори",
        custom_date=TODAY,
        member_club_id=south,
        destination_ids=[group],
    )
    rules, form = "/notifications/rules", f"/notifications/rules/{rule.id}"
    admin, edit = "/admin/notifications", f"/admin/notifications?edit={group}"
    pages = (rules, form, admin, edit)
    rule_form = {
        "name": "Правило Півдня",
        "kind": "custom",
        "days_before": "0",
        "send_time": "09:30",
        "enabled": "true",
        "member_club_id": south,
        "custom_text": "Збори",
        "custom_date": TODAY.isoformat(),
        "destination_ids": [group],
    }
    dest_form = {
        "name": "Група Півдня",
        "kind": "telegram",
        "address": "-100123",
        "member_club_id": south,
        "is_active": "true",
    }

    def stored() -> tuple[str | None, str | None]:
        db.expire_all()
        destination = db.get(NotificationDestination, group)
        assert destination is not None
        return rule.member_club_id, destination.member_club_id

    for url in pages:
        assert "data-club-note" not in admin_client.get(url).text, url

    # Switched off: the note, next to the name of the club (not "all clubs").
    _switch(admin_client, south, "Південь", on=False, coaches=(seed.coach.id,))
    for url in pages:
        page = admin_client.get(url).text
        assert OFF_NOTE in page and DELETED_NOTE not in page, url
    page = admin_client.get(rules).text
    assert "Південь" in page and "Усі клуби" not in page
    assert OFF_NOTE in coach_client.get(rules).text  # the coach of the club sees it too
    # The form keeps the club selected, so saving it does not make a rule for all clubs.
    assert _chosen(admin_client.get(form).text, south)
    r = admin_client.post(form, data=rule_form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert stored() == (south, south) and rule.send_time == "09:30"

    # In the trash: the same, with its own note.
    _switch(admin_client, south, "Південь", on=True, coaches=(seed.coach.id,))
    _delete(admin_client, south)
    for url in pages:
        page = admin_client.get(url).text
        assert DELETED_NOTE in page and OFF_NOTE not in page, url
    page = admin_client.get(rules).text
    assert "Південь" in page and "Усі клуби" not in page
    assert _chosen(admin_client.get(form).text, south)
    assert _chosen(admin_client.get(edit).text, south)
    r = admin_client.post(form, data={**rule_form, "send_time": "09:45"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    r = admin_client.post(
        f"/admin/notifications/destinations/{group}",
        data={**dest_form, "name": "Група"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert stored() == (south, south) and rule.send_time == "09:45"
    assert admin_client.patch(f"{RULES}/{rule.id}", json={"name": "Нова назва"}).status_code == 200
    # Only the club the rule already has is kept: another deleted one cannot be chosen.
    north = club(admin_client, "Північ")
    _delete(admin_client, north)
    r = admin_client.post(form, data={**rule_form, "member_club_id": north})
    assert r.status_code == 422
    r = admin_client.post(
        f"/admin/notifications/destinations/{group}", data={**dest_form, "member_club_id": north}
    )
    assert r.status_code == 422
    assert stored() == (south, south)
