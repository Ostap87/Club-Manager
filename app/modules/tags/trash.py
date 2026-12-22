"""What the tags module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind
from app.modules.tags.models import Tag


def _tag(_session: Session, tag: Tag) -> str:
    return tag.name


KINDS = [
    TrashKind(
        "athlete_tag",
        Tag,
        "tags.trash.tag",
        _tag,
        purge=purge_kind("athlete_tag_link"),  # it goes from the athletes with the tag
        order=59,
    ),
]
