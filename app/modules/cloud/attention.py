"""The club's cloud (Google Drive) on «Потребує уваги» (``app/core/attention.py``): the
connection is lost or files are not copied. For whoever may open its settings."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import false, func, or_, select

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.db import utcnow
from app.modules.cloud.models import AccountStatus, CloudObject, ObjectStatus
from app.modules.cloud.service import CloudService, standing_retention

PAGE = "/admin/cloud"
STUCK_AFTER = timedelta(hours=3)
# So many tries of one file are over two and a half hours (``sync``: 1, 5, 30, 120 minutes).
STUCK_TRIES = 5


def _reason(q: AttentionQuery, code: str | None) -> str:
    """The words for a stored code; an unknown one is not shown."""
    key = f"cloud.error_code.{code}"
    return q.t.gettext(key) if code and code != "other" and key in q.t.catalog else ""


def _stuck(q: AttentionQuery, account_failed: bool) -> bool:
    """Files have been waiting for hours: the connection is not merely unsteady, which the
    next run (in minutes) would put right without anybody. Each try is written into the
    file, so one that is tried again and again is known by the number of tries."""
    oldest = select(CloudObject.id).where(
        CloudObject.club_id == q.ctx.club_id,
        CloudObject.status == ObjectStatus.QUEUED.value,
        or_(
            CloudObject.attempts >= STUCK_TRIES,
            CloudObject.updated_at < utcnow() - STUCK_AFTER if account_failed else false(),
        ),
    )
    return q.session.scalar(oldest.limit(1)) is not None


def failures(q: AttentionQuery) -> Iterator[AttentionItem]:
    account = CloudService(q.session, q.ctx).account()
    if account is None:
        return
    since = q.day(account.last_sync_at) if account.last_sync_at else None
    subject = q.t.gettext("cloud.attention.subject")
    lost = account.status in (AccountStatus.REAUTH.value, AccountStatus.ERROR.value)
    if lost or account.last_error == "quota" or _stuck(q, bool(account.last_error)):
        what = "lost" if lost else "trouble"
        if account.status == AccountStatus.ERROR.value:
            what = "connect"  # it was never connected: the attempt failed
        yield AttentionItem(
            key=account.id,
            occurrence=f"{account.status}:{'full' if account.last_error == 'quota' else ''}",
            title=q.t.gettext(f"cloud.attention.{what}"),
            subject=subject,
            detail=_reason(q, account.last_error),
            since=since,
            tone=DANGER if lost or account.last_error == "quota" else WARNING,
            href=PAGE,
            action_key="cloud.attention.open",
        )
    standing = None if lost else standing_retention(q.session, q.ctx.club_id)
    if standing is not None:
        yield AttentionItem(
            key="retention",
            occurrence="retention",
            title=q.t.gettext("cloud.retention.title"),
            subject=subject,
            detail=q.t.gettext("cloud.retention.detail"),
            since=q.day(standing.updated_at),
            tone=WARNING,
            href=PAGE,
            action_key="cloud.attention.open",
        )
    count, deletions, first, last = q.session.execute(
        select(
            func.count(),
            func.count().filter(CloudObject.delete_failed),
            func.min(CloudObject.updated_at),
            func.max(CloudObject.updated_at),
        ).where(
            CloudObject.club_id == q.ctx.club_id,
            CloudObject.status == ObjectStatus.ERROR.value,
        )
    ).one()
    if count:
        what = "files" if not deletions else "copies" if deletions == count else "both"
        yield AttentionItem(
            key="files",
            occurrence="files",
            moment=last,
            title=q.t.gettext(f"cloud.attention.{what}"),
            subject=subject,
            detail=q.t.ngettext("cloud.attention.files_count", int(count)),
            since=q.day(first),
            tone=DANGER,
            href=PAGE,
            action_key="cloud.attention.open",
        )


SOURCES = [
    AttentionSource(
        "cloud.failure",
        "cloud.attention.title",
        failures,
        icon="cloud",
        order=80,
        admin_right="admin.options",
        troubles=failures,
    )
]
