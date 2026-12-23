"""Changes that used to slip past the change log (owner's decision of 23.12.2026: every
change of anything is recorded): many-to-many lists, personal settings, the club's name,
who goes with a team, chats of Telegram, stored documents that were opened. The guard of
new tables and direct writes is ``tests/unit/test_audit_coverage.py``."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.core.models import AuditLog, Club
from app.core.prefs import set_pref
from app.modules.athletes.models import MemberClub
from app.modules.competitions.models import Tournament
from app.modules.telegram_hub.models import TgChat
from tests.api.conftest_b import athlete, club
from tests.api.test_insurance import PDF, _policy
from tests.api.test_insurance import _athlete as insured
from tests.conftest import Seed, club_day


def _log(db: Session, entity_type: str, action: str | None = None) -> list[AuditLog]:
    db.expire_all()
    stmt = select(AuditLog).where(AuditLog.entity_type == entity_type)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    return list(db.scalars(stmt.order_by(AuditLog.created_at, AuditLog.id)))


def _count(db: Session) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(AuditLog)) or 0)


# ---- personal settings ------------------------------------------------------------------------


def test_a_personal_setting_is_recorded_in_words(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    token = {"csrf_token": admin_client.headers["X-CSRF-Token"]}
    for theme in ("dark", "light"):
        r = admin_client.post("/account/settings", data=token | {"theme": theme})
        assert r.status_code == 204, r.text
    created, changed = _log(db, "user_pref")
    assert (created.action, changed.action) == ("create", "update")
    assert changed.changes == {"value": ["dark", "light"]}
    assert changed.actor_id == seed.admin.id and changed.club_id == seed.club.id
    assert created.important is False
    page = admin_client.get("/admin/audit?entity_type=user_pref").text
    assert "Особисте налаштування" in page and "Темна" in page and "Світла" in page
    # Nobody's own colours are news of the club.
    assert "Особисте налаштування" not in admin_client.get("/").text


def test_a_mark_of_the_program_is_not_recorded(db: Session, seed: Seed) -> None:
    before = _count(db)
    for value in (["a"], ["a", "b"], None):
        set_pref(db, seed.admin.id, seed.club.id, "messages.seen", value, mark=True)
        db.commit()
    assert _count(db) == before


def test_no_change_no_entry_and_no_entry_without_the_change(db: Session, seed: Seed) -> None:
    """The entry is in the transaction of the change."""
    before = _count(db)
    set_pref(db, seed.admin.id, seed.club.id, "ui.theme", "dark")
    db.flush()
    db.rollback()
    assert _count(db) == before


# ---- many-to-many lists -----------------------------------------------------------------------


def _disciplines(client: TestClient) -> list[str]:
    return [d["id"] for d in client.get("/api/v1/disciplines").json()][:2]


def test_the_disciplines_of_a_card_are_recorded_once(admin_client: TestClient, db: Session) -> None:
    first, second = _disciplines(admin_client)
    aid = athlete(admin_client, "Бойко", None, [first])
    [created] = _log(db, "athlete", "create")
    assert (created.changes or {})["disciplines"] == [None, [first]]
    r = admin_client.patch(
        f"/api/v1/athletes/{aid}", json={"disciplines": [first, second], "nickname": "Бій"}
    )
    assert r.status_code == 200, r.text
    # One flush or two, each change is there once.
    changes = [e.changes or {} for e in _log(db, "athlete", "update")]
    lists = [c["disciplines"] for c in changes if "disciplines" in c]
    assert lists == [[[first], sorted([first, second])]]
    assert [c["nickname"] for c in changes if "nickname" in c] == [[None, "Бій"]]
    rows = admin_client.get("/api/v1/admin/audit?entity_type=athlete&action=update").json()
    assert "Дисципліни" in " ".join(r["summary_text"] for r in rows)


# ---- the club ---------------------------------------------------------------------------------


def test_the_name_of_the_club_is_recorded_once(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    page = admin_client.get("/api/v1/club").json()
    r = admin_client.put("/api/v1/club", json=page | {"name": "Нова назва"})
    assert r.status_code == 200, r.text
    [entry] = _log(db, "club", "update")
    assert entry.changes == {"name": ["Test Club", "Нова назва"]}
    assert entry.club_id == seed.club.id == entry.entity_id and entry.important is True


def test_a_tournament_hidden_with_its_club_is_recorded(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    gone = club(admin_client, "Клуб В")
    t = Tournament(
        club_id=seed.club.id, name="Кубок", starts_on=club_day(), member_club_id=gone, hidden=False
    )
    db.add(t)
    db.commit()
    db.delete(db.get(MemberClub, gone))
    db.commit()
    db.refresh(t)
    assert t.hidden is True
    [entry] = _log(db, "tournament", "update")
    assert entry.entity_id == t.id and (entry.changes or {})["hidden"] == [False, True]


# ---- Telegram ---------------------------------------------------------------------------------


def test_who_may_post_to_a_chat_is_recorded(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    chat = TgChat(
        id=new_id(), club_id=seed.club.id, chat_id="-1001234567890", kind="supergroup", title="Г",
        status="active", post_user_ids=[], post_roles=[],
    )  # fmt: skip
    db.add(chat)
    db.commit()
    body = {"post_user_ids": [seed.coach.id], "schedule_mode": "events"}
    url = f"/api/v1/telegram/chats/{chat.id}"
    assert coach_client.patch(url, json=body).status_code in (403, 404)
    assert _log(db, "tg_chat") == []
    r = admin_client.patch(url, json=body)
    assert r.status_code == 200, r.text
    [entry] = _log(db, "tg_chat")
    assert entry.action == "telegram_chat_updated"
    assert entry.changes == {
        "post_user_ids": [[], [seed.coach.id]],
        "schedule_mode": ["off", "events"],
    }
    assert "1001234567890" not in str(entry.changes) + str(entry.summary)
    page = admin_client.get("/admin/audit?entity_type=tg_chat").text
    assert "Хто може публікувати" in page and "Coach" in page
    assert admin_client.patch(url, json=body).status_code == 200
    assert len(_log(db, "tg_chat")) == 1  # the same again is no change


# ---- documents --------------------------------------------------------------------------------


def test_an_opened_document_is_recorded(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    a = insured(admin_client)
    p = _policy(admin_client, a["id"])
    path = f"/athletes/{a['id']}/insurance/{p['id']}/scan"
    assert admin_client.get(path).status_code == 404
    assert _log(db, "insurance_policy", "download") == []  # there is no file yet
    up = {"file": ("scan.pdf", PDF, "application/pdf")}
    assert admin_client.put(f"/api/v1{path}", files=up).status_code == 200
    assert coach_client.get(path).status_code in (403, 404)
    assert _log(db, "insurance_policy", "download") == []
    assert admin_client.get(path).status_code == 200
    assert admin_client.get(f"/api/v1{path}").status_code == 200
    # Drawn as a part of a page: the reader opened the page, not the file.
    shown = admin_client.get(path, headers={"Sec-Fetch-Dest": "image"})
    assert shown.status_code == 200
    entries = _log(db, "insurance_policy", "download")
    assert [e.entity_id for e in entries] == [p["id"], p["id"]]
    assert all(e.important and e.changes is None for e in entries)


def test_a_new_club_is_in_its_own_log(db: Session, seed: Seed) -> None:
    other = Club(name="Other", slug="other")
    db.add(other)
    db.commit()
    [entry] = _log(db, "club", "create")[-1:]
    assert entry.club_id == other.id and "settings" not in (entry.changes or {})
