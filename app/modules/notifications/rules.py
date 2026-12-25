"""Reminder rule evaluation: which occasions a rule reports on a given day.

Each kind returns :class:`Item` s (one per athlete / tournament / custom date). Source
modules (competitions, medical, insurance, membership, equipment, profiles) are imported
lazily and only when installed and enabled for the club, so a disabled module simply yields nothing.
Recipient visibility is applied later, per recipient, from ``Item.member_club_id``.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import has_disciplines
from app.modules.notifications import clubs
from app.modules.notifications.models import ReminderRule, RuleKind

# Kind -> module that must be installed and enabled for the club.
SOURCE_MODULE: dict[str, str] = {
    RuleKind.TOURNAMENT_UPCOMING: "competitions",
    RuleKind.MEDICAL_EXPIRING: "medical",
    RuleKind.INSURANCE_EXPIRING: "insurance",
    RuleKind.MEMBERSHIP_EXPIRING: "membership",
    RuleKind.MEMBERSHIP_DEBT: "membership",
    RuleKind.RESULT_ADDED: "competitions",
    RuleKind.TEAM_DEPARTURE: "teams",
    RuleKind.EQUIPMENT_RETURN: "equipment",
}
KINDS = tuple(k.value for k in RuleKind)
# Kinds whose items concern a particular athlete (visibility applies per recipient).
ATHLETE_KINDS = frozenset(
    {
        RuleKind.BIRTHDAY,
        RuleKind.MEDICAL_EXPIRING,
        RuleKind.INSURANCE_EXPIRING,
        RuleKind.MEMBERSHIP_EXPIRING,
        RuleKind.MEMBERSHIP_DEBT,
        RuleKind.RESULT_ADDED,
        RuleKind.EQUIPMENT_RETURN,
    }
)

# Kind -> RBAC resources a coach must be able to read to set up or receive it (the
# permission matrix applies to reminders exactly as to the pages they summarize).
_CORE = "athlete.core"
KIND_RESOURCES: dict[str, tuple[str, ...]] = {
    RuleKind.BIRTHDAY: (_CORE,),
    RuleKind.TOURNAMENT_UPCOMING: ("tournament",),
    RuleKind.MEDICAL_EXPIRING: (_CORE, "medical"),
    RuleKind.INSURANCE_EXPIRING: (_CORE, "athlete.insurance"),
    RuleKind.MEMBERSHIP_EXPIRING: (_CORE, "membership"),
    RuleKind.MEMBERSHIP_DEBT: (_CORE, "membership", "membership.payment"),
    RuleKind.RESULT_ADDED: (_CORE, "athlete.results"),
    RuleKind.TEAM_DEPARTURE: ("team",),
    RuleKind.EQUIPMENT_RETURN: (_CORE, "equipment.item", "equipment.issue"),
    RuleKind.CUSTOM: (),
    # Not rule kinds: notices of other modules that go through the delivery queue. The
    # recipient's right is asked again right before sending, like for a rule's kind.
    "cabinet_message": ("message",),  # delivery.MESSAGE_KIND, the messages module
    "absence_notice": ("attendance",),  # delivery.ABSENCE_KIND, the absence module
    "absence_withdrawn": ("attendance",),  # delivery.ABSENCE_BACK_KIND, the same
    "tournament_request": ("tournament",),  # delivery.REQUEST_KIND, competitions
    "family_request": (_CORE,),  # delivery.FAMILY_KIND, the family module
    "summary_monthly": ("summary",),  # the monthly letter of the summary module
}
# Kind -> an element of the interface the administrator may hide from a coach: what it shows
# is then not told by a reminder either (``membership.service.UI_DEBTORS``).
KIND_UI: dict[str, str] = {RuleKind.MEMBERSHIP_DEBT: "ui:membership.tab.debtors"}
# Kinds only an administrator receives: a recipient who is no longer one gets nothing,
# whatever channel it was queued for (the role is asked again right before sending).
STORAGE_LOW = "storage_low"  # before 1.5.0; now PROGRAM_TROUBLE
TRASH_PURGE_SOON = "trash_purge_soon"  # :mod:`.trash_notice`
RETURN_QUEUED = "group_return_queued"  # :mod:`.return_notice`
APPOINTER_LEFT = "appointer_left"  # :mod:`.appointees_notice`
PAYMENT_DETAILS = "payment_details"  # :mod:`.payment_details_notice`
PROGRAM_TROUBLE = "program_trouble"  # the attention module (``troubles``)
ADMIN_KINDS = frozenset(
    {
        STORAGE_LOW,
        TRASH_PURGE_SOON,
        RETURN_QUEUED,
        APPOINTER_LEFT,
        PAYMENT_DETAILS,
        PROGRAM_TROUBLE,
    }
)
# The super-administrator's alone, written straight to his in-app list, never queued in a
# club's delivery log: :mod:`.admin_contact_notice`.
ADMIN_CONTACT = "admin_contact"


# The largest "days before" of a rule.
MAX_DAYS = 365
# The "day" of an occasion that has none of its own: it is told once, whenever it is found.
ONCE = date.min
# A thing to return: before its day, and after it (an occasion of its own).
EQUIPMENT_TYPES = ("equipment_issue", "equipment_overdue")
# What one look at the rules keeps between them (see due_items).
Memo = dict[Any, Any]


@dataclass
class Item:
    entity_type: str
    entity_id: str
    occasion: date
    context: dict[str, Any] = field(default_factory=dict)
    athlete_id: str | None = None
    member_club_id: str | None = None  # of the athlete; None = not athlete data
    path: str | None = None  # deep link inside the app
    admins_only: bool = False  # no member club to check a coach against
    # The occasion does not depend on the rule's "days before": every rule of the kind
    # finds it, so a recipient is told once, whichever rule comes first.
    any_rule: bool = False
    # After this day the reminder says nothing any more (the tournament has begun); empty:
    # it matters also later (a debt, a certificate that ended).
    last_day: date | None = None

    def once_per(self, rule: ReminderRule) -> str:
        """What a recipient is told once per: the rule, or the kind of rule."""
        return rule.kind if self.any_rule else rule.id

    def key_parts(self, rule: ReminderRule) -> tuple[object, ...]:
        """The occasion in a dedup key; the channel and the recipient follow."""
        return (self.once_per(rule), self.entity_type, self.entity_id, self.occasion)

    def same_told(self, rule: ReminderRule) -> Iterator[tuple[object, ...]]:
        """The ``key_parts`` the same debt would have had with another number of days in the
        rule: a debt told before the days were changed is not told again after it. Made one
        by one: there are many, and mostly the key itself settles it."""
        if self.entity_type != "membership_debt":
            return
        from app.modules.membership.domain import shift

        start = shift(self.occasion, -rule.days_before)
        for n in range(MAX_DAYS + 1):
            if n != rule.days_before:
                yield (*self.key_parts(rule)[:-1], shift(start, n))

    def other_days(self, rule: ReminderRule, today: date) -> Iterator[tuple[object, ...]]:
        """The ``key_parts`` this occasion would have had on any day within a year: the
        reminder of a tournament, a certificate, a thing whose day was changed since."""
        if self.any_rule and self.occasion == ONCE:
            return
        names = [(self.once_per(rule), self.entity_type)]
        if self.entity_type in EQUIPMENT_TYPES:  # overdue now, or not any more
            names = [(rule.id, EQUIPMENT_TYPES[0]), (rule.kind, EQUIPMENT_TYPES[1])]
        for n in range(-MAX_DAYS, MAX_DAYS + 1):
            for once, entity_type in names:
                yield (once, entity_type, self.entity_id, today + timedelta(days=n))


def source_available(session: Session, club_id: str, kind: str) -> bool:
    module = SOURCE_MODULE.get(kind)
    if module is None:
        return True
    return module in registry and ModuleAccess(session, club_id).is_enabled(module)


def hidden_kinds(session: Session, club_id: str) -> tuple[str, ...]:
    """The kinds of the modules that are off: the settings pages do not offer them."""
    access = ModuleAccess(session, club_id)  # one for all: it reads the switches once
    return tuple(
        k
        for k in KINDS
        if (module := SOURCE_MODULE.get(RuleKind(k))) is not None
        and not (module in registry and access.is_enabled(module))
    )


def birthday_on(birth: date, day: date) -> bool:
    """True when ``day`` is the birthday; Feb 29 birthdays are on Feb 28 in common years."""
    if birth.month == 2 and birth.day == 29 and not calendar.isleap(day.year):
        return day.month == 2 and day.day == 28
    return (birth.month, birth.day) == (day.month, day.day)


def _athletes(rule: ReminderRule, *, left: bool = False, only: str | None = None) -> Select[Any]:
    """The athletes the rule is about; ``left``: also those who left the club; ``only``:
    this one, if the rule is about them."""
    # A rule limited to a member club reports on nobody while that club is deleted or
    # switched off; a rule for all clubs skips the athletes of a switched-off club and
    # keeps those of a deleted one, who are "without a club" (see :mod:`.clubs`).
    stmt = select(Athlete).where(
        Athlete.club_id == rule.club_id,
        Athlete.deleted_at.is_(None),
        clubs.scope(Athlete.member_club_id, rule.member_club_id),
    )
    if not left:
        stmt = stmt.where(Athlete.status != AthleteStatus.LEFT.value)
    if rule.discipline_id:
        stmt = stmt.where(has_disciplines([rule.discipline_id]))
    if only is not None:
        stmt = stmt.where(Athlete.id == only)
    return fresh(stmt)


def fresh(stmt: Select[Any]) -> Select[Any]:
    """Reads the rows anew: one session sends a whole queue, and what was changed meanwhile
    must be seen."""
    return stmt.execution_options(populate_existing=True)


def _athlete_item(
    a: Athlete,
    entity_type: str,
    entity_id: str,
    occasion: date,
    any_rule: bool = False,
    last_day: date | None = None,
    **ctx: Any,
) -> Item:
    return Item(
        entity_type=entity_type,
        entity_id=entity_id,
        occasion=occasion,
        context={"name": a.short_name, **ctx},
        athlete_id=a.id,
        member_club_id=a.member_club_id,
        path=f"/athletes/{a.id}",
        any_rule=any_rule,
        last_day=last_day,
    )


# ---- kinds ------------------------------------------------------------------------------------
#
# Every kind answers two questions with the same query, so that they never disagree: what is
# due on the day ``target`` (the scan), and, with ``target`` None, what there is now about
# ``only`` one athlete, tournament or departure whatever its day (``items_now``, asked right
# before a reminder is sent).


def _birthday(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    def days_of(birth: date) -> list[date]:
        if target is not None:
            return [target] if birthday_on(birth, target) else []
        # The nearest one (yesterday's may be caught up) and the one the rule looks at.
        near = (today + timedelta(days=n) for n in range(-1, MAX_DAYS + 1))
        found = [next(day for day in near if birthday_on(birth, day))]
        ahead = today + timedelta(days=rule.days_before)
        return found + [ahead] * (ahead not in found and birthday_on(birth, ahead))

    items = [
        _athlete_item(
            a,
            "athlete",
            a.id,
            day,
            last_day=day,
            age=day.year - a.birth_date.year,
            days=(day - today).days,
            on=day,
        )
        for a in session.scalars(_athletes(rule, only=only))
        for day in days_of(a.birth_date)
    ]
    # Users who entered a date of birth in their profile (club-wide rules only).
    if (
        not rule.member_club_id
        and not rule.discipline_id
        and "profiles" in registry
        and ModuleAccess(session, rule.club_id).is_enabled("profiles")
    ):
        from app.core.models import STAFF_ROLES, User, UserClub
        from app.modules.profiles.models import UserProfile

        people = (
            select(User, UserProfile)
            .join(UserProfile, UserProfile.user_id == User.id)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == rule.club_id,
                UserClub.role.in_(STAFF_ROLES),
                # The super-administrator is nobody else's to see (roles.md §10.7.3).
                User.is_superadmin.is_(False),
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                UserProfile.deleted_at.is_(None),
                UserProfile.birth_date.is_not(None),
            )
        )
        if only is not None:
            people = people.where(User.id == only)
        for user, profile in session.execute(fresh(people)):
            for day in days_of(profile.birth_date):
                items.append(
                    Item(
                        entity_type="user",
                        entity_id=user.id,
                        occasion=day,
                        context={
                            "name": user.display_name,
                            "age": None,
                            "days": (day - today).days,
                            "on": day,
                        },
                        path=f"/coaches/{user.id}",
                        last_day=day,
                    )
                )
    return items


def _tournaments(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    from app.modules.competitions.models import Registration, Tournament

    stmt = select(Tournament).where(
        Tournament.club_id == rule.club_id,
        Tournament.deleted_at.is_(None),
        Tournament.starts_on == target if target is not None else Tournament.id == only,
    )
    if rule.member_club_id or rule.discipline_id:
        regs = (
            select(Registration.tournament_id)
            .join(Athlete, Athlete.id == Registration.athlete_id)
            .where(
                Registration.deleted_at.is_(None),
                Athlete.deleted_at.is_(None),
                # Whose entries make a tournament the rule's business: as in _athletes.
                clubs.scope(Athlete.member_club_id, rule.member_club_id),
            )
        )
        if rule.discipline_id:
            regs = regs.where(Registration.discipline_id == rule.discipline_id)
        stmt = stmt.where(Tournament.id.in_(regs))
    items = []
    for t in session.scalars(fresh(stmt)):
        count = session.scalar(
            select(func.count(Registration.id)).where(
                Registration.tournament_id == t.id, Registration.deleted_at.is_(None)
            )
        )
        items.append(
            Item(
                entity_type="tournament",
                entity_id=t.id,
                occasion=t.starts_on,
                context={
                    "name": t.name,
                    "on": t.starts_on,
                    "location": t.location or "",
                    "days": (t.starts_on - today).days,
                    "registered": int(count or 0),
                },
                path=f"/tournaments/{t.id}",
                last_day=t.starts_on,
            )
        )
    return items


def _medical(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    from app.modules.medical.domain import current_by_athlete
    from app.modules.medical.models import MedicalCertificate

    athletes = {a.id: a for a in session.scalars(_athletes(rule, only=only))}
    certs = session.scalars(
        fresh(
            select(MedicalCertificate).where(
                MedicalCertificate.club_id == rule.club_id,
                MedicalCertificate.deleted_at.is_(None),
                MedicalCertificate.athlete_id.in_(athletes),
            )
        )
    )
    return [
        _athlete_item(
            athletes[aid],
            "medical_certificate",
            c.id,
            c.valid_until,
            until=c.valid_until,
            days=(c.valid_until - today).days,
        )
        for aid, c in current_by_athlete(certs).items()
        if target is None or c.valid_until == target
    ]


def _insurance(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    from app.modules.insurance.models import InsurancePolicy

    athletes = {a.id: a for a in session.scalars(_athletes(rule, only=only))}
    latest: dict[str, InsurancePolicy] = {}
    stmt = select(InsurancePolicy).where(
        InsurancePolicy.club_id == rule.club_id,
        InsurancePolicy.deleted_at.is_(None),
        # One bought for a tournament reminds of nothing and hides no general one.
        InsurancePolicy.is_general(),
        InsurancePolicy.athlete_id.in_(athletes),
    )
    for p in session.scalars(fresh(stmt)):
        cur = latest.get(p.athlete_id)
        if cur is None or p.valid_until > cur.valid_until:
            latest[p.athlete_id] = p
    return [
        _athlete_item(
            athletes[aid],
            "insurance_policy",
            p.id,
            p.valid_until,
            until=p.valid_until,
            days=(p.valid_until - today).days,
            provider=p.provider,
        )
        for aid, p in latest.items()
        if target is None or p.valid_until == target
    ]


def _memberships(
    session: Session, rule: ReminderRule, today: date, only: str | None = None
) -> tuple[dict[str, Athlete], dict[str, Any]]:
    """The rule's athletes and the current membership of each. Without those whose next
    membership is issued already, or has not begun: they have renewed, there is nothing to
    remind of."""
    from app.modules.membership.models import Membership
    from app.modules.membership.service import pick_current

    athletes = {a.id: a for a in session.scalars(_athletes(rule, only=only))}
    rows = session.scalars(
        fresh(
            select(Membership).where(
                Membership.club_id == rule.club_id,
                Membership.deleted_at.is_(None),
                Membership.athlete_id.in_(athletes),
            )
        )
    )
    found = pick_current(rows, today)
    return athletes, {
        a: m for a, (m, ahead) in found.items() if not ahead and m.start_date <= today
    }


def _membership_expiring(
    session: Session,
    rule: ReminderRule,
    today: date,
    target: date | None,
    only: str | None = None,
    memo: Memo | None = None,
) -> list[Item]:
    """A membership ends on the rule's day (its last day with the freeze periods: the
    entered end date plus the frozen days), or runs out of trainings: two or fewer are
    left, or none. The last two do not wait for the rule's day: each is an occasion of
    its own, told once (per membership, kind and number of trainings: no day that a
    sheet filled in late could move) by whichever rule of this kind is checked next,
    while it is fresh. A membership that is used up is not also reported by its date.

    Around a freeze (``membership.domain.expiry_due``): when every freeze has a last day
    the end is certain, so the reminder goes out on its day also when that day is
    frozen, and says until when the membership is frozen. A freeze without a last day,
    running or still to come, makes it silent: nobody knows the end, and it moves every
    day. Once the latest freeze is over and fewer days are left than the rule asks for,
    the reminder is sent then, however long ago the freeze ended: the occasion is the
    last day, so a recipient is told once per membership and last day by this rule, and
    not again what was told on its day.

    Counting the trainings reads attendance, so rules with the same athletes share the
    count through ``memo``."""
    from app.modules.membership.domain import ends_on, expiry_due, frozen_now, spans
    from app.modules.membership.trainings import occasion, usage_of

    athletes, current = _memberships(session, rule, today, only)
    shared = ("membership.usage", rule.club_id, rule.member_club_id, rule.discipline_id)
    if memo is not None and shared in memo:
        usage = memo[shared]
    else:
        usage = usage_of(session, rule.club_id, current.values())
        if memo is not None:
            memo[shared] = usage
    items = []
    for aid, m in current.items():
        used = usage.get(m.id)
        ends = ends_on(m, today)
        about = {"until": ends, "days": (ends - today).days, "plan": m.plan.name}
        if target is not None:
            due = expiry_due(m.end_date, spans(m), today, (target - today).days)
        else:  # the last day, unless a freeze without an end hides it
            due = None if any(s.end is None for s in spans(m)) else ends
        if due is not None and not (used is not None and used.spent):
            frozen = frozen_now(m, today)
            extra = {"frozen_until": frozen.end} if frozen and frozen.end else {}
            items.append(_athlete_item(athletes[aid], "membership", m.id, due, **about, **extra))
        # A reminder that waits already may be about what is no news any more.
        found = occasion(m, used, today, old=target is None)
        if found is not None:
            items.append(
                _athlete_item(
                    athletes[aid],
                    f"membership_{found.key}",
                    m.id,
                    ONCE,
                    any_rule=True,
                    left=found.left,
                    **about,
                )
            )
    return items


# A debt reminder that could not go out on its day (the membership was entered later,
# the debt appeared after the price was corrected) still goes out this many days after.
DEBT_LATE_DAYS = 31


def _membership_debt(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    """A membership is not paid in full ``days_before`` days after its start ("days
    before" means days after the start for this kind). The day is the occasion, so it
    is told once; found up to ``DEBT_LATE_DAYS`` days after that day it is still told
    (once: the occasion stays that day), so a membership entered late is not missed.
    The sum named is everything the person owes, by currency: also for the earlier
    memberships, whose debt stays when the next one is issued, and also after the
    athlete left the club. One reminder a person: about the latest membership that is
    due (``debt_due``: not before the day the rule was switched on). Without ``target``: an
    item for every unpaid membership of the athlete, the latest first."""
    # Somebody who left still owes what they owe.
    athletes = {a.id: a for a in session.scalars(_athletes(rule, left=True, only=only))}
    items = []
    for aid, debts in _debts(session, rule.club_id, athletes).items():
        for m, _owed in debts:
            if target is None:
                items.append(_debt_item(rule, athletes[aid], m, debts))
            elif debt_due(rule, m.start_date, today):
                items.append(_debt_item(rule, athletes[aid], m, debts))
                break
    return items


def debt_due(rule: ReminderRule, start: date, today: date) -> bool:
    """Whether the rule reminds today of a debt for a membership that began on ``start``.

    The reminder day (``days_before`` days after the start) has come, not more than
    ``DEBT_LATE_DAYS`` ago, and is not earlier than ``effective_from``. The reminder day
    decides, not the day of the entry: a membership entered late, or whose price was
    corrected, is told when its reminder day is the rule's first day or later. One entered
    today with an old start, whose reminder day was before the rule was switched on, is a
    missed one like the others of that time and is not told."""
    late = (today - start).days - rule.days_before
    if not 0 <= late <= DEBT_LATE_DAYS:
        return False
    return rule.effective_from is None or today - timedelta(days=late) >= rule.effective_from


def _debts(session: Session, club_id: str, athlete_ids: Iterable[str]) -> dict[str, list[Any]]:
    """What these people owe now, by the money rules of the membership module."""
    from app.modules.membership.models import Membership
    from app.modules.membership.service import debts_by_athlete

    return debts_by_athlete(
        session.scalars(
            fresh(
                select(Membership).where(
                    Membership.club_id == club_id,
                    Membership.deleted_at.is_(None),
                    Membership.athlete_id.in_(athlete_ids),
                )
            )
        )
    )


def _debt_item(rule: ReminderRule, athlete: Athlete, m: Any, debts: list[Any]) -> Item:
    from app.modules.membership.domain import shift
    from app.modules.membership.service import money_text, totals

    return _athlete_item(
        athlete,
        "membership_debt",
        m.id,
        shift(m.start_date, rule.days_before),
        debt=money_text(totals(debts)),
        plan=m.plan.name,
    )


def _team_departure(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    from app.modules.teams.models import MemberStatus, Team, TeamLeg, TeamMember, TeamStatus

    stmt = select(Team).where(
        Team.club_id == rule.club_id,
        Team.deleted_at.is_(None),
        Team.starts_on == target if target is not None else Team.id == only,
        Team.starts_on.is_not(None),
        Team.status.not_in((TeamStatus.CANCELLED.value, TeamStatus.FINISHED.value)),
        # The team of a switched-off member club departs without a reminder; the team of
        # a deleted one is a team without a club (administrators still hear of it).
        clubs.scope(Team.member_club_id, rule.member_club_id),
    )
    if rule.discipline_id:
        stmt = stmt.where(Team.discipline_id == rule.discipline_id)
    items = []
    for team in session.scalars(fresh(stmt)):
        assert team.starts_on is not None
        going = session.scalar(
            select(func.count(TeamMember.id)).where(
                TeamMember.team_id == team.id,
                TeamMember.deleted_at.is_(None),
                TeamMember.status.not_in(
                    (MemberStatus.DECLINED.value, MemberStatus.WITHDRAWN.value)
                ),
            )
        )
        departure = session.scalar(
            select(func.min(TeamLeg.starts_at)).where(
                TeamLeg.team_id == team.id, TeamLeg.deleted_at.is_(None)
            )
        )
        items.append(
            Item(
                entity_type="team",
                entity_id=team.id,
                occasion=team.starts_on,
                context={
                    "name": team.name,
                    "on": team.starts_on,
                    "destination": team.destination or "",
                    "days": (team.starts_on - today).days,
                    "members": int(going or 0),
                    "departure": departure.strftime("%d.%m.%Y %H:%M") if departure else "",
                },
                # Coaches receive it only for teams of their own member clubs.
                member_club_id=team.member_club_id,
                admins_only=team.member_club_id is None,
                path=f"/teams/{team.id}",
                last_day=team.starts_on,
            )
        )
    return items


def _equipment_return(
    session: Session, rule: ReminderRule, today: date, target: date | None, only: str | None = None
) -> list[Item]:
    """A thing of the club is to be returned on the rule's day, or its day has passed and
    it is still with the athlete. The overdue return does not wait for the rule's day: it
    is an occasion of its own, told once per issue and day of return (a return put off and
    missed again is told again) by whichever rule of this kind is checked next. An athlete
    who left the club is reminded too: the thing is still the club's."""
    from app.modules.equipment.models import EquipmentIssue, EquipmentItem

    athletes = {a.id: a for a in session.scalars(_athletes(rule, left=True, only=only))}
    stmt = (
        select(EquipmentIssue, EquipmentItem)
        .join(EquipmentItem, EquipmentItem.id == EquipmentIssue.item_id)
        .where(
            EquipmentIssue.club_id == rule.club_id,
            EquipmentIssue.deleted_at.is_(None),
            EquipmentIssue.returned_on.is_(None),
            or_(EquipmentIssue.due_on == target, EquipmentIssue.due_on < today)
            if target is not None
            else EquipmentIssue.athlete_id == only,
        )
        .order_by(EquipmentIssue.due_on, EquipmentIssue.id)
    )
    items = []
    for issue, thing in session.execute(fresh(stmt)):
        athlete = athletes.get(issue.athlete_id)
        if athlete is None:
            continue
        overdue = issue.due_on < today
        items.append(
            _athlete_item(
                athlete,
                EQUIPMENT_TYPES[overdue],
                issue.id,
                issue.due_on,
                any_rule=overdue,
                last_day=None if overdue else issue.due_on,
                item=" ".join(p for p in (thing.name, thing.size) if p),
                until=issue.due_on,
                days=(issue.due_on - today).days,
                overdue=overdue,
            )
        )
    return items


def _custom(
    _session: Session,
    rule: ReminderRule,
    today: date,
    target: date | None,
    _only: str | None = None,
) -> list[Item]:
    if rule.custom_date is None or (target is not None and rule.custom_date != target):
        return []
    return [
        Item(
            entity_type="reminder_rule",
            entity_id=rule.id,
            occasion=rule.custom_date,
            context={
                "text": rule.custom_text or rule.name,
                "on": rule.custom_date,
                "days": (rule.custom_date - today).days,
            },
            last_day=rule.custom_date,
        )
    ]


def _result_added(
    session: Session,
    rule: ReminderRule,
    _today: date,
    _target: date | None,
    only: str | None = None,
) -> list[Item]:
    """The medals of one athlete. Nothing to scan for: a new result makes the reminder
    itself (``delivery.on_result_added``)."""
    if only is None:
        return []
    from app.modules.competitions.models import Result

    athlete = session.scalar(_athletes(rule, left=True, only=only))
    if athlete is None:
        return []
    stmt = select(Result).where(
        Result.club_id == rule.club_id,
        Result.deleted_at.is_(None),
        Result.athlete_id == only,
        Result.place.in_((1, 2, 3)),
    )
    return [
        result_item(athlete, r.id, r.place, r.event_date, r.event_name)
        for r in session.scalars(fresh(stmt))
    ]


def result_item(athlete: Athlete, result_id: str, place: int, on: date, event: str) -> Item:
    return _athlete_item(
        athlete, "competition_result", result_id, on, place=place, event=event, on=on
    )


EVALUATORS: dict[str, Callable[..., list[Item]]] = {
    RuleKind.BIRTHDAY: _birthday,
    RuleKind.TOURNAMENT_UPCOMING: _tournaments,
    RuleKind.MEDICAL_EXPIRING: _medical,
    RuleKind.INSURANCE_EXPIRING: _insurance,
    RuleKind.MEMBERSHIP_EXPIRING: _membership_expiring,
    RuleKind.MEMBERSHIP_DEBT: _membership_debt,
    RuleKind.CUSTOM: _custom,
    RuleKind.TEAM_DEPARTURE: _team_departure,
    RuleKind.EQUIPMENT_RETURN: _equipment_return,
    RuleKind.RESULT_ADDED: _result_added,
}
# Kinds that are also about an athlete who left the club.
LEFT_TOO = frozenset({RuleKind.MEMBERSHIP_DEBT, RuleKind.EQUIPMENT_RETURN, RuleKind.RESULT_ADDED})


def due_items(
    session: Session, rule: ReminderRule, today: date, memo: Memo | None = None
) -> list[Item]:
    """Occasions the rule reports on ``today`` (``days_before`` days ahead). A rule
    limited to a member club that is deleted or switched off reports on nothing, whatever
    its kind (a custom date has no athlete to filter by). ``memo``: a dictionary that
    lives for one look at all the rules (a scan), in which a kind may keep what is costly
    to work out and the same for several rules."""
    evaluate = EVALUATORS.get(rule.kind)
    if evaluate is None or not source_available(session, rule.club_id, rule.kind):
        return []
    if clubs.club_problem(session, rule.member_club_id) is not None:
        return []
    target = today + timedelta(days=rule.days_before)
    if rule.kind == RuleKind.MEMBERSHIP_EXPIRING:
        return _membership_expiring(session, rule, today, target, memo=memo)
    return evaluate(session, rule, today, target)


def items_now(
    session: Session, rule: ReminderRule, today: date, only: str | None
) -> list[Item] | None:
    """What the rule could say at this moment about ``only`` one athlete, tournament or
    departure, whatever its day: a reminder that waited is compared with it. None: the rule
    is not about this athlete any more, or the module of the kind is off."""
    if not source_available(session, rule.club_id, rule.kind):
        return None
    items = EVALUATORS[rule.kind](session, rule, today, None, only)
    if items or only is None or rule.kind not in ATHLETE_KINDS:
        return items
    return items if about_athlete(session, rule, only) else None


def about_athlete(session: Session, rule: ReminderRule, athlete_id: str) -> bool:
    stmt = _athletes(rule, left=rule.kind in LEFT_TOO, only=athlete_id)
    return session.scalar(stmt) is not None
