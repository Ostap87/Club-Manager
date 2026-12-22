"""The bulk action «Додати мітку» (``athlete.bulk_action`` of the athletes module)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.tenancy import NotFound
from app.modules.athletes.extensions import BulkAction, BulkChange, BulkPlan, BulkSkip
from app.modules.athletes.models import Athlete
from app.modules.tags.models import Tag
from app.modules.tags.service import TAG, tag_service

KEY = "tag"


class TagAction(BulkAction):
    key = KEY
    label_key = "tags.bulk.label"
    icon = "tag"
    permission = f"{TAG}.update"
    order = 30
    template = "tags/_bulk_tag.html"

    def context(self, session: Session, ctx: ClubContext) -> dict[str, Any]:
        return {"tags": tag_service(session, ctx).tags(active_only=True)}

    @staticmethod
    def _tag(session: Session, ctx: ClubContext, tag_id: str) -> Tag:
        try:
            tag = tag_service(session, ctx).repo.get(tag_id)
        except NotFound:
            tag = None
        if tag is None or not tag.is_active:
            raise ValidationFailed({"tag_id": "tags.bulk.error.tag"})
        return tag

    def clean(self, session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
        tag_id = str(raw.get("tag_id") or "")
        if not tag_id:
            raise ValidationFailed({"tag_id": "tags.bulk.error.pick"})
        return {"tag_id": self._tag(session, ctx, tag_id).id}

    def target(
        self, session: Session, ctx: ClubContext, params: Mapping[str, Any], t: Translator
    ) -> str:
        return self._tag(session, ctx, params["tag_id"]).name

    def plan(
        self,
        session: Session,
        ctx: ClubContext,
        athletes: Sequence[Athlete],
        params: Mapping[str, Any],
    ) -> BulkPlan:
        tag = self._tag(session, ctx, params["tag_id"])
        now = tag_service(session, ctx).of_athletes([a.id for a in athletes])
        plan = BulkPlan()
        for a in athletes:
            before = [t.id for t in now.get(a.id, [])]
            if tag.id in before:
                plan.skips.append(BulkSkip(a, "tags.bulk.skip.already", settled=True))
            else:
                plan.changes.append(BulkChange(a, before, [*before, tag.id]))
        return plan

    def apply(
        self, session: Session, ctx: ClubContext, plan: BulkPlan, params: Mapping[str, Any]
    ) -> None:
        svc = tag_service(session, ctx)
        tag = self._tag(session, ctx, params["tag_id"])
        for change in plan.changes:
            svc.change(change.athlete.id, add=[tag])

    def show(self, session: Session, ctx: ClubContext, value: Any, t: Translator) -> str:
        names = []
        for tag_id in value or []:
            tag = session.get(Tag, tag_id)
            known = tag is not None and tag.club_id == ctx.club_id
            names.append(tag.name if known and tag is not None else t.gettext("tags.bulk.gone"))
        return ", ".join(names) or t.gettext("tags.bulk.none")
