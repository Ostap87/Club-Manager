"""Insurance policies on «Потребує уваги» (``app/core/attention.py``): running out or
over, by the same overall status as the page «Страхування», and photos of new ones waiting
for a check."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import DANGER, WARNING, AttentionItem, AttentionQuery, AttentionSource
from app.core.ui import blocked_path
from app.modules.athletes.service import CORE
from app.modules.insurance.router import _overview
from app.modules.insurance.service import INSURANCE, InsuranceStatus
from app.modules.insurance.uploads import StaffUploads
from app.modules.portal.models import PENDING


def policies(q: AttentionQuery) -> Iterator[AttentionItem]:
    # The policies are kept on the athlete's profile; the list of the module shows them to
    # who has no right to open it or has the section hidden.
    profile = q.perms.can_read(CORE) and not blocked_path(q.session, q.ctx.actor, "/athletes")
    for r in _overview(q.session, q.ctx, q.today, names_only=True):
        status, policy, a = r["status"], r["policy"], r["a"]
        if policy is None or status not in (InsuranceStatus.EXPIRING, InsuranceStatus.EXPIRED):
            continue
        yield AttentionItem(
            key=policy.id,
            occurrence=f"{status}:{policy.valid_until.isoformat()}",
            title=q.t.gettext(f"insurance.attention.{status}"),
            subject=f"{a.last_name} {a.first_name}",
            athlete_id=a.id,
            due=policy.valid_until,
            tone=DANGER if status == InsuranceStatus.EXPIRED else WARNING,
            href=f"/athletes/{a.id}#insurance" if profile else f"/insurance?status={status}",
        )


def uploads(q: AttentionQuery) -> Iterator[AttentionItem]:
    """Photos of new policies that families sent and nobody has looked at yet."""
    if blocked_path(q.session, q.ctx.actor, "/insurance"):
        return
    for w in StaffUploads(q.session, q.ctx, q.perms, None).waiting():
        yield AttentionItem(
            key=w.upload.id,
            occurrence=PENDING,
            title=q.t.gettext("insurance.attention.upload"),
            subject=f"{w.athlete.last_name} {w.athlete.first_name}",
            athlete_id=w.athlete.id,
            since=q.day(w.upload.created_at),
            tone=WARNING,
            href=f"/insurance/uploads/{w.upload.id}",
            action_key="insurance.upload.check",
        )


SOURCES = [
    AttentionSource(
        "insurance.upload",
        "insurance.attention.uploads",
        uploads,
        icon="camera",
        order=39,
        permissions=(INSURANCE,),
        actions=(f"{INSURANCE}.create",),
    ),
    AttentionSource(
        "insurance.policy",
        "insurance.attention.title",
        policies,
        icon="shield",
        order=40,
        permissions=(INSURANCE,),
    ),
]
