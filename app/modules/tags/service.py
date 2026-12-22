"""The club's tags and the tags of its athletes."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CORE, DISCIPLINE_COLORS, AthleteRepository
from app.modules.tags.models import Tag, TagLink

TAG = "athlete.tag"
NAME_MAX = 40
COLORS = DISCIPLINE_COLORS  # the colours of chips
_CHUNK = 500


class TagRepository(TenantRepository[Tag]):
    model = Tag


class TagService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = TagRepository(session, ctx)

    # ---- the list of tags (administrators) ------------------------------------------------

    def tags(self, *, active_only: bool = False) -> Sequence[Tag]:
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(Tag.is_active.is_(True))
        return self.repo.list(stmt.order_by(Tag.sort_order, Tag.name))

    def usage(self) -> dict[str, int]:
        """tag id -> how many athletes (not deleted) have it."""
        rows = self.session.execute(
            select(TagLink.tag_id, func.count(TagLink.id))
            .join(Athlete, Athlete.id == TagLink.athlete_id)
            .where(TagLink.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None))
            .group_by(TagLink.tag_id)
        )
        return {tag_id: int(n) for tag_id, n in rows}

    def _require_admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied("athlete.tag.manage")

    def name_taken(self, name: str, own_id: str | None = None) -> bool:
        # Compared in Python: SQLite lowers ASCII letters only.
        return any(t.name.casefold() == name.casefold() and t.id != own_id for t in self.tags())

    def clean(self, raw: Mapping[str, Any], existing: Tag | None = None) -> dict[str, Any]:
        errors: dict[str, str] = {}
        name = " ".join(str(raw.get("name") or "").split())
        if not name:
            errors["name"] = "tags.error.name"
        elif len(name) > NAME_MAX:
            errors["name"] = "tags.error.name_long"
        elif self.name_taken(name, existing.id if existing is not None else None):
            errors["name"] = "tags.error.name_taken"
        color = str(raw.get("color") or "slate")
        if color not in COLORS:
            errors["color"] = "tags.error.color"
        text = str(raw.get("sort_order") if raw.get("sort_order") is not None else "").strip()
        order = int(text) if text.isdecimal() else (100 if not text else -1)
        if not 0 <= order <= 9999:
            errors["sort_order"] = "tags.error.order"
        if errors:
            raise ValidationFailed(errors)
        return {"name": name, "color": color, "sort_order": order}

    def create(self, raw: Mapping[str, Any]) -> Tag:
        self._require_admin()
        tag = self.repo.add(Tag(**self.clean(raw)))
        self.session.flush()
        return tag

    def update(self, tag: Tag, raw: Mapping[str, Any], *, active: bool) -> Tag:
        self._require_admin()
        self.repo.update(tag, {**self.clean(raw, tag), "is_active": active})
        return tag

    def delete(self, tag: Tag) -> None:
        """Into the trash; brought back, it is on the same athletes again."""
        self._require_admin()
        self.repo.soft_delete(tag)

    # ---- the tags of athletes -------------------------------------------------------------

    def athlete(self, athlete_id: str) -> Athlete:
        """An athlete the actor may see; NotFound otherwise."""
        self.perms.require(f"{CORE}.read")
        return AthleteRepository(self.session, self.ctx).get(athlete_id)

    def active(self, tag_id: str) -> Tag:
        """A tag that may be put on athletes."""
        if not tag_id:
            raise ValidationFailed({"tag_id": "tags.bulk.error.pick"})
        try:
            tag = self.repo.get(tag_id)
        except NotFound:
            tag = None
        if tag is None or not tag.is_active:
            raise ValidationFailed({"tag_id": "tags.bulk.error.tag"})
        return tag

    def of_athletes(self, athlete_ids: Iterable[str]) -> dict[str, list[Tag]]:
        """athlete id -> the tags, in the order of the list of tags."""
        ids = list(dict.fromkeys(athlete_ids))
        found: dict[str, list[Tag]] = {}
        for i in range(0, len(ids), _CHUNK):
            rows = self.session.execute(
                select(TagLink.athlete_id, Tag)
                .join(Tag, Tag.id == TagLink.tag_id)
                .where(
                    TagLink.club_id == self.ctx.club_id,
                    TagLink.athlete_id.in_(ids[i : i + _CHUNK]),
                    Tag.deleted_at.is_(None),
                )
                .order_by(Tag.sort_order, Tag.name)
            )
            for athlete_id, tag in rows:
                found.setdefault(athlete_id, []).append(tag)
        return found

    def of_athlete(self, athlete_id: str) -> list[Tag]:
        return self.of_athletes([athlete_id]).get(athlete_id, [])

    def change(
        self, athlete_id: str, *, add: Collection[Tag] = (), remove: Collection[Tag] = ()
    ) -> bool:
        """Put tags on an athlete and take others off, with one journal entry of the
        athlete: the tags before and after. False when nothing changes. The caller has
        checked the right (a bulk action, an approved request)."""
        before = self.of_athlete(athlete_id)
        have = {t.id for t in before}
        new = [t for t in add if t.id not in have]
        gone = {t.id for t in remove if t.id in have}
        if not new and not gone:
            return False
        for tag in new:
            self.session.add(
                TagLink(club_id=self.ctx.club_id, athlete_id=athlete_id, tag_id=tag.id)
            )
        if gone:
            self.session.execute(
                delete(TagLink).where(
                    TagLink.club_id == self.ctx.club_id,
                    TagLink.athlete_id == athlete_id,
                    TagLink.tag_id.in_(gone),
                )
            )
        self.session.flush()
        after = self.of_athlete(athlete_id)
        record(
            self.session,
            "update",
            "athlete",
            athlete_id,
            # The names, not the ids: the journal is read by people.
            changes={"tags": [[t.name for t in before], [t.name for t in after]]},
        )
        return True

    def add_to_many(self, tag: Tag, athlete_ids: Sequence[str]) -> None:
        """``change`` for many athletes who do not have the tag, with few statements."""
        before = self.of_athletes(athlete_ids)
        for athlete_id in athlete_ids:
            self.session.add(
                TagLink(club_id=self.ctx.club_id, athlete_id=athlete_id, tag_id=tag.id)
            )
        self.session.flush()
        after = self.of_athletes(athlete_ids)
        for athlete_id in athlete_ids:
            names = [[t.name for t in v.get(athlete_id, [])] for v in (before, after)]
            record(self.session, "update", "athlete", athlete_id, changes={"tags": names})


def tag_service(session: Session, ctx: ClubContext) -> TagService:
    return TagService(session, ctx, PermissionService(session, ctx.actor))
