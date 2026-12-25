"""Medical certificates on «Потребує уваги» (``app/core/attention.py``): running out or
over, and photos of new ones waiting for a check. An athlete without any certificate is not
on the list: nothing has happened there, and the page «Медичні довідки» has a tab for it."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import (
    DANGER,
    DEFAULT_ACTION,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.rbac.permissions import Decision
from app.modules.medical.domain import Status
from app.modules.medical.service import MEDICAL, MedicalService
from app.modules.medical.uploads import StaffUploads
from app.modules.portal.models import PENDING


def certificates(q: AttentionQuery) -> Iterator[AttentionItem]:
    can_add = q.perms.decision(f"{MEDICAL}.create") != Decision.DENY
    for r in MedicalService(q.session, q.ctx, q.perms).rows(q.today, names_only=True):
        if r.cert is None or r.status not in (Status.EXPIRING, Status.EXPIRED):
            continue
        yield AttentionItem(
            key=r.cert.id,
            occurrence=f"{r.status.value}:{r.cert.valid_until.isoformat()}",
            title=q.t.gettext(f"medical.attention.{r.status.value}"),
            subject=f"{r.athlete.last_name} {r.athlete.first_name}",
            athlete_id=r.athlete.id,
            due=r.cert.valid_until,
            tone=DANGER if r.status == Status.EXPIRED else WARNING,
            href=f"/medical/new?athlete={r.athlete.id}" if can_add else f"/medical/{r.cert.id}",
            action_key="medical.attention.add" if can_add else DEFAULT_ACTION,
        )


def uploads(q: AttentionQuery) -> Iterator[AttentionItem]:
    """Photos of new certificates that families sent and nobody has looked at yet."""
    for w in StaffUploads(q.session, q.ctx, q.perms, None).waiting():
        yield AttentionItem(
            key=w.upload.id,
            occurrence=PENDING,
            title=q.t.gettext("medical.attention.upload"),
            subject=f"{w.athlete.last_name} {w.athlete.first_name}",
            athlete_id=w.athlete.id,
            since=q.day(w.upload.created_at),
            tone=WARNING,
            href=f"/medical/uploads/{w.upload.id}",
            action_key="medical.attention.check",
        )


SOURCES = [
    AttentionSource(
        "medical.certificate",
        "medical.attention.title",
        certificates,
        icon="heart",
        order=30,
        permissions=(MEDICAL,),
    ),
    AttentionSource(
        "medical.upload",
        "medical.attention.uploads",
        uploads,
        icon="camera",
        order=29,
        permissions=(MEDICAL,),
        actions=(f"{MEDICAL}.create",),
    ),
]
