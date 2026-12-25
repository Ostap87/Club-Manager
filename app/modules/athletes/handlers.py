"""Change-request handlers: how proposals for athletes are displayed and applied."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.contact_ways import WAY_LABELS
from app.core.context import ClubContext
from app.core.db import BusinessModel
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.numbers import fmt_number
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage, delete_after_commit
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.domain import format_phone
from app.modules.athletes.duplicates import PossibleDuplicates
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import (
    AthleteRepository,
    AthleteService,
    DisciplineService,
    parse_kg,
    snapshot,
)


def _service(session: Session, ctx: ClubContext) -> AthleteService:
    return AthleteService(session, ctx, PermissionService(session, ctx.actor), current_storage())


def names_of(
    session: Session, ctx: ClubContext, ids: Iterable[str | None], *, deleted: bool = True
) -> dict[str, str]:
    """Full names of the athletes the viewer sees, by id, for ``ChangeHandler.titles``.
    ``deleted``: the deleted ones too, for an administrator."""
    return {a.id: a.full_name for a in found_by_id(AthleteRepository(session, ctx), ids, deleted)}


def found_by_id[M: BusinessModel](
    repo: TenantRepository[M], ids: Iterable[str | None], deleted: bool = True
) -> list[M]:
    """The records of the repository with these ids, as its ``get`` finds them."""
    ask = sorted({i for i in ids if i})
    return [
        row
        for n in range(0, len(ask), 500)
        for row in repo.session.scalars(
            repo.query(include_deleted=deleted).where(repo.model.id.in_(ask[n : n + 500]))
        ).unique()
    ]


def _fmt_date(v: Any) -> str:
    try:
        return date.fromisoformat(str(v)).strftime("%d.%m.%Y")
    except ValueError:
        return str(v)


def ways_text(ways: Any, t: Translator) -> str:
    """The ways to reach a person in their order: "1. Viber, 2. call"."""
    return ", ".join(f"{n}. {t.gettext(WAY_LABELS + str(w))}" for n, w in enumerate(ways, 1))


def parent_text(p: dict[str, Any], t: Translator) -> str:
    """One parent's entry in words: "Name (relation) phone, e-mail, @telegram, the ways
    to reach them."""
    relation = p.get("relation")
    head = " ".join(
        part
        for part in (
            p.get("name") or "",
            f"({t.gettext(f'athletes.parents.relation.{relation}')})" if relation else "",
        )
        if part
    )
    rest = [
        format_phone(str(p["phone"])) if p.get("phone") else "",
        p.get("email") or "",
        f"@{p['telegram']}" if p.get("telegram") else "",
        ways_text(p["contact_ways"], t) if p.get("contact_ways") else "",
    ]
    return " ".join([head, ", ".join(r for r in rest if r)]).strip()


class AthleteChangeHandler(ChangeHandler):
    entity_type = "athlete"
    links = frozenset({"disciplines"})
    label_key = "athletes.entity"
    section = "/athletes"

    def _athlete(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> Athlete | None:
        if not cr.entity_id:
            return None
        try:
            return AthleteRepository(session, ctx).get(cr.entity_id, include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        names = names_of(session, ctx, (cr.entity_id for cr in crs))

        def proposed(p: dict[str, Any]) -> str:
            return " ".join(str(p[k]) for k in ("last_name", "first_name") if p.get(k)) or "—"

        return {cr.id: names.get(cr.entity_id or "") or proposed(cr.payload) for cr in crs}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        repo = AthleteRepository(session, ctx)
        found = {a.id: a for a in found_by_id(repo, (cr.entity_id for cr in crs))}
        return {cr.id: snapshot(found.get(cr.entity_id or "")) for cr in crs}

    def field_label_key(self, field: str) -> str:
        return f"athletes.field.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, "", []):
            return "—"
        if field == "disciplines":
            names = {d.id: d.name for d in DisciplineService(session, ctx).by_ids(value)}
            return ", ".join(names.get(v, "?") for v in value)
        if field in ("birth_date", "joined_date", "consent_date"):
            return _fmt_date(value)
        if field == "sex":
            return t.gettext(f"athletes.sex.{value}")
        if field == "status":
            return t.gettext(f"athletes.status.{value}")
        if field in ("phone", "emergency_phone"):
            return format_phone(str(value))
        if field == "parents":
            return "; ".join(parent_text(p, t) for p in value if isinstance(p, dict))
        if field == "contact_ways":
            return ways_text(value, t)
        if field == "photo":
            return t.gettext("athletes.photo_attached")
        if field == "consent_doc":
            return t.gettext("athletes.document_attached")
        if field == "weight_kg":
            return t.gettext("athletes.kg", value=fmt_number(value))
        return super().format_value(session, ctx, field, value, t)

    def confirmation(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> PossibleDuplicates | None:
        """The warning of the form, looked up anew for whoever decides: with their own
        rights, and with the athletes added since the request was filed."""
        a = self._athlete(session, ctx, cr)
        if cr.action != "create" and a is None:
            return None
        found = _service(session, ctx).possible_duplicates(a, cr.payload)
        return PossibleDuplicates(found) if found is not None else None

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        if cr.action == "create":
            a = None
        else:
            a = self._athlete(session, ctx, cr)
            if a is None or a.deleted_at is not None:
                raise NotFound(f"Athlete {cr.entity_id}")
        # Whoever approves has confirmed it (``ChangeRequestService.approve``).
        found = svc.possible_duplicates(a, cr.payload)
        saved = svc.create_from(cr.payload) if a is None else svc.update_from(a, cr.payload)
        if found is not None:
            svc.log_confirmed(found, saved)
        return saved.id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/athletes/{cr.entity_id}" if cr.entity_id else None

    def decidable(self, session: Session, ctx: ClubContext) -> ColumnElement[bool] | None:
        """A coach may decide edits of athletes of their own member clubs (when they
        also hold the permission the request names: write on those fields)."""
        mine = scoped(
            select(Athlete.id).where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None)),
            ctx,
        )
        return and_(ChangeRequest.action == "update", ChangeRequest.entity_id.in_(mine))

    def discard(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> None:
        """The files a rejected or withdrawn proposal uploaded go once that decision is
        committed; if it is rolled back, the proposal is still pending and keeps them."""
        keys: list[str | None] = []
        photo = cr.payload.get("photo")
        if isinstance(photo, dict):
            keys += [photo.get("full"), photo.get("thumb")]
        keys.append(cr.payload.get("consent_doc"))
        delete_after_commit(session, current_storage(), [str(k) for k in keys if k])


class WeightChangeHandler(ChangeHandler):
    entity_type = "athlete_weight"
    label_key = "athletes.weight_entry"

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        names = names_of(session, ctx, (cr.entity_id for cr in crs), deleted=False)
        return {cr.id: names.get(cr.entity_id or "", "—") for cr in crs}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return {}

    def field_label_key(self, field: str) -> str:
        return f"athletes.field.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, ""):
            return "—"
        if field == "measured_on":
            return _fmt_date(value)
        if field == "weight_kg":
            return t.gettext("athletes.kg", value=fmt_number(value))
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        a = AthleteRepository(session, ctx).get(str(cr.entity_id))
        p = cr.payload
        svc.add_weight_entry(
            a, date.fromisoformat(p["measured_on"]), parse_kg(p["weight_kg"]), p.get("note")
        )
        return a.id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/athletes/{cr.entity_id}#weight"
