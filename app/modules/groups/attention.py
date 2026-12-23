"""«Потребує уваги»: the assistants of the club do not see the groups.

Until 23.12.2026 the role had no right to them, so an assistant's «Сьогодні» was empty. The update
widens nobody's rights by itself (migration core_0017 keeps the old level); this offers the
administrator to decide. A level an administrator has set is a decision already."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import func, select

from app.core.attention import AttentionItem, AttentionQuery, AttentionSource
from app.core.models import ClubRole, RoleGrant, User, UserClub
from app.core.rbac.permissions import Level
from app.modules.groups.service import GROUP


def assistants_without_groups(q: AttentionQuery) -> Iterator[AttentionItem]:
    club_id = q.ctx.club_id
    kept = q.session.scalar(
        select(RoleGrant.id).where(
            RoleGrant.club_id == club_id,
            RoleGrant.role == ClubRole.ASSISTANT.value,
            RoleGrant.resource == GROUP,
            RoleGrant.level == Level.NONE.value,
            RoleGrant.updated_by.is_(None),
        )
    )
    if kept is None:
        return
    count = q.session.scalar(
        select(func.count())
        .select_from(UserClub)
        .join(User, User.id == UserClub.user_id)
        .where(
            UserClub.club_id == club_id,
            UserClub.club_role == ClubRole.ASSISTANT.value,
            UserClub.inherit_defaults.is_(True),
            User.is_active.is_(True),
        )
    )
    if count:
        yield AttentionItem(
            key="assistant",
            occurrence="none",
            title=q.t.gettext("groups.attention.assistant"),
            detail=q.t.gettext("groups.attention.assistant.detail"),
            href="/admin/permissions",
            action_key="groups.attention.assistant.open",
        )


SOURCES = [
    AttentionSource(
        "groups.assistant_rights",
        "groups.attention.title",
        assistants_without_groups,
        icon="users",
        order=90,
        admin_right="admin.users",
    )
]
