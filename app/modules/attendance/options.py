"""Club options of the attendance (the page "Загальні налаштування")."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.options import ClubOption, ClubOptions, OptionChoice, OptionKind

# After how many trainings missed in a row an athlete is on «Потребує уваги»; "0": never.
MISSED = "attendance.missed_in_a_row"
OFF = "0"

OPTIONS = [
    ClubOption(
        key=MISSED,
        kind=OptionKind.CHOICE,
        default="3",
        label_key="attendance.option.missed",
        hint_key="attendance.option.missed_hint",
        affects=("admins", "coaches"),
        group="module.attendance",
        order=64,
        choices=(
            OptionChoice(OFF, "attendance.option.missed.off"),
            *(OptionChoice(str(n)) for n in range(2, 11)),
        ),
    )
]


def missed_in_a_row(session: Session, club_id: str) -> int:
    """The club's number; 0: the club does not want to be told."""
    return int(ClubOptions(session, club_id).get(MISSED))
