"""The filters of a list page: one search line, a few quick filters, the rest behind
«Більше фільтрів», a chip for every chosen value.

    bar = FilterBar("membership", "/membership", fields, params, t, keep=[("tab", tab)])
    rows = svc.rows(..., club=bar.one("club"))
    page.render("membership/list.html", bar=bar, total=len(rows))

    {% from "core/partials/_filter_bar.html" import filter_bar, filter_chips with context %}
    {{ filter_bar(bar, total) }}
    <div id="results">{{ filter_chips(bar, total) }} ... </div>

A page builds the fields it offers: only those the viewer has the right to and that have
something to choose from. ``FilterBar`` reads the address against them, so a value of a
field that is not offered, or that the field does not know, neither filters nor shows a
chip. Without scripts it is a form and links; ``static/js/filters.js`` makes them quick.

The address holds the state, so a page can be opened again or sent to a colleague; what a
person typed is masked in the access log (``app.core.web.log_mask``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit

from fastapi import Request

from app.core.i18n import Translator
from app.core.numbers import fmt_number
from app.core.saved_filters import LISTS, MAX_SETS, SavedSet, kept
from app.core.web.paging import PAGE_ROWS, Pager, paginate

Kind = Literal["multi", "choice", "bool", "range", "dates"]
Params = Mapping[str, Sequence[str]]

QUICK, SWITCH = "quick", "switch"
# The folds of «Більше фільтрів», in their order (``filter.section.<key>``).
SECTIONS = ("person", "training", "money", "papers", "other")
LONG_LIST = 8  # more choices than this are folded into one line
MAX_QUERY = 100
MAX_VALUES = 50
FIRST_DAY, LAST_DAY = date(1900, 1, 1), date(2200, 12, 31)


@dataclass(frozen=True)
class Option:
    value: str
    text: str
    dot: str | None = None  # a colour token
    group: str = ""  # the heading it stands under in a long list of a single choice
    chosen: str = ""  # what the chip says when ``text`` is clear only under the heading


@dataclass(frozen=True)
class Field:
    """One filter. ``place``: ``"quick"``, ``"switch"`` (the page draws the control itself)
    or a section of the panel."""

    key: str  # the name of the group on the page
    label: str
    kind: Kind
    options: tuple[Option, ...] = ()
    place: str = "other"
    param: str = ""  # the parameter of the address; ``key`` when empty
    ends: tuple[str, str] = ("", "")  # those of a range; <param>.min / <param>.max
    chip: str = "{label}: {value}"
    unit: str = ""
    step: str = "0.1"
    hint: str = ""  # a message key, shown under the control
    about: str = ""  # the key of a hint() by the label
    everything: str = ""  # the text of "no choice" (``filter.any``)
    clears: str = ""  # the name of a control that a choice here empties
    limits: tuple[str, str] = ("1900-01-01", "")  # the first and the last day of ``dates``

    @property
    def name(self) -> str:
        return self.param or self.key

    @property
    def names(self) -> tuple[str, str]:
        return self.ends if self.ends[0] else (f"{self.name}.min", f"{self.name}.max")

    @property
    def groups(self) -> list[tuple[str, list[Option]]]:
        """The choices by their headings, in the order the headings come."""
        found: dict[str, list[Option]] = {}
        for o in self.options:
            found.setdefault(o.group, []).append(o)
        return list(found.items())

    @property
    def is_range(self) -> bool:
        return self.kind in ("range", "dates")

    @property
    def folded(self) -> bool:
        return self.kind == "multi" and len(self.options) > LONG_LIST

    @property
    def segmented(self) -> bool:
        """A choice short enough to be seen whole."""
        if any(o.group for o in self.options):
            return False
        return len(self.options) <= 2 and sum(len(o.text) for o in self.options) <= 24


@dataclass(frozen=True)
class Chip:
    text: str
    href: str  # the address without it
    names: str  # the controls it clears, space separated (for the script)
    value: str = ""
    dot: str | None = None


def _one(params: Params, name: str) -> str:
    found = params.get(name) or [""]
    return str(found[0]).strip()


def number(raw: str) -> float | None:
    """A number as it is typed ("5,5"); None for nonsense, "nan" and "inf" included."""
    try:
        value = float(raw.replace(",", ".").replace(" ", "")) if raw else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) and abs(value) < 1e9 else None


def day(raw: str) -> date | None:
    try:
        found = date.fromisoformat(raw) if raw else None
    except ValueError:
        return None
    return found if found is not None and FIRST_DAY <= found <= LAST_DAY else None


def span[T: (float, Decimal, date)](lo: T | None, hi: T | None) -> tuple[T | None, T | None]:
    """The two ends in their order: "from 90 to 60" is what "from 60 to 90" is."""
    return (hi, lo) if lo is not None and hi is not None and lo > hi else (lo, hi)


def fmt_number_param(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def read(params: Params, f: Field) -> Any:
    """The value of a field in the address; None when nothing (known) is chosen. A list of
    values, one value, or the two ends of a range: numbers as ``[lo, hi]``, dates as
    ``{"min": "2010-01-01", "max": None}`` (the forms of a saved report)."""
    if f.is_range:
        first, last = (_one(params, n) for n in f.names)
        if f.kind == "dates":
            a, b = span(day(first), day(last))
            if a is None and b is None:
                return None
            return {"min": a.isoformat() if a else None, "max": b.isoformat() if b else None}
        lo, hi = span(number(first), number(last))
        return None if lo is None and hi is None else [lo, hi]
    known = {"yes", "no"} if f.kind == "bool" else {o.value for o in f.options}
    if f.kind == "multi":
        chosen = dict.fromkeys(str(v) for v in params.get(f.name, ()) if str(v) in known)
        return list(chosen)[:MAX_VALUES] or None
    value = _one(params, f.name)
    return value if value and value in known else None


def ends_of(value: Any) -> tuple[Any, Any]:
    """The two ends of a range value in either form; (None, None) when there is none."""
    if isinstance(value, Mapping):
        return value.get("min"), value.get("max")
    return (value[0], value[1]) if value else (None, None)


def pairs(f: Field, value: Any) -> list[tuple[str, str]]:
    """The value as parameters of the address."""
    if value in (None, "", []):
        return []
    if f.is_range:
        return [
            (name, end if isinstance(end, str) else fmt_number_param(end))
            for name, end in zip(f.names, ends_of(value), strict=True)
            if end is not None
        ]
    if isinstance(value, list):
        return [(f.name, str(v)) for v in value]
    return [(f.name, str(value))]


def _shown_day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def range_text(t: Translator, f: Field, value: Any) -> str:
    places = max(1, len(f.step.partition(".")[2]))

    def show(end: Any) -> str:
        return _shown_day(end) if f.kind == "dates" else fmt_number(end, places)

    lo, hi = ends_of(value)
    if lo is not None and hi is not None:
        text = show(lo) if lo == hi else f"{show(lo)}\u2013{show(hi)}"
    elif lo is not None:
        text = f"{t.gettext('filter.from')} {show(lo)}"
    else:
        text = f"{t.gettext('filter.to')} {show(hi)}"
    return f"{text} {f.unit}" if f.unit else text


@dataclass
class FilterBar:
    key: str  # of the list: the page's cookie and the saved sets
    base: str
    fields: Sequence[Field]
    params: Params
    t: Translator
    placeholder: str = ""  # the text of the search line; empty: the list has none
    keep: Sequence[tuple[str, str]] = ()  # what stays with «Скинути»: the tab, the order
    chosen: Mapping[str, Any] | None = None  # values already read by the page
    q: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    saved: Sequence[SavedSet] = ()  # «Мої фільтри», put in by the page that is rendered

    def __post_init__(self) -> None:
        if self.placeholder:
            self.q = _one(self.params, "q")[:MAX_QUERY]
        if self.chosen is None:
            self.values = {f.key: v for f in self.fields if (v := read(self.params, f)) is not None}
        else:
            self.values = {k: v for k, v in self.chosen.items() if v not in (None, "", [])}

    # ---- what the page asks ----------------------------------------------------------

    def one(self, key: str) -> str:
        """A single value: of a choice, or the first of several."""
        value = self.values.get(key)
        return str(value[0]) if isinstance(value, list) and value else str(value or "")

    def many(self, key: str) -> list[str]:
        value = self.values.get(key)
        return [str(v) for v in value] if isinstance(value, list) else [str(value)] if value else []

    def days(self, key: str) -> tuple[date | None, date | None]:
        lo, hi = ends_of(self.values.get(key))
        return (day(lo) if lo else None, day(hi) if hi else None)

    def paginate[T](self, rows: Sequence[T], *, size: int = PAGE_ROWS) -> Pager[T]:
        """The page of the address, with the filters in the links to the others. ``rows``
        may be ids: read the records of ``pager.rows`` only."""
        params = [*self.keep, *self.filter_params()]
        return paginate(rows, _one(self.params, "page"), self.base, params, size=size)

    # ---- what the templates ask ------------------------------------------------------

    @property
    def quick(self) -> list[Field]:
        return [f for f in self.fields if f.place == QUICK]

    @property
    def sections(self) -> list[tuple[str, list[Field]]]:
        found = [(s, [f for f in self.fields if f.place == s]) for s in SECTIONS]
        return [(s, fields) for s, fields in found if fields]

    def _count(self, fields: Iterable[Field]) -> int:
        return sum(1 for f in fields if f.key in self.values)

    @property
    def more_count(self) -> int:
        """Active filters of the folded panel (one per filter, whatever its values)."""
        return self._count(f for f in self.fields if f.place not in (QUICK, SWITCH))

    @property
    def count(self) -> int:
        """Every active filter; the search and a switch of the page are not counted."""
        return self._count(f for f in self.fields if f.place != SWITCH)

    def used(self, fields: Iterable[Field]) -> int:
        return self._count(fields)

    @property
    def narrowed(self) -> bool:
        return bool(self.q or self.values)

    @property
    def cookie(self) -> str:
        return f"scm_{self.key}_filters"

    def typed(self, end: Any) -> str:
        """An end of a range as the input holds it."""
        if end is None:
            return ""
        return end if isinstance(end, str) else fmt_number_param(end)

    def text(self, f: Field, value: str) -> str:
        if f.kind == "bool" and not f.options:
            return self.t.gettext("common.yes" if value == "yes" else "common.no")
        return next((o.chosen or o.text for o in f.options if o.value == value), value)

    # ---- addresses -------------------------------------------------------------------

    def filter_params(self) -> list[tuple[str, str]]:
        """The search and the filters, without what is kept."""
        out = [("q", self.q)] if self.q else []
        for f in self.fields:
            out += pairs(f, self.values.get(f.key))
        return out

    def address(self, drop: Callable[[str, str], bool] | None = None, **change: str | None) -> str:
        """The address of the list with what is chosen, without the parameters
        ``drop(name, value)``; ``change`` sets one of those kept (None: leaves it out)."""
        kept = [(k, v) for k, v in self.keep if v and k not in change]
        kept += [(k, v) for k, v in change.items() if v]
        query = kept + [(n, v) for n, v in self.filter_params() if drop is None or not drop(n, v)]
        return f"{self.base}?{urlencode(query)}" if query else self.base

    def _without(self, *names: str, value: str | None = None) -> str:
        """The address without these parameters (``value``: only where they hold it)."""
        return self.address(lambda n, v: n in names and value in (None, v))

    @property
    def reset_url(self) -> str:
        return self.address(lambda _n, _v: True)

    @property
    def panel_url(self) -> str:
        """The page with the panel open: the button without scripts."""
        return self.address(panel="1")

    @property
    def panel_open(self) -> bool:
        return _one(self.params, "panel") == "1"

    # ---- «Мої фільтри» ---------------------------------------------------------------

    @property
    def query(self) -> str:
        return self.address().partition("?")[2]

    @property
    def current_set(self) -> str:
        """The name of the kept set that is on the page now; also of one the page can no
        longer open as it was kept (``set_changed``), so that it can be let go."""
        now = kept(self.query)
        found = next((s.name for s in self.saved if s.query == now), "")
        return found or next((s.name for s in self.saved if s.query == self._asked), "")

    @property
    def _asked(self) -> str:
        """What the address asked for, whether the page knows it or not."""
        return kept(urlencode([(k, v) for k, values in self.params.items() for v in values]))

    @property
    def set_changed(self) -> bool:
        """A kept set was opened, and something it asks for is no longer among the filters:
        a deleted group, a right taken away."""
        now = kept(self.query)
        return bool(self.current_set) and all(s.query != now for s in self.saved)

    @property
    def can_save(self) -> bool:
        chosen = any(self.values.get(f.key) is not None for f in self.fields)
        plain = kept(self.query) != kept(self.reset_url.partition("?")[2])
        return self.key in LISTS and chosen and plain and not self.current_set

    @property
    def sets_full(self) -> bool:
        return len(self.saved) >= MAX_SETS

    # ---- chips -----------------------------------------------------------------------

    @property
    def chips(self) -> list[Chip]:
        """One per chosen value. A switch of the page shows a single choice itself."""
        out: list[Chip] = []
        if self.q:
            text = self.t.gettext("filter.chip.q", q=self.q)
            out.append(Chip(text, self._without("q"), "q"))
        for f in self.fields:
            value = self.values.get(f.key)
            if value is None or (f.place == SWITCH and len(self.many(f.key)) < 2):
                continue
            if f.is_range:
                names = f.names
                text = f.chip.format(label=f.label, value=range_text(self.t, f, value))
                out.append(Chip(text, self._without(*names), " ".join(names)))
                continue
            dots = {o.value: o.dot for o in f.options}
            for v in self.many(f.key):
                out.append(
                    Chip(
                        f.chip.format(label=f.label, value=self.text(f, v)),
                        self._without(f.name, value=v),
                        f.name,
                        v if f.kind == "multi" else "",
                        dots.get(v),
                    )
                )
        return out


def back_to(request: Request, base: str) -> str:
    """The list a button of a row was pressed on, as it was filtered: the query of the page
    the form came from when that is ``base``, else the list itself."""
    sent = urlsplit(request.headers.get("referer", ""))
    return f"{base}?{sent.query}" if sent.path == base and sent.query else base


def multi_params(items: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """``request.query_params.multi_items()`` as a mapping of lists."""
    out: dict[str, list[str]] = {}
    for k, v in items:
        out.setdefault(k, []).append(v)
    return out
