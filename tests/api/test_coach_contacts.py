"""The coach's phone in the cabinets of the coach's own athletes: only after the coach has read
what families will see and agreed, only for the families of the groups and private trainings
of today, and nothing else of the coach's profile."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog, ClubRole, Role, UserClub
from app.modules.athletes.models import Athlete
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
)
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from app.modules.profiles.models import UserProfile
from tests.api.conftest_b import disable_module
from tests.api.test_admin import set_level
from tests.api.test_cabinet_pages import _group, _summary
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed, add_user, page_csrf

PHONE = "+380509998877"
SECRET = "1987-06-05"
MAIL = "coach.private@example.test"
TOMORROW = TODAY + timedelta(days=1)


def _agree(coach: TestClient, **more: Any) -> dict[str, Any]:
    body = {
        "phone": PHONE,
        "birth_date": SECRET,
        "public_email": MAIL,
        "bio": "Таємна розповідь",
        "contact_ways": ["viber", "phone", "in_app"],
        "shown_to_families": True,
        **more,
    }
    r = coach.patch("/api/v1/profiles/me", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _family(app: FastAPI, admin: TestClient, last: str, name: str) -> tuple[TestClient, str]:
    aid = _athlete(admin, last, _born(9))
    return _join(app, _invite(admin, aid, "parent")["url"], name), aid


def _nothing(client: TestClient, aid: str) -> None:
    for url in ("/my", "/my/training", "/my/profile", f"/api/v1/my/athletes/{aid}/summary"):
        text = client.get(url).text
        assert "data-coach-contact" not in text and PHONE not in text, url
    cards = client.get(f"/api/v1/my/athletes/{aid}/cards/training")
    assert PHONE not in cards.text


@pytest.fixture
def family(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> tuple[TestClient, str]:
    parent, aid = _family(app, admin_client, "Абрамчук", "mama")
    _group(db, seed, aid, TOMORROW)
    return parent, aid


def test_a_family_sees_the_number_once_the_coach_agreed(
    family: tuple[TestClient, str], coach_client: TestClient, db: Session
) -> None:
    parent, aid = family
    # A number in the profile is not an agreement: as after the update.
    r = coach_client.patch("/api/v1/profiles/me", json={"phone": PHONE})
    assert r.status_code == 200 and r.json()["shown_to_families"] is False
    _nothing(parent, aid)

    assert _agree(coach_client)["shown_to_families"] is True
    for url in ("/my", "/my/training"):
        page = parent.get(url).text
        assert page.count("data-coach-contact") == 1, url
        assert f'href="tel:{PHONE}"' in page and "viber://chat?number=%2B380509998877" in page
        assert f'href="/my/messages?a={aid}"' in page  # the chat of the program
        # Nothing else of the profile, and no address the coach did not choose as a way.
        for secret in (SECRET, "05.06.1987", MAIL, "Таємна розповідь"):
            assert secret not in page, url
    contact = _summary(parent, aid)["trainings"][0]["contact"]
    assert contact["phone"] == PHONE and set(contact) == {"name", "phone", "ways"}
    assert [w["way"] for w in contact["ways"]] == ["viber", "phone", "in_app"]
    group = parent.get(f"/api/v1/my/athletes/{aid}/cards/training").json()
    assert PHONE in str(group) and MAIL not in str(group) and SECRET not in str(group)

    # Taken back: gone at once, and the log knows both without the number in words.
    r = coach_client.patch("/api/v1/profiles/me", json={"shown_to_families": False})
    assert r.json()["shown_to_families"] is False
    _nothing(parent, aid)
    db.expire_all()
    seen = [
        a.changes["shown_to_families_at"]
        for a in db.scalars(select(AuditLog).where(AuditLog.entity_type == "user_profile"))
        if "shown_to_families_at" in a.changes and any(a.changes["shown_to_families_at"])
    ]
    assert len(seen) == 2 and seen[0][0] is None and seen[1][1] is None


def test_other_families_and_former_athletes_see_nothing(
    app: FastAPI,
    family: tuple[TestClient, str],
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    parent, aid = family
    _agree(coach_client)
    assert PHONE in parent.get("/my").text
    # The family of an athlete in no group, and of one whose group has another coach.
    stranger, other = _family(app, admin_client, "Чужий", "tato")
    _nothing(stranger, other)
    colleague = add_user(db, seed.club, "colleague", "Colleague-Password-2026", Role.COACH)
    first = db.scalar(select(TrainingGroup))
    assert first is not None
    group = TrainingGroup(
        club_id=seed.club.id,
        member_club_id=first.member_club_id,
        name="Інша",
        coach_user_id=colleague.id,
    )
    db.add(group)
    db.flush()
    since = TODAY - timedelta(days=30)
    db.add(
        TrainingGroupMember(
            club_id=seed.club.id, group_id=group.id, athlete_id=other, joined_on=since
        )
    )
    db.commit()
    _nothing(stranger, other)

    # Out of the group since yesterday: the number goes with the group.
    row = db.scalar(select(TrainingGroupMember).where(TrainingGroupMember.athlete_id == aid))
    assert row is not None
    row.left_on = TODAY - timedelta(days=1)
    db.commit()
    _nothing(parent, aid)
    row.left_on = None
    db.commit()
    assert PHONE in parent.get("/my/training").text


@pytest.mark.parametrize("how", ["left", "deleted"])
def test_an_athlete_in_the_archive_sees_nothing(
    family: tuple[TestClient, str], coach_client: TestClient, db: Session, how: str
) -> None:
    parent, aid = family
    _agree(coach_client)
    athlete = db.get(Athlete, aid)
    assert athlete is not None
    if how == "left":  # still named in the group, the cabinet is still open
        athlete.status = "left"
    else:
        athlete.deleted_at = utcnow()
    db.commit()
    for url in ("/my", "/my/training"):
        assert PHONE not in parent.get(url).text, url
    r = parent.get(f"/api/v1/my/athletes/{aid}/summary")
    assert PHONE not in r.text


@pytest.mark.parametrize("why", ["blocked", "reception", "no group", "group closed"])
def test_a_coach_who_does_not_teach_now_is_not_shown(
    family: tuple[TestClient, str],
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    why: str,
) -> None:
    parent, aid = family
    _agree(coach_client)
    assert PHONE in parent.get("/my").text
    group = db.scalar(select(TrainingGroup))
    assert group is not None
    if why == "blocked":
        seed.coach.is_active = False
    elif why == "reception":
        membership = db.scalar(select(UserClub).where(UserClub.user_id == seed.coach.id))
        assert membership is not None
        membership.set_club_role(ClubRole.RECEPTION)
    elif why == "no group":
        group.coach_user_id = None
    else:
        group.is_active = False
    db.commit()
    _nothing(parent, aid)


def test_functions_switched_off_show_nothing(
    family: tuple[TestClient, str], coach_client: TestClient, admin_client: TestClient
) -> None:
    parent, aid = family
    _agree(coach_client)
    # Without the messages there is no chat to offer; the rest is numbered anew.
    disable_module(admin_client, "messages")
    ways = _summary(parent, aid)["trainings"][0]["contact"]["ways"]
    assert [w["way"] for w in ways] == ["viber", "phone"]
    disable_module(admin_client, "profiles")
    _nothing(parent, aid)


def test_a_substitute_is_named_and_the_own_coach_can_be_called(
    family: tuple[TestClient, str], coach_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, aid = family
    _agree(coach_client)
    other = add_user(db, seed.club, "substitute", "Substitute-Password-2026", Role.COACH)
    db.add(UserProfile(club_id=seed.club.id, user_id=other.id, phone="+380631112233"))
    slot = db.scalar(select(TrainingSlot))
    assert slot is not None
    change = TrainingSessionChange(
        club_id=seed.club.id,
        slot_id=slot.id,
        group_id=slot.group_id,
        held_on=TOMORROW,
        kind="substitute",
        substitute_user_id=other.id,
    )
    db.add(change)
    db.commit()
    page = parent.get("/my").text
    assert other.display_name in page and "+380631112233" not in page
    assert f"Тренер {seed.coach.display_name}:" in page and PHONE in page
    # A cancelled training: nobody to call about it on the first page's struck line.
    change.kind, change.substitute_user_id = "cancelled", None
    db.commit()
    struck = [t for t in _summary(parent, aid)["trainings"] if t["off"]]
    assert struck and all(t["contact"] is None for t in struck)


def test_a_private_training_ahead_shows_its_coach(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    adult = _athlete(admin_client, "Дорослий", _born(25))
    c = _join(app, _invite(admin_client, adult, "self")["url"], "doroslyi")
    _agree(coach_client)
    _nothing(c, adult)
    training = PrivateTraining(
        club_id=seed.club.id,
        coach_user_id=seed.coach.id,
        held_on=TOMORROW,
        starts_at="10:00",
        duration_min=60,
        status="planned",
    )
    training.participants = [
        PrivateTrainingAthlete(club_id=seed.club.id, athlete_id=adult, takes_part=True)
    ]
    db.add(training)
    db.commit()
    assert PHONE in c.get("/my").text and PHONE in c.get("/my/training").text
    # Cancelled, or held long ago: no number any more.
    training.status = "cancelled"
    db.commit()
    _nothing(c, adult)
    training.status, training.held_on = "held", TODAY - timedelta(days=3)
    db.commit()
    _nothing(c, adult)


def test_the_profile_asks_and_explains(
    family: tuple[TestClient, str], coach_client: TestClient
) -> None:
    page = coach_client.get("/me").text
    assert 'data-families="no_phone"' in page and "data-families-alert" in page
    assert "Дату народження" in page  # what families do not see is said too
    form = {"csrf_token": page_csrf(coach_client, "/me"), "families_asked": "1"}
    # A tick without a number is refused; the box without a tick is a "no".
    r = coach_client.post("/me", data={**form, "shown_to_families": "1"}, follow_redirects=False)
    assert r.status_code == 422 and "Спершу додайте телефон" in r.text
    r = coach_client.post("/me", data={**form, "phone": PHONE}, follow_redirects=False)
    assert r.status_code == 303
    assert 'data-families="unconfirmed"' in coach_client.get("/me").text
    form = {**form, "phone": PHONE, "shown_to_families": "1"}
    assert coach_client.post("/me", data=form, follow_redirects=False).status_code == 303
    page = coach_client.get("/me").text
    assert 'data-families="shown"' in page and "data-families-alert" not in page
    # The number is taken away: the agreement goes along and does not come back with it.
    r = coach_client.patch("/api/v1/profiles/me", json={"phone": None})
    assert r.json()["shown_to_families"] is False
    r = coach_client.patch("/api/v1/profiles/me", json={"phone": PHONE})
    assert r.json()["shown_to_families"] is False


def test_who_leads_nothing_is_not_asked(admin_client: TestClient) -> None:
    assert "data-families" not in admin_client.get("/me").text


def test_the_coach_is_reminded_and_the_administrator_sees_who_has_not_agreed(
    family: tuple[TestClient, str],
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
) -> None:
    def mine() -> list[dict[str, Any]]:
        items = coach_client.get("/api/v1/attention", params={"state": "open"}).json()["items"]
        return [i for i in items if i["source"] == "profiles.families"]

    def state() -> dict[str, str]:
        r = admin_client.get("/api/v1/coach-contacts")
        assert r.status_code == 200 and PHONE not in r.text
        return {row["user_id"]: row["state"] for row in r.json()}

    assert mine() == []  # who may not read groups gets no empty section in the menu
    set_level(admin_client, seed, "training.group", "read")
    assert [i["href"] for i in mine()] == ["/me#families"]
    assert state() == {seed.coach.id: "no_phone"}
    coach_client.patch("/api/v1/profiles/me", json={"phone": PHONE})
    assert len(mine()) == 1 and state() == {seed.coach.id: "unconfirmed"}
    page = admin_client.get("/admin/coaches").text
    assert 'data-coach-contact-state="unconfirmed"' in page and PHONE not in page
    _agree(coach_client)
    assert mine() == [] and state() == {seed.coach.id: "shown"}
    # The reminder is the coach's own; the list is the administrator's.
    items = admin_client.get("/api/v1/attention", params={"state": "open"}).json()["items"]
    assert not [i for i in items if i["source"] == "profiles.families"]
    assert coach_client.get("/api/v1/coach-contacts").status_code == 403


def test_a_cabinet_does_not_reach_the_staff_pages(
    family: tuple[TestClient, str], coach_client: TestClient, seed: Seed
) -> None:
    parent, _aid = family
    _agree(coach_client)
    for url in (f"/coaches/{seed.coach.id}", f"/api/v1/coaches/{seed.coach.id}", "/me"):
        r = parent.get(url, follow_redirects=False)
        assert r.status_code != 200 and PHONE not in r.text, url


@pytest.mark.parametrize("private", [False, True])
def test_a_minor_with_an_own_cabinet_does_not_see_the_number(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    private: bool,
) -> None:
    """The coach agreed to parents and adult athletes: an athlete of 16 with an account of
    their own is neither; the parent of the same athlete is."""
    aid = _athlete(admin_client, "Шістнадцятирічний", _born(16))
    teen = _join(app, _invite(admin_client, aid, "self")["url"], "teen")
    parent = _join(app, _invite(admin_client, aid, "parent")["url"], "teen_mama")
    if private:
        training = PrivateTraining(
            club_id=seed.club.id,
            coach_user_id=seed.coach.id,
            held_on=TOMORROW,
            starts_at="10:00",
            duration_min=60,
            status="planned",
        )
        training.participants = [
            PrivateTrainingAthlete(club_id=seed.club.id, athlete_id=aid, takes_part=True)
        ]
        db.add(training)
        db.commit()
    else:
        _group(db, seed, aid, TOMORROW)
    _agree(coach_client)
    _nothing(teen, aid)
    assert seed.coach.display_name in teen.get("/my").text  # the name stays
    training_out = _summary(teen, aid)["trainings"][0]
    assert training_out["contact"] is None
    cards = teen.get(f"/api/v1/my/athletes/{aid}/cards/training").json()
    assert cards and "+38050" not in str(cards)

    for url in ("/my", "/my/training"):
        assert PHONE in parent.get(url).text, url
    assert _summary(parent, aid)["trainings"][0]["contact"]["phone"] == PHONE
    assert PHONE in parent.get(f"/api/v1/my/athletes/{aid}/cards/training").text
    # Eighteen: an adult athlete's own cabinet has it (and the parent's one ends).
    athlete = db.get(Athlete, aid)
    assert athlete is not None
    athlete.birth_date = _born(18)
    db.commit()
    assert PHONE in teen.get("/my").text and PHONE in teen.get("/my/training").text
    assert _summary(teen, aid)["trainings"][0]["contact"]["phone"] == PHONE


def test_the_consent_names_every_club_only_for_a_coach_of_several(
    family: tuple[TestClient, str], coach_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.models import Club

    words = "у кожному клубі цієї інсталяції"
    page = coach_client.get("/me").text
    assert "data-families=" in page and words not in page
    second = Club(name="Другий клуб", slug="second-club")
    db.add(second)
    db.flush()
    db.add(UserClub(user_id=seed.coach.id, club_id=second.id, role=Role.COACH.value))
    db.commit()
    page = coach_client.get("/me").text
    assert words in page and "data-families-every-club" in page
