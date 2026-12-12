"""Exchange-package handler for medical clearance: validity of the current certificate
(and its scan when selected). An import adds the certificate through
:class:`MedicalService` unless the athlete already has one valid until the same date."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import select

from app.core.errors import ValidationFailed
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.modules.athletes.models import Athlete
from app.modules.exchange.extensions import (
    Applied,
    DiffRow,
    ExchangeContext,
    Exported,
    FieldHandler,
    FileCategory,
)
from app.modules.medical.domain import current_by_athlete
from app.modules.medical.models import MedicalCertificate
from app.modules.medical.service import MEDICAL, MedicalService

SCAN = FileCategory("medical_scan", "exchange.files.medical_scan", MEDICAL)


def _current(xc: ExchangeContext, athlete: Athlete | None) -> MedicalCertificate | None:
    if athlete is None:
        return None
    certs = xc.session.scalars(
        select(MedicalCertificate).where(
            MedicalCertificate.club_id == xc.ctx.club_id,
            MedicalCertificate.athlete_id == athlete.id,
            MedicalCertificate.deleted_at.is_(None),
        )
    )
    return current_by_athlete(certs).get(athlete.id)


def _fmt(value: Any) -> str:
    if not value:
        return ""
    return date.fromisoformat(str(value)).strftime("%d.%m.%Y")


def export(
    xc: ExchangeContext, athlete: Athlete, _columns: set[str], categories: set[str]
) -> Exported | None:
    cert = _current(xc, athlete)
    if cert is None:
        return None
    out = Exported(
        {
            "issued_on": cert.issued_on.isoformat(),
            "valid_until": cert.valid_until.isoformat(),
            "issuer": cert.issuer,
        }
    )
    if SCAN.key in categories and cert.file_key:
        blob = xc.storage.get(cert.file_key)
        if blob is not None:
            out.files[SCAN.key] = blob
    return out


def preview(xc: ExchangeContext, athlete: Athlete | None, data: Mapping[str, Any]) -> list[DiffRow]:
    cert = _current(xc, athlete)
    current = cert.valid_until.isoformat() if cert else None
    label = xc.t.gettext("medical.report.valid_until")
    return [DiffRow("valid_until", label, _fmt(current), _fmt(data.get("valid_until")))]


def apply(
    xc: ExchangeContext,
    athlete: Athlete | None,
    data: Mapping[str, Any],
    files: Mapping[str, bytes],
    _columns: set[str],
) -> Applied:
    if athlete is None or not data.get("valid_until"):
        return Applied("skipped")
    cert = _current(xc, athlete)
    if cert is not None and cert.valid_until.isoformat() == data["valid_until"]:
        return Applied("skipped", athlete.id)
    svc = MedicalService(xc.session, xc.ctx, xc.perms, xc.storage, xc.max_upload_mb)
    raw = {
        "athlete_id": athlete.id,
        "issued_on": data.get("issued_on"),
        "valid_until": data["valid_until"],
        "issuer": data.get("issuer"),
        "note": xc.t.gettext("exchange.imported_note"),
    }
    try:
        result = svc.save(raw, file=files.get(SCAN.key))
    except (ValidationFailed, PermissionDenied):
        return Applied("error", athlete.id, "exchange.error.field")
    return Applied("proposed" if result.change is not None else "applied", athlete.id)


def writable(xc: ExchangeContext, create: bool) -> bool:
    return xc.perms.decision(f"{MEDICAL}.create") != Decision.DENY


HANDLER = FieldHandler(
    key="medical.certificate",
    module="medical",
    label_key="perm.medical",
    resource=MEDICAL,
    columns=frozenset({"medical_status", "medical_valid_until"}),
    export=export,
    preview=preview,
    apply=apply,
    writable=writable,
    file_categories=(SCAN,),
    sensitive=True,
    order=60,
)
