"""Q8-9 (roles.md 10.7 item 8): nobody but the super-administrator sees in the change log
that an account is the super-administrator's. The entries about their account and their
place in the club are left out, the field ``is_superadmin`` is never shown, and an entry
that changed nothing else is left out, in every reader other viewers have (the home
block, the athlete's history) and for every other viewer (an administrator, a coach with
the administrator's powers); the log itself (page, API, export) is closed to them. The
super-administrator still sees all of it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.admin.audit import AuditFilter, AuditQueryService
from app.core.audit.visibility import visible_to
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, Role, User, UserClub
from app.core.rbac.admin_rights import ADMIN_RIGHTS
from app.modules.dashboard.widgets import recent_changes
from tests.api.test_admin_rights import RIGHTS, _signed_in, _staff
from tests.conftest import Seed

AUDIT = "/api/v1/admin/audit"
FLAG = "is_superadmin"
CLOSED = ("/admin/audit", AUDIT, "/admin/audit/export")


def _plant(
    db: Session,
    club_id: str | None,
    entity_type: str,
    entity_id: str | None,
    changes: dict[str, Any] | None,
    *,
    action: str = "update",
    ago: int = 0,
    actor_id: str | None = None,
) -> str:
    """An entry written straight with SQL, as an old row would be."""
    row_id = new_id()
    db.execute(
        insert(AuditLog.__table__).values(
            id=row_id,
            club_id=club_id,
            actor_id=actor_id,
            actor_name="Planted",
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            changes=changes,
            created_at=utcnow() - timedelta(seconds=ago),
        )
    )
    db.commit()
    return row_id


def _viewers(app: FastAPI, admin: TestClient, db: Session, seed: Seed) -> dict[str, Any]:
    """An ordinary administrator and a coach with the administrator's powers, each with
    every administrator's right there is (none opens the change log itself)."""
    deputy_id = _staff(admin, db, "deputy", "admin")
    coach_id = _staff(admin, db, "headcoach", "head_coach")
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None
    membership.admin_rights = True
    db.commit()
    for user_id in (deputy_id, coach_id):
        for right in ADMIN_RIGHTS:
            body = {"user_id": user_id, "right": right.key, "level": right.levels[-1].value}
            assert admin.put(RIGHTS, json=body).status_code == 200
    return {
        "deputy": (deputy_id, _signed_in(app, "deputy")),
        "coach": (coach_id, _signed_in(app, "headcoach")),
    }


def _api_all(c: TestClient, **params: Any) -> list[dict[str, Any]]:
    """Every entry the API gives, page after page."""
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        r = c.get(AUDIT, params={**params, "page": page})
        assert r.status_code == 200, r.text
        rows = r.json()
        if not rows:
            return out
        out.extend(rows)
        page += 1


def _actor(db: Session, seed: Seed, user_id: str) -> Actor:
    user = db.get(User, user_id)
    assert user is not None
    return Actor(user.id, user.display_name, seed.club.id, Role.ADMIN, user.is_superadmin)


