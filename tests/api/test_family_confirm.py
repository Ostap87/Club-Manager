"""Who confirms a family relation: the coach of one of the two, the head coach, or an
administrator alone, who has seen the documents (the club's choice)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import options as core_options
from app.core.models import AuditLog, ClubOptionValue, ClubRole, Role, UserClub
from app.modules.family.models import FamilyRelation
from app.modules.family.options import BY_ADMIN, BY_RIGHTS, PARENTS_BY
from app.modules.family.service import deciders
from tests.api.conftest_b import club
from tests.api.test_family import Family, _csrf, _waits_for, answer, ask, mine, sees, told
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, web_login

OPTION = "/api/v1/admin/options"


@pytest.fixture(autouse=True)
def _clean_options() -> Iterator[None]:
    core_options.reset_cache()
    yield
    core_options.reset_cache()


class Staff:
    """One person of every role, each with the built-in rights of the role; the coach, the
    assistant and the reception work in the son's member club."""

    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed, db: Session) -> None:
        self.app, self.db, self.seed, self.ids = app, db, seed, dict[str, str]()
        self.boss = self.person("boss", ClubRole.ADMIN)
        self.head = self.person("head", ClubRole.HEAD_COACH)
        self.coach = self.person("trainer", ClubRole.COACH)
        self.stranger = self.person("stranger", ClubRole.COACH)
        self.assistant = self.person("helper", ClubRole.ASSISTANT)
        self.reception = self.person("desk", ClubRole.RECEPTION)
        self.fam = Family(app, admin, seed, db)
        here = [self.ids[n] for n in ("head", "trainer", "helper", "desk")]
        # The son trains here; the father and the brother in another club.
        self.son_club = club(admin, "Дитячий", here)
        r = admin.patch(f"/api/v1/athletes/{self.fam.son}", json={"member_club": self.son_club})
        assert r.status_code == 200, r.text
        self.brother, self.brothers = self.fam.person("Брат", 14)

    def person(self, name: str, role: ClubRole) -> TestClient:
        tier = Role.ADMIN if role is ClubRole.ADMIN else Role.COACH
        user = add_user(self.db, self.seed.club, name, ADMIN_PASSWORD, tier)
        row = self.db.get(UserClub, (user.id, self.seed.club.id))
        assert row is not None
        row.set_club_role(role)
        row.inherit_defaults = True
        self.db.commit()
        self.ids[name] = user.id
        client = TestClient(self.app)
        web_login(client, name, ADMIN_PASSWORD)
        return client

    def everybody(self) -> dict[str, TestClient]:
        names = ("boss", "head", "coach", "stranger", "assistant", "reception")
        return {n: getattr(self, n) for n in names}

    def asked(self, athlete_id: str) -> set[str]:
        """Who finds a relation of the athlete in «Потребує уваги»."""
        both = (athlete_id, self.fam.father, self.brother)
        return {n for n, c in self.everybody().items() if any(_waits_for(c, a) for a in both)}

    def siblings(self) -> str:
        return ask(self.brothers, self.brother, "sibling", self.fam.mum, self.fam.son)

    def documents(self, value: str = BY_ADMIN) -> None:
        r = self.fam.admin.put(OPTION, json={"key": PARENTS_BY, "value": value})
        assert r.status_code == 200, r.text


@pytest.fixture
def staff(app: FastAPI, admin_client: TestClient, seed: Seed, db: Session) -> Staff:
    return Staff(app, admin_client, seed, db)


def _row(c: TestClient, athlete_id: str) -> dict[str, Any]:
    r = c.get(f"/api/v1/athletes/{athlete_id}/family")
    assert r.status_code == 200, r.text
    [row] = r.json()["relatives"]
    return dict(row)


# ---- brothers, sisters and other relatives ---------------------------------------------------


