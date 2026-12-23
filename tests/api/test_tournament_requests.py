""" "I want to take part" from the personal cabinet: the family asks, whoever may change
tournaments answers. A request enters nobody by itself."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.models import AuditLog, Role, UiSetting
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.models import member_club_coach
from app.modules.competitions import requests
from app.modules.competitions.models import Registration, TournamentRequest
from app.modules.competitions.requests import DAILY_LIMIT, CabinetRequests, StaffRequests
from app.modules.competitions.service import RegistrationService
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, clock_was_ahead, club_day

TODAY = club_day()
STAFF = "/api/v1/tournament-requests"
WAITING = "Заявку надіслано, чекає на тренера"


class Family:
    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed) -> None:
        self.admin = admin
        self.own = club(admin, "Клуб А", [seed.coach.id])
        self.other = club(admin, "Клуб Б")
        self.child = _athlete(admin, "Перша", _born(9), self.own)
        self.parent = _join(app, _invite(admin, self.child, "parent")["url"], "mama", "Олена")
        self.cup = self.add("Кубок")

    @property
    def api(self) -> str:
        return f"/api/v1/my/athletes/{self.child}/tournaments"

    def add(self, name: str, days: int = 20, **over: Any) -> str:
        body = {"name": name, "starts_on": (TODAY + timedelta(days=days)).isoformat(), **over}
        r = self.admin.post("/api/v1/tournaments", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def ask(self, tournament: str | None = None, expect: int = 201, note: str = "") -> Any:
        url = f"{self.api}/{tournament or self.cup}/request"
        r = self.parent.post(url, json={"note": note})
        assert r.status_code == expect, r.text
        return r.json()

    def waiting(self, who: TestClient | None = None) -> list[str]:
        r = (who or self.admin).get(STAFF)
        assert r.status_code == 200, r.text
        return [str(q["id"]) for q in r.json()]

    def asked(self, tournament: str | None = None) -> str:
        """Send one; its id."""
        before = set(self.waiting())
        self.ask(tournament)
        return next(i for i in self.waiting() if i not in before)

    def row(self, tournament: str | None = None) -> dict[str, Any]:
        rows = self.parent.get(self.api).json()
        return next(r for r in rows if r["id"] == (tournament or self.cup))

    def decide(self, request: str, verdict: str, expect: int, **body: Any) -> Any:
        r = self.admin.post(f"{STAFF}/{request}/{verdict}", json=body)
        assert r.status_code == expect, r.text
        return r


@pytest.fixture
def family(app: FastAPI, admin_client: TestClient, seed: Seed) -> Family:
    return Family(app, admin_client, seed)


def _told(db: Session, kind: str = "my.change_decided") -> list[Delivery]:
    db.expire_all()
    return list(db.scalars(select(Delivery).where(Delivery.kind == kind)))


def _entries(db: Session) -> list[tuple[str, str]]:
    db.expire_all()
    rows = db.scalars(select(Registration).where(Registration.deleted_at.is_(None)))
    return [(r.tournament_id, r.status) for r in rows]


def test_asked_and_put_on_the_list(family: Family, db: Session) -> None:
    assert family.row()["may_ask"] and "Хочу взяти участь" in family.parent.get("/my/results").text
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"], "note": "Приїдемо самі"}
    r = family.parent.post(f"/my/tournaments/{family.cup}/request?a={family.child}", data=token)
    assert r.status_code == 200 and WAITING in r.text and "Приїдемо самі" in r.text
    assert WAITING in family.parent.get("/my/results").text
    row = family.row()
    assert (row["entered"], row["request"], row["may_ask"]) == (False, "pending", False)
    assert _entries(db) == []  # a request is no entry

    # The staff is told, and finds it on both pages.
    [one] = family.waiting()
    [told] = _told(db, "tournament_request")
    assert told.link == f"/tournaments/{family.cup}#request-{one}"
    assert "Приїдемо самі" not in told.title + told.body
    assert told.link in family.admin.get("/attention").text
    page = family.admin.get(f"/tournaments/{family.cup}").text
    assert f'id="request-{one}"' in page and "Приїдемо самі" in page

    token = {"csrf_token": family.admin.headers["X-CSRF-Token"], "weight_class": "-30"}
    r = family.admin.post(f"/tournaments/{family.cup}/requests/{one}/approve", data=token)
    assert r.status_code == 200 and "data-request=" not in r.text
    assert _entries(db) == [(family.cup, "registered")]
    assert family.waiting() == []
    row = family.row()
    assert (row["entered"], row["request"], row["may_ask"]) == (True, "accepted", False)
    # Nobody promises more than there is.
    assert "Це ще не підтвердження від організатора" in family.parent.get("/my/tournaments").text
    [said] = _told(db)
    assert said.link == f"/my/tournaments?a={family.child}"
    assert "«Кубок»" in said.title and "не підтвердження від організатора" in said.body
    family.decide(one, "approve", 422)  # answered once
    family.decide(one, "decline", 422, note="Пізно")
    logged = db.scalars(select(AuditLog).where(AuditLog.entity_type == "tournament_request")).all()
    assert logged and all("Приїдемо" not in str(e.changes) for e in logged)


def test_declined_with_a_reason_and_asked_again(family: Family, db: Session) -> None:
    one = family.asked()
    path = f"/tournaments/{family.cup}/requests/{one}/decline"
    token = {"csrf_token": family.admin.headers["X-CSRF-Token"]}
    assert "Напишіть причину" in family.admin.post(path, data=token).text  # say why
    assert family.waiting() == [one]
    r = family.admin.post(path, data={**token, "decision_note": "Їде старша група"})
    assert r.status_code == 200 and "Заявку відхилено" in r.text
    assert "Їде старша група" in family.parent.get("/my/tournaments").text
    [told] = _told(db)
    assert "Їде старша" not in told.title + told.body and "відхилено" in told.title
    assert _entries(db) == []
    logged = db.scalars(select(AuditLog).where(AuditLog.entity_type == "tournament_request")).all()
    assert logged and all("старша" not in str(e.changes) for e in logged)
    assert family.row()["may_ask"]
    family.ask()


def test_taken_back(family: Family) -> None:
    one = family.asked()
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    url = f"/my/tournaments/{family.cup}/request/withdraw?a={family.child}"
    r = family.parent.post(url, data=token)
    assert r.status_code == 200 and WAITING not in r.text
    assert family.waiting() == []
    family.decide(one, "approve", 422)
    assert "вже відповіли" in family.parent.post(url, data=token).text
    assert family.row()["request"] is None
    family.ask()
    assert family.parent.delete(f"{family.api}/{family.cup}/request").status_code == 204
    assert family.parent.get(f"{family.api}/requests").json() == []


def test_one_waits_at_a_time(family: Family, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    family.ask()
    assert "request.error.again" in str(family.ask(expect=422))  # the database keeps it
    assert len(db.scalars(select(TournamentRequest)).all()) == 1


def test_a_day_has_a_limit(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(DAILY_LIMIT):
        family.ask()
        family.parent.delete(f"{family.api}/{family.cup}/request")
    assert "limit" in str(family.ask(expect=422))
    clock_was_ahead(monkeypatch, requests)
    family.ask()


def test_no_request_for_what_is_closed_or_not_shown(family: Family) -> None:
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    family.ask(family.add("Чернетка", hidden=True), expect=404)
    family.ask(family.add("Чужий", member_club_id=family.other), expect=404)
    family.ask("nothing", expect=404)
    assert "started" in str(family.ask(family.add("Минулий", -3), expect=422))
    assert "started" in str(family.ask(family.add("Сьогодні", 0), expect=422))
    late = family.add("Пізно", registration_deadline=yesterday)
    assert "closed" in str(family.ask(late, expect=422)) and not family.row(late)["may_ask"]
    gone = family.add("Скасований")
    assert family.admin.delete(f"/api/v1/tournaments/{gone}").status_code == 204
    family.ask(gone, expect=404)
    entered = family.add("Заявлений")
    family.admin.post(
        f"/api/v1/athletes/{family.child}/registrations", json={"tournament_id": entered}
    )
    assert "entered" in str(family.ask(entered, expect=422))
    assert "too_long" in str(family.ask(note="я" * 301, expect=422))
    # A club the family follows: its tournaments may be asked for as well.
    family.parent.put(f"{family.api}/clubs", json={"club_ids": [family.other]})
    foreign = family.add("Сусідній", member_club_id=family.other)
    one = family.asked(foreign)
    # What the account follows is its own taste: the request stands without it.
    family.parent.put(f"{family.api}/clubs", json={"club_ids": []})
    assert "Сусідній" in family.parent.get("/my/tournaments").text
    family.decide(one, "approve", 201)


def test_what_changed_meanwhile_is_looked_at_again(family: Family, db: Session) -> None:
    hidden, moved, gone = family.add("Схований"), family.add("Перенесений"), family.add("Скасов")
    ids = {t: family.asked(t) for t in (hidden, moved, gone)}
    family.admin.patch(f"/api/v1/tournaments/{hidden}", json={"hidden": True})
    family.admin.patch(f"/api/v1/tournaments/{moved}", json={"starts_on": TODAY.isoformat()})
    family.admin.delete(f"/api/v1/tournaments/{gone}")
    assert family.waiting() == [ids[hidden]]  # that one still needs an answer
    assert "не видно цій родині" in family.admin.get(f"/tournaments/{hidden}").text
    assert "hidden" in family.decide(ids[hidden], "approve", 422).text
    assert "started" in family.decide(ids[moved], "approve", 422).text
    assert "cancelled" in family.decide(ids[gone], "approve", 422).text
    assert _entries(db) == []
    html = family.parent.get("/my/tournaments").text
    assert "Схований" in html and "Турнір скасовано" in html
    family.decide(ids[hidden], "decline", 204, note="Не їдемо")


def test_entered_meanwhile_answers_the_request(family: Family, db: Session) -> None:
    one = family.asked()
    registrations = f"/api/v1/athletes/{family.child}/registrations"
    r = family.admin.post(registrations, json={"tournament_id": family.cup})
    assert r.status_code == 201, r.text
    assert family.waiting() == [] and family.row()["request"] == "accepted"
    assert len(_told(db)) == 1
    family.decide(one, "approve", 422)
    # Off the list: the family may ask, and approving puts the same entry back.
    entry = r.json()["id"]
    r = family.admin.patch(f"{registrations}/{entry}", json={"status": "withdrawn"})
    assert r.status_code == 200, r.text
    assert family.row()["may_ask"]
    family.decide(family.asked(), "approve", 201)
    assert _entries(db) == [(family.cup, "registered")]
    # Back from the trash: a request sent in between is answered as well.
    assert family.admin.delete(f"{registrations}/{entry}").status_code == 204
    family.asked()
    r = family.admin.post(f"/api/v1/admin/trash/tournament_registration/{entry}/restore")
    assert r.status_code in (200, 204), r.text
    assert family.waiting() == [] and family.row()["request"] == "accepted"


def test_an_entry_the_request_did_not_see(
    family: Family, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both at the same moment: the list has the athlete once and the request is closed."""
    one = family.asked()
    with monkeypatch.context() as m:
        m.setattr(RegistrationService, "answer_request", lambda _self, _obj: None)
        family.admin.post(
            f"/api/v1/athletes/{family.child}/registrations", json={"tournament_id": family.cup}
        )
    assert family.waiting() == []
    family.decide(one, "approve", 201)
    assert len(_entries(db)) == 1 and family.row()["request"] == "accepted"


