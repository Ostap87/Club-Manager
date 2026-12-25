"""Medical certificates: validation, uploads, direct or proposed saves, overviews."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import read_once
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import document
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.extensions import AthleteFlag
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import NAMES_ONLY, scoped
from app.modules.athletes.service import MemberClubService
from app.modules.medical import domain
from app.modules.medical.domain import Status
from app.modules.medical.models import MedicalCertificate

MEDICAL = "medical"
ENTITY = "medical_certificate"
TABS = ("expiring", "expired", "missing", "all")
FIELDS = ("issued_on", "valid_until", "issuer", "note")


def parse_date(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def visible_athletes(ctx: ClubContext) -> Select[Any]:
    return scoped(
        select(Athlete.id).where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None)),
        ctx,
    )


class CertificateRepository(TenantRepository[MedicalCertificate]):
    model = MedicalCertificate

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[MedicalCertificate]]:
        stmt = super().query(include_deleted=include_deleted)
        return stmt.where(MedicalCertificate.athlete_id.in_(visible_athletes(self.ctx)))


@dataclass
class Row:
    athlete: Athlete
    cert: MedicalCertificate | None
    status: Status


@dataclass
class SaveResult:
    cert: MedicalCertificate | None = None
    change: ChangeRequest | None = None
    created: bool = False


def snapshot(c: MedicalCertificate | None) -> dict[str, Any]:
    if c is None:
        return {}
    return {
        "athlete_id": c.athlete_id,
        "issued_on": c.issued_on.isoformat(),
        "valid_until": c.valid_until.isoformat(),
        "issuer": c.issuer,
        "note": c.note,
        "file_key": c.file_key,
    }


def _text(raw: Any, limit: int) -> str | None:
    return " ".join(str(raw or "").split())[:limit] or None


class MedicalService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        storage: Storage | None = None,
        max_upload_mb: int = 15,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage
        self.max_upload_mb = max_upload_mb
        self.repo = CertificateRepository(session, ctx)

    # ---- lookups ------------------------------------------------------------------------

    def athlete(self, athlete_id: str) -> Athlete:
        a = self.session.scalar(
            scoped(
                select(Athlete).where(
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.id == athlete_id,
                ),
                self.ctx,
            )
        )
        if a is None:
            raise NotFound(f"Athlete {athlete_id}")
        return a  # type: ignore[no-any-return]

    def choosable_athletes(self) -> list[Athlete]:
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
        return list(self.session.scalars(scoped(stmt, self.ctx).order_by(Athlete.sort_name)))

    def get(self, cert_id: str, *, include_deleted: bool = False) -> MedicalCertificate:
        return self.repo.get(cert_id, include_deleted=include_deleted)

    def history(self, athlete_id: str) -> list[MedicalCertificate]:
        stmt = self.repo.query().where(MedicalCertificate.athlete_id == athlete_id)
        return list(
            self.repo.list(
                stmt.order_by(
                    MedicalCertificate.valid_until.desc(), MedicalCertificate.issued_on.desc()
                )
            )
        )

    def clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def rows(
        self,
        today: date,
        *,
        tab: str = "all",
        member_club_id: str = "",
        narrow: Select[tuple[str]] | None = None,
        names_only: bool = False,
    ) -> list[Row]:
        """Every visible athlete who has not left, with the certificate that counts."""
        stmt = scoped(
            select(Athlete).where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status != AthleteStatus.LEFT.value,
            ),
            self.ctx,
        )
        if member_club_id:
            stmt = stmt.where(Athlete.member_club_id == member_club_id)
        if narrow is not None:
            stmt = stmt.where(Athlete.id.in_(narrow))
        if names_only:
            stmt = stmt.options(*NAMES_ONLY)
        athletes = list(self.session.scalars(stmt))
        if not athletes:
            return []
        certs = self.repo.list(
            self.repo.query().where(MedicalCertificate.athlete_id.in_([a.id for a in athletes]))
        )
        current = domain.current_by_athlete(certs)
        rows = [
            Row(a, current.get(a.id), domain.status(current.get(a.id), today)) for a in athletes
        ]
        if tab != "all":
            rows = [r for r in rows if r.status == tab]
        far = date.max
        return sorted(
            rows, key=lambda r: (r.cert.valid_until if r.cert else far, r.athlete.sort_name)
        )

    def everybody(self, today: date) -> list[Row]:
        """``rows`` of everybody, with the names alone of the athletes: read once a request
        (the home page needs them twice). Do not change the rows."""
        key = ("medical.rows", self.ctx.club_id, self.ctx.actor, self.ctx.include_deleted, today)
        return list(read_once(self.session, key, lambda: self.rows(today, names_only=True)))

    # ---- saving -------------------------------------------------------------------------

    def clean(
        self, raw: Mapping[str, Any], existing: MedicalCertificate | None, today: date
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}
        athlete_id = existing.athlete_id if existing else str(raw.get("athlete_id") or "")
        try:
            self.athlete(athlete_id)
        except NotFound:
            errors["athlete_id"] = "medical.error.athlete"

        def pick(field: str) -> Any:
            if field in raw or existing is None:
                return raw.get(field)
            return getattr(existing, field)

        issued = parse_date(pick("issued_on"))
        valid = parse_date(pick("valid_until"))
        if issued is None:
            errors["issued_on"] = "medical.error.date"
        elif issued > today:
            errors["issued_on"] = "medical.error.future"
        if valid is None:
            errors["valid_until"] = "medical.error.date"
        elif issued is not None and valid < issued:
            errors["valid_until"] = "medical.error.period"
        issuer, note = pick("issuer"), pick("note")
        if issuer and len(str(issuer).strip()) > 200:
            errors["issuer"] = "medical.error.too_long"
        if note and len(str(note).strip()) > 500:
            errors["note"] = "medical.error.too_long"
        if errors:
            raise ValidationFailed(errors)
        assert issued is not None and valid is not None
        return {
            "athlete_id": athlete_id,
            "issued_on": issued.isoformat(),
            "valid_until": valid.isoformat(),
            "issuer": _text(issuer, 200),
            "note": _text(note, 500),
        }

    def store_file(self, data: bytes) -> str:
        """Validate (images re-encoded, PDFs kept) and store a scan; returns its key."""
        if self.storage is None:
            raise RuntimeError("storage is required for uploads")
        content, ext = document(data, max_mb=self.max_upload_mb, field="file")
        key = new_key(self.ctx.club_id, "medical", ext)
        put_for_row(self.session, self.storage, key, content)
        return key

    def decision(self, existing: MedicalCertificate | None) -> Decision:
        action = "update" if existing else "create"
        return self.perms.decision(f"{MEDICAL}.{action}")

    def save(
        self,
        raw: Mapping[str, Any],
        existing: MedicalCertificate | None = None,
        *,
        file: bytes | None = None,
        today: date | None = None,
    ) -> SaveResult:
        today = today or self.ctx.today()
        action = "update" if existing else "create"
        decision = self.decision(existing)
        if decision == Decision.DENY:
            raise PermissionDenied(f"{MEDICAL}.{action}")
        data = self.clean(raw, existing, today)
        if file:
            data["file_key"] = self.store_file(file)
        elif existing is not None:
            data["file_key"] = existing.file_key
        if decision == Decision.PROPOSE:
            before = snapshot(existing)
            payload = {k: v for k, v in data.items() if before.get(k) != v} if existing else data
            if not payload:
                return SaveResult(cert=existing)
            cr = ChangeRequestService(self.session, self.ctx).propose(
                ENTITY,
                action,
                payload,
                before=before,
                entity_id=existing.id if existing else None,
                summary=data["valid_until"],
            )
            return SaveResult(cert=existing, change=cr)
        return SaveResult(cert=self.apply(data, existing), created=existing is None)

    def apply(
        self, data: Mapping[str, Any], existing: MedicalCertificate | None
    ) -> MedicalCertificate:
        values = {
            "issued_on": date.fromisoformat(data["issued_on"]),
            "valid_until": date.fromisoformat(data["valid_until"]),
            "issuer": data.get("issuer"),
            "note": data.get("note"),
            "file_key": data.get("file_key"),
        }
        if existing is None:
            c = MedicalCertificate(athlete_id=data["athlete_id"], **values)
            self.repo.add(c)
        else:
            old_key = existing.file_key
            c = self.repo.update(existing, values)
            if old_key and old_key != c.file_key and self.storage is not None:
                delete_after_commit(self.session, self.storage, [old_key])
        self.session.flush()
        return c

    def delete(self, c: MedicalCertificate) -> None:
        # Soft delete keeps the scan so that a restore brings it back.
        self.repo.soft_delete(c)

    def restore(self, c: MedicalCertificate) -> None:
        self.repo.restore(c)


# ---- the coach's page "Today" ----------------------------------------------------------


def today_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    """``athlete.flags`` of the page "Today": who has no certificate valid on ``day``. It
    does not say more than that (no dates, no issuer); shown only to those who may read
    certificates (``FlagProvider.resource``)."""
    certs: list[MedicalCertificate] = []
    for i in range(0, len(athlete_ids), 500):
        certs += session.scalars(
            select(MedicalCertificate).where(
                MedicalCertificate.club_id == ctx.club_id,
                MedicalCertificate.deleted_at.is_(None),
                MedicalCertificate.athlete_id.in_(athlete_ids[i : i + 500]),
            )
        )
    current = domain.current_by_athlete(certs)
    flag = AthleteFlag(t.gettext("medical.flag.invalid"), "red", icon="heart")
    return {
        a: [flag]
        for a in athlete_ids
        if domain.status(current.get(a), day) in (Status.EXPIRED, Status.MISSING)
    }
