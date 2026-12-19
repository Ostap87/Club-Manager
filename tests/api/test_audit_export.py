"""CSV export of the change log (owner's decision 19.12.2026): the rows the page shows for
the same filters, under the same rules (private fields masked, nothing about the
super-administrator for anybody else, no other club), to the same right (``admin.audit``
"read"); safe to open in a spreadsheet."""

from __future__ import annotations

import ast
import csv
import io
import textwrap
from datetime import UTC, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.core.audit import export
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, UserClub
from tests.api.test_admin_rights import RIGHTS, _club_b, _signed_in, _staff
from tests.api.test_audit_superadmin import FLAG, _api_all, _plant, _viewers
from tests.conftest import ADMIN_PASSWORD, Seed, web_login

EXPORT = "/api/v1/admin/audit/export"
HEADER = ["Час", "Хто", "Дія", "Об'єкт", "ID об'єкта", "Зміни"]
HIDDEN = "приховано"


def _csv(r: Any) -> list[list[str]]:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    raw = r.content
    assert raw.startswith(b"\xef\xbb\xbf")  # the BOM: Excel reads the file as UTF-8
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == HEADER
    return rows[1:]


def test_the_file_holds_the_rows_of_the_page_for_the_same_filters(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    club = seed.club.id
    for i in range(3):
        _plant(db, club, "athlete", f"ath-{i}", {"last_name": [f"Old{i}", f"New{i}"]}, ago=i)
    _plant(db, club, "athlete", "ath-x", None, action="delete", ago=5)
    _plant(db, club, "discipline", "d-1", {"name": [None, "Judo"]}, action="create", ago=6)

    for params in ({}, {"entity_type": "athlete"}, {"action": "update"}, {"entity_id": "ath-1"}):
        page = _api_all(admin_client, **params)
        r = admin_client.get(EXPORT, params=params)
        rows = _csv(r)
        assert [(row[1], row[4]) for row in rows] == [
            (e["actor_name"] or "Система", e["entity_id"] or "") for e in page
        ], params
    assert "change-log-" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.csv"')

    rows = _csv(admin_client.get(EXPORT, params={"entity_id": "ath-1"}))
    (row,) = rows
    when, actor, action, entity, entity_id, details = row
    assert (actor, action, entity_id) == ("Planted", "Зміна", "ath-1")
    assert entity == "Спортсмен" or entity == "athlete"
    assert details.endswith("Old1 → New1")
    # The club's wall clock, as the page prints it.
    assert len(when) == len("19.12.2026 10:00") and when[2] == "." and when[10] == " "

    # The export is itself in the change log, as every other export.
    db.expire_all()
    entries = _api_all(admin_client, action="export", entity_type="audit_log")
    assert entries and entries[0]["actor_name"]


def test_dates_filter_the_club_days(admin_client: TestClient, db: Session, seed: Seed) -> None:
    club = seed.club.id
    _plant(db, club, "athlete", "recent", {"last_name": ["A", "B"]})
    _plant(db, club, "athlete", "old", {"last_name": ["C", "D"]}, ago=10 * 86400)
    day = (utcnow().replace(tzinfo=UTC) - timedelta(days=2)).date().isoformat()
    ids = {row[4] for row in _csv(admin_client.get(EXPORT, params={"date_from": day}))}
    assert "recent" in ids and "old" not in ids
    ids = {row[4] for row in _csv(admin_client.get(EXPORT, params={"date_to": day}))}
    assert "old" in ids and "recent" not in ids


def test_private_fields_are_masked(admin_client: TestClient, db: Session, seed: Seed) -> None:
    # An old row that still holds the value of a private field.
    _plant(
        db,
        seed.club.id,
        "athlete",
        "ath-p",
        {"notes": ["Secret before", "Secret after"], "last_name": ["Aa", "Bb"]},
    )
    rows = _csv(admin_client.get(EXPORT, params={"entity_id": "ath-p"}))
    text = "\n".join(";".join(r) for r in rows)
    assert "Secret" not in text
    assert f"{HIDDEN} → {HIDDEN}" in text
    assert "Aa → Bb" in text


def test_the_superadministrator_is_hidden_from_everybody_else(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    assert root.is_superadmin
    club = seed.club.id
    viewers = _viewers(app, admin_client, db, seed)
    deputy_id = viewers["deputy"][0]
    about_root = _plant(db, club, "user", root.id, {"display_name": ["Old Root", "Root"]})
    _plant(db, club, "user_club", f"{root.id}:{club}", {"role": ["coach", "admin"]})
    _plant(db, club, "user", deputy_id, {FLAG: [False, True]})  # only the flag
    _plant(db, club, "user", deputy_id, {FLAG: [True, False], "display_name": ["Mx", "My"]})
    assert about_root

    for name, (_id, c) in viewers.items():
        rows = _csv(c.get(EXPORT))
        text = "\n".join(";".join(r) for r in rows)
        assert not any(r[4] == root.id or r[4].startswith(f"{root.id}:") for r in rows), name
        assert "Old Root" not in text, name
        assert FLAG not in text, name
        assert "Mx → My" in text, name
        # Asked for by name, still nothing.
        assert _csv(c.get(EXPORT, params={"entity_id": root.id})) == [], name

    rows = _csv(admin_client.get(EXPORT))
    text = "\n".join(";".join(r) for r in rows)
    assert "Old Root → Root" in text
    assert any(r[4] == root.id for r in rows) and any(r[4].startswith(f"{root.id}:") for r in rows)
    assert FLAG in text  # no label for the flag: the column name, as the page shows it


def test_another_club_is_never_in_the_file(admin_client: TestClient, db: Session) -> None:
    other = Club(name="Elsewhere", slug="elsewhere")
    db.add(other)
    db.commit()
    _plant(db, other.id, "athlete", "foreign-row", {"last_name": ["X", "Y"]})
    ids = {row[4] for row in _csv(admin_client.get(EXPORT))}
    assert "foreign-row" not in ids


def test_another_clubs_administrator_gets_only_their_club(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    _plant(db, seed.club.id, "athlete", "club-a-row", {"last_name": ["X", "Y"]})
    other, admin_b = _club_b(db)
    db.commit()
    _plant(db, other.id, "athlete", "club-b-row", {"last_name": ["X", "Y"]})
    with TestClient(app) as c:
        web_login(c, admin_b.username, ADMIN_PASSWORD)
        ids = {row[4] for row in _csv(c.get(EXPORT))}
    assert "club-b-row" in ids and "club-a-row" not in ids


def test_refused_without_the_right(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    # A coach.
    assert coach_client.get(EXPORT).status_code == 403
    # Nobody signed in.
    assert client.get(EXPORT).status_code in (401, 403)
    # A coach with the administrator's powers, but without the audit right.
    coach_id = _staff(admin_client, db, "nogrant", "head_coach")
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None
    membership.admin_rights = True
    db.commit()
    body = {"user_id": coach_id, "right": "admin.audit", "level": "none"}
    assert admin_client.put(RIGHTS, json=body).status_code == 200
    c = _signed_in(app, "nogrant")
    assert c.get(EXPORT).status_code == 403
    assert c.get("/admin/audit").status_code == 403  # the same right as the page
    # With the right the file is there.
    body["level"] = "read"
    assert admin_client.put(RIGHTS, json=body).status_code == 200
    _csv(c.get(EXPORT))


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_formula_injection_is_neutralised(
    admin_client: TestClient, db: Session, seed: Seed, start: str
) -> None:
    payload = f'{start}HYPERLINK("http://evil.invalid","x")'
    db.execute(
        insert(AuditLog.__table__).values(
            id=new_id(),
            club_id=seed.club.id,
            actor_name=payload,
            action="update",
            entity_type="athlete",
            entity_id="ath-inj",
            changes={"last_name": [None, "Q"]},
            created_at=utcnow(),
        )
    )
    db.commit()
    (row,) = _csv(admin_client.get(EXPORT, params={"entity_id": "ath-inj"}))
    assert row[1] == "'" + payload


def test_details_starting_a_cell_with_a_formula_are_neutralised(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _plant(db, seed.club.id, "custom_thing", "=1+1", {"=cmd": ["a", "b"]})
    (row,) = _csv(admin_client.get(EXPORT, params={"entity_id": "=1+1"}))
    assert row[4] == "'=1+1"
    assert row[5].startswith("'=cmd")


def test_the_file_stops_at_the_maximum_with_a_notice(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "MAX_ROWS", 3)
    for i in range(5):
        _plant(db, seed.club.id, "athlete", f"many-{i}", {"last_name": ["A", "B"]}, ago=i)
    r = admin_client.get(EXPORT, params={"entity_type": "athlete"})
    rows = _csv(r)
    assert r.headers[export.CUT_HEADER] == "3"
    assert [row[4] for row in rows[:3]] == ["many-0", "many-1", "many-2"]  # the newest
    assert len(rows) == 4 and "3" in rows[3][0] and len(rows[3]) == 1
    full = admin_client.get(EXPORT, params={"entity_id": "many-0"})
    assert export.CUT_HEADER not in full.headers


def test_the_page_links_to_the_export_with_its_filters(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/audit", params={"action": "update", "date_from": ""}).text
    assert f'href="{EXPORT}?action=update"' in html


def test_the_export_reads_through_the_pages_guarded_query() -> None:
    """The reader of the export holds no query of its own: it reads
    ``AuditQueryService.statement``, which adds ``visible_to`` (the guard of #167 scans
    everything outside ``app/core/audit/``; this checks the export too)."""
    import inspect

    from app.core.admin.service import AuditQueryService
    from tests.unit.test_audit_superadmin_guard import _calls_guard, unguarded_reads

    source = inspect.getsource(export)
    assert unguarded_reads(source) == []
    assert "svc.statement(" in inspect.getsource(export.export_entries)
    tree = ast.parse(textwrap.dedent(inspect.getsource(AuditQueryService.statement)))
    assert _calls_guard(tree)
