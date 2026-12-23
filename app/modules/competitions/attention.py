"""Requests to take part in a tournament on «Потребує уваги» (``app/core/attention.py``)."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import WARNING, AttentionItem, AttentionQuery, AttentionSource
from app.core.ui import blocked_path
from app.modules.competitions.requests import StaffRequests
from app.modules.competitions.service import TOURNAMENT
from app.modules.portal.models import PENDING


def requests(q: AttentionQuery) -> Iterator[AttentionItem]:
    if blocked_path(q.session, q.ctx.actor, "/tournaments"):
        return  # answered on the page of the tournament, which is hidden from this person
    for w in StaffRequests(q.session, q.ctx, q.perms).waiting():
        yield AttentionItem(
            key=w.request.id,
            occurrence=PENDING,
            title=q.t.gettext("competitions.attention.request", name=w.tournament.name),
            subject=f"{w.athlete.last_name} {w.athlete.first_name}",
            athlete_id=w.athlete.id,
            since=q.day(w.request.created_at),
            tone=WARNING,
            href=f"/tournaments/{w.tournament.id}#request-{w.request.id}",
            action_key="competitions.request.answer",
        )


SOURCES = [
    AttentionSource(
        "competitions.request",
        "competitions.attention.requests",
        requests,
        icon="trophy",
        order=45,
        permissions=(TOURNAMENT,),
        actions=(f"{TOURNAMENT}.update",),
    )
]
