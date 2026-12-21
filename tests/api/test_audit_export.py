"""CSV export of the change log (settings specification 4.5 «Export», 2.8, acceptance
68, 14 and 16): the head administrator's alone; six columns of labels for the page's
filters, no values and no device addresses; more than ``MAX_ROWS`` rows download nothing;
the export is itself an entry; no button at 0 rows. Safe to open in a spreadsheet."""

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
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.audit import export
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, UserClub
from tests.api.test_admin_rights import _club_b, _signed_in, _staff
from tests.api.test_audit_superadmin import FLAG, _api_all, _plant, _viewers
from tests.conftest import ADMIN_PASSWORD, Seed, web_login

EXPORT = "/admin/audit/export"
HEADER = ["Час", "Хто", "Дія", "Розділ", "Запис", "Що змінено"]
HEAD_ONLY = "data-head-only"


def _csv(r: Any) -> list[list[str]]:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    raw = r.content
    assert raw.startswith(b"\xef\xbb\xbf")  # the BOM: Excel reads the file as UTF-8
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == HEADER
    assert all(len(row) == 6 for row in rows)
    return rows[1:]


def _ids(rows: list[list[str]]) -> list[str]:
    """Which record each line is about: its title, else its identifier (``Спортсмен ·
    New1`` -> ``New1``)."""
    return [row[4].rpartition(" · ")[2] for row in rows]


def _exports(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "export", AuditLog.entity_type == "audit_log")
            .order_by(AuditLog.created_at)
        )
    )


