"""Club-to-club data sharing.

A coach of a member club (or an admin) grants other member clubs read-only access to
some athletes of that club, limited to chosen fields. The field vocabulary is the
"athletes" report dataset (its columns plus every column other modules contribute via
``report.extension``), so new modules (belts, results...) become shareable without
changes here.

Visibility rules:

* the sharer can only offer fields they can read themselves;
* the staff of the source club see in a share only the fields they can read themselves,
  whoever made it; a file of the table needs the right to export athletes;
* recipients see exactly the shared fields, read-only, through the share view (never
  through the regular athlete pages, which stay limited to the coach's own clubs);
* athletes who leave the source club, deleted athletes and expired or paused shares drop
  out automatically.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import delete, exists, insert, or_, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import (
    EXTENSION_POINT,
    DatasetExtension,
    PrepareFn,
    ReportColumn,
    RunContext,
)
from app.core.tenancy import TenantRepository
from app.core.watch import count_export
from app.modules.athletes.models import (
    Athlete,
    AthleteShare,
    MemberClub,
    athlete_share_athlete,
    athlete_share_target,
)
from app.modules.athletes.queries import live_clubs
from app.modules.athletes.reports import DATASET
from app.modules.athletes.service import CORE, MemberClubService

SHARE = "athlete.share"
EXPORT = f"{CORE}.export"
FULL_NAME = ReportColumn(
    "full_name", "athletes.field.full_name", CORE, lambda a, rc: a.full_name, "text", True, 0
)
# Navigation link into the owner's own pages; recipients get the plain full name.
EXCLUDED_COLUMNS = frozenset({"name"})


class ShareRepository(TenantRepository[AthleteShare]):
    model = AthleteShare


@dataclass
class ShareTable:
    share: AthleteShare
    columns: list[ReportColumn]
    rows: list[tuple[Athlete, list[Any]]]


class ShareService:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        t: Translator,
        today: date | None = None,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.t = t
        self.today = today or ctx.today()
        self.repo = ShareRepository(session, ctx)
        self.clubs = MemberClubService(session, ctx)

    # ---- permissions ------------------------------------------------------------------

    @property
    def is_admin(self) -> bool:
        return self.ctx.actor.is_admin

    def my_clubs(self) -> set[str]:
        return self.clubs.coach_clubs(self.ctx.actor.user_id)

    def can_view_incoming(self) -> bool:
        return self.perms.can_read(SHARE)

    def can_manage(self) -> bool:
        if self.is_admin:
            return True
        return self.perms.decision(f"{SHARE}.update") == Decision.ALLOW and bool(self.my_clubs())

    def source_clubs(self) -> list[MemberClub]:
        """Clubs the actor may share from."""
        clubs = list(self.clubs.list(active_only=True))
        if self.is_admin:
            return clubs
        mine = self.my_clubs()
        return [c for c in clubs if c.id in mine]

    def target_clubs(self) -> list[MemberClub]:
        return list(self.clubs.list(active_only=True))

    def _require_manage(self, share: AthleteShare | None = None) -> None:
        if not self.can_manage():
            raise PermissionDenied(f"{SHARE}.update")
        if (
            share is not None
            and not self.is_admin
            and share.from_member_club_id not in self.my_clubs()
        ):
            raise PermissionDenied(f"{SHARE}.update")

    # ---- fields -----------------------------------------------------------------------

    def _extensions(self) -> list[DatasetExtension]:
        access = ModuleAccess(self.session, self.ctx.club_id)
        return [
            ext
            for module, ext in registry.extensions(EXTENSION_POINT)
            if isinstance(ext, DatasetExtension)
            and ext.dataset == DATASET.key
            and access.is_enabled(module, self.ctx.actor.role)
        ]

    def all_columns(self) -> list[ReportColumn]:
        cols = [FULL_NAME, *(c for c in DATASET.columns if c.key not in EXCLUDED_COLUMNS)]
        for ext in self._extensions():
            cols += ext.columns
        return sorted(cols, key=lambda c: c.order)

    def shareable_columns(self) -> list[ReportColumn]:
        """Fields the actor may offer: only what they can read themselves."""
        return [c for c in self.all_columns() if self.perms.can_read(c.resource)]

    def _prepares(self) -> list[PrepareFn]:
        out = [DATASET.prepare] if DATASET.prepare else []
        return out + [ext.prepare for ext in self._extensions() if ext.prepare]

    # ---- queries ----------------------------------------------------------------------

    def get(self, share_id: str) -> AthleteShare:
        return self.repo.get(share_id)

    def outgoing(self) -> list[AthleteShare]:
        stmt = self.repo.query().order_by(AthleteShare.created_at.desc())
        if not self.is_admin:
            stmt = stmt.where(AthleteShare.from_member_club_id.in_(self.my_clubs() or {""}))
        return list(self.repo.list(stmt))

    def incoming(self) -> list[AthleteShare]:
        """Live shares addressed to the actor's clubs (admins: every live share)."""
        if not self.can_view_incoming():
            return []
        stmt = self.repo.query().where(
            AthleteShare.is_active.is_(True),
            # A deleted club shares nothing: its athletes are "without a club".
            AthleteShare.from_member_club_id.in_(live_clubs()),
        )
        stmt = stmt.where(
            or_(AthleteShare.expires_on.is_(None), AthleteShare.expires_on >= self.today)
        )
        if not self.is_admin:
            mine = self.my_clubs()
            stmt = stmt.where(
                exists().where(
                    athlete_share_target.c.share_id == AthleteShare.id,
                    athlete_share_target.c.member_club_id.in_(mine or {""}),
                ),
                AthleteShare.from_member_club_id.not_in(mine or {""}),
            )
        return list(self.repo.list(stmt.order_by(AthleteShare.created_at.desc())))

    def can_view(self, share: AthleteShare) -> bool:
        if self.is_admin:
            return True
        mine = self.my_clubs()
        if share.from_member_club_id in mine and self.can_manage():
            return True
        return (
            self.can_view_incoming()
            and share.is_live(self.today)
            and self.source_alive(share)
            and any(c.id in mine for c in share.targets)
        )

    def source_alive(self, share: AthleteShare) -> bool:
        """False once the sharing member club is deleted."""
        club = self.session.get(MemberClub, share.from_member_club_id)
        return club is not None and club.deleted_at is None

    def athletes_of(self, share: AthleteShare) -> list[Athlete]:
        if not self.is_admin and not self.source_alive(share):
            return []
        base = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.member_club_id == share.from_member_club_id,
        )
        if not share.all_athletes:
            base = base.where(
                Athlete.id.in_(
                    select(athlete_share_athlete.c.athlete_id).where(
                        athlete_share_athlete.c.share_id == share.id
                    )
                )
            )
        return list(self.session.scalars(base.order_by(Athlete.sort_name)).unique())

    def table(self, share: AthleteShare) -> ShareTable:
        if not self.can_view(share):
            raise PermissionDenied(f"{SHARE}.read")
        # What was shared is for the other club; the source club's own staff (and an
        # administrator) read these athletes by their own rights.
        own = self.is_admin or share.from_member_club_id in self.my_clubs()
        columns = self.shareable_columns() if own else self.all_columns()
        by_key = {c.key: c for c in columns}
        cols = sorted((by_key[k] for k in share.field_keys if k in by_key), key=lambda c: c.order)
        athletes = self.athletes_of(share) if cols else []
        rc = RunContext(self.session, self.ctx, self.t, self.today, perms=self.perms)
        for prep in self._prepares():
            rc.data.update(prep(self.session, self.ctx, athletes))
        return ShareTable(share, cols, [(a, [c.value(a, rc) for c in cols]) for a in athletes])

    # ---- writes -----------------------------------------------------------------------

    def clean(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        title = " ".join(str(raw.get("title") or "").split())
        if not title:
            errors["title"] = "athletes.error.required"
        elif len(title) > 120:
            errors["title"] = "athletes.error.too_long"
        note = str(raw.get("note") or "").strip() or None
        if note and len(note) > 1000:
            errors["note"] = "athletes.error.too_long"

        source = str(raw.get("from_club") or "")
        if not source:
            errors["from_club"] = "athletes.error.required"
        elif source not in {c.id for c in self.source_clubs()}:
            errors["from_club"] = "athletes.error.club_scope"

        targets = sorted({str(x) for x in raw.get("targets") or [] if x})
        valid_targets = {c.id for c in self.target_clubs()} - {source}
        if not targets:
            errors["targets"] = "athletes.sharing.error.targets"
        elif set(targets) - valid_targets:
            errors["targets"] = "athletes.error.choice"

        fields = [str(x) for x in raw.get("fields") or [] if x]
        offer = {c.key for c in self.shareable_columns()}
        if not fields:
            errors["fields"] = "athletes.sharing.error.fields"
        elif set(fields) - offer:
            errors["fields"] = "athletes.error.choice"

        all_athletes = raw.get("all_athletes") in (True, "true", "on", "1")
        athlete_ids = sorted({str(x) for x in raw.get("athletes") or [] if x})
        if not all_athletes:
            if not athlete_ids:
                errors["athletes"] = "athletes.sharing.error.athletes"
            elif source and not errors.get("from_club"):
                found = set(
                    self.session.scalars(
                        select(Athlete.id).where(
                            Athlete.club_id == self.ctx.club_id,
                            Athlete.deleted_at.is_(None),
                            Athlete.member_club_id == source,
                            Athlete.id.in_(athlete_ids),
                        )
                    )
                )
                if found != set(athlete_ids):
                    errors["athletes"] = "athletes.sharing.error.athlete_club"

        expires: date | None = None
        if raw.get("expires_on"):
            try:
                expires = date.fromisoformat(str(raw["expires_on"]))
            except ValueError:
                errors["expires_on"] = "athletes.error.date"
        if errors:
            raise ValidationFailed(errors)
        order = {c.key: c.order for c in self.all_columns()}
        return {
            "title": title,
            "note": note,
            "from_member_club_id": source,
            "all_athletes": all_athletes,
            "fields": ",".join(sorted(dict.fromkeys(fields), key=lambda k: order.get(k, 0))),
            "expires_on": expires,
            "targets": targets,
            "athletes": [] if all_athletes else athlete_ids,
        }

    def create(self, raw: Mapping[str, Any]) -> AthleteShare:
        self._require_manage()
        data = self.clean(raw)
        targets, athletes = data.pop("targets"), data.pop("athletes")
        share = self.repo.add(AthleteShare(**data, is_active=True))
        self.session.flush()
        self._set_links(share, targets, athletes, initial=True)
        return share

    def update(self, share: AthleteShare, raw: Mapping[str, Any]) -> AthleteShare:
        self._require_manage(share)
        data = self.clean(raw)
        if data["from_member_club_id"] != share.from_member_club_id and not self.is_admin:
            self._require_manage(share)
        targets, athletes = data.pop("targets"), data.pop("athletes")
        self.repo.update(share, data)
        self._set_links(share, targets, athletes, initial=False)
        return share

    def set_active(self, share: AthleteShare, active: bool) -> None:
        self._require_manage(share)
        self.repo.update(share, {"is_active": active})

    def delete(self, share: AthleteShare) -> None:
        if not self.is_admin:
            raise PermissionDenied(f"{SHARE}.delete")
        self.repo.soft_delete(share)

    def _set_links(
        self, share: AthleteShare, targets: Iterable[str], athletes: Iterable[str], *, initial: bool
    ) -> None:
        changes: dict[str, Any] = {}
        for table, col, new in (
            (athlete_share_target, "member_club_id", sorted(targets)),
            (athlete_share_athlete, "athlete_id", sorted(athletes)),
        ):
            old = sorted(
                self.session.scalars(select(table.c[col]).where(table.c.share_id == share.id))
            )
            if old == new:
                continue
            self.session.execute(delete(table).where(table.c.share_id == share.id))
            if new:
                self.session.execute(insert(table), [{"share_id": share.id, col: v} for v in new])
            changes["targets" if col == "member_club_id" else "athletes"] = [old, new]
        if changes:
            record(
                self.session,
                "create" if initial else "update",
                "athlete_share",
                share.id,
                changes=changes,
            )
        self.session.expire(share, ["targets", "athletes"])

    def can_export(self) -> bool:
        """May the table leave as a file? The same right as for the list of athletes."""
        return self.perms.can(EXPORT)

    def log_export(self, table: ShareTable) -> None:
        self.perms.require(EXPORT)
        share, rows = table.share, len(table.rows)
        record(
            self.session,
            "export",
            "athlete_share",
            share.id,
            summary=f"{share.title}: {rows}",
            changes={"fields": [None, [c.key for c in table.columns]]},
        )
        count_export(self.session, rows)


def share_summaries(shares: Sequence[AthleteShare], svc: ShareService) -> list[dict[str, Any]]:
    """Row counts for list pages."""
    return [{"share": s, "count": len(svc.athletes_of(s))} for s in shares]
