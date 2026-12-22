"""What the tags module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.purge import purge_kind
from app.core.trash import TrashKind, restore_row
from app.modules.tags.models import Tag
from app.modules.tags.service import tag_service


def _tag(_session: Session, tag: Tag) -> str:
    return tag.name


def _restore(session: Session, ctx: ClubContext, tag: Tag) -> None:
    """Not beside a tag made since with the same name: nobody could tell them apart."""
    if tag_service(session, ctx).name_taken(tag.name, tag.id):
        raise ValidationFailed({"name": "tags.error.restore_taken"})
    restore_row(session, ctx, tag)


KINDS = [
    TrashKind(
        "athlete_tag",
        Tag,
        "tags.trash.tag",
        _tag,
        restore=_restore,
        purge=purge_kind("athlete_tag_link"),  # it goes from the athletes with the tag
        order=59,
    ),
]
