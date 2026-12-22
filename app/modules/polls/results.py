"""The results of a poll: one table for both channels, the list of answers of a named poll
and the CSV.

An anonymous poll shows only what cannot point at a person:

* who has voted is never shown, only how many;
* the totals appear when the poll is closed (watching them grow would tell the vote of
  whoever has just answered) and only for ``ANONYMOUS_MIN`` votes or more;
* the split by channel appears only when no channel has fewer votes than that (the history
  of the broadcast names the people reached in Telegram).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.i18n import Translator
from app.core.reports import csv_safe
from app.modules.athletes.models import Athlete
from app.modules.polls.domain import ANONYMOUS_MIN
from app.modules.polls.models import (
    Poll,
    PollAnswer,
    PollChannel,
    PollMessage,
    PollRecipient,
    PollTally,
)
from app.modules.polls.voting import VOTERS, is_open

Seen = Callable[[list[str]], set[str]]
CABINET, TELEGRAM = PollChannel.CABINET.value, PollChannel.TELEGRAM.value


@dataclass(frozen=True)
class OptionRow:
    text: str
    total: int
    percent: int
    cabinet: int | None  # None: not shown (an anonymous poll with few votes in a channel)
    telegram: int | None


@dataclass(frozen=True)
class AnswerRow:
    athlete_id: str
    athlete: str
    choices: tuple[str, ...]
    channel: str
    at: datetime


@dataclass(frozen=True)
class Results:
    invited: int
    voted: int
    # Why there are no totals: "" (they are here), "open" or "few" (an anonymous poll),
    # "people" (the recipients are not the viewer's to know: the numbers are 0 too).
    hidden: str
    options: list[OptionRow] = field(default_factory=list)
    voted_cabinet: int | None = None
    voted_telegram: int | None = None
    # A named poll only.
    answers: list[AnswerRow] = field(default_factory=list)
    waiting: list[tuple[str, str]] = field(default_factory=list)  # (athlete id, name)
    unseen: int = 0  # athletes in the totals whom the viewer may not see
    # Chats that have got the text but not the poll: Telegram refused it, or the
    # connection broke. Only how many: it says nothing of who has answered.
    not_in_telegram: int = 0


NOT_FOR_YOU = Results(invited=0, voted=0, hidden="people")


def _percent(n: int, of: int) -> int:
    return round(100 * n / of) if of else 0


def _named(session: Session, poll: Poll, seen: Seen) -> Results:
    people = {
        a.id: a
        for a in session.scalars(
            select(Athlete)
            .join(PollRecipient, PollRecipient.athlete_id == Athlete.id)
            .where(
                PollRecipient.club_id == poll.club_id,
                PollRecipient.poll_id == poll.id,
                Athlete.deleted_at.is_(None),
            )
            .order_by(Athlete.sort_name, Athlete.id)
        )
    }
    given = {
        a.athlete_id: a
        for a in session.scalars(
            select(PollAnswer).where(
                PollAnswer.club_id == poll.club_id,
                PollAnswer.poll_id == poll.id,
                PollAnswer.deleted_at.is_(None),
            )
        )
        if a.choices and a.athlete_id in people
    }
    votes = {(ch, i): 0 for ch in (CABINET, TELEGRAM) for i in range(len(poll.options))}
    voters = {CABINET: 0, TELEGRAM: 0}
    for a in given.values():
        voters[a.channel] += 1
        for i in a.choices:
            votes[a.channel, i] += 1
    shown = seen(list(people)) if people else set()
    return Results(
        invited=len(people),
        voted=len(given),
        hidden="",
        options=[
            OptionRow(
                text,
                votes[CABINET, i] + votes[TELEGRAM, i],
                _percent(votes[CABINET, i] + votes[TELEGRAM, i], len(given)),
                votes[CABINET, i],
                votes[TELEGRAM, i],
            )
            for i, text in enumerate(poll.options)
        ],
        voted_cabinet=voters[CABINET],
        voted_telegram=voters[TELEGRAM],
        answers=[
            AnswerRow(
                p.id,
                p.full_name,
                tuple(poll.options[i] for i in given[p.id].choices),
                given[p.id].channel,
                given[p.id].updated_at,
            )
            for p in people.values()
            if p.id in given and p.id in shown
        ],
        waiting=[
            (p.id, p.full_name) for p in people.values() if p.id not in given and p.id in shown
        ],
        unseen=len(people) - len(shown),
    )


def _anonymous(session: Session, poll: Poll) -> Results:
    invited = session.scalar(
        select(func.count())
        .select_from(PollRecipient)
        .where(PollRecipient.club_id == poll.club_id, PollRecipient.poll_id == poll.id)
    )
    votes = {
        (channel, position): n
        for channel, position, n in session.execute(
            select(PollTally.channel, PollTally.position, PollTally.votes).where(
                PollTally.club_id == poll.club_id, PollTally.poll_id == poll.id
            )
        )
    }
    voters = {ch: votes.get((ch, VOTERS), 0) for ch in (CABINET, TELEGRAM)}
    voted = sum(voters.values())
    hidden = "open" if is_open(poll) else "few" if voted < ANONYMOUS_MIN else ""
    if hidden:
        return Results(invited=int(invited or 0), voted=voted, hidden=hidden)
    split = all(n == 0 or n >= ANONYMOUS_MIN for n in voters.values())

    def row(i: int, text: str) -> OptionRow:
        cabinet, telegram = votes.get((CABINET, i), 0), votes.get((TELEGRAM, i), 0)
        total = cabinet + telegram
        shown = (cabinet, telegram) if split else (None, None)
        return OptionRow(text, total, _percent(total, voted), *shown)

    return Results(
        invited=int(invited or 0),
        voted=voted,
        hidden="",
        options=[row(i, text) for i, text in enumerate(poll.options)],
        voted_cabinet=voters[CABINET] if split else None,
        voted_telegram=voters[TELEGRAM] if split else None,
    )


def results_of(session: Session, poll: Poll, seen: Seen) -> Results:
    """The caller has checked that the viewer may read the poll's broadcast. ``seen``:
    those of the athletes whose names the viewer may see."""
    r = _anonymous(session, poll) if poll.anonymous else _named(session, poll, seen)
    missing = session.scalar(
        select(func.count())
        .select_from(PollMessage)
        .where(
            PollMessage.poll_id == poll.id,
            PollMessage.message_id.is_(None),
            PollMessage.tg_poll_id.is_(None),
            PollMessage.live.is_(False) | PollMessage.unconfirmed.is_(True),
        )
    )
    return replace(r, not_in_telegram=int(missing or 0))


def to_csv(poll: Poll, r: Results, t: Translator, fmt_dt: Callable[[datetime], str]) -> bytes:
    """What the page shows, as UTF-8 with BOM and ``;`` (opens in Excel)."""
    _ = t.gettext
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")

    def line(*cells: object) -> None:
        w.writerow([csv_safe(str(c)) for c in cells])

    def shown(n: int | None) -> object:
        return _("polls.results.not_shown") if n is None else n

    line(_("polls.field.question"), poll.question)
    line(_("polls.field.closes_at"), fmt_dt(poll.closes_at))
    if r.hidden != NOT_FOR_YOU.hidden:
        line(_("polls.results.invited"), r.invited)
        line(_("polls.results.voted"), r.voted)
    line()
    if r.hidden:
        line(_(f"polls.results.hidden.{r.hidden}"))
    else:
        line(
            _("polls.results.option"),
            _("polls.channel.cabinet"),
            _("polls.channel.telegram"),
            _("polls.results.total"),
            "%",
        )
        for o in r.options:
            line(o.text, shown(o.cabinet), shown(o.telegram), o.total, o.percent)
        line(
            _("polls.results.voted"),
            shown(r.voted_cabinet),
            shown(r.voted_telegram),
            r.voted,
            "",
        )
    if not poll.anonymous and not r.hidden:
        line()
        line(
            _("polls.results.athlete"),
            _("polls.results.answer"),
            _("polls.results.channel"),
            _("polls.results.at"),
        )
        for a in r.answers:
            line(a.athlete, ", ".join(a.choices), _(f"polls.channel.{a.channel}"), fmt_dt(a.at))
        for _id, name in r.waiting:
            line(name, _("polls.results.no_answer"), "", "")
        if r.unseen:
            line(_("polls.results.unseen", count=r.unseen))
    if r.not_in_telegram:
        line(_("polls.results.not_in_telegram", count=r.not_in_telegram))
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
