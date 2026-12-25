"""Notifications module tables: destinations, reminder rules, user preferences, in-app
notifications, the delivery log and a tiny key/value state (Telegram polling offset)."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, TimestampMixin, utcnow


class DestinationKind(StrEnum):
    TELEGRAM = "telegram"  # a chat, group or channel id
    EMAIL = "email"


class RuleKind(StrEnum):
    TOURNAMENT_UPCOMING = "tournament_upcoming"
    BIRTHDAY = "birthday"
    MEDICAL_EXPIRING = "medical_expiring"
    INSURANCE_EXPIRING = "insurance_expiring"
    MEMBERSHIP_EXPIRING = "membership_expiring"
    MEMBERSHIP_DEBT = "membership_debt"
    CUSTOM = "custom"
    RESULT_ADDED = "result_added"  # event-driven: congratulate on a medal
    TEAM_DEPARTURE = "team_departure"
    EQUIPMENT_RETURN = "equipment_return"


class Channel(StrEnum):
    IN_APP = "in_app"
    TELEGRAM = "telegram"
    EMAIL = "email"


class DeliveryStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    # The rule or the recipient lost the right to this data, or the member club was
    # deleted or switched off after queueing (the reason is in ``last_error``).
    CANCELLED = "cancelled"


class NotificationDestination(BusinessModel, Base):
    """A club-level recipient: a Telegram group/channel or a mailing address."""

    __tablename__ = "notification_destination"

    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16))
    address: Mapped[str] = mapped_column(String(254))
    # Optional: the member club the destination belongs to (coaches may pick only these).
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class ReminderRule(BusinessModel, Base):
    __tablename__ = "reminder_rule"
    # A mark of the scan, not a change of the rule.
    __audit_exclude__ = frozenset({"scanned_on", "scanned_at"})

    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # Days before the occasion (for membership_debt: days after the membership start).
    days_before: Mapped[int] = mapped_column(Integer, default=0)
    send_time: Mapped[str] = mapped_column(String(5), default="09:00")  # HH:MM, club time
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE"), nullable=True, index=True
    )
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True
    )
    custom_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    custom_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Explicit recipients.
    destination_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    user_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    emails: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Also remind the personal cabinets (the athlete from 15 and the parents) that own
    # the athletes the rule reports on (see :mod:`.cabinet`).
    to_cabinets: Mapped[bool] = mapped_column(Boolean, default=False)
    # membership_debt only: the club day the rule was switched on. A debt whose reminder day
    # is earlier was missed and is not reminded of. Empty: the person asked for the missed
    # ones too, or the rule was already on before 1.5.1 (``rules.debt_due``). It moves along
    # with ``days_before``, so the same memberships stay new.
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The latest club day the scan is done with for this rule: its reminders queued (its
    # send time had come) or, a day before today, given up. When the day before today is
    # missing from the row of days (the club's time zone was moved east across midnight
    # before the send time), the scan does that day too: ``delivery.daily_scan``.
    scanned_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The real moment the scan last looked at the rule, due or not. The missing day is
    # done only when that was a moment ago: a calendar that jumped, not a rule that was
    # switched off or a server that was down for a day.
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NotificationPref(IdMixin, TimestampMixin, Base):
    """A user's own notification settings (one row per user)."""

    __tablename__ = "notification_pref"
    __audited__ = True
    # The chat id and the one-time link code are not business data for the audit trail;
    # linking/unlinking shows up as a change of ``telegram_linked_at``.
    __audit_exclude__ = frozenset({"telegram_chat_id", "link_code", "link_code_expires_at"})

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), unique=True
    )
    club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), nullable=True
    )
    kinds: Mapped[list[str]] = mapped_column(JSON, default=list)  # wanted kinds
    channels: Mapped[list[str]] = mapped_column(JSON, default=list)  # wanted channels
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    telegram_linked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    link_code: Mapped[str | None] = mapped_column(String(16), nullable=True, unique=True)
    link_code_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def forget_addresses(self) -> None:
        """The linked chat and the person's own address for notifications are dropped:
        they are chosen again."""
        self.forget_telegram()
        self.email = None
        if "email" in (self.channels or []):
            self.channels = [c for c in self.channels if c != "email"]

    def forget_telegram(self) -> None:
        """The linked chat and a link code still waiting are dropped."""
        self.telegram_chat_id = None
        self.telegram_linked_at = None
        self.link_code = None
        self.link_code_expires_at = None
        if "telegram" in (self.channels or []):
            self.channels = [c for c in self.channels if c != "telegram"]


class Notification(IdMixin, Base):
    """An in-app notification (the bell / "Сповіщення" page)."""

    __tablename__ = "notification"
    __table_args__ = (Index("ix_notification_user_read", "user_id", "read_at"),)

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Delivery(IdMixin, TimestampMixin, Base):
    """One message to one recipient over one channel; the delivery log."""

    __tablename__ = "notification_delivery"
    __table_args__ = (
        Index("ix_notification_delivery_status_next", "status", "next_attempt_at"),
        Index("ix_notification_delivery_club_created", "club_id", "created_at"),
        Index("ix_notification_delivery_user_created", "recipient_user_id", "created_at"),
    )

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    rule_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("reminder_rule.id", ondelete="SET NULL"), nullable=True, index=True
    )
    destination_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(16))
    recipient: Mapped[str] = mapped_column(String(254))  # chat id, e-mail or user id
    recipient_user_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    # For a personal cabinet: the athlete the notice is about (re-checked when sending).
    athlete_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # SHA-256 of rule/entity/occasion/channel/recipient: the same reminder is sent once.
    dedup_key: Mapped[str] = mapped_column(String(64), unique=True)
    # The last day (the club's) it still says something: the day of the tournament it reminds
    # of. Empty: it matters whenever it comes.
    last_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=DeliveryStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NotificationState(Base):
    """Small key/value store of the module (e.g. the Telegram getUpdates offset)."""

    __tablename__ = "notification_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))


class ClubMail(BusinessModel, Base):
    """The club's outgoing mail, entered once on Settings -> "Автоматичні листи" (one row per
    club). The password (usually an app password) is stored sealed with a key derived
    from the application secret (:mod:`.crypto`) and never shown, returned or audited.
    ``SCM_NOTIFY_SMTP_*`` in the environment, when set, wins over this row."""

    __tablename__ = "club_mail"
    __table_args__ = (UniqueConstraint("club_id", name="uq_club_mail_club_id"),)
    # Recorded as changed, never with a value (``audit.privacy``).
    __audit_private__ = frozenset({"password_sealed"})

    preset: Mapped[str] = mapped_column(String(16), default="gmail")
    host: Mapped[str] = mapped_column(String(200))
    port: Mapped[int] = mapped_column(Integer, default=587)
    security: Mapped[str] = mapped_column(String(16), default="starttls")
    address: Mapped[str] = mapped_column(String(254))
    username: Mapped[str | None] = mapped_column(String(254), nullable=True)
    password_sealed: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Length of the stored password, for "saved · N characters" (never its characters).
    password_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sender_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
