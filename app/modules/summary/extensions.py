"""The extension point of the monthly summary: ``summary.section``.

A module puts a card on the page «Підсумок місяця» (and a few lines into the monthly
letter) by contributing a :class:`SummarySection`::

    extensions={SUMMARY_SECTION: [SummarySection("trials", "trials.summary.title",
                                                  "trials/_summary.html", build)]}

``build(session, ctx, month)`` gets the first day of the month and returns the card's data
or ``None`` (nothing to say, or the viewer may not see it). It must scope by ``ctx``
(tenant and the coach's member clubs) and check the viewer's rights itself. The data is a
JSON-friendly ``dict``: the page gives it to ``template`` as ``data``, the API returns it
as it is. ``lines(data, t)`` gives the plain-text lines of the letter: totals only, never a
name, a phone, an address or money of one athlete. Each line is ``name: value`` with a
fixed name: a queued letter is compared by these names before it goes
(``delivery.still_allowed``), so a number before the colon would cancel it.
A section of a module that is switched
off for the club (or for the viewer's role) is skipped; so is one whose ``requires`` names
such a module.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator

SUMMARY_SECTION = "summary.section"

SectionData = dict[str, Any]


@dataclass(frozen=True)
class SummarySection:
    key: str
    title_key: str
    template: str
    build: Callable[[Session, ClubContext, date], SectionData | None]
    # Plain-text lines for the letter (totals only); None: the section is page-only.
    lines: Callable[[SectionData, Translator], list[str]] | None = None
    order: int = 100
    icon: str = "chart"
    # Other modules the section reads; switched off for the club or the role: skipped.
    requires: tuple[str, ...] = ()
