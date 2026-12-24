"""Every kind of «Видалені» can go for good, by its module's own path (``app.core.purge``),
and core runs the daily removal and serves the pages that open without signing in."""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.jobs import find_job
from app.core.modules.registry import registry
from app.core.storage import current_storage
from app.core.trash import TRASH_EXTENSION_POINT
from app.core.web.public import PUBLIC_ROUTER_EXTENSION_POINT
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import kept_athletes
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.equipment.models import EquipmentIssue
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, Payment
from tests.api.conftest_b import athlete
from tests.api.test_athletes import ADULT
from tests.api.test_i18n_coverage import _seed_demo
from tests.api.test_medical import PDF, _cert
from tests.api.test_member_clubs import _club
from tests.api.test_membership import _membership, _plan
from tests.api.test_portal import _paths
from tests.api.test_trash import add_kinds_missing_from_demo
from tests.conftest import Seed, club_day

TRASH = "/api/v1/admin/trash"


def _kinds() -> list[str]:
    return [kind.key for _module, kind in registry.extensions(TRASH_EXTENSION_POINT)]


def _purge(client: TestClient, kind: str, id_: str) -> int:
    return client.delete(f"{TRASH}/{kind}/{id_}").status_code


def _count(db: Session, model: type, **where: object) -> int:
    db.expire_all()
    stmt = select(func.count()).select_from(model)
    for attr, value in where.items():
        stmt = stmt.where(getattr(model, attr) == value)
    return int(db.scalar(stmt) or 0)


def test_every_kind_has_a_way_to_go_for_good(app: FastAPI) -> None:
    missing = [
        kind.key
        for _module, kind in registry.extensions(TRASH_EXTENSION_POINT)
        if kind.purge is None
    ]
    assert missing == []


