"""Club options of the page «Потребує уваги» (the page "Загальні налаштування")."""

from __future__ import annotations

from app.core.options import ClubOption, OptionKind

# How long a message or a request may wait for an answer before it is an item.
REQUEST_HOURS = "attention.request_hours"

OPTIONS = [
    ClubOption(
        key=REQUEST_HOURS,
        kind=OptionKind.INT,
        default=72,
        label_key="attention.option.request_hours",
        hint_key="attention.option.request_hours_hint",
        affects=("admins", "coaches"),
        group="module.attention",
        order=65,
        min=1,
        max=720,
    )
]