def test_a_coach_confirms_and_ends_what_opens_no_cabinet(staff: Staff) -> None:
    rid, son = staff.siblings(), staff.fam.son
    assert staff.asked(son) == {"boss", "head", "coach"}
    seen = _row(staff.coach, son)
    assert seen["may_answer"] and not seen["waits_for"] and not seen["needs_documents"]
    # Sees the athlete, may not even propose a change: reads who will answer.
    helper = _row(staff.assistant, son)
    assert not helper["may_answer"] and helper["waits_for"] == "family.staff.waits.coach"
    answer(staff.assistant, son, rid, "confirm", expect=403)
    assert 'href="/attention"' not in staff.assistant.get("/?home=1").text
    # Nobody's coach here; no athletes at the reception.
    answer(staff.stranger, son, rid, "confirm", expect=404)
    answer(staff.reception, son, rid, "confirm", expect=403)
    answer(staff.coach, son, rid, "confirm")
    assert mine(staff.brothers, staff.brother)[0]["status"] == "confirmed"
    assert not staff.asked(son)
    page = staff.coach.get(f"/athletes/{son}/family").text
    assert f"/family/{rid}/end" in page and "data-family-add" not in page
    path = f"/api/v1/athletes/{son}/family/{rid}"
    assert staff.assistant.delete(path).status_code == 403
    assert staff.coach.delete(path).status_code == 204
    assert mine(staff.brothers, staff.brother) == []


def test_a_coach_declines_and_does_not_write_down(staff: Staff) -> None:
    rid, son = staff.siblings(), staff.fam.son
    answer(staff.coach, son, rid, "decline")
    assert mine(staff.brothers, staff.brother) == []
    body = {"other_id": staff.brother, "choice": "sibling"}
    assert staff.coach.post(f"/api/v1/athletes/{son}/family", json=body).status_code == 403


def test_notices_go_to_those_who_may_answer(staff: Staff, db: Session) -> None:
    def asked() -> set[str | None]:
        return {d.recipient_user_id for d in told(db, "family_request")}

    owner = staff.seed.admin.id
    staff.fam.pair()
    assert asked() == {owner, staff.ids["boss"], staff.ids["head"]}
    staff.siblings()
    assert asked() == {owner, staff.ids["boss"], staff.ids["head"], staff.ids["trainer"]}


# ---- a parent, a guardian ----------------------------------------------------------------------


def test_a_parent_is_confirmed_by_the_head_coach(staff: Staff) -> None:
    rid, son = staff.fam.pair(), staff.fam.son
    assert staff.asked(son) == {"boss", "head"}
    seen = _row(staff.coach, son)
    assert not seen["may_answer"] and seen["waits_for"] == "family.staff.waits.head"
    page = staff.coach.get(f"/athletes/{son}/family").text
    assert "головний тренер або адміністратор" in page and f"/{rid}/confirm" not in page
    for verdict in ("confirm", "decline"):
        answer(staff.coach, son, rid, verdict, expect=403)
        answer(staff.assistant, son, rid, verdict, expect=403)
    assert not sees(staff.fam.dad, son)
    answer(staff.head, son, rid, "confirm")
    assert sees(staff.fam.dad, son)
    path = f"/api/v1/athletes/{son}/family/{rid}"
    assert staff.coach.delete(path).status_code == 403
    assert sees(staff.fam.dad, son)
    assert staff.head.delete(path).status_code == 204


def test_by_the_documents_an_administrator_alone(staff: Staff, db: Session) -> None:
    rid, son = staff.fam.pair(), staff.fam.son
    staff.documents()
    # The request that waited goes to the right people at once.
    assert staff.asked(son) == {"boss"}
    seen = _row(staff.head, son)
    assert not seen["may_answer"] and seen["waits_for"] == "family.staff.waits.admin"
    for verdict in ("confirm", "decline"):
        answer(staff.head, son, rid, verdict, expect=403, documents=True)
        answer(staff.coach, son, rid, verdict, expect=403, documents=True)
    # Without the tick nothing happens, whatever page sent it.
    assert _row(staff.boss, son)["needs_documents"]
    assert "family.error.documents" in str(answer(staff.boss, son, rid, "confirm", expect=422))
    page = staff.boss.get(f"/athletes/{son}/family").text
    assert 'name="documents"' in page
    url, data = f"/athletes/{son}/family/{rid}/confirm", {"csrf_token": _csrf(page)}
    r = staff.boss.post(url, data=data, follow_redirects=False)
    assert r.status_code == 422 and "Спершу перегляньте документи" in r.text
    assert not sees(staff.fam.dad, son)
    r = staff.boss.post(url, data=data | {"documents": "1"}, follow_redirects=False)
    assert r.status_code == 303 and sees(staff.fam.dad, son)
    db.expire_all()
    row = db.get(FamilyRelation, rid)
    assert row is not None and row.documents_seen
    assert row.decided_name == "Boss" and row.decided_at is not None
    assert "data-family-documents-seen" in staff.head.get(f"/athletes/{son}/family").text
    # The change log knows it too.
    logged = db.scalars(select(AuditLog).where(AuditLog.entity_id == rid)).all()
    assert any("documents_seen" in (entry.changes or {}) for entry in logged)


