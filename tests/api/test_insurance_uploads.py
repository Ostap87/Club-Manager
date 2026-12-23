"""A photo of a new insurance policy from the personal cabinet: the family sends it, whoever
may enter policies confirms or declines it. Until then it is no policy."""

from __future__ import annotations

import io
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.models import AuditLog, Role, UiSetting
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage, key_area
from app.core.tenancy import NotFound
from app.modules.athletes.models import member_club_coach
from app.modules.cloud.areas import BY_KEY
from app.modules.insurance.models import InsurancePolicy, PolicyUpload
from app.modules.insurance.uploads import CabinetUploads, StaffUploads
from app.modules.notifications.models import Delivery
from app.modules.portal import uploads
from app.modules.portal.uploads import DAILY_LIMIT
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_medical import PDF, _png
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, clock_was_ahead, club_day

TODAY = club_day()
DATES = {
    "provider": "Demo",
    "valid_from": (TODAY - timedelta(days=2)).isoformat(),
    "valid_until": (TODAY + timedelta(days=300)).isoformat(),
}
SECRET = "camera of a private person"


def _photo() -> bytes:
    """A JPEG with metadata, like one from a phone."""
    exif = Image.Exif()
    exif[0x010E] = SECRET
    out = io.BytesIO()
    Image.new("RGB", (60, 80), (30, 90, 200)).save(out, "JPEG", exif=exif)
    return out.getvalue()


class Family:
    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed) -> None:
        self.club = club(admin, "Клуб А", [seed.coach.id])
        self.child = _athlete(admin, "Перша", _born(9), self.club)
        self.parent = _join(app, _invite(admin, self.child, "parent")["url"], "mama", "Олена")

    @property
    def api(self) -> str:
        return f"/api/v1/my/athletes/{self.child}/insurance"

    def send(self, data: bytes | None = None, expect: int = 201, name: str = "a.jpg") -> Any:
        files = {"file": (name, _photo() if data is None else data, "image/jpeg")}
        r = self.parent.post(f"{self.api}/upload", files=files)
        assert r.status_code == expect, r.text
        return r.json()


@pytest.fixture
def family(app: FastAPI, admin_client: TestClient, seed: Seed) -> Family:
    return Family(app, admin_client, seed)


def _key(db: Session, upload_id: str) -> str | None:
    db.expire_all()
    row = db.get(PolicyUpload, upload_id)
    assert row is not None
    return row.file_key


