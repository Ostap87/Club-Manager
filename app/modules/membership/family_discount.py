"""The discount of one family: a percent a coach or an administrator gives to athletes who
are a family already (their confirmed relations, the parents' contacts, one cabinet account,
joined by hand).

It is a :class:`DiscountGroup` with a ``percent``: one decision about the people written into
it. Such a group joins nobody, and it is for those people alone: money is given by whoever
may give it, not by a new relation, so a relative who came later has the discount when the
staff saves the percent again. It holds while two of its people are still in one family and in
the club. Of several decisions about a person the last one is in force; taking the discount
away is a decision too (0), so whoever may give it may take it, and an older one does not
come back.

It is one of the discounts :mod:`app.modules.membership.discounts` chooses from when a
membership is issued: never two at once, and the memberships issued before keep their price."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import begin_write, utcnow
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


def typed_percent(value: Decimal) -> str:
    """As a person types it: «7,5»."""
    text = f"{Decimal(value):f}"
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return text.replace(".", ",")


def fmt_percent(value: Decimal) -> str:
    return f"{typed_percent(value)}\u00a0%"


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


def _when(group: DiscountGroup) -> tuple[datetime, str]:
    moment = group.decided_at or group.created_at
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC), group.id)


def decision(
    groups: Iterable[DiscountGroup], family: frozenset[str], athlete_id: str
) -> DiscountGroup | None:
    """The last decision about this person that holds in the family; its percent may be 0."""
    found = [
        g
        for g in groups
        if g.percent is not None and athlete_id in g.athlete_ids and len(family & g.people) > 1
    ]
    return max(found, key=_when) if found else None


def in_force(
    groups: Iterable[DiscountGroup], family: frozenset[str], athlete_id: str
) -> DiscountGroup | None:
    found = decision(groups, family, athlete_id)
    return found if found is not None and found.percent else None


def shown_in_settings(
    given: Sequence[DiscountGroup], families: Iterable[frozenset[str]]
) -> tuple[list[DiscountGroup], set[str]]:
    """The discounts of families for the administrator, and the ids of those that work now.
    Without what was taken away and what a later decision about the same people replaced."""
    works = {g.id for f in families for one in f if (g := in_force(given, f, one)) is not None}
    rows = [
        g
        for g in given
        if g.id in works
        or (g.percent and not any(g.people <= x.people and _when(x) > _when(g) for x in given))
    ]
    return rows, works


@dataclass(frozen=True)
class FamilyDiscount:
    family: frozenset[str]
    group: DiscountGroup | None = None

    @property
    def percent(self) -> Decimal | None:
        return self.group.percent if self.group is not None else None


def discount_for(session: Session, club_id: str, athlete_id: str) -> FamilyDiscount | None:
    """The discount the athlete has now; None: there is none. A club that gave no such
    discount pays one small query for the answer."""
    groups = live_groups(session, club_id)
    if not any(g.percent for g in groups):
        return None
    family = _family_of(session, club_id, athlete_id, groups)
    group = in_force(groups, family, athlete_id)
    return FamilyDiscount(family, group) if group is not None else None


def _family_of(
    session: Session, club_id: str, athlete_id: str, groups: Sequence[DiscountGroup]
) -> frozenset[str]:
    present = present_athletes(session, club_id)
    everybody = club_families(session, club_id, present, groups)
    return next((f for f in everybody if athlete_id in f), frozenset({athlete_id}))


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
    # Somebody of the family has a discount that not all of them have.
    partly: bool = False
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

    def _found(self, athlete_id: str) -> tuple[list[DiscountGroup], frozenset[str]]:
        groups = live_groups(self.session, self.ctx.club_id)
        return groups, _family_of(self.session, self.ctx.club_id, athlete_id, groups)

    def panel(self, athlete: Athlete) -> Panel | None:
        """None when there is nothing to say: no family, or no discount and no right to
        give one."""
        self.perms.require("membership.read")
        can_edit = self.perms.can(RIGHT)
        groups, family = self._found(athlete.id)
        have = {one: in_force(groups, family, one) for one in family}
        mine = have[athlete.id]
        if len(family) < 2 or (mine is None and not can_edit):
            return None
        others = named(self.session, self.ctx, self.perms, family - {athlete.id})
        percents = {g.percent if g is not None else None for g in have.values()}
        percent = mine.percent if mine is not None else None
        return Panel(athlete, percent, len(family), can_edit, len(percents) > 1, others)

    def _hold(self, athlete_id: str) -> tuple[list[DiscountGroup], frozenset[str]]:
        """The decisions and the family, read under a lock: of two people who change the
        discount of one family at once the second sees what the first did."""
        self.perms.require(RIGHT)
        begin_write(self.session)
        athlete = self.athlete(athlete_id)
        _, family = self._found(athlete.id)
        self.session.execute(
            select(Athlete.id)
            .where(Athlete.id.in_(sorted(family)))
            .order_by(Athlete.id)
            .with_for_update()
        )
        self.session.expire_all()
        return self._found(athlete_id)

    def give(self, athlete_id: str, raw: Any) -> Decimal:
        groups, family = self._hold(athlete_id)  # first whether they may, then what they typed
        value = parse_money(raw)
        if value is None or not 0 < value <= 100:
            raise ValidationFailed({"percent": ERR_PERCENT})
        if len(family) < 2:
            raise ValidationFailed({"percent": ERR_ALONE})
        self._decide(groups, family, value)
        return value

    def take(self, athlete_id: str) -> None:
        """Nobody of the family has a discount after this, nor gets one back with a relative
        who returns to the club."""
        groups, family = self._hold(athlete_id)
        if any(g.percent and g.people & family for g in groups):
            self._decide(groups, family, Decimal(0))

    def _decide(self, groups: list[DiscountGroup], family: frozenset[str], value: Decimal) -> None:
        present = present_athletes(self.session, self.ctx.club_id)
        # Those that are about this family alone; whoever left the club is no other family.
        own = sorted(
            (
                g
                for g in groups
                if g.percent is not None and g.people & family and g.people & present <= family
            ),
            key=_when,
        )
        # The last word is already this one: nothing is written, not even to the log.
        if (
            own
            and own[-1].percent == value
            and all(decision(groups, family, one) is own[-1] for one in family)
        ):
            return
        if own:
            group = self.groups.update(own[-1], {"percent": value, "decided_at": utcnow()})
        else:
            name = get_translator(get_settings().default_locale).gettext("membership.family.title")
            group = self.groups.add(
                DiscountGroup(
                    name=name,
                    basis=DiscountBasis.FAMILY.value,
                    percent=value,
                    decided_at=utcnow(),
                )
            )
            self.session.flush()
        for one in sorted(family - group.people):
            group.member_rows.append(
                self.members.add(DiscountMember(group_id=group.id, athlete_id=one))
            )
        for older in own[:-1]:
            if older.percent:
                self.groups.update(older, {"percent": Decimal(0)})
        self.session.flush()


def panel_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The block on the family's page of the staff; empty: no block."""
    panel = FamilyDiscountService(session, ctx, PermissionService(session, ctx.actor)).panel(
        athlete
    )
    if panel is None:
        return {}
    return {"p": panel, "percent": fmt_percent, "typed": typed_percent}


# ---- the cabinet -----------------------------------------------------------------------------


def card(session: Session, club_id: str, athlete: Athlete, _today: date) -> dict[str, Any] | None:
    found = discount_for(session, club_id, athlete.id)
    if found is None or found.percent is None:
        return None
    return {"percent": fmt_percent(found.percent), "value": found.percent}


def _out(shown: Mapping[str, Any]) -> dict[str, Any]:
    if shown.get("parents_pay"):  # a minor's own cabinet: the same rule as for the debt
        return {"parents_pay": True}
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
