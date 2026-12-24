"""The filters of people for any list of athletes: the list of athletes itself, the
memberships, the certificates.

They are the filters of the ``athletes`` report dataset marked ``list_filter`` (its own
and those other modules add by ``report.extension``), so a filter is written once and
works in the report builder, in every list and in the CSV. The address has them as
``f.<key>``.

    people = athlete_filters(db, ctx, perms, t, params, own=PERSON)
    bar = FilterBar(..., fields=[..., *people.fields], ...)
    if (ids := people.ids(people.read(params))) is not None:
        stmt = stmt.where(Membership.athlete_id.in_(ids))
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Select, select

from app.core import filters
from app.core.context import ClubContext
from app.core.filters import Field, Option, Params
from app.core.i18n import Translator
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.reports import EXTENSION_POINT, DatasetExtension, ReportFilter, RunContext
from app.core.ui import hidden_ui, module_hidden
from app.modules.athletes import queries
from app.modules.athletes.models import Athlete

LIST_KINDS = ("choice", "multi", "bool", "range", "dates")
# The dataset's own filters a list of something else offers besides the marked ones: the
# list of athletes has these under names of its own.
PERSON = ("discipline", "age_group", "weight")
_PLACES = {"discipline": "training", "age_group": "person", "weight": "training"}
_HINTS = {"born": "athletes.filter.born.hint"}


@dataclass
class AthleteFilters:
    rc: RunContext
    specs: list[ReportFilter] = field(default_factory=list)
    fields: list[Field] = field(default_factory=list)

    def read(self, params: Params) -> dict[str, Any]:
        """What is chosen, by the key of the report filter."""
        found = {
            spec.key: filters.read(params, f)
            for spec, f in zip(self.specs, self.fields, strict=True)
        }
        return {k: v for k, v in found.items() if v is not None}

    def apply(self, stmt: Select[Any], chosen: Mapping[str, Any]) -> Select[Any]:
        for spec in self.specs:
            value = chosen.get(spec.key)
            if value not in (None, "", []):
                stmt = spec.apply(stmt, value, self.rc)
        return stmt

    def ids(self, chosen: Mapping[str, Any], q: str = "") -> Select[tuple[str]] | None:
        """The ids of the visible athletes that answer the filters and the search line, as
        a subquery; None when nothing is asked."""
        if not chosen and not q:
            return None
        ctx = self.rc.ctx
        stmt = select(Athlete.id).where(
            Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None)
        )
        stmt = self.apply(queries.scoped(stmt, ctx), chosen)
        if q:
            stmt = stmt.where(
                queries.search(
                    q,
                    contacts=self.rc.can_read("athlete.contacts"),
                    births=self.rc.can_read("athlete.core"),
                )
            )
        return stmt


def _specs(
    db: Any, ctx: ClubContext, perms: PermissionService, own: Collection[str]
) -> list[ReportFilter]:
    """The filters of the modules that are on for the viewer, not hidden from them, and
    whose resource the viewer may read."""
    from app.modules.athletes.reports import FILTERS  # the dataset imports the services

    hidden = hidden_ui(db, ctx.actor)
    if queries.UI_FILTERS in hidden:
        return []
    found = [
        spec
        for spec in FILTERS
        if (spec.list_filter or spec.key in own)
        and queries.UI_LIST_FILTERS.get(spec.key) not in hidden
    ]
    access = ModuleAccess(db, ctx.club_id)
    for module, ext in registry.extensions(EXTENSION_POINT):
        if (
            isinstance(ext, DatasetExtension)
            and ext.dataset == "athletes"
            and access.is_enabled(module, ctx.actor.role)
            and not module_hidden(db, ctx.actor, module)
        ):
            found += [spec for spec in ext.filters if spec.list_filter]
    return sorted(
        (s for s in found if s.kind in LIST_KINDS and perms.can_read(s.resource)),
        key=lambda s: s.order,
    )


def _field(
    spec: ReportFilter, db: Any, ctx: ClubContext, t: Translator, params: Params
) -> Field | None:
    """The control of a filter; None when the club has nothing to choose from (unless the
    address already asks for it: then the chip says what limits the list)."""
    param = f"f.{spec.key}"
    out = Field(
        f"f-{spec.key}",
        t.gettext(spec.label_key),
        spec.kind,  # type: ignore[arg-type]
        param=param,
        place=_PLACES.get(spec.key, spec.section),
        unit=t.gettext(spec.unit) if spec.unit else "",
        step="1" if spec.key == "years" else "0.1",
        hint=_HINTS.get(spec.key, ""),
    )
    if spec.options is None:
        empty = spec.list_options is not None and not spec.list_options(db, ctx, t)
        return None if empty and not params.get(param) else out
    asked = {v for v in params.get(param, ()) if v}
    options = (spec.list_options or spec.options)(db, ctx, t)
    if asked - {v for v, _ in options} and spec.list_options is not None:
        full = spec.options(db, ctx, t)
        options = options if options and not asked & {v for v, _ in full} else full
    if not options:
        return None
    return replace(out, options=tuple(Option(v, text) for v, text in options))


def athlete_filters(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    t: Translator,
    params: Params,
    *,
    own: Collection[str] = (),
    skip: Collection[str] = (),
) -> AthleteFilters:
    """``own``: filters of the dataset itself to offer too (``PERSON``); ``skip``: those the
    list has in a form of its own."""
    out = AthleteFilters(RunContext(db, ctx, t, ctx.today(), perms=perms))
    for spec in _specs(db, ctx, perms, own):
        if spec.key in skip:
            continue
        made = _field(spec, db, ctx, t, params)
        if made is not None:
            out.specs.append(spec)
            out.fields.append(made)
    return out


def search_placeholder(perms: PermissionService) -> str:
    """The message key of the search line: what the viewer can really search by."""
    if not perms.can_read("athlete.core"):
        return "athletes.search.placeholder.names"
    if perms.can_read("athlete.contacts"):
        return "athletes.search.placeholder.contacts"
    return "athletes.search.placeholder"
