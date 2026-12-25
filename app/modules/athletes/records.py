"""Athlete-linked records: a reusable base for modules that attach rows to an athlete
(belts, ranks, titles, results, federation memberships, insurance...).

It centralises the rules every such module must follow:

* the athlete must be visible to the actor (tenant + coach member-club scope);
* create/update are routed by the actor's decision for the module resource: ALLOW
  writes directly, PROPOSE stores a change request for admin approval (with a field
  level before/after diff), DENY raises :class:`PermissionDenied`;
* deletes are soft and admin-only (enforced by :class:`TenantRepository`);
* a generic :class:`RecordChangeHandler` displays and applies proposals.

Subclasses only declare the model, resource and fields, and implement :meth:`clean`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import Select, and_, or_
from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import BusinessModel
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.handlers import found_by_id, names_of
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import AthleteRepository


def jsonable(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def fmt_date(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
    except ValueError:
        return str(value)


# ---- input parsing helpers (shared by record modules) -----------------------------------


class Cleaner:
    """Collects field errors while parsing a raw mapping (form or JSON)."""

    def __init__(self, raw: Mapping[str, Any], prefix: str) -> None:
        self.raw = raw
        self.prefix = prefix
        self.errors: dict[str, str] = {}

    def _raw(self, name: str) -> str:
        v = self.raw.get(name)
        return "" if v is None else str(v).strip()

    def text(self, name: str, max_len: int, *, required: bool = False) -> str | None:
        value = " ".join(self._raw(name).split())
        if not value:
            if required:
                self.errors[name] = "athletes.error.required"
            return None
        if len(value) > max_len:
            self.errors[name] = "athletes.error.too_long"
        return value[:max_len]

    def long_text(self, name: str, max_len: int) -> str | None:
        value = self._raw(name)
        if len(value) > max_len:
            self.errors[name] = "athletes.error.too_long"
        return value[:max_len] or None

    def day(
        self, name: str, *, required: bool = False, not_future: date | None = None
    ) -> date | None:
        value = self._raw(name)
        if not value:
            if required:
                self.errors[name] = "athletes.error.required"
            return None
        try:
            d = date.fromisoformat(value[:10])
        except ValueError:
            self.errors[name] = "athletes.error.date"
            return None
        if not_future is not None and d > not_future:
            self.errors[name] = "athletes.error.future"
        return d

    def integer(
        self, name: str, lo: int, hi: int, *, default: int | None = None, required: bool = False
    ) -> int | None:
        value = self._raw(name)
        if not value:
            if required:
                self.errors[name] = "athletes.error.required"
            return default
        try:
            n = int(value)
        except ValueError:
            self.errors[name] = "athletes.error.number"
            return default
        if not lo <= n <= hi:
            self.errors[name] = "athletes.error.number"
        return n

    def decimal(self, name: str, lo: Decimal, hi: Decimal) -> Decimal | None:
        value = self._raw(name).replace(",", ".")
        if not value:
            return None
        try:
            d = Decimal(value).quantize(Decimal("0.01"))
        except ArithmeticError:
            self.errors[name] = "athletes.error.number"
            return None
        if not lo <= d <= hi:
            self.errors[name] = "athletes.error.number"
        return d

    def flag(self, name: str) -> bool:
        v = self.raw.get(name)
        if isinstance(v, bool):
            return v
        return str(v or "").strip().lower() in ("1", "true", "on", "yes")

    def choice(
        self, name: str, allowed: Sequence[str] | set[str], *, required: bool = False
    ) -> str | None:
        value = self._raw(name)
        if not value:
            if required:
                self.errors[name] = "athletes.error.required"
            return None
        if value not in allowed:
            self.errors[name] = "athletes.error.choice"
            return None
        return value

    def error(self, name: str, key: str) -> None:
        self.errors.setdefault(name, key)

    def done(self) -> None:
        if self.errors:
            raise ValidationFailed(self.errors)


# ---- service base -----------------------------------------------------------------------


@dataclass
class Saved[M]:
    record: M | None
    change: ChangeRequest | None = None

    @property
    def proposed(self) -> bool:
        return self.change is not None


class RecordService[M: BusinessModel]:
    """CRUD for one athlete-linked record type, honouring RBAC and the propose flow."""

    model: ClassVar[type[Any]]
    resource: ClassVar[str]
    entity_type: ClassVar[str]
    fields: ClassVar[tuple[str, ...]]
    order_by: ClassVar[tuple[Any, ...]] = ()

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        model = self.model

        class _Repo(TenantRepository[Any]):
            pass

        _Repo.model = model
        self.repo: TenantRepository[Any] = _Repo(session, ctx)
        self.athletes = AthleteRepository(session, ctx)

    # ---- hooks ------------------------------------------------------------------------

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        raise NotImplementedError

    def after_create(self, obj: M, athlete: Athlete) -> None:
        """Publish domain events etc."""

    def after_update(self, obj: M, athlete: Athlete) -> None:
        """Publish domain events etc."""

    # ---- queries ----------------------------------------------------------------------

    def athlete(self, athlete_id: str) -> Athlete:
        return self.athletes.get(athlete_id)

    def query(self) -> Select[Any]:
        return self.repo.query()

    def for_athlete(self, athlete: Athlete) -> list[M]:
        stmt = self.repo.query().where(self.model.athlete_id == athlete.id)
        if self.order_by:
            stmt = stmt.order_by(*self.order_by)
        return list(self.repo.list(stmt))

    def get(self, record_id: str, athlete: Athlete | None = None) -> M:
        obj = self.repo.get(record_id)
        if athlete is not None and obj.athlete_id != athlete.id:
            raise NotFound(f"{self.model.__name__} {record_id}")
        # Coach scope: the owning athlete must be visible too.
        self.athletes.get(obj.athlete_id)
        return obj  # type: ignore[no-any-return]

    def snapshot(self, obj: M | None) -> dict[str, Any]:
        if obj is None:
            return {}
        return {f: jsonable(getattr(obj, f)) for f in self.fields}

    # ---- permissions ------------------------------------------------------------------

    def decision(self, action: str = "create") -> Decision:
        return self.perms.decision(f"{self.resource}.{action}")

    def can_edit(self) -> bool:
        return self.decision("update") in (Decision.ALLOW, Decision.PROPOSE)

    # ---- writes -----------------------------------------------------------------------

    def create(self, athlete: Athlete, raw: Mapping[str, Any]) -> Saved[M]:
        decision = self.perms.require(f"{self.resource}.create", allow_propose=True)
        values = self.clean(raw, athlete)
        if decision == Decision.PROPOSE:
            cr = ChangeRequestService(self.session, self.ctx).propose(
                self.entity_type,
                "create",
                {k: jsonable(v) for k, v in values.items()},
                entity_id=athlete.id,
            )
            return Saved(None, cr)
        return Saved(self.insert(athlete, values))

    def insert(self, athlete: Athlete, values: Mapping[str, Any]) -> M:
        obj = self.repo.add(self.model(athlete_id=athlete.id, **values))
        self.session.flush()
        self.after_create(obj, athlete)
        return obj  # type: ignore[no-any-return]

    def update(self, obj: M, raw: Mapping[str, Any]) -> Saved[M]:
        decision = self.perms.require(f"{self.resource}.update", allow_propose=True)
        athlete = self.athletes.get(obj.athlete_id)  # type: ignore[attr-defined]
        values = self.clean(raw, athlete)
        before = self.snapshot(obj)
        changed = {k: jsonable(v) for k, v in values.items() if jsonable(v) != before.get(k)}
        if not changed:
            return Saved(obj)
        if decision == Decision.PROPOSE:
            cr = ChangeRequestService(self.session, self.ctx).propose(
                self.entity_type,
                "update",
                changed,
                before={k: before.get(k) for k in changed},
                entity_id=obj.id,
            )
            return Saved(None, cr)
        return Saved(self.apply_update(obj, athlete, values))

    def apply_update(self, obj: M, athlete: Athlete, values: Mapping[str, Any]) -> M:
        self.repo.update(obj, dict(values))
        self.session.flush()
        self.after_update(obj, athlete)
        return obj

    def delete(self, obj: M) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{self.resource}.delete")
        self.repo.soft_delete(obj)


def pending_count(
    session: Session,
    ctx: ClubContext,
    entity_type: str,
    athlete: Athlete,
    record_ids: Iterable[str] = (),
) -> int:
    """Change requests waiting for approval in one profile block: proposed new records of
    the athlete (``entity_id`` is the athlete) and proposed edits of the block's records.
    Only requests the actor may see count: an administrator sees all, a coach their own
    and those they may decide."""
    ids = [rid for rid in record_ids if rid]
    creates = and_(ChangeRequest.action == "create", ChangeRequest.entity_id == athlete.id)
    target = or_(creates, ChangeRequest.entity_id.in_(ids)) if ids else creates
    return ChangeRequestService(session, ctx).count_pending(
        ChangeRequest.entity_type == entity_type, target
    )


# ---- change handler -------------------------------------------------------------------


class RecordChangeHandler(ChangeHandler):
    """Displays and applies proposals for a :class:`RecordService`.

    ``entity_id`` is the athlete for ``create`` and the record for ``update``.
    """

    def __init__(
        self,
        factory: Callable[[Session, ClubContext], RecordService[Any]],
        entity_type: str,
        label_key: str,
        field_prefix: str,
        anchor: str,
        formatters: Mapping[str, Callable[[Session, ClubContext, Any, Translator], str]]
        | None = None,
    ) -> None:
        self.factory = factory
        self.entity_type = entity_type
        self.label_key = label_key
        self.field_prefix = field_prefix
        self.anchor = anchor
        self.formatters = dict(formatters or {})

    def _service(self, session: Session, ctx: ClubContext) -> RecordService[Any]:
        return self.factory(session, ctx)

    def _athlete_id(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str | None:
        if cr.action == "create":
            return cr.entity_id
        svc = self._service(session, ctx)
        try:
            return str(svc.repo.get(str(cr.entity_id), include_deleted=True).athlete_id)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        edited = [cr.entity_id for cr in crs if cr.action != "create"]
        repo = self._service(session, ctx).repo
        of = {r.id: str(r.athlete_id) for r in found_by_id(repo, edited)} if edited else {}
        about = {
            cr.id: (cr.entity_id if cr.action == "create" else of.get(cr.entity_id or "")) or ""
            for cr in crs
        }
        names = names_of(session, ctx, about.values())
        return {cr_id: names.get(athlete_id, "—") for cr_id, athlete_id in about.items()}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        svc = self._service(session, ctx)
        edited = [cr.entity_id for cr in crs if cr.action != "create"]
        found = {r.id: svc.snapshot(r) for r in found_by_id(svc.repo, edited)}
        return {
            cr.id: found.get(cr.entity_id or "", {}) if cr.action != "create" else {} for cr in crs
        }

    def field_label_key(self, field: str) -> str:
        return f"{self.field_prefix}.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, "", []):
            return "—"
        if field in self.formatters:
            return self.formatters[field](session, ctx, value, t)
        if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
            return fmt_date(value)
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = self._service(session, ctx)
        if cr.action == "create":
            athlete = svc.athletes.get(str(cr.entity_id))
            obj = svc.insert(athlete, svc.clean(cr.payload, athlete))
            return str(obj.id)
        obj = svc.repo.get(str(cr.entity_id))
        athlete = svc.athletes.get(obj.athlete_id)
        merged = {**svc.snapshot(obj), **cr.payload}
        svc.apply_update(obj, athlete, svc.clean(merged, athlete))
        return str(obj.id)

    def url(self, cr: ChangeRequest) -> str | None:
        if cr.action == "create" and cr.entity_id:
            return f"/athletes/{cr.entity_id}#{self.anchor}"
        return None
