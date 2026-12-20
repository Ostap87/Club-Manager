"""Club options of the mail module (the page "Загальні налаштування")."""

from __future__ import annotations

from app.core.options import ClubOption, OptionKind

# Letters the program keeps (received ones and the copies of sent ones, with their bodies
# and attachments) are removed from the program after N days. The mail server is never
# touched: the letters stay in the mailbox itself. Off: the program keeps what it has.
RETENTION = "mail.retention"
RETENTION_DAYS = "mail.retention_days"
RETENTION_DAYS_DEFAULT = 90
RETENTION_DAYS_MIN = 30
RETENTION_DAYS_MAX = 365

OPTIONS = [
    ClubOption(
        key=RETENTION,
        kind=OptionKind.BOOL,
        default=True,
        label_key="mail.club.retention",
        hint_key="mail.club.retention_hint",
        affects=("admins", "coaches"),
        group="module.mail",
        order=95,
    ),
    ClubOption(
        key=RETENTION_DAYS,
        kind=OptionKind.INT,
        default=RETENTION_DAYS_DEFAULT,
        label_key="mail.club.retention_days",
        hint_key="mail.club.retention_days_hint",
        affects=("admins", "coaches"),
        group="module.mail",
        order=96,
        min=RETENTION_DAYS_MIN,
        max=RETENTION_DAYS_MAX,
    ),
]
