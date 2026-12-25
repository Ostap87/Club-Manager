"""Exchange-package handler for insurance: the latest policy (provider, number, validity)
and its scan when selected. An import adds the policy through :class:`InsuranceService`
unless the athlete already has one valid until the same date; a scan is attached only
with direct write access (the propose flow carries no files)."""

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
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import INSURANCE, InsuranceService

SCAN = FileCategory("insurance_scan", "exchange.files.insurance_scan", INSURANCE)


def _latest(xc: ExchangeContext, athlete: Athlete | None) -> InsurancePolicy | None:
    """The last general policy: one bought for a tournament would be a general one in the
    club that receives the athlete, which does not have that tournament."""
    if athlete is None:
        return None
    return xc.session.scalars(
        select(InsurancePolicy)
        .where(
            InsurancePolicy.club_id == xc.ctx.club_id,
            InsurancePolicy.athlete_id == athlete.id,
            InsurancePolicy.deleted_at.is_(None),
            InsurancePolicy.is_general(),
        )
        .order_by(InsurancePolicy.valid_until.desc(), InsurancePolicy.created_at.desc())
    ).first()


def _fmt(value: Any) -> str:
    if not value:
        return ""
    return date.fromisoformat(str(value)).strftime("%d.%m.%Y")


def export(
    xc: ExchangeContext, athlete: Athlete, _columns: set[str], categories: set[str]
) -> Exported | None:
    p = _latest(xc, athlete)
    if p is None:
        return None
    out = Exported(
        {
            "provider": p.provider,
            "policy_number": p.policy_number,
            "valid_from": p.valid_from.isoformat() if p.valid_from else None,
            "valid_until": p.valid_until.isoformat(),
        }
    )
    if SCAN.key in categories and p.scan_key:
        blob = xc.storage.get(p.scan_key)
        if blob is not None:
            out.files[SCAN.key] = blob
    return out


def preview(xc: ExchangeContext, athlete: Athlete | None, data: Mapping[str, Any]) -> list[DiffRow]:
    p = _latest(xc, athlete)
    label = xc.t.gettext("insurance.report.until")
    current = p.valid_until.isoformat() if p else None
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
    p = _latest(xc, athlete)
    if p is not None and p.valid_until.isoformat() == data["valid_until"]:
        return Applied("skipped", athlete.id)
    svc = InsuranceService(xc.session, xc.ctx, xc.perms)
    raw = {
        "provider": data.get("provider"),
        "policy_number": data.get("policy_number"),
        "valid_from": data.get("valid_from"),
        "valid_until": data["valid_until"],
        "notes": xc.t.gettext("exchange.imported_note"),
    }
    try:
        saved = svc.create(athlete, raw)
        if saved.record is not None and SCAN.key in files and svc.can_upload():
            svc.attach_scan(saved.record, files[SCAN.key], xc.storage, max_mb=xc.max_upload_mb)
    except (ValidationFailed, PermissionDenied):
        return Applied("error", athlete.id, "exchange.error.field")
    return Applied("proposed" if saved.proposed else "applied", athlete.id)


def writable(xc: ExchangeContext, create: bool) -> bool:
    return xc.perms.decision(f"{INSURANCE}.create") != Decision.DENY


HANDLER = FieldHandler(
    key="insurance.policy",
    module="insurance",
    label_key="perm.athlete.insurance",
    resource=INSURANCE,
    columns=frozenset({"insurance_status", "insurance_until", "insurance_policy"}),
    export=export,
    preview=preview,
    apply=apply,
    writable=writable,
    file_categories=(SCAN,),
    sensitive=True,
    order=70,
)
