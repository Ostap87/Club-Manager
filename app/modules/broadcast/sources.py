"""Where the recipients of a broadcast come from, by the rights of the one who sends.

Every source belongs to a module and is there only for those who may open that module's
own list: the module is on and not hidden from the person, and the person may read what
the source gives away. "Debtors" tells who owes money, "certificate expires" tells about
health, so without the right to payments or to certificates the source is neither
offered nor counted, and a broadcast that uses it does not show whom it reached.

The athletes of a source are always those the person sees in the application (a coach:
of the own member clubs).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.ui import module_hidden
from app.modules.athletes.extensions import TrainingRef
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import CORE, AthleteRepository

ATHLETES, GROUPS, TOURNAMENTS, SEGMENTS = "athletes", "groups", "tournaments", "segments"
KINDS = (GROUPS, ATHLETES, SEGMENTS, TOURNAMENTS)
ALL, DEBTORS, MEDICAL = "all", "debtors", "medical"
MAX_IDS = 2000  # values of one kind in a selection


@dataclass(frozen=True)
class Source:
    module: str
    resources: tuple[str, ...]


# What a kind of selection, or a segment, needs.
SOURCES: dict[str, Source] = {
    ATHLETES: Source("athletes", (CORE,)),
    ALL: Source("athletes", (CORE,)),
    GROUPS: Source("groups", (CORE, "training.group")),
    TOURNAMENTS: Source("competitions", (CORE, "tournament")),
    DEBTORS: Source("membership", (CORE, "membership", "membership.payment")),
    MEDICAL: Source("medical", (CORE, "medical")),
}
SEGMENT_KEYS = (ALL, DEBTORS, MEDICAL)
# These tell something about the people in them: money, health.
SENSITIVE = (DEBTORS, MEDICAL)

Selection = dict[str, list[str]]


def clean(raw: Mapping[str, Any]) -> Selection:
    """A selection as it is stored: every kind, each value once, in the given order."""
    out: Selection = {}
    for kind in KINDS:
        values = raw.get(kind) or []
        if isinstance(values, str):
            values = [values]
        out[kind] = list(dict.fromkeys(str(v).strip()[:26] for v in values if str(v).strip()))
    return out


def empty(selection: Mapping[str, list[str]]) -> bool:
    return not any(selection.get(k) for k in KINDS)


def needs(selection: Mapping[str, list[str]]) -> list[str]:
    """The keys of ``SOURCES`` a selection uses."""
    kinds = [k for k in (ATHLETES, GROUPS, TOURNAMENTS) if selection.get(k)]
    return kinds + [s for s in selection.get(SEGMENTS) or [] if s in SEGMENT_KEYS]


def training_href(training: TrainingRef) -> str | None:
    """``training.action``: the window with the group of this training chosen."""
    key, _, group_id = training.source.partition(":")
    if key != "group" or not group_id:
        return None
    return f"/broadcasts/new?{urlencode({'group': group_id})}"


@dataclass
class Options:
    """What the window offers to the sender."""

    athletes: list[Athlete] = field(default_factory=list)
    groups: list[tuple[str, str, int]] = field(default_factory=list)  # id, name, people
    tournaments: list[tuple[str, str, date]] = field(default_factory=list)
    segments: list[tuple[str, int]] = field(default_factory=list)  # key, people


class Sources:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self._usable: dict[str, bool] = {}
        self._group_names: dict[str, str] | None = None
        self._tournament_names: dict[str, str] | None = None

    # ---- rights -------------------------------------------------------------------------

    def usable(self, key: str) -> bool:
        source = SOURCES.get(key)
        if source is None:
            return False
        if key not in self._usable:
            actor = self.ctx.actor
            self._usable[key] = (
                source.module in registry
                and ModuleAccess(self.session, self.ctx.club_id).is_enabled(
                    source.module, actor.role
                )
                and not module_hidden(self.session, actor, source.module)
                and all(self.perms.can_read(r) for r in source.resources)
            )
        return self._usable[key]

    def allowed(self, selection: Mapping[str, list[str]]) -> bool:
        """The person may use every source of the selection."""
        return all(self.usable(k) for k in needs(selection))

    def seen(self, ids: Iterable[str]) -> list[str]:
        """Those of ``ids`` the person sees."""
        repo = AthleteRepository(self.session, self.ctx)
        found: list[str] = []
        wanted = list(dict.fromkeys(ids))
        for i in range(0, len(wanted), 500):
            stmt = repo.query(include_deleted=False).where(Athlete.id.in_(wanted[i : i + 500]))
            found += self.session.scalars(stmt.with_only_columns(Athlete.id))
        return found

    def exist(self, selection: Mapping[str, list[str]]) -> bool:
        """Everything chosen by its id is there and is the person's to see."""
        athletes, groups = selection.get(ATHLETES) or [], selection.get(GROUPS) or []
        if len(self.seen(athletes)) != len(set(athletes)):
            return False
        if groups:
            known = {g.id for g in self._groups().groups(include_inactive=True)}
            if not set(groups) <= known:
                return False
        chosen = selection.get(TOURNAMENTS) or []
        if chosen:
            svc = self._tournaments()
            return all(self._tournament(svc, i) is not None for i in chosen)
        return True

    # ---- the modules ---------------------------------------------------------------------

    def _groups(self) -> Any:
        from app.modules.groups.service import GroupService

        return GroupService(self.session, self.ctx, self.perms)

    def _tournaments(self) -> Any:
        from app.modules.competitions.service import TournamentService

        return TournamentService(self.session, self.ctx, self.perms)

    def _visible(self) -> list[Athlete]:
        repo = AthleteRepository(self.session, self.ctx)
        return list(
            repo.list(
                repo.query(include_deleted=False)
                .where(Athlete.status != AthleteStatus.LEFT.value)
                .order_by(Athlete.sort_name, Athlete.id)
            )
        )

    def _debtors(self) -> list[Athlete]:
        from app.modules.membership.service import MembershipService

        rows = MembershipService(self.session, self.ctx, self.perms).rows(
            self.ctx.today(), tab="debtors"
        )
        return [r.athlete for r in rows]

    def _medical(self) -> list[Athlete]:
        from app.modules.medical.service import MedicalService

        rows = MedicalService(self.session, self.ctx, self.perms).rows(
            self.ctx.today(), tab="expiring"
        )
        return [r.athlete for r in rows]

    def segment(self, key: str) -> list[Athlete]:
        """The athletes of a segment today; nobody when it is not the person's to use."""
        if not self.usable(key):
            return []
        find: dict[str, Callable[[], list[Athlete]]] = {
            ALL: lambda: [a for a in self._visible() if a.status == AthleteStatus.ACTIVE.value],
            DEBTORS: self._debtors,
            MEDICAL: self._medical,
        }
        return find[key]() if key in find else []

    def group_members(self, group_ids: list[str] | None = None) -> dict[str, tuple[str, set[str]]]:
        """Group id -> (name, ids of those who train there now); all of the person's
        groups without ``group_ids``. A group that is gone is left out."""
        if not self.usable(GROUPS):
            return {}
        svc = self._groups()
        found = {}
        for g in svc.groups(include_inactive=True):
            if group_ids is not None and g.id not in group_ids:
                continue
            found[g.id] = (
                g.name,
                {a.id for _m, a in svc.members(g) if a.status == AthleteStatus.ACTIVE.value},
            )
        return found

    # ---- the window ---------------------------------------------------------------------

    def options(self) -> Options:
        out = Options()
        if self.usable(ATHLETES):
            out.athletes = self._visible()
        if self.usable(GROUPS):
            svc = self._groups()
            groups = svc.groups()
            counts = svc.member_counts([g.id for g in groups])
            out.groups = [(g.id, g.name, counts.get(g.id, 0)) for g in groups]
        if self.usable(TOURNAMENTS):
            out.tournaments = [
                (t.id, t.name, t.starts_on) for t in self._tournaments().list(upcoming=True)
            ]
        out.segments = [(k, len(self.segment(k))) for k in SEGMENT_KEYS if self.usable(k)]
        return out

    # ---- resolving ----------------------------------------------------------------------

    def athlete_ids(self, selection: Mapping[str, list[str]]) -> list[str]:
        """Ids of the athletes of a selection, as they are now. What the person may not
        use gives nobody; callers ask :meth:`allowed` first."""
        found: dict[str, None] = {}
        chosen = selection.get(ATHLETES) or []
        if chosen and self.usable(ATHLETES):
            visible = {a.id for a in self._visible()}
            found.update((i, None) for i in chosen if i in visible)
        if selection.get(GROUPS):
            for _name, ids in self.group_members(selection[GROUPS]).values():
                found.update(dict.fromkeys(sorted(ids)))
        if selection.get(TOURNAMENTS) and self.usable(TOURNAMENTS):
            svc = self._tournaments()
            ids = [t for t in selection[TOURNAMENTS] if self._tournament(svc, t) is not None]
            found.update((r.athlete_id, None) for r in svc.active_registrations(ids))
        for key in selection.get(SEGMENTS) or []:
            found.update((a.id, None) for a in self.segment(key))
        return list(found)

    @staticmethod
    def _tournament(svc: Any, tournament_id: str) -> Any:
        try:
            return svc.get(tournament_id)
        except NotFound:
            return None

    def label(self, t: Translator, selection: Mapping[str, list[str]]) -> str:
        """The selection in words, for the pages and the change log. Names only what the
        person may see; the athletes chosen by hand are counted, not named."""
        parts: list[str] = []
        if selection.get(GROUPS):
            if self._group_names is None:
                found = self._groups().groups(include_inactive=True) if self.usable(GROUPS) else []
                self._group_names = {g.id: g.name for g in found}
            known = self._group_names
            names = [known[i] for i in selection[GROUPS] if i in known]
            gone = len(selection[GROUPS]) - len(names)
            parts += [t.gettext("broadcast.to.group", name=n) for n in names]
            if gone > 0:
                parts.append(t.ngettext("broadcast.to.groups_gone", gone))
        for key in selection.get(SEGMENTS) or []:
            if key in SENSITIVE and not self.usable(key):
                parts.append(t.gettext("broadcast.to.hidden"))
            elif key in SEGMENT_KEYS:
                parts.append(t.gettext(f"broadcast.segment.{key}"))
        if selection.get(TOURNAMENTS):
            if self._tournament_names is None:
                seen = self._tournaments().list() if self.usable(TOURNAMENTS) else []
                self._tournament_names = {one.id: one.name for one in seen}
            for i in selection[TOURNAMENTS]:
                name = self._tournament_names.get(i)
                parts.append(
                    t.gettext("broadcast.to.tournament", name=name)
                    if name is not None
                    else t.gettext("broadcast.to.tournament_gone")
                )
        if selection.get(ATHLETES):
            parts.append(t.ngettext("broadcast.to.athletes", len(selection[ATHLETES])))
        return "; ".join(dict.fromkeys(parts))