def test_others_never_see_the_superadministrators_account_or_the_flag(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    assert root.is_superadmin
    viewers = _viewers(app, admin_client, db, seed)
    # A real account made by the super-administrator: the creation holds the flag.
    made = admin_client.post(
        "/api/v1/admin/users",
        json={
            "username": "plainuser",
            "display_name": "Plain User",
            "role": "coach",
            "password": "Long-Enough-Pass-2026",
        },
    )
    assert made.status_code == 201, made.text
    plain_id = made.json()["id"]
    club = seed.club.id
    about_root = {
        _plant(db, club, "user", root.id, {"display_name": ["Old Root", "Root"]}),
        _plant(db, club, "user", root.id, None, action="login"),
        _plant(db, None, "user", root.id, {"email": ["a@example.com", "b@example.com"]}),
        _plant(db, club, "user_club", f"{root.id}:{club}", {"role": ["coach", "admin"]}),
    }
    only_flag = _plant(db, club, "user", plain_id, {FLAG: [False, True]})
    mixed = _plant(db, club, "user", plain_id, {FLAG: [True, False], "display_name": ["A", "B"]})
    # A row about no account at all (a locked sign-in) stays visible to everyone.
    locked = _plant(db, club, "user", None, None, action="login_locked")
    other_club = Club(name="Elsewhere", slug="elsewhere")
    db.add(other_club)
    db.commit()
    foreign = _plant(db, other_club.id, "user", plain_id, {"display_name": ["X", "Y"]})
    hidden = about_root | {only_flag}

    for name, (viewer_id, c) in viewers.items():
        # The log itself is closed to them; what they see of it is the condition's.
        for path in CLOSED:
            assert c.get(path).status_code == 403, (name, path)
        viewer = _actor(db, seed, viewer_id)
        entries = list(
            db.scalars(select(AuditLog).where(AuditLog.club_id == club, visible_to(db, viewer)))
        )
        ids = {e.id for e in entries}
        assert not ids & hidden, name
        assert foreign not in ids, name
        assert {mixed, locked} <= ids, name
        assert not any(e.entity_id == root.id for e in entries), name
        assert not any((e.entity_id or "").startswith(f"{root.id}:") for e in entries)

        # The home block.
        block = recent_changes(db, ClubContext(club, viewer))
        rows = block["rows"]
        assert rows, name
        assert not {r.id for r in rows} & hidden, name
        assert not any(FLAG in (r.changes or {}) for r in rows), name
        shown = next((r for r in rows if r.id == mixed), None)
        assert shown is None or shown.changes == {"display_name": ["A", "B"]}

    # The super-administrator sees every entry and the flag, as before.
    entries = _api_all(admin_client)
    ids = {e["id"] for e in entries}
    assert hidden | {mixed, locked} <= ids
    assert foreign not in ids
    by_id = {e["id"]: e for e in entries}
    assert by_id[only_flag]["changes"] == {FLAG: [False, True]}
    assert by_id[mixed]["changes"][FLAG] == [True, False]
    created = next(e for e in entries if e["entity_id"] == plain_id and e["action"] == "create")
    assert FLAG in created["changes"]
    html = admin_client.get("/admin/audit", params={"entity_type": "user"}).text
    assert "Old Root" in html
    block = recent_changes(db, ClubContext(club, _actor(db, seed, root.id)))
    assert only_flag in {r.id for r in block["rows"]}


def test_hidden_rows_do_not_break_the_count_or_the_paging(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    viewers = _viewers(app, admin_client, db, seed)
    club = seed.club.id
    deputy_id, deputy = viewers["deputy"]
    # Newer than everything else: 60 hidden rows would fill the first page.
    hidden = {
        _plant(db, club, "user", root.id, {"display_name": [f"R{i}", f"S{i}"]}, ago=-100 - i)
        for i in range(60)
    }
    visible = {
        _plant(db, club, "user", deputy_id, {"display_name": [f"D{i}", f"E{i}"]}, ago=10 + i)
        for i in range(55)
    }
    f = AuditFilter(entity_type="user")
    viewer = _actor(db, seed, deputy_id)
    seen = list(
        db.scalars(
            select(AuditLog.id)
            .where(AuditLog.entity_type == "user", visible_to(db, viewer))
            .order_by(AuditLog.created_at.desc())
            .limit(50)
        )
    )
    assert len(seen) == 50  # the hidden rows leave no hole in a page
    assert not set(seen) & hidden
    # The home block: its eight rows, none of them hidden.
    rows = recent_changes(db, ClubContext(club, viewer))["rows"]
    assert len(rows) == 8 and not {r.id for r in rows} & hidden
    for path in CLOSED:
        assert deputy.get(path).status_code == 403, path
    # The super-administrator's page counts them all.
    _, full = AuditQueryService(db, _actor(db, seed, root.id)).query(f, 1)
    assert full >= len(hidden) + len(visible)


# ---- the condition on PostgreSQL, and odd details on SQLite --------------------------------


def test_the_condition_compiles_for_postgresql(db: Session, seed: Seed) -> None:
    """CI has no PostgreSQL server: the whole condition is compiled for its dialect and
    the ``jsonb`` form of "only the flag changed" checked, with the SQLite JSON functions
    nowhere in it."""
    viewer = _actor(db, seed, seed.coach.id)
    assert not viewer.is_superadmin
    sql = str(
        select(AuditLog.id)
        .where(visible_to(db, viewer))
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    doc = "CAST(audit_log.changes AS JSONB)"
    assert f"jsonb_typeof({doc}) = 'object'" in sql
    assert f"({doc} ? 'is_superadmin')" in sql
    assert f"({doc} - 'is_superadmin') = CAST('{{}}' AS JSONB)" in sql
    assert "ELSE false END" in sql  # never NULL, so NOT (...) keeps the other rows
    assert "json_type" not in sql and "json_remove" not in sql
    # The super-administrator's account and place in the club are still left out.
    root = seed.admin.id
    assert f"coalesce(audit_log.entity_id, '') IN ('{root}')" in sql
    assert (
        f"audit_log.entity_type = 'user_club' AND (coalesce(audit_log.entity_id, '') LIKE '{root}:'"
        in sql
    )


def test_details_that_are_not_an_object_stay_visible(db: Session, seed: Seed) -> None:
    """Details that are a list, a scalar or an empty object are not "only the flag"."""
    viewer = _actor(db, seed, seed.coach.id)
    club = seed.club.id
    other = seed.coach.id
    kept = {
        _plant(db, club, "user", other, [FLAG]),  # type: ignore[arg-type]
        _plant(db, club, "user", other, FLAG),  # type: ignore[arg-type]
        _plant(db, club, "user", other, {}),
        _plant(db, club, "user", other, {"display_name": ["A", "B"]}),
        _plant(db, club, "athlete", other, {FLAG: [False, True]}),  # not a ``user`` row
    }
    dropped = _plant(db, club, "user", other, {FLAG: [False, True]})
    seen = set(db.scalars(select(AuditLog.id).where(visible_to(db, viewer))))
    assert kept <= seen and dropped not in seen
