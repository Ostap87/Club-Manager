"""Club options of the membership module (the page "Параметри клубу")."""

from __future__ import annotations

from app.core.options import ClubOption, OptionKind

# Freezing memberships is offered in the club. Off: nobody adds, corrects or removes a
# freeze period; the periods that exist stay in force (they keep the terms longer and
# are shown as history) and a running one can still be ended.
FREEZE = "membership.freeze"

OPTIONS = [
    ClubOption(
        key=FREEZE,
        kind=OptionKind.BOOL,
        default=True,
        label_key="membership.club.freeze",
        hint_key="membership.club.freeze_hint",
        affects=("admins", "coaches"),
        group="module.membership",
        order=60,
    ),
]
