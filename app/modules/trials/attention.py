"""Requests for a trial training on «Потребує уваги» (``app/core/attention.py``): nobody
has set the day for longer than the club allows."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import AttentionItem, AttentionQuery, AttentionSource
from app.modules.trials.models import Trial, TrialStatus
from app.modules.trials.service import TRIAL, TrialService


def requests(q: AttentionQuery) -> Iterator[AttentionItem]:
    stmt = (
        TrialService(q.session, q.ctx, q.perms)
        ._query()
        .where(Trial.status == TrialStatus.REQUESTED.value, Trial.created_at < q.unanswered_before)
        .order_by(Trial.created_at)
    )
    for trial, athlete in q.session.execute(stmt):
        yield AttentionItem(
            key=trial.id,
            occurrence="requested",
            title=q.t.gettext("trials.attention.request"),
            subject=f"{athlete.last_name} {athlete.first_name}",
            since=q.day(trial.created_at),
            href=f"/trials/{trial.id}",
        )


SOURCES = [
    AttentionSource(
        "trials.request",
        "trials.attention.title",
        requests,
        icon="inbox",
        order=50,
        permissions=(TRIAL,),
    )
]
