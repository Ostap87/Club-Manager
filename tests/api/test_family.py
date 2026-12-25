"""Relationships between athletes: a code, an answer, the staff's word; the access to the
child's cabinet that comes with it and goes with it."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.athletes.models import Athlete
from app.modules.family.models import FamilyInvite, FamilyRelation
from app.modules.notifications.models import Delivery
from app.modules.portal.models import PortalLink
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed


def _sex(db: Session, athlete_id: str, sex: str) -> None:
    row = db.get(Athlete, athlete_id)
    assert row is not None
    row.sex = sex
    db.commit()


class Family:
    """A father of 40 and a son of 12 in different clubs. The father has an own account;
    the son's cabinet is held by ``mum``, who does not train."""

    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed, db: Session) -> None:
        self.app, self.admin, self.db, self.seed = app, admin, db, seed
        self.gym = club(admin, "Зал")
        self.mma = club(admin, "ММА", [seed.coach.id])
        self.father = _athlete(admin, "Батько", _born(40), self.gym)
        self.son = _athlete(admin, "Син", _born(12), self.mma)
        _sex(db, self.father, "male")
        _sex(db, self.son, "male")
        self.dad = self.join(self.father, "self", "dad")
        self.mum = self.join(self.son, "parent", "mum")
        self.joined = 0

    def join(self, athlete_id: str, relation: str, username: str) -> TestClient:
        url = _invite(self.admin, athlete_id, relation)["url"]
        return _join(self.app, url, username, username.title())

    def person(self, last: str, years: int, sex: str = "male") -> tuple[str, TestClient]:
        pid = _athlete(self.admin, last, _born(years), self.gym)
        _sex(self.db, pid, sex)
        self.joined += 1
        return pid, self.join(pid, "self" if years >= 15 else "parent", f"person{self.joined}")

    def pair(self) -> str:
        """The father says "my child", the mother agrees for the son."""
        return ask(self.dad, self.father, "child", self.mum, self.son)

    def confirmed(self) -> str:
        rid = self.pair()
        answer(self.admin, self.son, rid, "confirm")
        return rid


def code(c: TestClient, athlete_id: str, choice: str, expect: int = 201) -> str:
    r = c.post(f"/api/v1/my/athletes/{athlete_id}/family/code", json={"choice": choice})
    assert r.status_code == expect, r.text
    return str(r.json().get("url", "")) if expect == 201 else r.text


def reply(
    c: TestClient, url: str, athlete_id: str = "", agree: bool = True, expect: int = 204
) -> str:
    body = {"code": url, "agree": agree, "athlete_id": athlete_id}
    r = c.post("/api/v1/my/family/answer", json=body)
    assert r.status_code == expect, r.text
    return r.text


def mine(c: TestClient, athlete_id: str) -> list[dict[str, Any]]:
    r = c.get(f"/api/v1/my/athletes/{athlete_id}/family")
    assert r.status_code == 200, r.text
    return list(r.json()["relatives"])


def ask(asker: TestClient, one: str, choice: str, other: TestClient, two: str) -> str:
    reply(other, code(asker, one, choice), two)
    return str(next(r["id"] for r in mine(asker, one) if r["other_id"] == two))


