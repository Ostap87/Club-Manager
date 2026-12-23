"""Medical certificates on «Потребує уваги» (``app/core/attention.py``): running out or
over. An athlete without any certificate is not on the list: nothing has happened there,
and the page «Медичні довідки» has a tab for it."""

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


def certificates(q: AttentionQuery) -> Iterator[AttentionItem]:
    can_add = q.perms.decision(f"{MEDICAL}.create") != Decision.DENY
    for r in MedicalService(q.session, q.ctx, q.perms).rows(q.today):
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


SOURCES = [
    AttentionSource(
        "medical.certificate",
        "medical.attention.title",
        certificates,
        icon="heart",
        order=30,
        permissions=(MEDICAL,),
    )
]
