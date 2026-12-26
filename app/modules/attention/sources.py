"""The core's own sources: backups, the program's regular jobs, accounts that opened or
took out unusually many personal cards, and the change log's old entries. They belong to no
module, so the page brings them itself; backups cover every club and the log is read by the
super-administrator alone, so only that role sees them."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC

from app.core.attention import (
    DANGER,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.audit.retention import AuditRetention
from app.core.backup import (
    current_health,
    current_success,
    encryption_state,
    mirror,
    second_copy_behind,
)
from app.core.backup.keys import MISSING
from app.core.backup.scheduler import backup_job
from app.core.backup.service import STALE_AFTER
from app.core.db import utcnow
from app.core.jobs import collect_jobs, failing
from app.core.modules.registry import registry
from app.core.storage import storage_settings
from app.core.watch import PAGE as PERSONAL_PAGE
from app.core.watch import alerts

PAGE = "/admin/backups"
STORAGE_PAGE = "/setup/storage"
JOBS_PAGE = "/help/troubles"


def backups(q: AttentionQuery) -> Iterator[AttentionItem]:
    health = current_health()
    if health is None:  # backups are not set up in this process
        return
    level = health.level
    if level == "ok" and current_success(health) is None:
        level = "missing"  # the last archive is not where it was written
    elif level == "warn" and health.note == "clock":
        level = "clock"  # the backup is there; its date is before that of older ones
    elif level == "error" and health.note == "damaged":
        level = "damaged"  # the database itself: older backups are kept, no new one is made
    since = q.day(health.last_success_at) if health.last_success_at else None
    subject = q.t.gettext("attention.backup.subject")
    if level != "ok":
        yield AttentionItem(
            key="backup",
            occurrence=level,
            title=q.t.gettext(f"attention.backup.{level}"),
            subject=subject,
            detail=q.t.gettext("attention.backup.damaged_detail") if level == "damaged" else "",
            since=since,
            tone=WARNING if level in ("warn", "clock") else DANGER,
            href=PAGE,
        )
    first = mirror.primary_club(q.session)
    if mirror.choice(first).last_error:
        yield AttentionItem(
            key="mirror",
            occurrence="error",
            title=q.t.gettext("attention.backup.mirror"),
            subject=subject,
            tone=DANGER,
            href=PAGE,
        )
    elif second_copy_behind(first):
        # No error on record (the last copy went well, or none was tried), and yet the
        # newest backups are not there. Looked up each time: it ends with the copies.
        yield AttentionItem(
            key="mirror",
            occurrence="behind",
            title=q.t.gettext("attention.backup.behind"),
            subject=subject,
            tone=DANGER,
            href=STORAGE_PAGE,
        )
    if encryption_state(first) == MISSING:  # it was on: the new backups are plain
        yield AttentionItem(
            key="encryption",
            occurrence="missing",
            title=q.t.gettext("attention.backup.encryption"),
            subject=subject,
            tone=DANGER,
            href=f"{PAGE}/encryption",
        )


def backup_troubles(q: AttentionQuery) -> Iterator[AttentionItem]:
    """The same, without a program so new that its first night has not come yet."""
    first = mirror.primary_club(q.session)
    created = first.created_at if first is not None else None
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    new = created is not None and utcnow() - created < STALE_AFTER
    # With PostgreSQL, or switched off, the backups are made by somebody else.
    ours = backup_job(storage_settings()) is not None
    for item in backups(q):
        if item.key == "backup" and (not ours or (new and item.occurrence == "never")):
            continue
        yield replace(item, installation=True)


def failing_jobs(q: AttentionQuery) -> Iterator[AttentionItem]:
    """The program's own regular work that ends with an error (``app.core.jobs``)."""
    settings = storage_settings()
    backup = backup_job(settings)
    for f in failing(settings, [*collect_jobs(registry), *([backup] if backup else [])]):
        name = f"job.{f.job.id}"
        yield AttentionItem(
            key=f.job.id,
            occurrence="failing",
            title=q.t.gettext("attention.jobs.failing"),
            subject=q.t.gettext(name if name in q.t.catalog else "attention.jobs.other"),
            since=q.day(f.since),
            tone=DANGER,
            href=JOBS_PAGE,
            action_key="attention.jobs.read",
            installation=True,
        )


def many_cards(q: AttentionQuery) -> Iterator[AttentionItem]:
    """An account opened or took out unusually many cards: who and how many, never whose."""
    for a in alerts(q.session, q.ctx.club_id):
        yield AttentionItem(
            key=f"{a.kind}:{a.user_id}:{a.at:%Y%m%d}",
            occurrence="over",
            title=q.t.gettext(f"attention.watch.{a.kind}"),
            subject=a.name,
            detail=q.t.ngettext(f"watch.detail.{a.kind}", a.count),
            since=q.day(a.at),
            tone=WARNING,
            href=PERSONAL_PAGE,
        )


def audit_retention(q: AttentionQuery) -> Iterator[AttentionItem]:
    """Old entries of the change log that go for good when the present hold ends
    (``app.core.audit.retention``): the first time, and after a term was changed."""
    svc = AuditRetention(q.session, q.ctx.club_id)
    found = svc.pending(q.today)
    if found is None:
        return
    yield AttentionItem(
        key="audit",
        occurrence=f"{svc.terms.days}/{svc.terms.important_days}/{found.on.isoformat()}",
        title=q.t.gettext("attention.audit.item"),
        subject=q.t.gettext("entity.audit_log"),
        detail=q.t.ngettext("attention.audit.detail", found.count),
        due=found.on,
        href="/admin/audit",
    )


SOURCES = [
    AttentionSource(
        "attention.watch",
        "attention.watch.title",
        many_cards,
        icon="shield",
        order=88,
        superadmin_only=True,
    ),
    AttentionSource(
        "attention.backup",
        "attention.backup.title",
        backups,
        icon="save",
        order=90,
        superadmin_only=True,
        troubles=backup_troubles,
    ),
    AttentionSource(
        "attention.jobs",
        "attention.jobs.title",
        failing_jobs,
        icon="refresh",
        order=89,
        superadmin_only=True,
        troubles=failing_jobs,
    ),
    AttentionSource(
        "attention.audit",
        "attention.audit.title",
        audit_retention,
        icon="history",
        order=91,
        superadmin_only=True,
    ),
]