def test_the_family_reads_that_documents_are_needed(staff: Staff) -> None:
    staff.fam.pair()
    assert "data-family-documents" not in staff.fam.dad.get("/my/family").text
    staff.documents()
    assert "data-family-documents" in staff.fam.dad.get("/my/family").text


def test_brothers_need_no_documents(staff: Staff) -> None:
    rid, son = staff.siblings(), staff.fam.son
    staff.documents()
    assert staff.asked(son) == {"boss", "head", "coach"}
    answer(staff.coach, son, rid, "confirm")
    assert not _row(staff.boss, son)["documents_seen"]
    assert "data-family-documents" not in staff.brothers.get("/my/family").text


def test_written_down_by_the_staff_by_the_same_rules(staff: Staff) -> None:
    fam, path = staff.fam, f"/api/v1/athletes/{staff.fam.son}/family"
    body = {"other_id": fam.father, "choice": "father"}
    r = fam.admin.patch(f"/api/v1/athletes/{fam.father}", json={"member_club": staff.son_club})
    assert r.status_code == 200, r.text
    staff.documents()
    page = staff.head.get(f"/athletes/{fam.son}/family").text
    assert 'value="sibling"' in page and 'value="father"' not in page
    assert 'name="documents"' not in page
    assert staff.head.post(path, json=body | {"documents": True}).status_code == 403
    r = staff.boss.post(path, json=body)
    assert r.status_code == 422 and "family.error.documents" in r.text
    page = staff.boss.get(f"/athletes/{fam.son}/family").text
    assert 'value="father"' in page and 'name="documents"' in page
    r = staff.boss.post(f"/athletes/{fam.son}/family", data=body | {"csrf_token": _csrf(page)})
    assert r.status_code == 422 and "Спершу перегляньте документи" in r.text
    assert staff.boss.post(path, json=body | {"documents": True}).status_code == 201
    assert _row(staff.boss, fam.son)["documents_seen"] and sees(fam.dad, fam.son)


def test_the_choice_changes_nothing_confirmed_and_goes_back(staff: Staff) -> None:
    fam = staff.fam
    rid = fam.pair()
    answer(staff.head, fam.son, rid, "confirm")
    staff.documents()
    row = _row(staff.boss, fam.son)
    assert row["status"] == "confirmed" and not row["documents_seen"] and sees(fam.dad, fam.son)
    assert staff.head.delete(f"/api/v1/athletes/{fam.son}/family/{rid}").status_code == 204
    fam.pair()
    assert staff.asked(fam.son) == {"boss"}
    staff.documents(BY_RIGHTS)
    assert staff.asked(fam.son) == {"boss", "head"}


# ---- the setting ---------------------------------------------------------------------------------


def test_only_the_super_administrator_sets_it(staff: Staff, db: Session) -> None:
    def stored() -> list[str]:
        db.expire_all()
        rows = select(ClubOptionValue.id).where(ClubOptionValue.key == PARENTS_BY)
        return list(db.scalars(rows))

    body = {"key": PARENTS_BY, "value": BY_ADMIN}
    for name, c in staff.everybody().items():
        assert c.put(OPTION, json=body).status_code == 403, name
        assert c.delete(f"{OPTION}/{PARENTS_BY}").status_code == 403, name
    assert not stored() and PARENTS_BY not in staff.boss.get("/admin/options").text
    assert PARENTS_BY in staff.fam.admin.get("/admin/options").text
    staff.documents()
    [entry] = db.scalars(select(AuditLog).where(AuditLog.entity_id.in_(stored()))).all()
    assert entry.actor_id == staff.seed.admin.id and BY_ADMIN in str(entry.changes)
    r = staff.fam.admin.put(OPTION, json={"key": PARENTS_BY, "value": "nobody"})
    assert r.status_code == 422


