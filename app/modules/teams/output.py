"""CSV export and print sheet of a team.

Both are built from the same :class:`TeamSheet` so the file and the paper always show the
same rows and the same columns. The CSV is a single file with one block per section (a
title row, a header row, the rows, then an empty row): it opens directly in Excel or
LibreOffice, while a zip of three files would need unpacking first.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.core.reports import csv_safe, format_value
from app.modules.athletes.domain import fold
from app.modules.teams.models import Team
from app.modules.teams.service import SECTIONS, Roster, RosterColumn, TeamService, period_text


@dataclass
class TeamSheet:
    team: Team
    period: str
    sections: list[str]
    roster: Roster
    staff: list[dict[str, Any]] = field(default_factory=list)
    legs: list[dict[str, Any]] = field(default_factory=list)


STAFF_COLUMNS = (
    ("role", "teams.col.staff_role"),
    ("name", "teams.col.name"),
    ("travels", "teams.col.travels"),
    ("phone", "teams.col.phone"),
    ("notes", "teams.col.notes"),
)
LEG_COLUMNS = (
    ("no", "teams.col.no"),
    ("kind", "teams.col.kind"),
    ("title", "teams.col.title"),
    ("when", "teams.col.when"),
    ("place", "teams.col.place"),
    ("transport", "teams.col.transport"),
    ("who", "teams.col.who"),
    ("details", "teams.col.details"),
    ("map_url", "teams.col.map_url"),
)


def parse_sections(raw: str | Sequence[str] | None) -> list[str]:
    if raw is None or raw == "" or raw == []:
        return list(SECTIONS)
    items = raw.split(",") if isinstance(raw, str) else [x for r in raw for x in r.split(",")]
    picked = [s for s in SECTIONS if s in {i.strip() for i in items}]
    return picked or list(SECTIONS)


def build(svc: TeamService, team: Team, sections: Sequence[str]) -> TeamSheet:
    roster = svc.roster(team)
    sheet = TeamSheet(team, period_text(team.starts_on, team.ends_on), list(sections), roster)
    if "staff" in sections:
        sheet.staff = svc.staff_rows(team)
    if "logistics" in sections:
        sheet.legs = svc.leg_view(team, roster)
    return sheet


def leg_who(row: dict[str, Any], t: Any) -> str:
    if row["everyone"]:
        return str(t.gettext("teams.legs.everyone"))
    who = ", ".join(row["who"])
    if row["hidden"]:
        who = ", ".join(x for x in (who, t.ngettext("teams.hidden", row["hidden"])) if x)
    return who


def to_csv(sheet: TeamSheet, t: Any) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")

    def row(values: Sequence[Any]) -> None:
        w.writerow([csv_safe(format_value(v, t)) for v in values])

    team = sheet.team
    row([t.gettext("teams.title"), team.name])
    if sheet.period:
        row([t.gettext("teams.field.dates"), sheet.period])
    if team.destination:
        row([t.gettext("teams.field.destination"), team.destination])
    if team.tournament is not None:
        row([t.gettext("teams.field.tournament_id"), team.tournament.name])
    w.writerow([])
    if "roster" in sheet.sections:
        cols: list[RosterColumn] = sheet.roster.columns
        row([t.gettext("teams.section.roster")])
        row([t.gettext(c.label_key) for c in cols])
        for r in sheet.roster.rows:
            row([r.cells.get(c.key) for c in cols])
        if sheet.roster.hidden:
            row([t.ngettext("teams.hidden", sheet.roster.hidden)])
        w.writerow([])
    if "staff" in sheet.sections:
        row([t.gettext("teams.section.staff")])
        row([t.gettext(label) for _k, label in STAFF_COLUMNS])
        for s in sheet.staff:
            row([s[k] for k, _label in STAFF_COLUMNS])
        w.writerow([])
    if "logistics" in sheet.sections:
        row([t.gettext("teams.section.logistics")])
        row([t.gettext(label) for _k, label in LEG_COLUMNS])
        for n, x in enumerate(sheet.legs, 1):
            leg = x["leg"]
            row(
                [
                    n,
                    x["kind"],
                    leg.title,
                    x["when"],
                    leg.place,
                    x["transport"],
                    leg_who(x, t),
                    leg.details,
                    leg.map_url,
                ]
            )
    return ("﻿" + buf.getvalue()).encode("utf-8")


# Ukrainian national transliteration (simplified: no position-dependent forms).
_UK_FROM = "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя'"
_UK_TO = "a b v h g d e ie zh z y i i i k l m n o p r s t u f kh ts ch sh shch _ iu ia _"
_UK = dict(zip(_UK_FROM, _UK_TO.split(), strict=True))


def slug(text: str) -> str:
    latin = "".join(_UK.get(ch, ch) for ch in fold(text)).replace("_", "")
    ascii_ = unicodedata.normalize("NFKD", latin).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-z0-9]+", "-", ascii_).strip("-")
    return value[:60].strip("-") or "team"


def filename(team: Team, today: date) -> str:
    return f"team-{slug(team.name)}-{today:%Y%m%d}.csv"
