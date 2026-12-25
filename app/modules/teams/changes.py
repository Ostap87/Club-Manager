"""Change handlers: admins review proposed team and team member updates.

The athlete-record :class:`~app.modules.athletes.records.RecordChangeHandler` assumes the
record hangs off an athlete; a team does not, so these small handlers implement the same
contract (``change.handler``) directly on :class:`TeamService`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.i18n import Translator, get_translator
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.handlers import found_by_id, names_of
from app.modules.athletes.records import fmt_date
from app.modules.teams.models import Team, TeamMember
from app.modules.teams.service import MEMBER_FIELDS, TEAM_FIELDS, TeamService


def _service(session: Session, ctx: ClubContext) -> TeamService:
    perms = PermissionService(session, ctx.actor)
    return TeamService(session, ctx, perms, get_translator(get_settings().default_locale))


class _Base(ChangeHandler):
    field_prefix = "teams.field"

    def field_label_key(self, field: str) -> str:
        return f"{self.field_prefix}.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, "", []):
            return "—"
        if field == "status":
            return t.gettext(f"teams.{self.status_prefix}.{value}")
        if field == "role":
            return t.gettext(f"teams.member_role.{value}")
        if field in ("starts_on", "ends_on"):
            return fmt_date(value)
        return super().format_value(session, ctx, field, value, t)

    status_prefix = "status"


class TeamChangeHandler(_Base):
    entity_type = "team"
    label_key = "teams.entity.team"

    def _team(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> Team | None:
        try:
            return _service(session, ctx).teams.get(str(cr.entity_id), include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        team = self._team(session, ctx, cr)
        return team.name if team else "—"

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        team = self._team(session, ctx, cr)
        return _service(session, ctx).snapshot(team, TEAM_FIELDS) if team else {}

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        team = svc.teams.get(str(cr.entity_id))
        merged = {**svc.snapshot(team, TEAM_FIELDS), **cr.payload}
        svc.apply_update(team, svc.clean(merged, team))
        return team.id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/teams/{cr.entity_id}" if cr.entity_id else None


class TeamMemberChangeHandler(_Base):
    entity_type = "team_member"
    label_key = "teams.entity.team_member"
    status_prefix = "member_status"

    def _member(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> TeamMember | None:
        try:
            return _service(session, ctx).members.get(str(cr.entity_id), include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        repo = _service(session, ctx).members
        members = {m.id: m for m in found_by_id(repo, (cr.entity_id for cr in crs))}
        names = names_of(session, ctx, (m.athlete_id for m in members.values()))
        ids = {m.team_id for m in members.values()}
        teams = {i: team.name for i in ids if (team := session.get(Team, i)) is not None}

        def title(m: TeamMember | None) -> str:
            name = names.get(m.athlete_id) if m is not None else None
            if m is None or name is None:
                return "—"
            return f"{name} · {teams[m.team_id]}" if m.team_id in teams else name

        return {cr.id: title(members.get(cr.entity_id or "")) for cr in crs}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        m = self._member(session, ctx, cr)
        return _service(session, ctx).snapshot(m, MEMBER_FIELDS) if m else {}

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        m = svc.members.get(str(cr.entity_id))
        team = svc.teams.get(m.team_id)
        merged = {**svc.snapshot(m, MEMBER_FIELDS), **cr.payload}
        svc.apply_member_update(team, m, svc.clean_member(merged))
        return m.id

    def url(self, cr: ChangeRequest) -> str | None:
        return None