# ---- the rest of the people and of the ways ---------------------------------------------------


def test_a_coach_with_the_powers_of_an_administrator(staff: Staff, db: Session) -> None:
    """Answers as an administrator, and hears of the request as one."""
    row = db.get(UserClub, (staff.ids["head"], staff.seed.club.id))
    assert row is not None
    row.admin_rights = True
    db.commit()
    staff.documents()
    rid, son = staff.fam.pair(), staff.fam.son
    assert staff.ids["head"] in {d.recipient_user_id for d in told(db, "family_request")}
    answer(staff.head, son, rid, "confirm", expect=422)
    answer(staff.head, son, rid, "confirm", documents=True)
    assert sees(staff.fam.dad, son)


def test_the_choice_decides_whom_a_request_concerns(staff: Staff, db: Session) -> None:
    """Asked again when a queued notice is sent (``notifications.delivery``)."""
    rid = staff.fam.pair()
    row = db.get(FamilyRelation, rid)
    assert row is not None
    owner = staff.seed.admin.id
    assert set(deciders(db, row)) == {owner, staff.ids["boss"], staff.ids["head"]}
    staff.documents()
    db.expire_all()
    assert set(deciders(db, row)) == {owner, staff.ids["boss"]}


def test_the_super_administrator_ticks_too_and_a_refusal_needs_no_tick(staff: Staff) -> None:
    staff.documents()
    fam = staff.fam
    rid = fam.pair()
    answer(fam.admin, fam.son, rid, "confirm", expect=422)
    answer(staff.boss, fam.son, rid, "decline")
    answer(fam.admin, fam.son, fam.pair(), "confirm", documents=True)
    assert sees(fam.dad, fam.son)


def test_a_guardian_nearly_of_the_same_age_and_the_documents(staff: Staff) -> None:
    """Two ticks, each asked for, and neither lost while the other is missing."""
    staff.documents()
    guardian, _own = staff.fam.person("Опікун", 22)
    son = staff.fam.son
    url, page = f"/athletes/{son}/family", staff.boss.get(f"/athletes/{son}/family").text
    form = {"other_id": guardian, "choice": "guardian", "csrf_token": _csrf(page)}
    r = staff.boss.post(url, data=form | {"checked": "1"})
    assert r.status_code == 422 and 'name="checked" value="1" checked' in r.text
    r = staff.boss.post(url, data=form | {"documents": "1"})
    assert r.status_code == 422 and 'name="documents" value="1" checked' in r.text
    assert 'name="checked" value="1" required' in r.text
    both = form | {"checked": "1", "documents": "1"}
    assert staff.boss.post(url, data=both, follow_redirects=False).status_code == 303


def test_a_parent_of_an_adult_is_the_head_coach_s_too(staff: Staff) -> None:
    fam = staff.fam
    adult, adults = fam.person("Дорослий", 19)
    r = fam.admin.patch(f"/api/v1/athletes/{adult}", json={"member_club": staff.son_club})
    assert r.status_code == 200, r.text
    rid = ask(fam.dad, fam.father, "child", adults, adult)
    answer(staff.coach, adult, rid, "confirm", expect=403)
    answer(staff.head, adult, rid, "confirm")
    assert not sees(fam.dad, adult)


def test_families_have_no_way_to_the_staff_s_answers(staff: Staff) -> None:
    rid, son = staff.siblings(), staff.fam.son
    for c in (staff.brothers, staff.fam.mum, staff.fam.dad):
        for verdict in ("confirm", "decline"):
            r = c.post(f"/api/v1/athletes/{son}/family/{rid}/{verdict}", json={})
            assert r.status_code in (403, 404)


def test_a_coach_answers_on_the_page(staff: Staff) -> None:
    son = staff.fam.son
    for verdict in ("confirm", "end", "decline"):
        rid = mine(staff.brothers, staff.brother)[0]["id"] if verdict == "end" else staff.siblings()
        page = staff.coach.get(f"/athletes/{son}/family").text
        r = staff.coach.post(
            f"/athletes/{son}/family/{rid}/{verdict}",
            data={"csrf_token": _csrf(page)},
            follow_redirects=False,
        )
        assert r.status_code == 303, (verdict, r.text)
    assert mine(staff.brothers, staff.brother) == []
