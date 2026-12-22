"""What a poll may be: the limits, the form of the message type and the participation
template. Pure rules plus the reading of a form; nothing is written here.

The limits are those of the Telegram Bot API (docs/telegram.md, "Polls"), so that every
poll fits both channels: a question of 1-300 characters, options of 1-100 characters.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.modules.polls.models import PollKind

# Telegram allows 300; the rest is kept for the child's name in front of the question in
# a parent's chat ("Ivan P.: ...").
QUESTION_MAX = 250
OPTION_MAX = 100
OPTIONS_MIN, OPTIONS_MAX = 2, 10
SUBJECT_MAX = 120
# A poll must be open for a while: the bot reads the answers once a minute.
MIN_OPEN = timedelta(minutes=10)
MAX_OPEN = timedelta(days=180)
# Fewer people than this cannot be anonymous: the totals would name them.
ANONYMOUS_MIN = 3
PARTICIPATION = (PollKind.TRAINING.value, PollKind.TOURNAMENT.value, PollKind.GATHERING.value)
# Zero-width characters: an option made of them looks empty, or the same as another.
INVISIBLE = dict.fromkeys((0x200B, 0x2060, 0xFEFF))
ANSWERS = ("yes", "no", "unsure")  # polls.participation.<key>


@dataclass(frozen=True)
class PollSpec:
    """A checked poll, before it has recipients."""

    kind: str
    question: str
    options: tuple[str, ...]
    multiple: bool
    anonymous: bool
    closes_at: datetime  # UTC
    subject: str | None = None
    subject_on: date | None = None

    @property
    def cabinet_only(self) -> bool:
        """Answered by a form only: see ``telegram``."""
        return self.anonymous and self.multiple

    def payload(self, zone: tzinfo) -> dict[str, Any]:
        """The same as JSON: what the broadcast keeps until it goes out. The deadline is
        the club's wall clock with its offset, so the form shows it by cutting the end."""
        return {
            "kind": self.kind,
            "question": self.question,
            "options": list(self.options),
            "multiple": self.multiple,
            "anonymous": self.anonymous,
            "closes_at": self.closes_at.astimezone(zone).isoformat(timespec="minutes"),
            "subject": self.subject,
            "subject_on": self.subject_on.isoformat() if self.subject_on else None,
        }

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> PollSpec:
        on = raw.get("subject_on")
        return cls(
            kind=str(raw["kind"]),
            question=str(raw["question"]),
            options=tuple(str(o) for o in raw["options"]),
            multiple=bool(raw["multiple"]),
            anonymous=bool(raw["anonymous"]),
            closes_at=datetime.fromisoformat(str(raw["closes_at"])).astimezone(UTC),
            subject=raw.get("subject") or None,
            subject_on=date.fromisoformat(on) if on else None,
        )


def _line(raw: Any) -> str:
    """One line of plain text; "" for what is not a text (a list from the API)."""
    if not isinstance(raw, str | int | float):
        return ""
    return " ".join(str(raw or "").translate(INVISIBLE).split())


def _flag(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "on", "yes")


def _items(raw: Any) -> Sequence[Any]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return raw.splitlines()
    return raw if isinstance(raw, list | tuple) else ()


def _closes(raw: Any, zone: tzinfo, opens: datetime, errors: dict[str, str]) -> datetime | None:
    """The deadline typed as the club's wall clock (or an ISO moment with an offset, from
    the API) as a UTC moment."""
    value = str(raw or "").strip()
    if not value:
        errors["closes_at"] = "polls.error.closes_required"
        return None
    try:
        when = datetime.fromisoformat(value)
        if when.tzinfo is None:
            local = when.replace(tzinfo=zone)
            when = local.astimezone(UTC)
            if when < opens + MIN_OPEN:  # the second of an hour the clocks repeat in autumn
                when = local.replace(fold=1).astimezone(UTC)
        when = when.astimezone(UTC).replace(second=0, microsecond=0)
    except (ValueError, OverflowError):  # the year 1 has no moment before it
        errors["closes_at"] = "polls.error.closes"
        return None
    if when < opens + MIN_OPEN:
        errors["closes_at"] = "polls.error.closes_soon"
    elif when > opens + MAX_OPEN:
        errors["closes_at"] = "polls.error.closes_far"
    return when


def clean(raw: Mapping[str, Any], t: Translator, *, zone: tzinfo, opens: datetime) -> PollSpec:
    """The poll a form or an API body describes; ``opens`` is when it goes out (now, or
    the time the broadcast is scheduled for). Raises ``ValidationFailed``."""
    errors: dict[str, str] = {}
    kind = _line(raw.get("kind")) or PollKind.CUSTOM.value
    if kind not in {k.value for k in PollKind}:
        raise ValidationFailed({"kind": "polls.error.kind"})
    multiple, anonymous = _flag(raw.get("multiple")), _flag(raw.get("anonymous"))
    subject: str | None = None
    subject_on: date | None = None
    if kind in PARTICIPATION:
        subject = _line(raw.get("subject"))
        if not subject:
            errors["subject"] = "polls.error.subject"
        elif len(subject) > SUBJECT_MAX:
            errors["subject"] = "polls.error.too_long"
        on = _line(raw.get("subject_on"))
        if on:
            try:
                subject_on = date.fromisoformat(on)
            except ValueError:
                errors["subject_on"] = "polls.error.date"
        if anonymous:
            errors["anonymous"] = "polls.error.participation_named"
        multiple = False
        options = [t.gettext(f"polls.participation.{key}") for key in ANSWERS]
        what = f"{subject}, {subject_on:%d.%m.%Y}" if subject_on else subject
        question = t.gettext(f"polls.participation.question.{kind}", what=what)
    else:
        question = _line(raw.get("question"))
        if not question:
            errors["question"] = "polls.error.question"
        elif len(question) > QUESTION_MAX:
            errors["question"] = "polls.error.too_long"
        options = [text for text in (_line(o) for o in _items(raw.get("options"))) if text]
        if not OPTIONS_MIN <= len(options) <= OPTIONS_MAX:
            errors["options"] = "polls.error.options_count"
        elif any(len(o) > OPTION_MAX for o in options):
            errors["options"] = "polls.error.option_long"
        elif len({o.casefold() for o in options}) != len(options):
            errors["options"] = "polls.error.options_same"
    closes_at = _closes(raw.get("closes_at"), zone, opens, errors)
    if errors or closes_at is None:
        raise ValidationFailed(errors)
    return PollSpec(
        kind=kind,
        question=question,
        options=tuple(options),
        multiple=multiple,
        anonymous=anonymous,
        closes_at=closes_at,
        subject=subject,
        subject_on=subject_on,
    )


def clean_choices(raw: Any, *, count: int, multiple: bool) -> list[int]:
    """The chosen positions, sorted and without repeats. Raises ``ValidationFailed``."""
    try:
        chosen = sorted({int(c) for c in _items(raw)})
    except (TypeError, ValueError):
        raise ValidationFailed({"choices": "polls.error.choices"}) from None
    if not chosen:
        raise ValidationFailed({"choices": "polls.error.choices_none"})
    if chosen[0] < 0 or chosen[-1] >= count:
        raise ValidationFailed({"choices": "polls.error.choices"})
    if len(chosen) > 1 and not multiple:
        raise ValidationFailed({"choices": "polls.error.choices_one"})
    return chosen