def test_a_photo_becomes_a_policy_only_when_confirmed(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    sent = family.send()
    key = _key(db, sent["id"])
    assert key is not None
    stored = current_storage().get(key)
    assert stored is not None and SECRET.encode() not in stored
    mine = family.parent.get(family.api).json()
    assert (mine["status"], mine["upload"]["status"]) == ("none", "pending")
    assert "Надіслано, очікує перевірки" in family.parent.get("/my/documents").text
    first = family.parent.get("/my").text
    assert "Фото поліса чекає на перевірку клубом" in first and "Немає страхування" not in first
    assert db.scalar(select(InsurancePolicy.id)) is None

    # The staff finds it on both pages, opens the picture and confirms it.
    assert f"/insurance/uploads/{sent['id']}" in admin_client.get("/insurance").text
    assert f"/insurance/uploads/{sent['id']}" in admin_client.get("/attention").text
    assert "Дані з поліса" in admin_client.get(f"/insurance/uploads/{sent['id']}").text
    r = admin_client.get(f"/insurance/uploads/{sent['id']}/file")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    accept = f"/api/v1/insurance/uploads/{sent['id']}/accept"
    bad = {**DATES, "valid_until": (TODAY - timedelta(days=9)).isoformat()}
    assert admin_client.post(accept, json=bad).status_code == 422
    over = {
        "provider": "Demo",
        "valid_from": (TODAY - timedelta(days=99)).isoformat(),
        "valid_until": (TODAY - timedelta(days=1)).isoformat(),
    }
    r = admin_client.post(accept, json=over)
    assert r.status_code == 422 and "insurance.upload.error.expired" in r.text
    r = admin_client.post(accept, json=DATES)
    assert r.status_code == 201, r.text
    # Only now the file is a scan of a policy; before, no copy went to the cloud.
    assert key_area(key) not in BY_KEY and current_storage().get(key) is None
    db.expire_all()
    assert key_area(str(db.scalars(select(InsurancePolicy.scan_key)).one())) == "insurance"
    assert r.json()["has_scan"] and r.json()["status"] == "valid"
    assert (
        admin_client.get(f"/athletes/{family.child}/insurance/{r.json()['id']}/scan").content
        == stored
    )
    assert admin_client.post(accept, json=DATES).status_code == 404  # decided once
    mine = family.parent.get(family.api).json()
    assert (mine["status"], mine["upload"]) == ("valid", None)

    told = db.scalars(select(Delivery).where(Delivery.kind == "my.change_decided")).all()
    assert [d.link for d in told] == [f"/my/insurance?a={family.child}"]
    assert "підтверджено" in told[0].title


def test_declined_with_a_reason(family: Family, admin_client: TestClient, db: Session) -> None:
    sent = family.send(PDF, name="scan.pdf")
    key = _key(db, sent["id"])
    path = f"/insurance/uploads/{sent['id']}/decline"
    token = {"csrf_token": admin_client.headers["X-CSRF-Token"]}
    assert admin_client.post(path, data=token).status_code == 422  # say why
    r = admin_client.post(path, data={**token, "decision_note": "Не видно дати"})
    assert r.status_code == 200 and r.url.path == "/insurance"
    assert _key(db, sent["id"]) is None and current_storage().get(str(key)) is None
    page = family.parent.get("/my/insurance").text
    assert "Не видно дати" in page and f'href="/my/documents?a={family.child}"' in page
    assert "Фото поліса не підійшло" in family.parent.get("/my").text
    told = db.scalars(select(Delivery).where(Delivery.kind == "my.change_decided")).one()
    assert "Не видно дати" not in told.title + told.body
    logged = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "insurance_policy_upload")
    ).all()
    assert logged and all("Не видно" not in str(e.changes) for e in logged)
    # And another one may be sent.
    family.send()


