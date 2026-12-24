"""The club's cloud (Google Drive) on «Потребує уваги» (``app/core/attention.py``): the
connection is lost or files are not copied. For whoever may open its settings."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import func, select

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.db import utcnow
from app.modules.cloud.models import AccountStatus, CloudObject, ObjectStatus
from app.modules.cloud.service import CloudService

PAGE = "/admin/cloud"
STUCK_AFTER = timedelta(hours=3)


def _reason(q: AttentionQuery, code: str | None) -> str:
    """The words for a stored code; an unknown one is not shown."""
    key = f"cloud.error_code.{code}"
    return q.t.gettext(key) if code and code != "other" and key in q.t.catalog else ""


def _stuck(q: AttentionQuery) -> bool:
    """Files have been waiting for hours: the connection is not merely unsteady, which the
    next run (in minutes) would put right without anybody."""
    oldest = select(CloudObject.id).where(
        CloudObject.club_id == q.ctx.club_id,
        CloudObject.status == ObjectStatus.QUEUED.value,
        CloudObject.updated_at < utcnow() - STUCK_AFTER,
    )
    return q.session.scalar(oldest.limit(1)) is not None


def failures(q: AttentionQuery) -> Iterator[AttentionItem]:
    account = CloudService(q.session, q.ctx).account()
    if account is None:
        return
    since = q.day(account.last_sync_at) if account.last_sync_at else None
    subject = q.t.gettext("cloud.attention.subject")
    lost = account.status in (AccountStatus.REAUTH.value, AccountStatus.ERROR.value)
    if lost or account.last_error == "quota" or (account.last_error and _stuck(q)):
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
    count, first, last = q.session.execute(
        select(
            func.count(), func.min(CloudObject.updated_at), func.max(CloudObject.updated_at)
        ).where(
            CloudObject.club_id == q.ctx.club_id,
            CloudObject.status == ObjectStatus.ERROR.value,
        )
    ).one()
    if count:
        yield AttentionItem(
            key="files",
            occurrence="files",
            moment=last,
            title=q.t.gettext("cloud.attention.files"),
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
