"""Certificate status rules (pure functions, no database)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.medical.models import MedicalCertificate

EXPIRING_DAYS = 30


class Status(StrEnum):
    VALID = "valid"
    EXPIRING = "expiring"  # still valid, ends within EXPIRING_DAYS (today included)
    EXPIRED = "expired"
    MISSING = "missing"


STATUSES = tuple(s.value for s in Status)

STATUS_BADGE = {
    Status.VALID: "badge-success",
    Status.EXPIRING: "badge-warning",
    Status.EXPIRED: "badge-danger",
    Status.MISSING: "badge-muted",
}


def status_of(valid_until: date | None, today: date) -> Status:
    if valid_until is None:
        return Status.MISSING
    if valid_until < today:
        return Status.EXPIRED
    if (valid_until - today).days <= EXPIRING_DAYS:
        return Status.EXPIRING
    return Status.VALID


def status(cert: MedicalCertificate | None, today: date) -> Status:
    return status_of(cert.valid_until if cert else None, today)


def current_by_athlete(certs: Iterable[MedicalCertificate]) -> dict[str, MedicalCertificate]:
    """The certificate that counts for each athlete: the one valid the longest
    (ties broken by the later issue date). Deleted certificates are ignored."""
    out: dict[str, MedicalCertificate] = {}
    for c in certs:
        if c.deleted_at is not None:
            continue
        cur = out.get(c.athlete_id)
        if cur is None or (c.valid_until, c.issued_on) > (cur.valid_until, cur.issued_on):
            out[c.athlete_id] = c
    return out


def is_image(key: str | None) -> bool:
    return bool(key) and str(key).rsplit(".", 1)[-1] in ("jpg", "jpeg", "png", "webp")
