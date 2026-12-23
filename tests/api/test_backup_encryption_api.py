"""Encryption of the backups: its page and API, who may open them, and what they never say."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import backup
from app.core.backup import keys, mirror
from app.core.config import Settings
from app.core.models import AuditLog
from tests.api.test_backup_api import club_admin_client  # noqa: F401 - a fixture
from tests.conftest import page_csrf

API = "/api/v1/admin/backups/encryption"
PAGE = "/admin/backups/encryption"


def post(client: TestClient, action: str, **data: str) -> object:
    data["csrf_token"] = page_csrf(client, PAGE)
    return client.post(f"{PAGE}/{action}", data=data, follow_redirects=False)


def turn_on(client: TestClient) -> str:
    text: str = client.post(f"{API}/start").json()["recovery_key"]
    r = client.post(f"{API}/confirm", json={"answer": text[-4:]})
    assert r.status_code == 200 and r.json()["state"] == "on", r.text
    return text


def test_off_until_the_key_is_typed_back(admin_client: TestClient, settings: Settings) -> None:
    body = admin_client.get(API).json()
    assert body["state"] == "off" and body["key_number"] is None
    started = admin_client.post(f"{API}/start")
    assert started.headers["cache-control"] == "no-store"
    text = started.json()["recovery_key"]
    assert admin_client.get(API).json()["state"] == "pending"
    assert admin_client.post("/api/v1/admin/backups").json()["encrypted"] is False
    r = admin_client.post(f"{API}/confirm", json={"answer": "????"})
    assert r.status_code == 422 and "answer" in r.json()["detail"]["errors"]
    assert text not in r.text
    r = admin_client.post(f"{API}/confirm", json={"answer": text})
    assert r.json()["state"] == "on" and r.json()["plain_backups"] == 1

    made = admin_client.post("/api/v1/admin/backups").json()
    assert made["encrypted"] and made["key_number"] == r.json()["key_number"]
    got = admin_client.get(f"/api/v1/admin/backups/{made['name']}/download")
    assert got.status_code == 200 and got.content.startswith(b"SCMB1")
    assert got.headers["content-type"] == "application/octet-stream"
    listed = admin_client.get("/api/v1/admin/backups").json()
    assert [b["encrypted"] for b in listed["backups"]] == [True, False]
    assert listed["status"]["level"] == "ok"


def test_the_page_step_by_step(admin_client: TestClient, settings: Settings) -> None:
    assert 'data-backup-encryption="off"' in admin_client.get("/admin/backups").text
    assert 'data-encryption="off"' in admin_client.get(PAGE).text
    shown = post(admin_client, "start")
    pending = keys.load(settings).pending
    assert pending is not None
    text = keys.recovery_text(pending)
    assert shown.status_code == 200 and f'data-recovery-key="{text}"' in shown.text  # type: ignore[attr-defined]
    assert shown.headers["cache-control"] == "no-store"  # type: ignore[attr-defined]
    page = admin_client.get(PAGE)
    assert "data-encryption-confirm" in page.text and text not in page.text
    wrong = post(admin_client, "confirm", answer="zzz")
    assert wrong.status_code == 422 and 'aria-invalid="true"' in wrong.text  # type: ignore[attr-defined]
    assert text not in wrong.text  # type: ignore[attr-defined]
    assert post(admin_client, "confirm", answer=text[-4:].lower()).status_code == 303  # type: ignore[attr-defined]
    page = admin_client.get(PAGE).text
    assert 'data-encryption="on"' in page and text not in page
    assert text in post(admin_client, "key").text  # type: ignore[attr-defined]
    assert post(admin_client, "off").status_code == 303  # type: ignore[attr-defined]
    assert 'data-encryption="off"' in admin_client.get(PAGE).text
    assert not backup.create_backup(settings).encrypted


def test_a_changed_key_and_the_backups_of_the_old_one(admin_client: TestClient) -> None:
    turn_on(admin_client)
    first = admin_client.get(API).json()["key_number"]
    admin_client.post("/api/v1/admin/backups")
    turn_on(admin_client)
    body = admin_client.get(API).json()
    assert body["key_number"] != first
    assert body["older_keys"] == [{"number": first, "backups": 1, "known": True}]
    assert "data-encryption-older" in admin_client.get(PAGE).text


def test_a_server_without_the_key_says_so_and_takes_it_back(
    admin_client: TestClient, settings: Settings, db: Session
) -> None:
    text = turn_on(admin_client)
    (settings.data_dir / keys.KEYS_NAME).unlink()  # the database came from another computer
    assert admin_client.get(API).json()["state"] == "missing"
    assert not backup.create_backup(settings).encrypted
    assert "data-encryption-adopt" in admin_client.get(PAGE).text
    assert 'data-backup-encryption="missing"' in admin_client.get("/admin/backups").text
    items = admin_client.get("/attention").text
    assert f'href="{PAGE}"' in items

    other = keys.recovery_text(keys.BackupKey(bytes(32)))
    for wrong in ("abc", other):
        r = admin_client.post(f"{API}/adopt", json={"recovery_key": wrong})
        assert r.status_code == 422 and wrong not in r.text
    r = admin_client.post(f"{API}/adopt", json={"recovery_key": text})
    assert r.json()["state"] == "on"
    assert backup.create_backup(settings).encrypted
    # Not a way to put any key in while one works.
    assert admin_client.post(f"{API}/adopt", json={"recovery_key": other}).status_code == 422


def test_a_lost_key_is_no_dead_end(admin_client: TestClient, settings: Settings) -> None:
    turn_on(admin_client)
    (settings.data_dir / keys.KEYS_NAME).unlink()
    assert admin_client.delete(API).json()["state"] == "off"
    turn_on(admin_client)
    assert admin_client.get(API).json()["state"] == "on"


def test_the_key_is_nowhere_but_in_its_file(
    admin_client: TestClient,
    settings: Settings,
    db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        text = turn_on(admin_client)
        admin_client.post(f"{API}/key")
        admin_client.post("/api/v1/admin/backups")
        admin_client.delete(API)
    secret = keys.parse_recovery(text).secret
    forms = (text, text.replace("-", ""), secret.hex())
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "backup")).all()
    said = " ".join(f"{e.summary} {e.changes} {e.entity_id}" for e in entries)
    for form in forms:
        assert form not in said and form not in caplog.text
    for event in ("encryption_key_shown", "encryption_on", "encryption_off"):
        assert event in said
    club = mirror.primary_club(db)
    assert club is not None and keys.expected_id(club) is None
    raw = (settings.data_dir / "scm.db").read_bytes()
    assert secret not in raw and text.encode() not in raw
    log_page = admin_client.get("/admin/audit?action=g:copies").text
    assert text not in log_page and "encryption" not in log_page.split("<tbody")[-1]


ROUTES = [
    ("get", API),
    ("post", f"{API}/start"),
    ("post", f"{API}/confirm"),
    ("post", f"{API}/key"),
    ("post", f"{API}/adopt"),
    ("delete", f"{API}/pending"),
    ("delete", API),
    ("get", PAGE),
    *(("post", f"{PAGE}/{a}") for a in ("start", "confirm", "cancel", "key", "adopt", "off")),
]


@pytest.mark.parametrize(("method", "url"), ROUTES)
def test_only_the_superadmin(
    coach_client: TestClient,
    club_admin_client: TestClient,  # noqa: F811
    settings: Settings,
    method: str,
    url: str,
) -> None:
    for client in (coach_client, club_admin_client):
        kwargs: dict[str, object] = {}  # the token is in the header (``web_login``)
        if API in url and url.endswith(("confirm", "adopt")):
            kwargs = {"json": {"answer": "x"} if url.endswith("confirm") else {"recovery_key": "x"}}
        r = client.request(method, url, follow_redirects=False, **kwargs)  # type: ignore[arg-type]
        assert r.status_code == 403, (url, r.status_code)
    assert keys.load(settings).keys == {}