def test_six_columns_for_the_pages_filters(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    club = seed.club.id
    for i in range(3):
        _plant(db, club, "athlete", f"ath-{i}", {"last_name": [f"Old{i}", f"New{i}"]}, ago=i)
    _plant(db, club, "athlete", "ath-x", None, action="delete", ago=5)
    _plant(db, club, "user", "u-1", {"display_name": [None, "Mx"]}, action="create", ago=6)

    for params in ({}, {"entity_type": "athlete"}, {"action": "update"}, {"entity_id": "ath-1"}):
        page = _api_all(admin_client, **params)
        r = admin_client.get(EXPORT, params=params)
        rows = _csv(r)
        assert [(row[1], _ids([row])[0]) for row in rows] == [
            (e["who"], e["title"] or e["entity_id"] or "") for e in page
        ], params
    assert "change-log-" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.csv"')

    ((when, actor, action, section, record, changed),) = _csv(
        admin_client.get(EXPORT, params={"entity_id": "ath-1"})
    )
    # The record by its name (the last one the log knows for a deleted or unknown one).
    assert (actor, action, record) == ("Planted", "Зміна", "Спортсмен · New1")
    assert section and section != "Користувачі й доступ"  # the athletes' function
    assert changed and "Old1" not in changed and "New1" not in changed  # the label only
    # The club's wall clock, as the page prints it.
    assert len(when) == len("19.12.2026 10:00") and when[2] == "." and when[10] == " "
    ((_, _, _, section, _, changed),) = _csv(admin_client.get(EXPORT, params={"entity_id": "u-1"}))
    assert section == "Користувачі й доступ"  # core's own table
    assert "Mx" not in changed


def test_dates_filter_the_club_days(admin_client: TestClient, db: Session, seed: Seed) -> None:
    club = seed.club.id
    _plant(db, club, "athlete", "recent", {"last_name": ["A", "Recent"]})
    _plant(db, club, "athlete", "old", {"last_name": ["C", "Old"]}, ago=10 * 86400)
    day = (utcnow().replace(tzinfo=UTC) - timedelta(days=2)).date().isoformat()
    ids = set(_ids(_csv(admin_client.get(EXPORT, params={"date_from": day}))))
    assert "Recent" in ids and "Old" not in ids
    ids = set(_ids(_csv(admin_client.get(EXPORT, params={"date_to": day}))))
    assert "Old" in ids and "Recent" not in ids


def test_no_values_and_no_device_addresses(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    # An old row that still holds the value of a private field, and the device's address.
    db.execute(
        insert(AuditLog.__table__).values(
            id=new_id(),
            club_id=seed.club.id,
            actor_name="Planted",
            action="update",
            entity_type="athlete",
            entity_id="ath-p",
            changes={"notes": ["Secret before", "Secret after"], "last_name": ["Aa", "Bb"]},
            ip="203.0.113.77",
            created_at=utcnow(),
        )
    )
    db.commit()
    raw = admin_client.get(EXPORT, params={"entity_id": "ath-p"})
    ((*_, changed),) = _csv(raw)
    text = raw.content.decode("utf-8-sig")
    # No value of a field; the record is named by its last name, as on the page.
    for value in ("Secret", "Aa", "приховано", "203.0.113.77", "→"):
        assert value not in text, value
    assert len(changed.split(", ")) == 2  # both fields named, by their labels


def test_the_export_is_an_entry_with_its_rows_and_filters(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    for i in range(2):
        _plant(db, seed.club.id, "athlete", f"e-{i}", {"last_name": ["A", "B"]}, ago=i)
    rows = _csv(admin_client.get(EXPORT, params={"entity_type": "athlete", "action": "update"}))
    (entry,) = _exports(db)
    assert entry.summary is not None
    assert entry.summary.startswith(f"Рядків: {len(rows)}")
    assert "Вид дії: Зміна" in entry.summary and "Розділ: Спортсмен" in entry.summary
    assert entry.actor_id == seed.admin.id
    # The page shows it as «Експорт · Журнал змін».
    html = admin_client.get("/admin/audit", params={"action": "export"}).text
    assert "Експорт" in html and "Журнал змін" in html


def test_too_many_rows_download_nothing_and_say_so(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "MAX_ROWS", 3)
    for i in range(4):
        _plant(db, seed.club.id, "athlete", f"many-{i}", {"last_name": ["A", "B"]}, ago=i)
    r = admin_client.get(EXPORT, params={"entity_type": "athlete"}, follow_redirects=False)
    assert r.status_code == 303
    assert not r.headers.get("content-type", "").startswith("text/csv")
    assert r.headers["location"] == "/admin/audit?entity_type=athlete"
    page = admin_client.get(r.headers["location"]).text
    assert "Забагато записів для одного файлу: 4." in page
    assert _exports(db) == []  # nothing was exported
    # Within the limit, the file is there.
    assert len(_csv(admin_client.get(EXPORT, params={"entity_id": "many-0"}))) == 1


def test_the_button_carries_the_filters_and_is_absent_at_zero_rows(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _plant(db, seed.club.id, "athlete", "b-1", {"last_name": ["A", "B"]})
    html = admin_client.get("/admin/audit", params={"action": "update", "date_from": ""}).text
    assert f'href="{EXPORT}?action=update"' in html
    assert "Експортувати список (CSV)" in html
    html = admin_client.get("/admin/audit", params={"entity_id": "nothing-here"}).text
    assert EXPORT not in html
    assert "Експортувати список (CSV)" not in html


def test_only_the_head_administrator_exports(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    _plant(db, seed.club.id, "athlete", "r-1", {"last_name": ["A", "B"]})
    # A coach (acceptance 14).
    assert coach_client.get(EXPORT).status_code == 403
    # Nobody signed in.
    r = client.get(EXPORT, follow_redirects=False)
    assert r.status_code in (303, 401, 403)
    assert not r.headers.get("content-type", "").startswith("text/csv")
    # A second administrator and a coach with the administrator's powers, both with the
    # right to read the change log (acceptance 16): 403 with the head-only page.
    for name, (_id, c) in _viewers(app, admin_client, db, seed).items():
        refused = c.get(EXPORT)
        assert refused.status_code == 403, name
        assert HEAD_ONLY in refused.text, name
        page = c.get("/admin/audit")
        if page.status_code == 200:  # who reads the page itself is not this export's
            assert EXPORT not in page.text, name
    # Another club's administrator.
    _other, admin_b = _club_b(db)
    db.commit()
    with TestClient(app) as c:
        web_login(c, admin_b.username, ADMIN_PASSWORD)
        assert c.get(EXPORT).status_code == 403
    # The former API address is gone.
    assert admin_client.get("/api/v1/admin/audit/export").status_code in (404, 405)
    assert _exports(db) == []


def test_the_head_administrator_sees_every_entry_of_the_club_only(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    assert root.is_superadmin
    club = seed.club.id
    _plant(db, club, "user", root.id, {"display_name": ["Old Root", "Root"], FLAG: [False, True]})
    other = Club(name="Elsewhere", slug="elsewhere")
    db.add(other)
    db.commit()
    _plant(db, other.id, "athlete", "foreign-row", {"last_name": ["X", "Y"]})
    rows = _csv(admin_client.get(EXPORT))
    assert any(row[4] == f"Користувач · {root.display_name or root.username}" for row in rows)
    assert not {"Y", "foreign-row"} & set(_ids(rows))
    assert "Old Root" not in "\n".join(";".join(r) for r in rows)


def test_a_powered_coach_without_the_audit_right_is_refused_too(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    coach_id = _staff(admin_client, db, "nogrant", "head_coach")
    membership = db.get(UserClub, (coach_id, seed.club.id))
    assert membership is not None
    membership.admin_rights = True
    db.commit()
    assert _signed_in(app, "nogrant").get(EXPORT).status_code == 403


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


def test_labels_starting_a_cell_with_a_formula_are_neutralised(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _plant(db, seed.club.id, "=custom_thing", "x-1", {"=cmd": ["a", "b"]})
    (row,) = _csv(admin_client.get(EXPORT, params={"entity_id": "x-1"}))
    assert row[4].startswith("'=custom_thing")
    assert row[5] == "'=cmd"


def test_the_export_reads_through_the_pages_guarded_query() -> None:
    """The reader of the export holds no query of its own: it reads
    ``AuditQueryService.statement``, which adds ``visible_to`` (the guard of #167 scans
    everything outside ``app/core/audit/``; this checks the export too)."""
    import inspect

    from app.core.admin.audit import AuditQueryService
    from tests.unit.test_audit_superadmin_guard import _calls_guard, unguarded_reads

    source = inspect.getsource(export)
    assert unguarded_reads(source) == []
    assert "svc.statement(" in inspect.getsource(export.export_entries)
    assert "svc.statement(" in inspect.getsource(export.count)
    tree = ast.parse(textwrap.dedent(inspect.getsource(AuditQueryService.statement)))
    assert _calls_guard(tree)
