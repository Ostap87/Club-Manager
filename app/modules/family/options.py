"""Who confirms that somebody is a child's parent or guardian: the club's choice, which only
the super-administrator sees and changes (``ClubOption.head_only``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.options import ClubOption, ClubOptions, OptionChoice, OptionKind

PARENTS_BY = "family.parents_confirmed_by"
BY_RIGHTS = "rights"  # whoever may change athletes and open cabinets: the head coach
BY_ADMIN = "admin"  # an administrator of the club, who has seen the documents

OPTIONS = [
    ClubOption(
        key=PARENTS_BY,
        kind=OptionKind.CHOICE,
        default=BY_RIGHTS,
        label_key="family.option.parents.label",
        hint_key="family.option.parents.hint",
        affects=("admins", "coaches"),
        group="module.family",
        order=61,
        choices=(
            OptionChoice(BY_RIGHTS, "family.option.parents.rights"),
            OptionChoice(BY_ADMIN, "family.option.parents.admin"),
        ),
        head_only=True,
    ),
]


def by_admin(session: Session, club_id: str) -> bool:
    return bool(ClubOptions(session, club_id).get(PARENTS_BY) == BY_ADMIN)
