"""Report framework: modules contribute datasets, filters and columns; core runs them.

A module registers a :class:`Dataset` under the ``report.dataset`` extension point and may
extend *another* module's dataset with extra filters/columns through
``report.extension`` (:class:`DatasetExtension`). E.g. the regalia module adds a "belt"
filter to the athletes dataset without the athletes module knowing about it.

Every filter and column names the RBAC resource it reveals; the :class:`ReportEngine`
hides anything the current user cannot read and anything from a module that is
disabled for the club or role. Filters are applied in SQL; sorting and formatting are
done in Python, which is fine for club-sized data (bounded by ``MAX_ROWS``).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.filters import Field, number, read, span
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden

FilterKind = Literal["multi", "choice", "range", "dates", "bool", "text"]
ColumnKind = Literal["text", "number", "date", "chips", "badge", "link", "phone"]

DATASET_POINT = "report.dataset"
EXTENSION_POINT = "report.extension"
KIND_POINT = "report.kind"
MAX_ROWS = 20_000
PAGE_SIZE = 50
PREVIEW_ALL = 0


@dataclass(frozen=True, slots=True)
class Chip:
    """A coloured label (discipline, belt...). ``color`` is a CSS token, e.g. "blue"."""

    label: str
    color: str = "muted"

    def __str__(self) -> str:
        return self.label


@dataclass(frozen=True, slots=True)
class Link:
    label: str
    href: str

    def __str__(self) -> str:
        return self.label


OptionsFn = Callable[[Session, ClubContext, Translator], list[tuple[str, str]]]
ApplyFn = Callable[[Select[Any], Any, "RunContext"], Select[Any]]
ValueFn = Callable[[Any, "RunContext"], Any]
PrepareFn = Callable[[Session, ClubContext, Sequence[Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class ReportFilter:
    key: str
    label_key: str
    kind: FilterKind
    resource: str
    apply: ApplyFn
    options: OptionsFn | None = None
    group: str = "report.group.general"
    unit: str | None = None  # e.g. "kg" for range filters
    order: int = 100
    # Also offered in the filters of the dataset's own list page (e.g. the athlete list),
    # not only in the report builder.
    list_filter: bool = False
    # The fold of the list's filters it belongs to (``app.core.filters.SECTIONS``).
    section: str = "other"
    # What a list offers when that is less than ``options``: only the ranks somebody holds.
    # An empty answer hides the filter there: a club without policies has nothing to choose.
    list_options: OptionsFn | None = None


@dataclass(frozen=True)
class ReportColumn:
    key: str
    label_key: str
    resource: str
    value: ValueFn
    kind: ColumnKind = "text"
    default: bool = False
    order: int = 100


@dataclass(frozen=True)
class DatasetExtension:
    dataset: str
    filters: list[ReportFilter] = field(default_factory=list)
    columns: list[ReportColumn] = field(default_factory=list)
    # Bulk-load lookups for the matched rows (avoid N+1); merged into RunContext.data.
    prepare: PrepareFn | None = None


@dataclass(frozen=True)
class Dataset:
    key: str
    label_key: str
    resource: str  # base resource needed to use the dataset at all
    query: Callable[[Session, ClubContext], Select[Any]]
    row_id: Callable[[Any], str]
    filters: list[ReportFilter] = field(default_factory=list)
    columns: list[ReportColumn] = field(default_factory=list)
    prepare: PrepareFn | None = None
    row_url: Callable[[Any], str] | None = None
    icon: str = "table"


@dataclass(frozen=True)
class ReportKind:
    """A ready report: a question in plain words, already answered with the columns and the
    filters that belong to it. The start page of the reports lists the kinds; a person
    opens one instead of building the same thing from every column there is.

    ``filters`` stay in sight on its page, the other filters are folded. ``preset``: filter
    values it opens with (the format of a saved report). ``needs``: columns or filters
    without which it answers nothing; who may not read them is not offered the kind.
    Columns the viewer may not read are simply left out."""

    key: str
    label_key: str
    about_key: str
    columns: tuple[str, ...]
    filters: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    preset: Mapping[str, Any] = field(default_factory=dict)
    sort: str = "name"
    desc: bool = False
    dataset: str = "athletes"
    icon: str = "table"
    order: int = 100

    def fits(self, ds: ResolvedDataset) -> bool:
        have = {c.key for c in ds.columns} | {f.key for f in ds.filters}
        return ds.key == self.dataset and have.issuperset(self.needs)

    def state(self, ds: ResolvedDataset) -> ReportState:
        data = {
            "columns": self.columns,
            "filters": self.preset,
            "sort": self.sort,
            "desc": self.desc,
        }
        return ReportState.from_dict(data, ds)


@dataclass
class RunContext:
    session: Session
    ctx: ClubContext
    t: Translator
    today: date
    data: dict[str, Any] = field(default_factory=dict)
    # The actor's permissions, for filters whose matching depends on a right beyond the
    # filter's own resource (e.g. the athletes ``q`` matches contacts for their readers).
    perms: PermissionService | None = None

    def can_read(self, resource: str) -> bool:
        return self.perms is not None and self.perms.can_read(resource)


@dataclass
class ReportState:
    """Serializable report definition (query string or saved template)."""

    dataset: str = ""
    filters: dict[str, Any] = field(default_factory=dict)
    columns: list[str] = field(default_factory=list)
    sort: str = ""
    desc: bool = False
    page: int = 1

    # Query-string format: ds, c (repeated), s, d=1, p, f.<key> (repeated),
    # f.<key>.min / f.<key>.max for ranges.
    @classmethod
    def from_params(cls, params: Mapping[str, list[str]], ds: ResolvedDataset) -> ReportState:
        def one(k: str) -> str:
            v = params.get(k) or [""]
            return v[0].strip()

        state = cls(dataset=ds.key)
        for f in ds.filters:
            pk = f"f.{f.key}"
            if f.kind == "multi":
                vals = [v for v in params.get(pk, []) if v]
                if vals:
                    state.filters[f.key] = vals
            elif f.kind == "range":
                lo, hi = span(number(one(pk + ".min")), number(one(pk + ".max")))
                if lo is not None or hi is not None:
                    state.filters[f.key] = [lo, hi]
            elif f.kind == "dates":
                if (days := read(params, Field(pk, "", "dates"))) is not None:
                    state.filters[f.key] = days
            elif f.kind == "bool":
                if one(pk) in ("yes", "no"):
                    state.filters[f.key] = one(pk)
            elif one(pk):
                state.filters[f.key] = one(pk)[:200]
        known = {c.key for c in ds.columns}
        state.columns = [c for c in params.get("c", []) if c in known]
        state.sort = one("s") if one("s") in known else ""
        state.desc = one("d") == "1"
        try:
            state.page = max(1, int(one("p") or 1))
        except ValueError:
            state.page = 1
        return state

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], ds: ResolvedDataset) -> ReportState:
        params: dict[str, list[str]] = {
            "c": [str(c) for c in data.get("columns", [])],
            "s": [str(data.get("sort", ""))],
            "d": ["1" if data.get("desc") else ""],
        }
        for k, v in dict(data.get("filters", {})).items():
            if isinstance(v, Mapping):
                params[f"f.{k}.min"] = [str(v.get("min") or "")]
                params[f"f.{k}.max"] = [str(v.get("max") or "")]
            elif isinstance(v, list) and len(v) == 2 and _is_range(ds, k):
                params[f"f.{k}.min"] = ["" if v[0] is None else str(v[0])]
                params[f"f.{k}.max"] = ["" if v[1] is None else str(v[1])]
            elif isinstance(v, list):
                params[f"f.{k}"] = [str(x) for x in v]
            else:
                params[f"f.{k}"] = [str(v)]
        return cls.from_params(params, ds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "filters": self.filters,
            "columns": self.columns,
            "sort": self.sort,
            "desc": self.desc,
        }

    def to_params(self, **override: Any) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = [("ds", self.dataset)]
        for k, v in self.filters.items():
            if isinstance(v, Mapping):
                out += [(f"f.{k}.{end}", str(d)) for end, d in v.items() if d]
            elif (
                isinstance(v, list)
                and len(v) == 2
                and all(x is None or isinstance(x, int | float) for x in v)
            ):
                if v[0] is not None:
                    out.append((f"f.{k}.min", _fmt_num(v[0])))
                if v[1] is not None:
                    out.append((f"f.{k}.max", _fmt_num(v[1])))
            elif isinstance(v, list):
                out.extend((f"f.{k}", str(x)) for x in v)
            else:
                out.append((f"f.{k}", str(v)))
        out.extend(("c", c) for c in self.columns)
        sort = override.get("sort", self.sort)
        desc = override.get("desc", self.desc)
        if sort:
            out.append(("s", sort))
            if desc:
                out.append(("d", "1"))
        page = override.get("page", self.page)
        if page and page > 1:
            out.append(("p", str(page)))
        return out


def _is_range(ds: ResolvedDataset, key: str) -> bool:
    return any(f.key == key and f.kind == "range" for f in ds.filters)


def _fmt_num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


@dataclass
class ResolvedDataset:
    """A dataset with extensions merged and inaccessible parts removed."""

    spec: Dataset
    filters: list[ReportFilter]
    columns: list[ReportColumn]
    prepares: list[PrepareFn]

    @property
    def key(self) -> str:
        return self.spec.key

    def filter_groups(self) -> list[tuple[str, list[ReportFilter]]]:
        groups: dict[str, list[ReportFilter]] = {}
        for f in self.filters:
            groups.setdefault(f.group, []).append(f)
        return list(groups.items())


@dataclass
class ReportResult:
    columns: list[ReportColumn]
    rows: list[tuple[Any, list[Any]]]  # (row object, cell values)
    total: int
    page: int
    pages: int
    truncated: bool = False


class ReportEngine:
    def __init__(
        self,
        session: Session,
        ctx: ClubContext,
        perms: PermissionService,
        t: Translator,
        today: date | None = None,
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.t = t
        self.today = today or ctx.today()
        self._access = ModuleAccess(session, ctx.club_id)

    def _module_on(self, module: str) -> bool:
        """On for the viewer and not hidden from them (Settings -> What coaches see)."""
        actor = self.ctx.actor
        return self._access.is_enabled(module, actor.role) and not module_hidden(
            self.session, actor, module
        )

    def datasets(self) -> list[ResolvedDataset]:
        out = []
        for module, item in registry.extensions(DATASET_POINT):
            if isinstance(item, Dataset) and self._module_on(module):
                resolved = self._resolve(item)
                if resolved is not None:
                    out.append(resolved)
        return out

    def dataset(self, key: str) -> ResolvedDataset | None:
        return next((d for d in self.datasets() if d.key == key), None)

    def kinds(self) -> list[tuple[ReportKind, ResolvedDataset]]:
        """The ready reports of the modules on and shown, those the viewer may read."""
        datasets = {d.key: d for d in self.datasets()}
        out = []
        for module, kind in registry.extensions(KIND_POINT):
            if not isinstance(kind, ReportKind) or not self._module_on(module):
                continue
            ds = datasets.get(kind.dataset)
            if ds is not None and kind.fits(ds):
                out.append((kind, ds))
        return sorted(out, key=lambda x: (x[0].order, x[0].key))

    def _resolve(self, ds: Dataset) -> ResolvedDataset | None:
        if not self.perms.can_read(ds.resource):
            return None
        filters, columns = list(ds.filters), list(ds.columns)
        prepares = [ds.prepare] if ds.prepare else []
        for module, ext in registry.extensions(EXTENSION_POINT):
            if (
                isinstance(ext, DatasetExtension)
                and ext.dataset == ds.key
                and self._module_on(module)
            ):
                filters += ext.filters
                columns += ext.columns
                if ext.prepare:
                    prepares.append(ext.prepare)
        readable = self.perms.can_read
        return ResolvedDataset(
            spec=ds,
            filters=sorted((f for f in filters if readable(f.resource)), key=lambda f: f.order),
            columns=sorted((c for c in columns if readable(c.resource)), key=lambda c: c.order),
            prepares=prepares,
        )

    def options(self, ds: ResolvedDataset) -> dict[str, list[tuple[str, str]]]:
        return {
            f.key: f.options(self.session, self.ctx, self.t)
            for f in ds.filters
            if f.options is not None
        }

    def run(
        self,
        ds: ResolvedDataset,
        state: ReportState,
        page_size: int = PAGE_SIZE,
        restrict: Callable[[Select[Any]], Select[Any]] | None = None,
    ) -> ReportResult:
        """``restrict`` narrows the dataset's own (already tenant- and visibility-scoped)
        query further, e.g. to a hand-picked selection of rows."""
        rc = RunContext(self.session, self.ctx, self.t, self.today, perms=self.perms)
        stmt = ds.spec.query(self.session, self.ctx)
        if restrict is not None:
            stmt = restrict(stmt)
        by_key = {f.key: f for f in ds.filters}
        for key, value in state.filters.items():
            f = by_key.get(key)
            if f is not None:
                stmt = f.apply(stmt, value, rc)
        objs = list(self.session.scalars(stmt.limit(MAX_ROWS + 1)).unique())
        truncated = len(objs) > MAX_ROWS
        objs = objs[:MAX_ROWS]
        for prep in ds.prepares:
            rc.data.update(prep(self.session, self.ctx, objs))

        cols_by_key = {c.key: c for c in ds.columns}
        chosen = [cols_by_key[k] for k in state.columns if k in cols_by_key] or [
            c for c in ds.columns if c.default
        ]
        rows = [(o, [c.value(o, rc) for c in chosen]) for o in objs]
        if state.sort in cols_by_key and state.sort in {c.key for c in chosen}:
            idx = [c.key for c in chosen].index(state.sort)
            rows.sort(key=lambda r: _sort_key(r[1][idx]), reverse=state.desc)

        total = len(rows)
        if page_size == PREVIEW_ALL:
            return ReportResult(chosen, rows, total, 1, 1, truncated)
        pages = max(1, -(-total // page_size))
        page = min(state.page, pages)
        start = (page - 1) * page_size
        return ReportResult(chosen, rows[start : start + page_size], total, page, pages, truncated)

    def format(self, value: Any) -> str:
        return format_value(value, self.t)


def _sort_key(v: Any) -> tuple[int, Any]:
    # None last; numbers numerically; everything else as case-insensitive text.
    if v is None or v == "" or v == []:
        return (2, "")
    if isinstance(v, bool):
        return (0, int(v))
    if isinstance(v, int | float | Decimal):
        return (0, float(v))
    if isinstance(v, date | datetime):
        return (0, v.toordinal() if isinstance(v, date) else v.timestamp())
    if isinstance(v, list | tuple):
        return (1, ", ".join(str(x) for x in v).casefold())
    return (1, str(v).casefold())


def format_value(value: Any, t: Translator) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return t.gettext("common.yes" if value else "common.no")
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, float | Decimal):
        return _fmt_num(float(value)).replace(".", ",")
    if isinstance(value, list | tuple):
        return ", ".join(format_value(v, t) for v in value)
    return str(value)


def to_cell(value: Any, kind: str, t: Translator) -> dict[str, Any]:
    """Template-friendly cell: kind (empty/link/chips/bool/number/phone/text) and
    label. A phone cell may hold several numbers, joined with ", "."""
    if value is None or value == [] or value == "":
        return {"kind": "empty"}
    if isinstance(value, Link):
        return {"kind": "link", "label": value.label, "href": value.href}
    if isinstance(value, Chip):
        return {"kind": "chips", "chips": [value]}
    if isinstance(value, list) and all(isinstance(v, Chip) for v in value):
        return {"kind": "chips", "chips": value}
    if isinstance(value, bool):
        return {"kind": "bool", "value": value, "label": format_value(value, t)}
    return {
        "kind": kind if kind in ("number", "phone") else "text",
        "label": format_value(value, t),
    }


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(text: str) -> str:
    """Neutralise spreadsheet formula injection (CSV injection)."""
    if text.startswith(_FORMULA_START) and not _looks_numeric(text):
        return "'" + text
    return text


def csv_plain(text: str) -> str:
    """The cell as it was before :func:`csv_safe`, for a file that comes back."""
    return text[1:] if text.startswith("'") and text[1:].startswith(_FORMULA_START) else text


def _looks_numeric(text: str) -> bool:
    try:
        float(text.replace(",", "."))
    except ValueError:
        return False
    return True


def to_csv(
    columns: Iterable[ReportColumn], rows: Iterable[tuple[Any, list[Any]]], t: Translator
) -> bytes:
    """UTF-8 with BOM and ``;`` delimiter: opens correctly in Excel with a Ukrainian locale."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow([csv_safe(t.gettext(c.label_key)) for c in columns])
    for _obj, values in rows:
        w.writerow([csv_safe(format_value(v, t)) for v in values])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
