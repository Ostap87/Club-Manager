"""Scheduled jobs (see ``app.core.jobs``) and domain event subscriptions."""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.changes.service import ChangeDecided, ChangeProposed
from app.core.clock import club_today
from app.core.config import get_settings
from app.core.db import get_db
from app.core.events.bus import bus
from app.core.jobs import ScheduledJob
from app.core.modules.registry import registry
from app.core.trash import TrashPurgeSoon
from app.modules.notifications import delivery, return_notice, trash_notice
from app.modules.notifications.settings import get_notify_settings

log = logging.getLogger("scm.notifications")


def scan_job() -> None:
    with get_db().session() as session:  # each club by its own time zone
        n = delivery.daily_scan(session, settings=get_notify_settings())
    if n:
        log.info("Reminder scan queued %d deliveries", n)


def dispatch_job() -> None:
    settings = get_settings()
    with get_db().session() as session:
        stats = delivery.dispatch(
            session,
            get_notify_settings(),
            settings.env,
            lang=settings.default_locale,
        )
    if stats["sent"] or stats["failed"]:
        log.info("Dispatch: %d sent, %d failed", stats["sent"], stats["failed"])


def telegram_poll_job() -> None:
    settings = get_settings()
    with get_db().session() as session:
        delivery.telegram_poll(session, get_notify_settings(), lang=settings.default_locale)


JOBS = [
    ScheduledJob(
        "notifications.daily_scan",
        scan_job,
        {"minute": "*/15"},
        "Queue due reminders (birthdays, tournaments, expiring documents, custom dates)",
        min_interval_seconds=120,
    ),
    ScheduledJob(
        "notifications.dispatch",
        dispatch_job,
        {"minute": "*/2"},
        "Send queued notifications, retry failed ones with backoff",
        misfire_grace_time=300,
        min_interval_seconds=30,
    ),
    ScheduledJob(
        "notifications.telegram_poll",
        telegram_poll_job,
        {"minute": "*"},
        "Read bot messages: link users' Telegram (/start CODE), answer /chatid",
        misfire_grace_time=60,
        min_interval_seconds=20,
    ),
]


def _on_result_added(evt: object) -> None:
    """New competition result -> congratulations by the enabled ``result_added`` rules."""
    from app.modules.competitions.models import Result

    with get_db().session() as session:
        result = session.get(Result, evt.result_id)  # type: ignore[attr-defined]
        if result is None:
            return
        delivery.on_result_added(
            session,
            club_id=result.club_id,
            athlete_id=result.athlete_id,
            result_id=result.id,
            place=result.place,
            event_date=result.event_date or club_today(session, result.club_id),
            event_name=result.event_name,
        )


def _on_change_proposed(evt: ChangeProposed) -> None:
    """A change request was filed -> tell those who may decide it."""
    with get_db().session() as session:
        delivery.on_change_proposed(session, evt.club_id, evt.change_id)


def _on_message_sent(evt: object) -> None:
    """A message from a personal cabinet -> tell the staff of that athlete; the club's
    answer -> tell the cabinets that own the athlete."""
    if evt.from_staff:  # type: ignore[attr-defined]
        with get_db().session() as session:
            delivery.on_club_reply(
                session,
                evt.club_id,  # type: ignore[attr-defined]
                evt.message_id,  # type: ignore[attr-defined]
            )
        return
    with get_db().session() as session:
        delivery.on_cabinet_message(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.message_id,  # type: ignore[attr-defined]
        )


def _on_decided(what: str, field: str) -> Callable[[object], None]:
    """The staff answered what a cabinet sent -> tell the cabinets of the athlete."""

    def handle(evt: object) -> None:
        with get_db().session() as session:
            delivery.on_decided(
                session,
                evt.club_id,  # type: ignore[attr-defined]
                what,
                getattr(evt, field),
            )

    return handle


def _athlete_of_request(session: Session, evt: object) -> str | None:
    from app.modules.competitions.models import TournamentRequest

    row = session.get(TournamentRequest, evt.request_id)  # type: ignore[attr-defined]
    return row.athlete_id if row is not None else None


def _athlete_of_change(session: Session, evt: object) -> str | None:
    from app.modules.athletes.selfedit import ENTITY

    same = evt.entity_type == ENTITY  # type: ignore[attr-defined]
    return evt.entity_id if same else None  # type: ignore[attr-defined]


def _on_minor(
    what: str | None, field: str, athlete_of: Callable[[Session, object], str | None] | None = None
) -> Callable[[object], None]:
    """A cabinet did something -> when it is the own account of an athlete under 18, tell
    the parents who have the cabinet (``portal.minors``). ``what`` None: the event says
    which document was sent (``UploadSent.area``)."""

    def handle(evt: object) -> None:
        kind = what or UPLOAD_AREAS.get(evt.area)  # type: ignore[attr-defined]
        if kind is None:
            return
        with get_db().session() as session:
            athlete_id = (
                athlete_of(session, evt) if athlete_of else evt.athlete_id  # type: ignore[attr-defined]
            )
            delivery.on_minor_action(
                session,
                evt.club_id,  # type: ignore[attr-defined]
                evt.actor_id,  # type: ignore[attr-defined]
                athlete_id,
                kind,
                getattr(evt, field),
            )

    return handle


UPLOAD_AREAS = {"medical": "certificate", "insurance": "policy"}


def _on_tournament_request(evt: object) -> None:
    """ "I want to take part" from a cabinet -> tell those who may answer it."""
    with get_db().session() as session:
        delivery.on_tournament_request(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.request_id,  # type: ignore[attr-defined]
        )