def answer(
    c: TestClient, athlete_id: str, rid: str, verdict: str, expect: int = 200, **body: Any
) -> Any:
    r = c.post(f"/api/v1/athletes/{athlete_id}/family/{rid}/{verdict}", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def sees(c: TestClient, athlete_id: str) -> bool:
    """The account has the athlete's cabinet."""
    return c.get(f"/api/v1/my/athletes/{athlete_id}/family").status_code == 200


def told(db: Session, kind: str) -> list[Delivery]:
    db.expire_all()
    return list(db.scalars(select(Delivery).where(Delivery.kind == kind)))


@pytest.fixture
def fam(app: FastAPI, admin_client: TestClient, seed: Seed, db: Session) -> Family:
    return Family(app, admin_client, seed, db)


# ---- the way of a relation ----------------------------------------------------------------


def test_code_answer_confirmation_access_and_end(fam: Family, db: Session) -> None:
    url = code(fam.dad, fam.father, "child")
    offer = fam.mum.post("/api/v1/my/family/offer", json={"code": url}).json()
    assert offer["word"] == "Батько" and offer["problem"] is None
    assert [a["id"] for a in offer["athletes"]] == [fam.son]
    assert not mine(fam.dad, fam.father)  # reading a code changes nothing
    reply(fam.mum, url, fam.son)

    # Agreed, not confirmed: the profile is silent and there is no access.
    [row] = mine(fam.dad, fam.father)
    assert (row["status"], row["word"], row["other_is_child"]) == ("waiting", "Син", True)
    assert "data-family-portal" not in fam.dad.get("/my/profile").text
    assert not sees(fam.dad, fam.son)

    [staff] = fam.admin.get(f"/api/v1/athletes/{fam.son}/family").json()["relatives"]
    assert staff["gives_access"] and staff["word"] == "Батько" and staff["problem"] is None
    answer(fam.admin, fam.son, row["id"], "confirm")
    assert "data-family-portal" in fam.dad.get("/my/profile").text
    assert "data-family-portal" in fam.mum.get("/my/profile").text
    assert sees(fam.dad, fam.son)
    assert not sees(fam.mum, fam.father)  # the child's side gets no access to the parent

    r = fam.dad.delete(f"/api/v1/my/athletes/{fam.father}/family/{row['id']}")
    assert r.status_code == 204, r.text
    assert not sees(fam.dad, fam.son) and sees(fam.mum, fam.son)
    assert mine(fam.dad, fam.father) == [] == mine(fam.mum, fam.son)

    entries = db.scalars(select(AuditLog).where(AuditLog.entity_type == "family_relation")).all()
    assert len(entries) >= 3
    assert not any("pair" in str(e.changes) for e in entries)


def test_code_is_hashed_works_once_and_expires(fam: Family, db: Session) -> None:
    url = code(fam.dad, fam.father, "child")
    token = url.rsplit("/", 1)[-1]
    row = db.scalars(select(FamilyInvite)).one()
    assert row.token_hash != token
    logged = db.scalars(select(AuditLog)).all()
    assert not any(token in str(e.changes) or row.token_hash in str(e.changes) for e in logged)
    reply(fam.mum, url, fam.son)
    reply(fam.mum, url, fam.son, expect=404)

    refused = code(fam.dad, fam.father, "relative")
    reply(fam.mum, refused, agree=False)
    fam.dad.cookies.set("scm_family_code", refused.rsplit("/", 1)[-1], path="/my/family")
    assert "data-family-refused" in fam.dad.get("/my/family").text
    reply(fam.mum, refused, fam.son, expect=404)

    old = code(fam.dad, fam.father, "relative")
    new = code(fam.dad, fam.father, "relative")
    reply(fam.mum, old, agree=False, expect=404)  # replaced by the next one
    last = db.scalars(select(FamilyInvite).where(FamilyInvite.status == "open")).one()
    last.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    reply(fam.mum, new, agree=False, expect=404)
    assert fam.mum.get("/my/family/join/" + new.rsplit("/", 1)[-1]).status_code == 404


def test_reading_a_code(fam: Family) -> None:
    url = code(fam.dad, fam.father, "child")
    read = fam.mum.post("/api/v1/my/family/read", json={"code": url}).json()
    assert read["href"] == "/my/family/join/" + url.rsplit("/", 1)[-1]
    foreign = fam.mum.post("/api/v1/my/family/read", json={"code": "123"}).json()
    assert foreign["href"] is None and foreign["tone"] == "error"


def test_jokes_are_refused(fam: Family) -> None:
    boy, boys = fam.person("Друг", 16)
    pal, pals = fam.person("Приятель", 17)
    assert "family.error.choice" in code(boys, boy, "child", expect=422)
    url = code(boys, boy, "father")
    assert "family.error.parent_minor" in reply(pals, url, pal, expect=422)
    # Not the own code either, and not somebody else's athlete.
    assert "family.error.same" in reply(boys, url, boy, expect=422)
    url = code(boys, boy, "sibling")
    assert "family.error.who" in reply(pals, url, boy, expect=422)
    reply(pals, url, pal)
    assert "family.error.exists" in reply(pals, code(boys, boy, "relative"), pal, expect=422)


def test_parent_answers_from_the_own_account_only(fam: Family) -> None:
    """The mother holds the son's cabinet; a girl's "my father" is not hers to answer."""
    url = code(fam.mum, fam.son, "father")
    assert "family.error" in reply(fam.mum, url, fam.son, expect=422)
    reply(fam.dad, url, fam.father)
    assert "family.error.choice" in code(fam.mum, fam.son, "child", expect=422)


def test_guardian_with_a_small_difference_needs_the_tick(fam: Family) -> None:
    ward, wards = fam.person("Підопічна", 16, "female")
    guard, guards = fam.person("Опікун", 25)
    rid = ask(wards, ward, "guardian", guards, guard)
    assert "guardian_gap" in str(answer(fam.admin, ward, rid, "confirm", expect=422))
    answer(fam.admin, ward, rid, "confirm", checked=True)
    assert sees(guards, ward)
    assert fam.db.scalars(select(FamilyRelation)).one().age_checked


def test_under_18_cannot_end_the_parents_relation(fam: Family) -> None:
    teen, teens = fam.person("Підліток", 16)
    rid = ask(teens, teen, "father", fam.dad, fam.father)
    answer(fam.admin, teen, rid, "confirm")
    assert sees(fam.dad, teen)
    r = teens.delete(f"/api/v1/my/athletes/{teen}/family/{rid}")
    assert r.status_code == 422 and "ask_staff" in r.text
    assert sees(fam.dad, teen)


def test_child_of_age_keeps_the_relation_without_access(fam: Family, db: Session) -> None:
    rid = fam.confirmed()
    row = db.get(Athlete, fam.son)
    assert row is not None
    row.birth_date = _born(18)
    db.commit()
    assert not sees(fam.dad, fam.son)
    assert [r["id"] for r in mine(fam.dad, fam.father)] == [rid]


def test_two_athletes_of_one_account(fam: Family) -> None:
    girl = _athlete(fam.admin, "Донька", _born(9), fam.mma)
    _sex(fam.db, girl, "female")
    r = fam.admin.post(
        f"/api/v1/athletes/{girl}/account/links",
        json={"user_id": _user_id(fam.db, "mum"), "relation": "parent"},
    )
    assert r.status_code == 201, r.text
    page = fam.mum.get(f"/my/family?a={fam.son}")
    assert "data-family-own" in page.text
    data = {"csrf_token": _csrf(page.text), "other_id": girl, "own_choice": "sibling"}
    r = fam.mum.post(f"/my/family/own?a={fam.son}", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    [row] = mine(fam.mum, fam.son)
    assert (row["status"], row["word"]) == ("waiting", "Сестра")
    data["other_id"] = fam.father  # not of this account
    assert fam.mum.post(f"/my/family/own?a={fam.son}", data=data).status_code == 404


def _waits_for(c: TestClient, athlete_id: str) -> bool:
    return f"/athletes/{athlete_id}/family#relation-" in c.get("/attention").text


def _user_id(db: Session, username: str) -> str:
    from app.core.models import User

    return str(db.scalars(select(User.id).where(User.username == username)).one())


def _csrf(html: str) -> str:
    found = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert found
    return found.group(1)


# ---- the access ------------------------------------------------------------------------------


def test_access_given_by_the_staff_stays(fam: Family, db: Session) -> None:
    dad = _user_id(db, "dad")
    r = fam.admin.post(
        f"/api/v1/athletes/{fam.son}/account/links", json={"user_id": dad, "relation": "parent"}
    )
    assert r.status_code == 201, r.text
    rid = fam.confirmed()
    assert fam.admin.delete(f"/api/v1/athletes/{fam.son}/family/{rid}").status_code == 204
    assert sees(fam.dad, fam.son)


def test_access_comes_and_goes_with_the_own_account(fam: Family, db: Session) -> None:
    """Confirmed while the mother has no account: the access comes when she joins, and
    ends when the staff closes her own account."""
    woman = _athlete(fam.admin, "Мати", _born(38), fam.gym)
    _sex(db, woman, "female")
    r = fam.admin.post(
        f"/api/v1/athletes/{fam.son}/family", json={"other_id": woman, "choice": "mother"}
    )
    assert r.status_code == 201, r.text
    her = fam.join(woman, "self", "woman")
    assert sees(her, fam.son)
    own = db.scalars(
        select(PortalLink).where(PortalLink.athlete_id == woman, PortalLink.relation == "self")
    ).one()
    r = fam.admin.delete(f"/api/v1/athletes/{woman}/account/links/{own.id}")
    assert r.status_code == 204, r.text
    assert not sees(her, fam.son)


def _links(db: Session, athlete_id: str, relation: str) -> list[PortalLink]:
    db.expire_all()
    stmt = select(PortalLink).where(
        PortalLink.athlete_id == athlete_id,
        PortalLink.relation == relation,
        PortalLink.ended_at.is_(None),
    )
    return list(db.scalars(stmt))


def _close_link(fam: Family, link: PortalLink) -> None:
    r = fam.admin.delete(f"/api/v1/athletes/{link.athlete_id}/account/links/{link.id}")
    assert r.status_code == 204, r.text


def test_access_closed_by_hand_does_not_come_back(fam: Family, db: Session) -> None:
    fam.confirmed()
    dad = _user_id(db, "dad")
    _close_link(fam, next(x for x in _links(db, fam.son, "parent") if x.user_id == dad))
    assert not sees(fam.dad, fam.son)
    [row] = fam.admin.get(f"/api/v1/athletes/{fam.son}/family").json()["relatives"]
    assert row["access"] == "closed"
    # The own account goes and another one comes: still closed.
    _close_link(fam, _links(db, fam.father, "self")[0])
    again = fam.join(fam.father, "self", "dadtwo")
    assert not sees(again, fam.son) and sees(fam.mum, fam.son)


def test_access_follows_the_parents_card_to_the_trash_and_back(fam: Family) -> None:
    fam.confirmed()
    assert fam.admin.delete(f"/api/v1/athletes/{fam.father}").status_code in (200, 204)
    assert not sees(fam.dad, fam.son)
    r = fam.admin.post(f"/api/v1/athletes/{fam.father}/restore")
    assert r.status_code in (200, 204), r.text
    assert sees(fam.dad, fam.son)


def test_switched_off_takes_away_and_gives_nothing_new(fam: Family, db: Session) -> None:
    fam.confirmed()
    dad = _user_id(db, "dad")

    def has() -> bool:
        db.expire_all()
        return any(x.user_id == dad for x in _links(db, fam.son, "parent"))

    assert has()
    disable_module(fam.admin, "family")
    _trash(fam, fam.father)
    assert not has()
    _restore(fam, fam.father)
    assert not has()  # nobody can see or end the relation now: it opens nothing


def _born_as(fam: Family, athlete_id: str, years: int, c: TestClient | None = None) -> None:
    body = {"birth_date": str(_born(years))}
    r = (c or fam.admin).patch(f"/api/v1/athletes/{athlete_id}", json=body)
    assert r.status_code == 200, r.text


def _trash(fam: Family, athlete_id: str) -> None:
    assert fam.admin.delete(f"/api/v1/athletes/{athlete_id}").status_code in (200, 204)


def _restore(fam: Family, athlete_id: str) -> None:
    r = fam.admin.post(f"/api/v1/athletes/{athlete_id}/restore")
    assert r.status_code in (200, 204), r.text


def _access(fam: Family) -> str:
    [row] = fam.admin.get(f"/api/v1/athletes/{fam.son}/family").json()["relatives"]
    return str(row["access"])


def test_an_own_link_of_the_staff_closed_by_hand_stays_closed(fam: Family, db: Session) -> None:
    dad = _user_id(db, "dad")
    links = f"/api/v1/athletes/{fam.son}/account/links"
    body = {"user_id": dad, "relation": "parent"}
    assert fam.admin.post(links, json=body).status_code == 201
    fam.confirmed()
    _close_link(fam, next(x for x in _links(db, fam.son, "parent") if x.user_id == dad))
    _trash(fam, fam.father)
    _restore(fam, fam.father)
    assert not sees(fam.dad, fam.son) and _access(fam) == "closed"
    # Opened again by hand: the staff's word is yes again.
    assert fam.admin.post(links, json=body).status_code == 201
    assert sees(fam.dad, fam.son) and _access(fam) == "open"


@pytest.mark.parametrize("father_first", [True, False])
def test_both_cards_back_from_the_trash_in_any_order(fam: Family, father_first: bool) -> None:
    fam.confirmed()
    _trash(fam, fam.father)
    _trash(fam, fam.son)
    order = [fam.father, fam.son] if father_first else [fam.son, fam.father]
    for athlete_id in order:
        _restore(fam, athlete_id)
    assert sees(fam.dad, fam.son) and _access(fam) == "open"


def test_a_corrected_birth_date_gives_the_access(fam: Family) -> None:
    rid = fam.pair()
    _born_as(fam, fam.son, 20)
    answer(fam.admin, fam.son, rid, "confirm")
    assert not sees(fam.dad, fam.son)
    _born_as(fam, fam.son, 12)
    assert sees(fam.dad, fam.son) and _access(fam) == "open"


def test_no_access_without_a_word_of_somebody_with_the_right(
    fam: Family, coach_client: TestClient, seed: Seed
) -> None:
    rid = fam.pair()
    assert set_level(fam.admin, seed, "athlete.core", "write") == 204
    _born_as(fam, fam.son, 20)
    answer(coach_client, fam.son, rid, "confirm")
    _born_as(fam, fam.son, 12)
    _trash(fam, fam.father)
    _restore(fam, fam.father)
    assert not sees(fam.dad, fam.son) and _access(fam) == "closed"


def test_an_account_that_is_gone_is_no_open_access(fam: Family, db: Session) -> None:
    from app.core.models import User

    fam.confirmed()
    user = db.get(User, _user_id(db, "dad"))
    assert user is not None
    user.deleted_at = utcnow()
    db.commit()
    assert _access(fam) == "no_account"


def test_the_staff_sees_that_a_minor_spoke_alone(fam: Family) -> None:
    teen, teens = fam.person("Підліток", 16)
    rid = ask(fam.dad, fam.father, "child", teens, teen)
    [row] = fam.admin.get(f"/api/v1/athletes/{teen}/family").json()["relatives"]
    assert row["id"] == rid and row["child_alone"]
    assert "data-family-child-alone" in fam.admin.get(f"/athletes/{teen}/family").text
    fam.pair()
    [row] = fam.admin.get(f"/api/v1/athletes/{fam.son}/family").json()["relatives"]
    assert not row["child_alone"]  # the mother answered


def test_the_own_code_is_not_refused(fam: Family) -> None:
    url = code(fam.dad, fam.father, "child")
    assert "family.error.same" in reply(fam.dad, url, agree=False, expect=422)
    reply(fam.mum, url, fam.son)  # the code still works


def test_the_log_hides_the_code_in_odd_addresses() -> None:
    from app.modules.family.router import _TOKEN_IN_PATH

    for path in (
        "/my/family/join/SECRET",
        "/my//family/join/SECRET",
        "/my/family/join%2FSECRET",
        "/my/family%2Fjoin/SECRET",
        "/login?next=%2Fmy%2Ffamily%2Fjoin%2FSECRET",
        "/login?next=%252Fmy%252Ffamily%252Fjoin%252FSECRET",
    ):
        assert "SECRET" not in _TOKEN_IN_PATH.sub(r"\1***", path), path


def test_the_own_cabinet_comes_before_the_child_s(fam: Family, db: Session) -> None:
    row = db.get(Athlete, fam.son)
    assert row is not None
    row.sort_name = "абетковий"
    db.commit()
    fam.confirmed()
    shown = fam.dad.get("/api/v1/my/athletes").json()
    assert [a["id"] for a in shown] == [fam.father, fam.son]


def test_a_corrected_card_that_breaks_the_rule_is_shown(fam: Family, db: Session) -> None:
    fam.confirmed()
    path = f"/athletes/{fam.son}/family"
    assert "data-family-doubt" not in fam.admin.get(path).text
    row = db.get(Athlete, fam.father)
    assert row is not None
    row.birth_date = _born(20)
    db.commit()
    assert "data-family-doubt" in fam.admin.get(path).text
    assert "#relation-" in fam.admin.get("/attention").text


def test_who_left_the_club_is_not_confirmed(fam: Family, db: Session) -> None:
    rid = fam.pair()
    row = db.get(Athlete, fam.father)
    assert row is not None
    row.status = "left"
    db.commit()
    [row_] = fam.admin.get(f"/api/v1/athletes/{fam.son}/family").json()["relatives"]
    assert row_["problem"] == "family.error.left"
    assert "family.error.left" in str(answer(fam.admin, fam.son, rid, "confirm", expect=422))


# ---- the staff ----------------------------------------------------------------------------


def test_who_may_confirm(fam: Family, coach_client: TestClient, seed: Seed) -> None:
    """The coach of one side, with the right to change athletes; not the coach who may only
    propose, and nobody of another club."""
    rid = fam.pair()
    assert set_level(fam.admin, seed, "athlete.core", "read") == 204
    seen = coach_client.get(f"/api/v1/athletes/{fam.son}/family").json()
    assert not seen["can_edit"] and len(seen["relatives"]) == 1
    assert seen["relatives"][0]["waits_for"] == "family.staff.waits.head"
    answer(coach_client, fam.son, rid, "confirm", expect=403)
    assert set_level(fam.admin, seed, "athlete.core", "write") == 204
    # It opens a cabinet: the right to manage cabinets is asked for as well.
    assert "cabinet_right" in str(answer(coach_client, fam.son, rid, "confirm", expect=422))
    assert not _waits_for(coach_client, fam.son)
    assert set_level(fam.admin, seed, "athlete.account", "write") == 204
    assert _waits_for(coach_client, fam.son)
    # The father trains in a club this coach does not lead.
    assert coach_client.get(f"/api/v1/athletes/{fam.father}/family").status_code == 404
    answer(coach_client, fam.father, rid, "confirm", expect=404)
    body = {"other_id": fam.father, "choice": "father"}
    r = coach_client.post(f"/api/v1/athletes/{fam.son}/family", json=body)
    assert r.status_code == 422 and "family.error.who" in r.text
    answer(coach_client, fam.son, rid, "confirm")
    answer(coach_client, fam.son, rid, "decline", expect=422)  # answered already
    page = coach_client.get(f"/athletes/{fam.son}").text
    assert "data-family-section" in page and f"/athletes/{fam.father}" not in page


def test_others_see_nothing(fam: Family) -> None:
    rid = fam.confirmed()
    other, others = fam.person("Чужий", 30)
    assert others.get(f"/api/v1/my/athletes/{fam.son}/family").status_code == 404
    assert others.get(f"/api/v1/athletes/{fam.son}/family").status_code in (401, 403, 404)
    assert others.delete(f"/api/v1/my/athletes/{other}/family/{rid}").status_code == 404
    assert others.delete(f"/api/v1/my/athletes/{fam.son}/family/{rid}").status_code == 404
    assert fam.father not in others.get("/my/family").text


def test_declined_may_be_asked_again(fam: Family) -> None:
    rid = fam.pair()
    answer(fam.admin, fam.father, rid, "decline")
    assert not sees(fam.dad, fam.son) and mine(fam.dad, fam.father) == []
    again = fam.pair()
    assert again != rid
    assert fam.mum.delete(f"/api/v1/my/athletes/{fam.son}/family/{again}").status_code == 204


def test_staff_pages(fam: Family) -> None:
    rid = fam.pair()
    page = fam.admin.get(f"/athletes/{fam.son}/family")
    assert page.status_code == 200 and "data-family-access" in page.text
    assert "data-family-waiting" in fam.admin.get(f"/athletes/{fam.son}").text
    assert (
        f"/athletes/{fam.father}/family#relation-{rid}" in fam.admin.get("/attention").text
        or f"/athletes/{fam.son}/family#relation-{rid}" in fam.admin.get("/attention").text
    )
    data = {"csrf_token": _csrf(page.text)}
    r = fam.admin.post(
        f"/athletes/{fam.son}/family/{rid}/confirm", data=data, follow_redirects=False
    )
    assert r.status_code == 303 and sees(fam.dad, fam.son)
    data |= {"other_id": fam.father, "choice": "father"}
    r = fam.admin.post(f"/athletes/{fam.son}/family", data=data)
    assert r.status_code == 422 and "вже мають родинний" in r.text


# ---- the pages of the cabinet ---------------------------------------------------------------


def test_cabinet_pages(fam: Family) -> None:
    page = fam.dad.get("/my/family")
    data = {"csrf_token": _csrf(page.text), "choice": "child"}
    r = fam.dad.post(f"/my/family/code?a={fam.father}", data=data, follow_redirects=False)
    assert r.status_code == 303
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "path=/my/family" in cookie and "samesite=strict" in cookie
    token = fam.dad.cookies.get("scm_family_code", path="/my/family")
    assert token and token not in r.headers["location"]
    shown = fam.dad.get(f"/my/family?a={fam.father}")
    assert "data-family-qr" in shown.text and token not in shown.text
    assert shown.headers["cache-control"] == "no-store"

    assert "camera=(self)" in fam.mum.get("/my/family/scan").headers["permissions-policy"]
    join = fam.mum.get(f"/my/family/join/{token}")
    assert join.status_code == 200 and "data-family-join" in join.text
    assert join.headers["referrer-policy"] == "no-referrer"
    data = {"csrf_token": _csrf(join.text), "athlete_id": fam.son, "answer": "agree"}
    r = fam.mum.post(f"/my/family/join/{token}", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert "data-family-qr" not in fam.dad.get("/my/family").text  # the code is used up
    assert "data-family-waiting" in fam.dad.get("/my/family").text


def test_staff_and_guests_have_no_cabinet_pages(fam: Family, app: FastAPI) -> None:
    url = code(fam.dad, fam.father, "child")
    path = "/my/family/join/" + url.rsplit("/", 1)[-1]
    assert fam.admin.get(path).status_code == 404
    with TestClient(app) as guest:
        r = guest.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
    disable_module(fam.admin, "family")
    assert fam.dad.get("/my/family").status_code == 404


# ---- who is told ------------------------------------------------------------------------------


def test_notices(fam: Family, db: Session) -> None:
    rid = fam.pair()
    asked = told(db, "family_request")
    assert {d.recipient_user_id for d in asked} == {fam.seed.admin.id}
    assert all(str(d.link).endswith(f"#relation-{rid}") for d in asked)
    answer(fam.admin, fam.son, rid, "confirm")
    who = {_user_id(db, "dad"), _user_id(db, "mum")}
    decided = told(db, "my.change_decided")
    assert {d.recipient_user_id for d in decided} == who and len(decided) == 2
    assert not any("Батько" in d.body or "Син" in d.body for d in decided)
    assert fam.admin.delete(f"/api/v1/athletes/{fam.son}/family/{rid}").status_code == 204
    assert len(told(db, "my.change_decided")) == 4


def test_parents_hear_what_a_minor_does(fam: Family, db: Session) -> None:
    teen, teens = fam.person("Підліток", 16)
    fam.join(teen, "parent", "granny")
    code(teens, teen, "sibling")
    [d] = told(db, "my.minor_action")
    assert d.recipient_user_id == _user_id(db, "granny")
