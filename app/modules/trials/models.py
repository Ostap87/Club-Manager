"""Trial sessions and the public links of the form "sign up for a trial".

A trial is one visit somebody tries before buying a membership: it is asked for through
the public form of a member club (``source = public_form``) or written down by the staff
(``source = staff``). The athlete is always a row of the athletes module: a request through
the form creates one, or is attached to an athlete of the club with the same phone or
e-mail and birth date (then ``possible_duplicate`` asks the staff to check; the same
contact with another birth date, only the name and the birth date, or a deleted athlete
creates an athlete and is marked as well).

``first_contact_on`` is the day the person first got in touch for this trial. The
conversion into a membership is counted from the athlete's earliest trial: a membership
that starts on or after the day of that trial (``trial_date``, or the first contact
when no day is set). One bought on the trial day itself counts as a conversion.

``note`` is free text, often about a minor, and ``request_data`` is what a person typed
into the public form: the audit log records that they changed, never their values
(``__audit_private__``). Older log entries are masked by the readers.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

# ``request_data`` of a trial whose new athlete resembles another athlete.
SIMILAR_KEY = "similar_athlete_id"


class TrialStatus(StrEnum):
    REQUESTED = "requested"  # a request: asked for, nobody has called yet
    SCHEDULED = "scheduled"  # scheduled: the day and the group are agreed
    ATTENDED = "attended"  # the person came
    NO_SHOW = "no_show"  # the person did not come
    CONVERTED = "converted"  # bought a membership: set by the program, never by hand
    DECLINED = "declined"  # the person said no


class TrialSource(StrEnum):
    PUBLIC_FORM = "public_form"
    STAFF = "staff"


class TrialLink(BusinessModel, Base):
    """The public address of the form of one member club (``None``: the whole club, for
    a club without member clubs). Switching it off or replacing it makes the old address
    answer 404 at once; only one link of a member club is active."""

    __tablename__ = "trial_link"

    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL"), nullable=True, index=True
    )
    token: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Trial(BusinessModel, Base):
    __tablename__ = "trial"
    __audit_private__ = frozenset({"note", "request_data"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL"), nullable=True, index=True
    )
    group_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="SET NULL"), nullable=True
    )
    # The day (and the time, "HH:MM") of the trial; for a request: the preferred day.
    trial_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    trial_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default=TrialSource.STAFF.value)
    first_contact_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default=TrialStatus.REQUESTED.value, index=True)
    # The price of the trial when it was written down (club option, 0: free).
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="UAH")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A request through the form attached to an athlete who already was in the club (by
    # the phone or the e-mail): the staff check that it is the same person.
    possible_duplicate: Mapped[bool] = mapped_column(Boolean, default=False)
    # What the person typed into the form when the request was attached to an existing
    # athlete (the athlete's record is not changed by an anonymous form): names, birth
    # date, phone, e-mail, the parent's contact. Shown to those who read contacts.
    request_data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # When the person ticked the consent to the processing of personal data (form only).
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    link_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("trial_link.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # A keyed hash of the sender's network address, for the rate limit only.
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