def test_one_record_of_every_kind_goes_with_purge_all(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """One record of every kind from the demo data is deleted, then «Очистити все»: every
    record that nothing else still uses is gone, and a record still in use stays."""
    _seed_demo(db, seed)
    add_kinds_missing_from_demo(db, seed)
    deleted: dict[str, str] = {}
    # Whoever still holds a thing of the club stays (tests of the equipment): not that one.
    holders = select(EquipmentIssue.athlete_id)
    athlete(admin_client, "Без грошей", None)  # the demo may give everybody a membership
    for _module, kind in registry.extensions(TRASH_EXTENSION_POINT):
        stmt = select(kind.model).where(
            kind.model.club_id == seed.club.id, kind.model.deleted_at.is_(None)
        )
        if kind.model is Athlete:
            # Nor one with money on the card (``tests/api/test_trash_kept.py``).
            ids = list(db.scalars(select(Athlete.id).where(Athlete.club_id == seed.club.id)))
            kept = set(kept_athletes(db, seed.club.id, ids))
            stmt = stmt.where(Athlete.id.not_in(holders), Athlete.id.not_in(kept))
        row = db.scalar(stmt.limit(1))
        if row is not None:
            row.deleted_at = utcnow()
            deleted[kind.key] = row.id
        if isinstance(row, Membership):
            # A membership is deleted after its payments (``MembershipService.delete``);
            # one with a payment left stays in the trash.
            for payment in row.payments:
                payment.deleted_at = utcnow()
    db.commit()
    assert set(deleted) == set(_kinds())

    until = admin_client.get(TRASH).json()["purge_until"]
    r = admin_client.post(f"{TRASH}/purge-all", params={"until": until})
    assert r.status_code == 200, r.text
    left = {item["kind"] for item in admin_client.get(TRASH).json()["items"]}
    # Only records the live data still points at stay: a member club with its trainings,
    # coaches and athletes' shares, a plan that memberships were sold on.
    assert left <= {"member_club", "membership_plan"}, left
    for key, id_ in deleted.items():
        if key in left:
            continue
        model = next(
            k.model for _m, k in registry.extensions(TRASH_EXTENSION_POINT) if k.key == key
        )
        assert _count(db, model, id=id_) == 0, key


def test_a_member_club_in_use_stays_until_its_trainings_go(
    admin_client: TestClient, db: Session
) -> None:
    club = _club(admin_client, "Зал")
    a = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Присутній", "member_club": club}
    ).json()["id"]
    body = {
        "member_club_id": club,
        "held_on": club_day().isoformat(),
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    session_id = admin_client.post("/api/v1/attendance/sessions", json=body).json()["id"]
    admin_client.post(f"/admin/member-clubs/{club}/delete", follow_redirects=False)

    r = admin_client.delete(f"{TRASH}/member_club/{club}")
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["errors"] == {"_": "trash.error.purge"}
    assert _count(db, MemberClub, id=club) == 1
    assert _count(db, AttendanceSession, id=session_id) == 1

    # The training goes first, with its marks; then the club can go.
    assert admin_client.delete(f"/api/v1/attendance/sessions/{session_id}").status_code == 204
    assert _purge(admin_client, "attendance_session", session_id) == 204
    assert _count(db, AttendanceMark, session_id=session_id) == 0
    assert _purge(admin_client, "member_club", club) == 204
    assert _count(db, MemberClub, id=club) == 0
    # The athlete stays, without a club.
    assert _count(db, Athlete, id=a) == 1


def test_a_membership_goes_with_its_payments_and_its_plan_stays_in_use(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Абонемент", None)
    plan = _plan(admin_client)
    m = _membership(admin_client, a, plan)
    r = admin_client.post(f"/api/v1/membership/{m['id']}/payments", json={"amount": "500"})
    assert r.status_code == 201, r.text
    # Money was received for it: the payment is deleted first, on purpose.
    assert admin_client.delete(f"/api/v1/membership/{m['id']}").status_code == 422
    paid = r.json()["id"]
    assert admin_client.delete(f"/api/v1/membership/payments/{paid}").status_code == 204
    assert admin_client.delete(f"/api/v1/membership/{m['id']}").status_code == 204
    assert admin_client.delete(f"/api/v1/membership/plans/{plan}").status_code == 204

    # A deleted membership was still sold on the plan: the plan stays.
    assert _purge(admin_client, "membership_plan", plan) == 422
    assert _purge(admin_client, "membership", m["id"]) == 204
    assert _count(db, Membership, id=m["id"]) == 0
    assert _count(db, Payment, membership_id=m["id"]) == 0
    assert _purge(admin_client, "membership_plan", plan) == 204


def test_a_certificate_takes_its_scan_after_the_commit(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Довідка", None)
    cert = _cert(
        admin_client, a, club_day() + timedelta(days=90), file=("c.pdf", PDF, "application/pdf")
    )
    db.expire_all()
    key = db.scalar(select(MedicalCertificate.file_key).where(MedicalCertificate.id == cert["id"]))
    assert key and current_storage().exists(key)
    assert admin_client.delete(f"/api/v1/medical/certificates/{cert['id']}").status_code == 204
    assert _purge(admin_client, "medical_certificate", cert["id"]) == 204
    assert _count(db, MedicalCertificate, id=cert["id"]) == 0
    assert not current_storage().exists(key)


def test_a_coach_cannot_remove_for_good(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Тренер", None)
    cert = _cert(admin_client, a, club_day() + timedelta(days=90))
    assert admin_client.delete(f"/api/v1/medical/certificates/{cert['id']}").status_code == 204
    assert _purge(coach_client, "medical_certificate", cert["id"]) == 403
    assert _count(db, MedicalCertificate, id=cert["id"]) == 1


def test_the_daily_removal_is_scheduled(app: FastAPI) -> None:
    job = find_job(registry, "core.trash_retention")
    assert job is not None and job.cron == {"hour": 4, "minute": 10}


def test_pages_without_signing_in_are_mounted_without_the_module_guard(
    app: FastAPI, seed: Seed
) -> None:
    assert dict(registry.extensions(PUBLIC_ROUTER_EXTENSION_POINT)), "no public page"
    served = {path for _method, path in _paths(app, {"GET", "POST"})}
    assert "/trial/{token}" in served and "/api/v1/trials/public/{token}" in served
    with TestClient(app) as anonymous:
        # An unknown link is the module's own 404, not a redirect to signing in.
        r = anonymous.get("/trial/" + "x" * 43, follow_redirects=False)
        assert r.status_code == 404, (r.status_code, r.headers.get("location"))
        # A page of the same module behind the guard still asks to sign in.
        r = anonymous.get("/trials", follow_redirects=False)
        assert r.status_code in (302, 303, 401), r.status_code
