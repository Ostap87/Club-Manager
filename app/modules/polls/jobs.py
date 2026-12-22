"""The job of the polls: once a minute, sends them to the chats their broadcasts have
reached, closes those whose deadline has come, and closes their messages in Telegram."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import utcnow
from app.core.i18n import get_translator
from app.core.jobs import ScheduledJob, session_job
from app.modules.notifications.channels import TelegramChannel
from app.modules.polls import service, telegram


def run(session: Session, channel: TelegramChannel | None, now: datetime | None = None) -> None:
    now = now or utcnow()
    service.address_all(session)
    service.close_due(session, now)
    if channel is not None:
        telegram.send_polls(session, channel, now)
    t = get_translator(get_settings().default_locale)
    telegram.close_messages(session, channel, t.gettext("polls.error.closed"))


def _tick(session: Session) -> None:
    run(session, telegram.bot(session))


JOBS = [
    ScheduledJob(
        "polls.tick",
        session_job(_tick),
        {"minute": "*"},
        description="Polls: sending to Telegram, closing at the deadline",
        misfire_grace_time=60,
        min_interval_seconds=30,
    ),
]
