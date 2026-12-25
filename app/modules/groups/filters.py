"""The filters of the groups: the list of groups, the week of the schedule and the plans of
the week have the same quick ones (the member club, the coach, the discipline, "only
mine"). Everything is chosen among the groups the viewer sees."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from app.core.filters import QUICK, Field, FilterBar, Option, Params
from app.core.i18n import Translator
from app.core.models import User
from app.core.names import sort_key
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.filters import club_field
from app.modules.groups.models import TrainingGroup
from app.modules.groups.service import Day, GroupService


def only(key: str, label: str, text: str, place: str, value: str = "1") -> Field:
    """A choice of one: everything, or only these."""
    return Field(key, label, "choice", (Option(value, text),), place=place, chip="{value}")


def quick_fields(
    svc: GroupService,
    groups: Sequence[TrainingGroup],
    t: Translator,
    params: Params,
    substitutes: Iterable[User] = (),
) -> list[Field]:
    """The member club, the coach and the discipline, each when there is something to choose
    from. ``substitutes``: who takes a training for a colleague in the days shown."""
    fields = club_field(svc.clubs(), t, params)
    coaches = {g.coach_user_id for g in groups}
    people = {k: u for k, u in svc.coach_names(groups).items() if k in coaches}
    people.update((u.id, u) for u in substitutes)
    known = list(people.values())
    if known and len(coaches | people.keys()) > 1:
        known.sort(key=lambda u: (sort_key(u.display_name), u.id))
        options = tuple(Option(u.id, u.display_name) for u in known)
        label = t.gettext("groups.filter.coach")
        fields.append(Field("coach", label, "choice", options, place=QUICK))
    used = {g.discipline_id for g in groups}
    if len(used) > 1:
        items = svc.disciplines()
        # A discipline is offered also when only its variants have groups.
        used |= {d.parent_id for d in items if d.id in used}
        if options := tuple(Option(d.id, d.name, d.color) for d in items if d.id in used):
            label = t.gettext("groups.field.discipline_id")
            fields.append(Field("discipline", label, "choice", options, place=QUICK))
    return fields


def mine_field(t: Translator, place: str = QUICK) -> Field:
    label, text = t.gettext("groups.filter.mine"), t.gettext("groups.schedule.mine")
    return only("mine", label, text, place)


def of_discipline(svc: GroupService, bar: FilterBar) -> set[str] | None:
    """The chosen discipline with its variants; None: any."""
    chosen = bar.many("discipline")
    return set(expand_ids(svc.session, svc.ctx, chosen)) if chosen else None


def matching(
    svc: GroupService, bar: FilterBar, groups: Iterable[TrainingGroup]
) -> list[TrainingGroup]:
    """The groups the quick filters leave."""
    club, coach, mine = bar.one("club"), bar.one("coach"), bar.one("mine")
    disciplines = of_discipline(svc, bar)
    return [
        g
        for g in groups
        if club in ("", g.member_club_id)
        and coach in ("", g.coach_user_id)
        and (disciplines is None or g.discipline_id in disciplines)
        and (not mine or svc.owns(g))
    ]


def matching_days(svc: GroupService, bar: FilterBar, days: Iterable[Day]) -> None:
    """Leave the trainings of the week the quick filters ask for. The coach is whoever
    takes the training: the substitute instead of the coach of the group."""
    club, coach = bar.one("club"), bar.one("coach")
    disciplines = of_discipline(svc, bar)
    for d in days:
        d.cells = [
            c
            for c in d.cells
            if club in ("", c.group.member_club_id)
            and coach in ("", c.training.substitute_id or c.group.coach_user_id)
            and (disciplines is None or c.group.discipline_id in disciplines)
        ]
