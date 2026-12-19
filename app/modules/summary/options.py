"""Club options of the monthly summary (the page «Параметри клубу»)."""

from __future__ import annotations

from app.core.options import ClubOption, OptionChoice, OptionKind

# The letter of the 1st of each month (08:00, the club's time) with the month before.
SEND = "summary.send"
# Who gets it: the administrators of the club, or also the coaches with the right to
# read the summary (each with the figures of his own member clubs).
RECIPIENTS = "summary.recipients"
ADMINS = "admins"
ADMINS_AND_COACHES = "admins_coaches"

OPTIONS = [
    ClubOption(
        key=SEND,
        kind=OptionKind.BOOL,
        default=False,
        label_key="summary.options.send",
        hint_key="summary.options.send_hint",
        affects=("admins", "coaches"),
        group="module.summary",
        order=70,
    ),
    ClubOption(
        key=RECIPIENTS,
        kind=OptionKind.CHOICE,
        default=ADMINS,
        label_key="summary.options.recipients",
        hint_key="summary.options.recipients_hint",
        affects=("admins", "coaches"),
        group="module.summary",
        order=71,
        choices=(
            OptionChoice(ADMINS, "summary.options.recipients.admins"),
            OptionChoice(ADMINS_AND_COACHES, "summary.options.recipients.admins_coaches"),
        ),
    ),
]
