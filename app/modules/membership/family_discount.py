"""The discount of one family: a percent a coach or an administrator gives to athletes who
are a family already (their confirmed relations, the parents' contacts, one cabinet account,
joined by hand).

It is a :class:`DiscountGroup` with a ``percent``. Such a group joins nobody: it holds only
while at least two of the people it was given to are still in one family and in the club, and
then it is the discount of that whole family, a child who came later too (who is written
into it when the staff saves the percent again). When the relation
ends or the people leave, nothing of it is offered or shown.

It is one of the discounts :mod:`app.modules.membership.discounts` chooses from when a
membership is issued: never two at once, and the memberships issued before keep their price."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import begin_write
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.money import parse_money
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.extensions import PORTAL_PAYMENT, PortalCard
from app.modules.athletes.family import families, family_links, present_athletes
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import CONTACTS
from app.modules.membership.models import DiscountBasis, DiscountGroup, DiscountMember

RIGHT = "membership.update"
ERR_PERCENT = "membership.error.percent"
ERR_ALONE = "membership.error.family_alone"


def fmt_percent(value: Decimal) -> str:
    text = f"{Decimal(value):f}"
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return f"{text.replace('.', ',')}\u00a0%"


# ---- who and how much ------------------------------------------------------------------------


def live_groups(session: Session, club_id: str) -> list[DiscountGroup]:
    stmt = select(DiscountGroup).where(
        DiscountGroup.club_id == club_id, DiscountGroup.deleted_at.is_(None)
    )
    return list(session.scalars(stmt))


def club_families(
    session: Session, club_id: str, present: set[str], groups: Iterable[DiscountGroup]
) -> list[frozenset[str]]:
    """The families of the club among ``present``, two people or more in each."""
    links = family_links(session, club_id)
    links += [
        (athlete_id, f"joined:{g.id}")
        for g in groups
        if g.basis == DiscountBasis.FAMILY.value and g.percent is None
        for athlete_id in g.athlete_ids
    ]
    return families(links, present)


def held(groups: Iterable[DiscountGroup], family: frozenset[str]) -> list[DiscountGroup]:
    """The discounts this family has, the largest first."""
    found = [g for g in groups if g.percent is not None and len(family & set(g.athlete_ids)) > 1]
    return sorted(found, key=lambda g: (-Decimal(g.percent or 0), g.id))


@dataclass(frozen=True)
class FamilyDiscount:
    family: frozenset[str]
    group: DiscountGroup | None = None

    @property
    def percent(self) -> Decimal | None:
        return self.group.percent if self.group is not None else None


def discount_for(session: Session, club_id: str, athlete_id: str) -> FamilyDiscount | None:
    """The discount in force for the athlete's family; None: there is none. A club that gave
    no such discount pays one small query for the answer."""
    groups = live_groups(session, club_id)
    if all(g.percent is None for g in groups):
        return None
    found = _family_of(session, club_id, athlete_id, groups)
    return found if found.group is not None else None


def _family_of(
    session: Session, club_id: str, athlete_id: str, groups: Sequence[DiscountGroup]
) -> FamilyDiscount:
    present = present_athletes(session, club_id)
    everybody = club_families(session, club_id, present, groups)
    family = next((f for f in everybody if athlete_id in f), frozenset({athlete_id}))
    return FamilyDiscount(family, next(iter(held(groups, family)), None))


def named(
    session: Session, ctx: ClubContext, perms: PermissionService, ids: Iterable[str]
) -> list[Athlete]:
    """Those of a family whom the viewer may see; nobody without the right to the contacts
    the family is found by."""
    if not perms.can_read(CONTACTS):
        return []
    stmt = select(Athlete).where(
        Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None), Athlete.id.in_(list(ids))
    )
    return list(session.scalars(scoped(stmt, ctx).order_by(Athlete.sort_name)))


# ---- the staff -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Panel:
    athlete: Athlete
    percent: Decimal | None
    people: int
    can_edit: bool
    # The rest of the family whom the viewer may see; the others are only a number.
    others: list[Athlete] = field(default_factory=list)

    @property
    def hidden(self) -> int:
        return self.people - 1 - len(self.others)


class _Groups(TenantRepository[DiscountGroup]):
    model = DiscountGroup


class _Members(TenantRepository[DiscountMember]):
    model = DiscountMember


class FamilyDiscountService:
    """Whoever may correct memberships gives the discount to the family of an athlete they
    may see. It is for the whole family, also for those who train with another coach."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.groups = _Groups(session, ctx)
        self.members = _Members(session, ctx)

    def athlete(self, athlete_id: str) -> Athlete:
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id == athlete_id,
        )
        found: Athlete | None = self.session.scalar(scoped(stmt, self.ctx))
        if found is None:
            raise NotFound(f"Athlete {athlete_id}")
        return found

    def _found(self, athlete_id: str) -> tuple[list[DiscountGroup], FamilyDiscount]:
        groups = live_groups(self.session, self.ctx.club_id)
        return groups, _family_of(self.session, self.ctx.club_id, athlete_id, groups)

    def panel(self, athlete: Athlete) -> Panel | None:
        """None when there is nothing to say: no family, or no discount and no right to
        give one."""
        self.perms.require("membership.read")
        can_edit = self.perms.can(RIGHT)
        _, found = self._found(athlete.id)
        if len(found.family) < 2 or (found.group is None and not can_edit):
            return None
        others = named(self.session, self.ctx, self.perms, found.family - {athlete.id})
        return Panel(athlete, found.percent, len(found.family), can_edit, others)

    def _hold(self, athlete_id: str) -> tuple[list[DiscountGroup], frozenset[str]]:
        """The discounts and the family, read under a lock: of two people who change the
        discount of one family at once the second sees what the first did."""
        self.perms.require(RIGHT)
        begin_write(self.session)
        athlete = self.athlete(athlete_id)
        _, found = self._found(athlete.id)
        ids = sorted(found.family)
        self.session.execute(
            select(Athlete.id).where(Athlete.id.in_(ids)).order_by(Athlete.id).with_for_update()
        )
        self.session.expire_all()
        groups, found = self._found(athlete_id)
        return held(groups, found.family), found.family

    def give(self, athlete_id: str, raw: Any) -> Decimal:
        have, family = self._hold(athlete_id)  # first whether they may, then what they typed
        value = parse_money(raw)
        if value is None or not 0 < value <= 100:
            raise ValidationFailed({"percent": ERR_PERCENT})
        if len(family) < 2:
            raise ValidationFailed({"percent": ERR_ALONE})
        # One that also serves people who are no longer of this family stays with them.
        own = next((g for g in have if set(g.athlete_ids) <= family), None)
        for group in have:
            if group is not own:
                self._leave(group, family)
        if own is None:
            name = get_translator(get_settings().default_locale).gettext("membership.family.title")
            own = self.groups.add(
                DiscountGroup(name=name, basis=DiscountBasis.FAMILY.value, percent=value)
            )
            self.session.flush()
        elif own.percent != value:
            self.groups.update(own, {"percent": value})
        for athlete_id_ in sorted(family - set(own.athlete_ids)):
            own.member_rows.append(
                self.members.add(DiscountMember(group_id=own.id, athlete_id=athlete_id_))
            )
        self.session.flush()
        return value

    def take(self, athlete_id: str) -> None:
        have, family = self._hold(athlete_id)
        for group in have:
            self._leave(group, family)
        self.session.flush()

    def _leave(self, group: DiscountGroup, family: frozenset[str]) -> None:
        # Those who left the club do not keep it alive: it would come back with them.
        present = present_athletes(self.session, self.ctx.club_id)
        if len((set(group.athlete_ids) - family) & present) < 2:
            self.groups.soft_delete(group)
            return
        for row in group.member_rows:
            if row.deleted_at is None and row.athlete_id in family:
                self.members.soft_delete(row)


def panel_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The block on the family's page of the staff; empty: no block."""
    panel = FamilyDiscountService(session, ctx, PermissionService(session, ctx.actor)).panel(
        athlete
    )
    return {"p": panel, "percent": fmt_percent} if panel is not None else {}


# ---- the cabinet -----------------------------------------------------------------------------


def card(session: Session, club_id: str, athlete: Athlete, _today: date) -> dict[str, Any] | None:
    found = discount_for(session, club_id, athlete.id)
    if found is None or found.percent is None:
        return None
    return {"percent": fmt_percent(found.percent), "value": found.percent}


def _out(shown: Mapping[str, Any]) -> dict[str, Any]:
    return {"percent": str(shown["value"])}


CARD = PortalCard(
    key="family_discount",
    label_key="membership.family.title",
    template="membership/_portal_family.html",
    context=card,
    icon="users",
    order=32,
    section=PORTAL_PAYMENT,
    out=_out,
)
