"""An assistant sees the groups by default, but nobody's rights widen by an update: a club
that has assistants keeps the old level until its administrator decides."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.models import RoleGrant
from tests.api.conftest_b import athlete, club
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_groups import _group, _slot
from tests.api.test_roles import _insert
from tests.conftest import Seed, make_settings

ATTENTION = "/api/v1/attention"
OFFER = "Помічники тренера не бачать груп"
MENU = '<a href="/attention"'


def _keep(db: Session, seed: Seed) -> RoleGrant:
    """What migration core_0017 leaves in a club that has assistants."""
    row = RoleGrant(club_id=seed.club.id, role="assistant", resource="training.group", level="none")
    db.add(row)
    db.commit()
    return row


def test_a_new_assistant_finds_todays_trainings(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    helper_id = _staff(admin_client, db, "helper", "assistant")
    home = club(admin_client, "Північ", [helper_id])
    group = _group(admin_client, home, "Діти")
    _slot(admin_client, group["id"])
    helper = _signed_in(app, "helper")
    assert "Діти" in helper.get("/today").text
    assert helper.get("/schedule").status_code == 200
    # To see is not to change.
    r = helper.patch(f"/api/v1/groups/{group['id']}", json={"name": "Інша"})
    assert r.status_code == 403


def test_the_right_opens_the_groups_of_ones_own_clubs_to_read_only(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """The people of a group follow the right to the athletes, which an assistant has; the
    groups of another club, the changes and the queue's order stay closed."""
    helper_id = _staff(admin_client, db, "helper", "assistant")
    home, away = club(admin_client, "Північ", [helper_id]), club(admin_client, "Південь")
    own, foreign = (_group(admin_client, c, n)["id"] for c, n in ((home, "Діти"), (away, "Чужа")))
    kid = athlete(admin_client, "Умовний", home)
    helper = _signed_in(app, "helper")
    assert [g["id"] for g in helper.get("/api/v1/groups").json()] == [own]
    assert helper.get(f"/api/v1/groups/{own}/members").status_code == 200
    for path in ("", "/members", "/waitlist"):
        assert helper.get(f"/api/v1/groups/{foreign}{path}").status_code == 404, path
    assert helper.get(f"/schedule/groups/{foreign}").status_code == 404
    assert "data-read-only" in helper.get(f"/schedule/groups/{own}").text
    body = {"athlete_ids": [kid]}
    assert helper.post(f"/api/v1/groups/{own}/members", json=body).status_code == 403
    slot = {"weekday": 1, "starts_at": "10:00", "ends_at": "11:00"}
    assert helper.post(f"/api/v1/groups/{own}/slots", json=slot).status_code == 403


def test_an_old_assistant_keeps_the_rights_and_the_administrator_is_asked(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    row = _keep(db, seed)
    assert OFFER not in admin_client.get(ATTENTION).text  # no assistant, no question
    helper_id = _staff(admin_client, db, "helper", "assistant")
    club(admin_client, "Північ", [helper_id])
    helper = _signed_in(app, "helper")
    assert helper.get("/api/v1/groups").status_code == 403
    page = helper.get("/today").text
    assert "Розклад груп вам недоступний" in page
    assert OFFER in admin_client.get(ATTENTION).text
    # The assistant is not asked. The page is in the menu for those who have not come for a
    # while; without the attendance there is nothing on it, and no empty section.
    assert OFFER not in helper.get(ATTENTION).text
    assert 'href="/attention"' in helper.get("/?home=1").text
    off = RoleGrant(club_id=seed.club.id, role="assistant", resource="attendance", level="none")
    db.add(off)
    db.commit()
    assert 'href="/attention"' not in helper.get("/?home=1").text
    db.delete(off)
    db.commit()
    assert 'href="/attention"' in admin_client.get("/").text
    # A decision of an administrator, whichever, ends the question.
    row = db.scalars(select(RoleGrant).where(RoleGrant.id == row.id)).one()
    row.updated_by = seed.admin.id
    db.commit()
    assert OFFER not in admin_client.get(ATTENTION).text


def test_the_migration_keeps_the_level_of_clubs_with_assistants(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0015")
    with sqlite3.connect(path) as c:
        for club_id, role in (("C_OLD", "assistant"), ("C_SET", "assistant"), ("C_NONE", "coach")):
            who = {"role": "coach", "club_role": role}
            _insert(c, "club", id=club_id, slug=club_id.lower())
            _insert(c, "user", id=f"U_{club_id}", username=club_id.lower(), is_superadmin=0)
            _insert(c, "user_club", user_id=f"U_{club_id}", club_id=club_id, **who)
        _insert(
            c,
            "role_grant",
            id="G1",
            club_id="C_SET",
            role="assistant",
            resource="training.group",
            level="read",
            updated_by="U_C_SET",
        )

    def levels() -> dict[str, str]:
        with sqlite3.connect(path) as c:
            return dict(c.execute("SELECT club_id, level FROM role_grant").fetchall())

    command.upgrade(cfg, "heads")
    assert levels() == {"C_OLD": "none", "C_SET": "read"}
    command.downgrade(cfg, "core@core_0015")
    assert levels() == {"C_SET": "read"}
    command.upgrade(cfg, "heads")
    assert levels() == {"C_OLD": "none", "C_SET": "read"}
