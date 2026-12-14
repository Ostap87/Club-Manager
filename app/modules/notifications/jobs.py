"""Scheduled jobs (see ``app.core.jobs``) and domain event subscriptions."""

from __future__ import annotations

import logging
from datetime import date

from app.core.changes.service import ChangeProposed
from app.core.config import get_settings
from app.core.db import get_db
from app.core.events.bus import bus
from app.core.jobs import ScheduledJob
from app.core.modules.registry import registry
from app.modules.notifications import delivery
from app.modules.notifications.settings import get_notify_settings

log = logging.getLogger("scm.notifications")


def scan_job() -> None:
    settings = get_settings()
    with get_db().session() as session:
        n = delivery.daily_scan(session, settings.timezone)
    if n:
        log.info("Reminder scan queued %d deliveries", n)


def dispatch_job() -> None:
    settings = get_settings()
    with get_db().session() as session:
        stats = delivery.dispatch(
            session, get_notify_settings(), settings.env, lang=settings.default_locale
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
            event_date=result.event_date or date.today(),
            event_name=result.event_name,
        )


def _on_change_proposed(evt: ChangeProposed) -> None:
    """A change request was filed -> tell those who may decide it."""
    with get_db().session() as session:
        delivery.on_change_proposed(session, evt.club_id, evt.change_id)


def _on_message_sent(evt: object) -> None:
    """A message from a personal cabinet -> tell the staff of that athlete."""
    if evt.from_staff:  # type: ignore[attr-defined]
        return
    with get_db().session() as session:
        delivery.on_cabinet_message(
            session,
            evt.club_id,  # type: ignore[attr-defined]
            evt.message_id,  # type: ignore[attr-defined]
        )


def on_startup() -> None:
    bus.subscribe(ChangeProposed, _on_change_proposed)
    if "messages" in registry:
        from app.modules.messages.events import MessageSent

        bus.subscribe(MessageSent, _on_message_sent)
    if "competitions" in registry:
        from app.modules.competitions.service import ResultAdded

        bus.subscribe(ResultAdded, _on_result_added)