def test_another_family_is_refused(app: FastAPI, family: Family) -> None:
    one = family.asked()
    other = _athlete(family.admin, "Чужа", _born(10), family.own)
    stranger = _join(app, _invite(family.admin, other, "parent")["url"], "tato")
    url = f"{family.api}/{family.cup}/request"
    assert stranger.post(url, json={}).status_code == 404
    assert stranger.delete(url).status_code == 404
    assert stranger.get(f"{family.api}/requests").status_code == 404
    token = {"csrf_token": stranger.headers["X-CSRF-Token"]}
    page = f"/my/tournaments/{family.cup}/request"
    for path in (f"{page}?a={family.child}", f"{page}/withdraw?a={family.child}"):
        assert stranger.post(path, data=token).status_code == 404
    assert WAITING not in stranger.get("/my/tournaments").text
    for who in (stranger, family.parent):  # answering is not for a cabinet
        assert who.get(STAFF).status_code in (403, 404)
        assert who.post(f"{STAFF}/{one}/approve", json={}).status_code in (403, 404)
    assert family.waiting() == [one]


def test_staff_without_the_right_or_the_club(
    family: Family, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    one = family.asked()
    page = f"/tournaments/{family.cup}"
    assert set_level(family.admin, seed, "athlete.results", "write") == 204
    assert set_level(family.admin, seed, "tournament", "read") == 204
    assert coach_client.get(STAFF).status_code == 403
    for verdict in ("approve", "decline"):
        r = coach_client.post(f"{STAFF}/{one}/{verdict}", json={"note": "Ні"})
        assert r.status_code == 403
    assert one not in coach_client.get(page).text
    assert set_level(family.admin, seed, "tournament", "write") == 204
    assert family.waiting(coach_client) == [one]
    # May answer, but not enter athletes alone: the page says so.
    for level in ("read", "propose"):
        assert set_level(family.admin, seed, "athlete.results", level) == 204
        assert coach_client.post(f"{STAFF}/{one}/approve", json={}).status_code == 403
        html = coach_client.get(page).text
        assert one in html and f"requests/{one}/approve" not in html
    assert set_level(family.admin, seed, "athlete.results", "write") == 204
    db.execute(delete(member_club_coach))  # a coach of another club
    db.commit()
    assert family.waiting(coach_client) == []
    assert one not in coach_client.get(page).text
    assert coach_client.post(f"{STAFF}/{one}/approve", json={}).status_code == 404
    assert coach_client.post(f"{STAFF}/{one}/decline", json={"note": "Ні"}).status_code == 404


def test_only_those_who_may_answer_are_told(
    family: Family, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    assert set_level(family.admin, seed, "tournament", "read") == 204
    family.ask()
    assert {d.recipient_user_id for d in _told(db, "tournament_request")} == {seed.admin.id}
    assert set_level(family.admin, seed, "tournament", "write") == 204
    second = family.asked(family.add("Другий"))
    told = [d for d in _told(db, "tournament_request") if second in str(d.link)]
    assert {d.recipient_user_id for d in told} == {seed.admin.id, seed.coach.id}
    # Asked again before sending: an answered one is told to nobody.
    assert all(delivery._event_allowed(db, d, str(d.recipient_user_id)) for d in told)
    family.decide(second, "decline", 204, note="Ні")
    db.expire_all()
    assert not any(delivery._event_allowed(db, d, str(d.recipient_user_id)) for d in told)


def test_switched_off(family: Family) -> None:
    disable_module(family.admin, "competitions")
    family.ask(expect=404)
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    url = f"/my/tournaments/{family.cup}/request?a={family.child}"
    assert family.parent.post(url, data=token).status_code == 404
    assert family.admin.get(STAFF).status_code in (403, 404)


def test_goes_with_the_athlete_and_with_the_tournament(family: Family, db: Session) -> None:
    second = family.add("Другий")
    family.ask()
    family.ask(second)
    assert family.admin.delete(f"/api/v1/tournaments/{second}").status_code == 204
    r = family.admin.delete(f"/api/v1/admin/trash/tournament/{second}")
    assert r.status_code == 204, r.text
    db.expire_all()
    assert db.scalars(select(TournamentRequest.tournament_id)).all() == [family.cup]
    assert family.admin.delete(f"/api/v1/athletes/{family.child}").status_code == 204
    assert family.waiting() == []  # in the trash it waits for nobody
    r = family.admin.delete(f"/api/v1/admin/trash/athlete/{family.child}")
    assert r.status_code == 204, r.text
    db.expire_all()
    assert db.scalar(select(TournamentRequest.id)) is None


def test_a_decision_holds_the_row(seed: Seed, db: Session) -> None:
    ctx = ClubContext(seed.club.id, Actor(seed.admin.id, None, seed.club.id, Role.ADMIN))
    seen: list[str] = []

    class Spy:
        def __getattr__(self, name: str) -> Any:
            return getattr(db, name)

        def execute(self, stmt: Any, *args: Any, **kw: Any) -> Any:
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return db.execute(stmt, *args, **kw)

        def scalars(self, stmt: Any) -> Any:
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return db.scalars(stmt)

    spy: Any = Spy()
    with pytest.raises(NotFound):
        StaffRequests(spy, ctx, PermissionService(db, ctx.actor))._hold("x")
    CabinetRequests(spy, ctx)._pending("x", "y")
    held = [s for s in seen if "FOR UPDATE" in s]
    assert len(held) == 2 and "FOR UPDATE OF tournament_request" in held[0]


def test_a_coach_with_the_section_hidden(
    family: Family, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    one = family.asked()
    assert set_level(family.admin, seed, "tournament", "write") == 204
    assert set_level(family.admin, seed, "athlete.results", "write") == 204
    assert family.waiting(coach_client) == [one]
    assert "#request-" in coach_client.get("/attention").text
    spec = registry.get("competitions")
    assert spec is not None
    element = next(n.ui_key for n in spec.nav if n.href == "/tournaments")
    db.add(UiSetting(club_id=seed.club.id, element=element, user_id=seed.coach.id, visible=False))
    db.commit()
    assert coach_client.get(STAFF).status_code == 404
    assert coach_client.post(f"{STAFF}/{one}/approve", json={}).status_code == 404
    assert coach_client.post(f"{STAFF}/{one}/decline", json={"note": "Ні"}).status_code == 404
    html = coach_client.get("/attention").text
    assert "Хоче на турнір" not in html and "#request-" not in html
    assert family.waiting() == [one]


def test_a_tournament_that_has_begun_ends_the_waiting(family: Family) -> None:
    long = family.add("Довгий", ends_on=(TODAY + timedelta(days=22)).isoformat())
    family.ask(long)
    r = family.admin.patch(f"/api/v1/tournaments/{long}", json={"starts_on": TODAY.isoformat()})
    assert r.status_code == 200, r.text
    html = family.parent.get("/my/tournaments").text
    assert "заявка більше не діє" in html and WAITING not in html
    assert f"/my/tournaments/{long}/request/withdraw" not in html


def test_an_athlete_who_left(family: Family, db: Session) -> None:
    one, second = family.asked(), family.add("Другий")
    r = family.admin.patch(f"/api/v1/athletes/{family.child}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert "error.left" in str(family.ask(second, expect=422))
    assert not family.row(second)["may_ask"]
    assert "data-ask>" not in family.parent.get("/my/tournaments").text
    assert "error.left" in family.decide(one, "approve", 422).text
    page = family.admin.get(f"/tournaments/{family.cup}").text
    assert "вибув із клубу" in page and f"requests/{one}/approve" not in page
    assert _entries(db) == []
    family.decide(one, "decline", 204, note="Вибув")


def test_a_change_of_an_entry_holds_the_request_first(family: Family) -> None:
    """The same order as an approval: otherwise the two could wait for each other."""
    entries = f"/api/v1/athletes/{family.child}/registrations"
    entry = family.admin.post(entries, json={"tournament_id": family.cup}).json()["id"]
    seen: list[str] = []

    def watch(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        r = family.admin.patch(f"{entries}/{entry}", json={"status": "confirmed"})
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert r.status_code == 200, r.text
    held = next(i for i, s in enumerate(seen) if "FROM tournament_request" in s)
    written = next(i for i, s in enumerate(seen) if s.startswith("UPDATE tournament_registration"))
    assert held < written