def test_a_new_photo_replaces_the_waiting_one_and_can_be_taken_back(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    first, second = family.send(), family.send(_png(), name="b.png")
    listed = admin_client.get("/api/v1/insurance/uploads").json()
    assert [u["id"] for u in listed] == [second["id"]]
    assert _key(db, first["id"]) is None
    key = str(_key(db, second["id"]))
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    r = family.parent.post(f"/my/insurance/withdraw?a={family.child}", data=token)
    assert r.status_code == 200 and "Надіслати фото нового поліса" in r.text
    assert current_storage().get(key) is None
    assert admin_client.get("/api/v1/insurance/uploads").json() == []


def test_what_is_no_document_is_refused(family: Family, app: FastAPI, db: Session) -> None:
    assert "bad_type" in str(family.send(b"MZ\x90\x00 not a picture", expect=422))
    assert "bad_type" in str(family.send(b"<svg xmlns='x'></svg>", expect=422, name="a.jpg"))
    assert "empty" in str(family.send(b"", expect=422))
    big = b"\xff\xd8\xff\xe0" + b"0" * (app.state.settings.max_upload_mb * 1024 * 1024)
    assert "too_large" in str(family.send(big, expect=422))
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    r = family.parent.post(
        f"/my/insurance?a={family.child}",
        data=token,
        files={"file": ("a.jpg", b"text", "image/jpeg")},
    )
    assert r.status_code == 422 and 'id="file-error"' in r.text
    assert db.scalar(select(PolicyUpload.id)) is None


def test_a_day_has_a_limit(family: Family, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(DAILY_LIMIT):
        family.send()
    assert "limit" in str(family.send(expect=422))
    clock_was_ahead(monkeypatch, uploads)
    family.send()


def test_another_family_is_refused(app: FastAPI, family: Family, admin_client: TestClient) -> None:
    sent = family.send()
    other = _athlete(admin_client, "Чужа", _born(10), family.club)
    stranger = _join(app, _invite(admin_client, other, "parent")["url"], "tato")
    assert stranger.get(family.api).status_code == 404
    files = {"file": ("a.jpg", _photo(), "image/jpeg")}
    assert stranger.post(f"{family.api}/upload", files=files).status_code == 404
    assert stranger.delete(f"{family.api}/upload").status_code == 404
    for who in (stranger, family.parent):  # the staff's pages are closed to a cabinet
        r = who.get(f"/insurance/uploads/{sent['id']}/file", follow_redirects=False)
        assert r.status_code in (303, 403, 404)
        assert who.get("/api/v1/insurance/uploads").status_code in (403, 404)


def test_staff_without_the_right_or_the_club(
    family: Family, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    sent = family.send()
    page, uploads = f"/insurance/uploads/{sent['id']}", "/api/v1/insurance/uploads"
    for level in ("read", "propose"):  # reads policies, does not enter them alone
        assert set_level(admin_client, seed, "athlete.insurance", level) == 204
        assert coach_client.get(uploads).status_code == 403
        assert coach_client.get(page).status_code == 403
        assert coach_client.get(f"{page}/file").status_code == 403
        assert coach_client.post(f"{uploads}/{sent['id']}/accept", json=DATES).status_code == 403
        assert page not in coach_client.get("/insurance").text
    assert set_level(admin_client, seed, "athlete.insurance", "write") == 204
    assert [u["id"] for u in coach_client.get(uploads).json()] == [sent["id"]]
    db.execute(delete(member_club_coach))  # a coach of another club
    db.commit()
    assert coach_client.get(uploads).json() == []
    assert coach_client.get(f"{page}/file").status_code == 404
    assert coach_client.post(f"{uploads}/{sent['id']}/accept", json=DATES).status_code == 404
    decline = f"{uploads}/{sent['id']}/decline"
    assert coach_client.post(decline, json={"note": "Чужа"}).status_code == 404


def test_two_photos_at_the_same_moment(
    family: Family, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = family.send()
    # The second request did not see the first one yet (PostgreSQL): the index decides.
    monkeypatch.setattr(CabinetUploads, "_pending", lambda _self, _athlete: None)
    assert "insurance.upload.error.again" in str(family.send(expect=422))
    key = str(_key(db, first["id"]))
    folder = Path(current_storage().inner.root) / Path(key).parent  # type: ignore[attr-defined]
    assert [p.name for p in folder.iterdir()] == [Path(key).name]  # no file without a row


def test_a_decision_holds_the_row(seed: Seed, db: Session) -> None:
    ctx = ClubContext(seed.club.id, Actor(seed.admin.id, None, seed.club.id, Role.ADMIN))
    seen: list[str] = []

    class Spy:
        def execute(self, stmt: Any) -> Any:
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return db.execute(stmt)

        def scalars(self, stmt: Any) -> Any:
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))
            return db.scalars(stmt)

    spy: Any = Spy()
    with pytest.raises(NotFound):
        StaffUploads(spy, ctx, PermissionService(db, ctx.actor), None).get("x", hold=True)
    CabinetUploads(spy, ctx, current_storage())._pending("x")
    assert "FOR UPDATE OF insurance_policy_upload" in seen[0] and "FOR UPDATE" in seen[1]


def test_switched_off(family: Family, admin_client: TestClient) -> None:
    disable_module(admin_client, "insurance")
    assert family.parent.get("/my/insurance").status_code == 404
    family.send(expect=404)


def test_the_photo_goes_with_the_athlete(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    key = str(_key(db, family.send()["id"]))
    assert admin_client.delete(f"/api/v1/athletes/{family.child}").status_code == 204
    r = admin_client.delete(f"/api/v1/admin/trash/athlete/{family.child}")
    assert r.status_code == 204, r.text
    assert current_storage().get(key) is None
    assert db.scalar(select(PolicyUpload.id)) is None


def test_the_end_date_of_the_family_is_only_a_hint(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    said, real = TODAY + timedelta(days=200), TODAY + timedelta(days=100)

    def send(day: str) -> Any:
        return family.parent.post(
            f"{family.api}/upload",
            data={"valid_until": day},
            files={"file": ("a.jpg", _photo(), "image/jpeg")},
        )

    for bad, why in ((TODAY - timedelta(days=1), "error.over"), ("soon", "error.date")):
        r = send(str(bad))
        assert r.status_code == 422 and why in r.text
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"], "valid_until": "2020-01-01"}
    files = {"file": ("a.jpg", _photo(), "image/jpeg")}
    r = family.parent.post(f"/my/insurance?a={family.child}", data=token, files=files)
    assert r.status_code == 422 and 'value="2020-01-01"' in r.text  # nothing to type again
    assert db.scalar(select(PolicyUpload.id)) is None

    sent = send(said.isoformat()).json()
    assert sent["valid_until"] == said.isoformat()
    # The staff finds it filled in and corrects it by the photo.
    page = admin_client.get(f"/insurance/uploads/{sent['id']}").text
    assert f'value="{said.isoformat()}"' in page
    body = {**DATES, "valid_until": real.isoformat()}
    r = admin_client.post(f"/api/v1/insurance/uploads/{sent['id']}/accept", json=body)
    assert r.status_code == 201, r.text
    assert family.parent.get(family.api).json()["valid_until"] == real.isoformat()


def test_a_policy_for_one_tournament(family: Family, admin_client: TestClient) -> None:
    body = {"name": "Кубок", "starts_on": (TODAY + timedelta(days=20)).isoformat()}
    t = admin_client.post("/api/v1/tournaments", json=body).json()["id"]
    sent = family.send()
    page = admin_client.get(f"/insurance/uploads/{sent['id']}")
    assert f'value="{t}"' in page.text
    form = {**DATES, "tournament_id": t, "csrf_token": admin_client.headers["X-CSRF-Token"]}
    r = admin_client.post(f"/insurance/uploads/{sent['id']}/accept", data=form)
    assert r.status_code == 200 and r.url.path == "/insurance", r.text
    # It is not the general one, and the family sees that it is there.
    assert family.parent.get(family.api).json()["status"] == "none"
    assert "Є поліс на змагання" in family.parent.get("/my/insurance").text


def test_too_late_to_take_it_back(family: Family, admin_client: TestClient) -> None:
    sent = family.send()
    r = admin_client.post(f"/api/v1/insurance/uploads/{sent['id']}/accept", json=DATES)
    assert r.status_code == 201, r.text
    token = {"csrf_token": family.parent.headers["X-CSRF-Token"]}
    html = family.parent.post(f"/my/insurance/withdraw?a={family.child}", data=token).text
    assert "Фото відкликано" not in html and "Відкликати вже нічого" in html


def test_a_coach_with_the_section_hidden(
    family: Family, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    sent = family.send()
    page, uploads = f"/insurance/uploads/{sent['id']}", "/api/v1/insurance/uploads"
    assert set_level(admin_client, seed, "athlete.insurance", "write") == 204
    assert coach_client.get(page).status_code == 200
    assert page in coach_client.get("/attention").text
    spec = registry.get("insurance")
    assert spec is not None
    for n in spec.nav:
        db.add(
            UiSetting(club_id=seed.club.id, element=n.ui_key, user_id=seed.coach.id, visible=False)
        )
    db.commit()
    for path in (page, f"{page}/file", uploads):
        assert coach_client.get(path).status_code == 404, path
    token = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    assert coach_client.post(f"{page}/accept", data={**token, **DATES}).status_code == 404
    assert coach_client.post(f"{uploads}/{sent['id']}/accept", json=DATES).status_code == 404
    decline = f"{uploads}/{sent['id']}/decline"
    assert coach_client.post(decline, json={"note": "Ні"}).status_code == 404
    assert page not in coach_client.get("/attention").text
