"""Club options of the trials module (the page of the club's options)."""

from __future__ import annotations

from app.core.options import ClubOption, OptionKind

# The price of a trial: copied onto every new trial; 0 is a free trial. There is
# no payment flow here: money is taken through memberships.
PRICE = "trials.price"
# How many days after the first trial an athlete without a membership is a newcomer.
NEWCOMER_DAYS = "trials.newcomer_days"
# The address of the club's text about the processing of personal data, linked from the
# consent of the public form. Empty: the consent is shown without a link.
PRIVACY_URL = "trials.privacy_url"

GROUP = "module.trials"

OPTIONS = [
    ClubOption(
        key=PRICE,
        kind=OptionKind.INT,
        default=0,
        label_key="trials.option.price",
        hint_key="trials.option.price_hint",
        affects=("admins", "coaches"),
        group=GROUP,
        order=10,
        min=0,
        max=100000,
    ),
    ClubOption(
        key=NEWCOMER_DAYS,
        kind=OptionKind.INT,
        default=30,
        label_key="trials.option.newcomer_days",
        hint_key="trials.option.newcomer_days_hint",
        affects=("admins", "coaches"),
        group=GROUP,
        order=20,
        min=1,
        max=365,
    ),
    ClubOption(
        key=PRIVACY_URL,
        kind=OptionKind.TEXT,
        default="",
        label_key="trials.option.privacy_url",
        hint_key="trials.option.privacy_url_hint",
        affects=("all",),
        group=GROUP,
        order=30,
        max_length=300,
    ),
]