def _on_family_asked(evt: object) -> None:
    """Two athletes agreed that they are a family -> tell those who may confirm it."""
    with get_db().session() as session:
        delivery.on_family_request(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.relation_id,  # type: ignore[attr-defined]
        )


def _on_family_decided(evt: object) -> None:
    """A family relation was confirmed, declined or ended -> tell the cabinets of both."""
    with get_db().session() as session:
        delivery.on_family_decided(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.relation_id,  # type: ignore[attr-defined]
            evt.status,  # type: ignore[attr-defined]
        )


def _on_absence(evt: object) -> None:
    """ "I will not come" from a cabinet -> tell whoever leads the training."""
    with get_db().session() as session:
        delivery.on_absence(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.notice_id,  # type: ignore[attr-defined]
        )


def _on_absence_withdrawn(evt: object) -> None:
    """The athlete comes after all -> tell whoever heard that they would not."""
    with get_db().session() as session:
        delivery.on_absence_withdrawn(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.notice_id,  # type: ignore[attr-defined]
        )


def _on_announcement(evt: object) -> None:
    """A new announcement -> tell the cabinets of the athletes it is addressed to."""
    with get_db().session() as session:
        delivery.on_announcement(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.announcement_id,  # type: ignore[attr-defined]
        )


def _on_change_decided(evt: ChangeDecided) -> None:
    """A change asked for from a cabinet was decided -> tell its author."""
    with get_db().session() as session:
        delivery.on_change_decided(session, evt.club_id, evt.change_id)


def _on_trash_purge_soon(evt: TrashPurgeSoon) -> None:
    """Deleted records go for good in a week -> tell the club's administrators in the
    application (core mails them the letter on its own)."""
    with get_db().session() as session:
        trash_notice.on_purge_soon(session, evt)


def _on_return_queued(evt: object) -> None:
    """An athlete came back to a full group and waits in its queue -> tell the club's
    administrators in the application."""
    with get_db().session() as session:
        return_notice.on_return_queued(session, evt)  # type: ignore[arg-type]


def _on_session_notice(evt: object) -> None:
    """The notice about a changed training was confirmed -> tell the group's cabinets."""
    with get_db().session() as session:
        delivery.on_session_notice(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.change_id,  # type: ignore[attr-defined]
            evt.version,  # type: ignore[attr-defined]
        )


def _on_orders_ready(evt: object) -> None:
    """Things from the shop can be picked up -> tell the family."""
    with get_db().session() as session:
        delivery.on_orders_ready(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.order_ids,  # type: ignore[attr-defined]
            evt.athlete_id,  # type: ignore[attr-defined]
            evt.occurred_at,  # type: ignore[attr-defined]
        )


def on_startup() -> None:
    bus.subscribe(ChangeProposed, _on_change_proposed)
    bus.subscribe(ChangeDecided, _on_change_decided)
    bus.subscribe(TrashPurgeSoon, _on_trash_purge_soon)
    # What the own account of an athlete under 18 does is told to the parents.
    from app.modules.portal.uploads import UploadSent

    bus.subscribe(ChangeProposed, _on_minor("change", "change_id", _athlete_of_change))
    bus.subscribe(UploadSent, _on_minor(None, "upload_id"))
    if "shop" in registry:
        from app.modules.shop.events import OrderRequested, OrdersReady

        bus.subscribe(OrdersReady, _on_orders_ready)
        bus.subscribe(OrderRequested, _on_minor("order", "order_id"))
    if "messages" in registry:
        from app.modules.messages.events import AnnouncementPublished, MessageSent

        bus.subscribe(MessageSent, _on_message_sent)
        bus.subscribe(AnnouncementPublished, _on_announcement)
    if "groups" in registry:
        from app.modules.groups.sessions import SessionNoticeSent
        from app.modules.groups.waitlist import ReturnQueued

        bus.subscribe(ReturnQueued, _on_return_queued)
        bus.subscribe(SessionNoticeSent, _on_session_notice)
    if "medical" in registry:
        from app.modules.medical.events import CertificateUploadDecided

        bus.subscribe(CertificateUploadDecided, _on_decided("certificate", "upload_id"))
    if "insurance" in registry:
        from app.modules.insurance.events import PolicyUploadDecided

        bus.subscribe(PolicyUploadDecided, _on_decided("policy", "upload_id"))
    if "absence" in registry:
        from app.modules.absence.events import AbsenceReported, AbsenceWithdrawn

        bus.subscribe(AbsenceReported, _on_absence)
        bus.subscribe(AbsenceReported, _on_minor("absence", "notice_id"))
        bus.subscribe(AbsenceWithdrawn, _on_absence_withdrawn)
    if "family" in registry:
        from app.modules.family.events import FamilyAsked, FamilyDecided, FamilyInvited

        bus.subscribe(FamilyInvited, _on_minor("family", "invite_id"))
        bus.subscribe(FamilyAsked, _on_minor("family", "relation_id"))
        bus.subscribe(FamilyAsked, _on_family_asked)
        bus.subscribe(FamilyDecided, _on_family_decided)
    if "competitions" in registry:
        from app.modules.competitions.service import (
            ResultAdded,
            TournamentRequestDecided,
            TournamentRequested,
        )

        bus.subscribe(ResultAdded, _on_result_added)
        bus.subscribe(TournamentRequested, _on_tournament_request)
        bus.subscribe(
            TournamentRequested, _on_minor("tournament", "request_id", _athlete_of_request)
        )
        bus.subscribe(TournamentRequestDecided, _on_decided("tournament", "request_id"))
