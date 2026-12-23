"""Domain events published by the membership module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class PaymentRecorded(DomainEvent):
    payment_id: str
    membership_id: str
    athlete_id: str
    amount: str  # decimal as text, e.g. "1200.00"
    currency: str
    paid_on: date


@dataclass(frozen=True, kw_only=True)
class MembershipExpiring(DomainEvent):
    """Published by :func:`app.modules.membership.jobs.daily_check` ``EXPIRING_DAYS``
    before the last day of a membership, once per membership and last day; after a
    freeze that hid the end has ended, as soon as fewer days are left. ``end_date`` is
    that last day: the entered end date plus the frozen days."""

    membership_id: str
    athlete_id: str
    end_date: date


@dataclass(frozen=True, kw_only=True)
class PaymentDetailsChanged(DomainEvent):
    """It changed where the club is paid. The values are not here: who may see them opens
    the settings or the change log. ``reason``: "saved", or what happened to the member club
    whose own set it is ("club_deleted": its athletes see the club's set from now on;
    "club_restored": they see the set of the member club again)."""

    details_id: str
    member_club_id: str | None = None
    reason: str = "saved"
