"""Photos of new certificates from the personal cabinet: sending and taking back by the
family, confirming and declining by the staff who may enter certificates.

Nothing here counts as a certificate before the staff has confirmed it: the photo is a row
of its own (``CertificateUpload``), and only confirming writes a ``MedicalCertificate``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import begin_write, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import document
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.medical.events import CertificateUploadDecided
from app.modules.medical.models import (
    ACCEPTED,
    DECLINED,
    PENDING,
    WITHDRAWN,
    CertificateUpload,
    MedicalCertificate,
)
from app.modules.medical.service import MEDICAL, MedicalService, visible_athletes

NOTE_MAX = 300
DAILY_LIMIT = 10  # photos one account may send in a day
SHOWN_DAYS = 30  # how long the cabinet shows why a photo was declined


class UploadRepository(TenantRepository[CertificateUpload]):
    model = CertificateUpload


def latest(session: Session, club_id: str, athlete_id: str) -> CertificateUpload | None:
    """What the cabinet shows by the certificate: the photo that waits, or the last one
    when it was declined lately."""
    row = session.scalar(
        select(CertificateUpload)
        .where(
            CertificateUpload.club_id == club_id,
            CertificateUpload.athlete_id == athlete_id,
            CertificateUpload.deleted_at.is_(None),
            CertificateUpload.status != WITHDRAWN,
        )
        .order_by(CertificateUpload.created_at.desc(), CertificateUpload.id.desc())
        .limit(1)
    )
    if row is None or row.status == PENDING:
        return row
    if row.status != DECLINED or row.decided_at is None:
        return None
    decided = row.decided_at.replace(tzinfo=None)
    return row if decided > utcnow().replace(tzinfo=None) - timedelta(days=SHOWN_DAYS) else None


class CabinetUploads:
    """The family's side. The caller has checked the ownership of the athlete."""

    def __init__(self, session: Session, ctx: ClubContext, storage: Storage) -> None:
        self.session = session
        self.ctx = ctx
        self.storage = storage
        self.repo = UploadRepository(session, ctx)

    def _pending(self, athlete_id: str) -> CertificateUpload | None:
        return self.session.scalars(
            self.repo.query().where(
                CertificateUpload.athlete_id == athlete_id, CertificateUpload.status == PENDING
            )
        ).first()

    def _drop(self, row: CertificateUpload) -> None:
        delete_after_commit(self.session, self.storage, [row.file_key] if row.file_key else [])
        self.repo.update(row, {"status": WITHDRAWN, "file_key": None})
        self.session.flush()

    def send(self, athlete: Athlete, data: bytes, max_mb: int) -> CertificateUpload:
        """Keep a photo or a PDF until the staff looks at it. What it is, is read from its
        content; a picture is written anew, so nothing hidden in it (the place, the
        phone) is kept. A photo that still waits is replaced."""
        # Before the lock: reading a large picture takes a second.
        content, ext = document(data, max_mb=max_mb, field="file")
        begin_write(self.session)
        sent = self.session.scalar(
            select(func.count(CertificateUpload.id)).where(
                CertificateUpload.club_id == self.ctx.club_id,
                CertificateUpload.created_by == self.ctx.actor.user_id,
                CertificateUpload.created_at >= utcnow() - timedelta(days=1),
            )
        )
        if int(sent or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"file": "medical.upload.error.limit"})
        old = self._pending(athlete.id)
        if old is not None:
            self._drop(old)
        key = new_key(self.ctx.club_id, "medical", ext)
        put_for_row(self.session, self.storage, key, content)
        row = self.repo.add(
            CertificateUpload(
                athlete_id=athlete.id,
                file_key=key,
                status=PENDING,
                author_name=(self.ctx.actor.display_name or "")[:200],
            )
        )
        self.session.flush()
        return row

    def withdraw(self, athlete: Athlete) -> None:
        """Take the waiting photo back; nothing to do when it was decided already."""
        begin_write(self.session)
        row = self._pending(athlete.id)
        if row is not None:
            self._drop(row)


@dataclass(frozen=True)
class Waiting:
    upload: CertificateUpload
    athlete: Athlete


class StaffUploads:
    """The staff's side: only for those who may enter certificates themselves, about the
    athletes they see."""

    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService, storage: Storage | None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage

    def allowed(self) -> bool:
        return self.perms.decision(f"{MEDICAL}.create") == Decision.ALLOW

    def require(self) -> None:
        if not self.allowed():
            raise PermissionDenied(f"{MEDICAL}.create")

    def _query(self) -> Any:
        return (
            select(CertificateUpload, Athlete)
            .join(Athlete, Athlete.id == CertificateUpload.athlete_id)
            .where(
                CertificateUpload.club_id == self.ctx.club_id,
                CertificateUpload.deleted_at.is_(None),
                CertificateUpload.status == PENDING,
                CertificateUpload.athlete_id.in_(visible_athletes(self.ctx)),
            )
        )

    def waiting(self) -> list[Waiting]:
        """The photos to look at, the oldest first; none without the right."""
        if not self.allowed():
            return []
        rows = self.session.execute(
            self._query().order_by(CertificateUpload.created_at, CertificateUpload.id)
        )
        return [Waiting(u, a) for u, a in rows]

    def get(self, upload_id: str) -> Waiting:
        """A photo that still waits; one that was decided or taken back is gone."""
        self.require()
        row = self.session.execute(self._query().where(CertificateUpload.id == upload_id)).first()
        if row is None:
            raise NotFound(f"CertificateUpload {upload_id}")
        return Waiting(row[0], row[1])

    def _decided(self, row: CertificateUpload, **values: Any) -> None:
        for name, value in {**values, "decided_at": utcnow(), "file_key": None}.items():
            setattr(row, name, value)
        self.session.flush()
        bus.publish(
            self.session,
            CertificateUploadDecided(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, upload_id=row.id
            ),
        )

    def accept(self, upload_id: str, raw: Mapping[str, Any]) -> MedicalCertificate:
        """Enter the certificate with the dates the staff read on the photo; the file
        becomes its scan."""
        begin_write(self.session)
        row = self.get(upload_id).upload
        svc = MedicalService(self.session, self.ctx, self.perms, self.storage)
        data = svc.clean({**raw, "athlete_id": row.athlete_id}, None, self.ctx.today())
        cert = svc.apply({**data, "file_key": row.file_key}, None)
        self._decided(row, status=ACCEPTED, certificate_id=cert.id)
        return cert

    def decline(self, upload_id: str, note: Any) -> CertificateUpload:
        """Say why the photo does not do; its file is removed."""
        begin_write(self.session)
        row = self.get(upload_id).upload
        text = " ".join(str(note or "").split())
        if not text or len(text) > NOTE_MAX:
            key = "medical.error.too_long" if text else "medical.upload.error.note"
            raise ValidationFailed({"decision_note": key})
        if self.storage is not None and row.file_key:
            delete_after_commit(self.session, self.storage, [row.file_key])
        self._decided(row, status=DECLINED, decision_note=text)
        return row
