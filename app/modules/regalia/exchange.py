"""Exchange-package handler for ranks: the current BJJ belt (stripes, dates) and sport
ranks. Ranks are matched by scale + code (or name) in the receiving installation; a rank
already current for the athlete is skipped, anything else becomes a new award through
:class:`RankAwardService` (write -> applied, propose -> change request)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from app.core.errors import ValidationFailed
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.modules.athletes.domain import fold
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import DisciplineService
from app.modules.exchange.extensions import (
    Applied,
    DiffRow,
    ExchangeContext,
    Exported,
    FieldHandler,
)
from app.modules.regalia.models import RankAward
from app.modules.regalia.service import REGALIA, RankAwardService, current_ranks
from app.modules.sport.service import RankService

COLUMNS = frozenset({"belt", "belt_stripes", "belt_since", "stripe_since", "sport_ranks"})


def _awards(xc: ExchangeContext, athlete: Athlete) -> list[RankAward]:
    return list(
        xc.session.scalars(
            select(RankAward).where(
                RankAward.club_id == xc.ctx.club_id,
                RankAward.athlete_id == athlete.id,
                RankAward.deleted_at.is_(None),
            )
        )
    )


def _items(xc: ExchangeContext, athlete: Athlete | None) -> list[dict[str, Any]]:
    if athlete is None:
        return []
    names = {d.id: d.name for d in DisciplineService(xc.session, xc.ctx).list()}
    out = []
    for cur in current_ranks(_awards(xc, athlete)):
        out.append(
            {
                "scale": cur.rank.scale,
                "code": cur.rank.code,
                "name": cur.rank.name,
                "stripes": cur.stripes,
                "since": cur.since.isoformat(),
                "awarded_on": cur.award.awarded_on.isoformat(),
                "discipline": names.get(cur.award.discipline_id or ""),
            }
        )
    return out


def _label(item: Mapping[str, Any]) -> str:
    text = str(item.get("name") or "")
    if item.get("stripes"):
        text += f" ({item['stripes']})"
    if item.get("discipline"):
        text += f", {item['discipline']}"
    return text


def _same(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    keys = ("scale", "code", "name", "stripes", "discipline")
    return all((a.get(k) or None) == (b.get(k) or None) for k in keys)


def export(
    xc: ExchangeContext, athlete: Athlete, columns: set[str], _categories: set[str]
) -> Exported | None:
    items = _items(xc, athlete)
    if "sport_ranks" not in columns:
        items = [i for i in items if i["scale"].startswith("bjj")]
    if not columns & {"belt", "belt_stripes", "belt_since", "stripe_since"}:
        items = [i for i in items if not i["scale"].startswith("bjj")]
    return Exported({"ranks": items}) if items else None


def preview(xc: ExchangeContext, athlete: Athlete | None, data: Mapping[str, Any]) -> list[DiffRow]:
    current = _items(xc, athlete)
    rows = []
    for item in data.get("ranks") or []:
        mine = next((c for c in current if c["scale"] == item.get("scale")), None)
        rows.append(
            DiffRow(
                "ranks",
                xc.t.gettext(
                    "regalia.report.belt"
                    if str(item.get("scale")).startswith("bjj")
                    else "regalia.report.sport_ranks"
                ),
                _label(mine) if mine else "",
                _label(item),
            )
        )
    return rows


def apply(
    xc: ExchangeContext,
    athlete: Athlete | None,
    data: Mapping[str, Any],
    _files: Mapping[str, bytes],
    columns: set[str],
) -> Applied:
    if athlete is None:
        return Applied("skipped")
    ranks = RankService(xc.session, xc.ctx).list()
    by_code = {(r.scale, fold(r.code)): r for r in ranks if r.code}
    by_name = {(r.scale, fold(r.name)): r for r in ranks}
    disciplines = {fold(d.name): d.id for d in DisciplineService(xc.session, xc.ctx).list()}
    current = _items(xc, athlete)
    svc = RankAwardService(xc.session, xc.ctx, xc.perms)
    outcomes: list[str] = []
    for item in data.get("ranks") or []:
        if any(_same(item, c) for c in current):
            outcomes.append("skipped")
            continue
        scale = str(item.get("scale") or "")
        rank = by_code.get((scale, fold(str(item.get("code") or "")))) or by_name.get(
            (scale, fold(str(item.get("name") or "")))
        )
        if rank is None:
            outcomes.append("error")
            continue
        raw = {
            "rank_id": rank.id,
            "stripes": item.get("stripes") or 0,
            "awarded_on": item.get("awarded_on") or item.get("since"),
            "discipline_id": disciplines.get(fold(str(item.get("discipline") or ""))),
            "notes": xc.t.gettext("exchange.imported_note"),
        }
        try:
            saved = svc.create(athlete, raw)
        except (ValidationFailed, PermissionDenied):
            outcomes.append("error")
            continue
        outcomes.append("proposed" if saved.proposed else "applied")
    for outcome in ("applied", "proposed", "error"):
        if outcome in outcomes:
            return Applied(outcome, athlete.id)
    return Applied("skipped", athlete.id)


def writable(xc: ExchangeContext, create: bool) -> bool:
    return xc.perms.decision(f"{REGALIA}.create") != Decision.DENY


HANDLER = FieldHandler(
    key="regalia.ranks",
    module="regalia",
    label_key="perm.athlete.regalia",
    resource=REGALIA,
    columns=COLUMNS,
    export=export,
    preview=preview,
    apply=apply,
    writable=writable,
    order=50,
)
