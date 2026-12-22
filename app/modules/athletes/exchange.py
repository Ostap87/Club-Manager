"""Exchange-package field handlers for athlete fields (see ``app.modules.exchange``).

Four handlers, one per permission group: core fields (+ photo), contacts, consent
(+ consent scan) and identity documents. Writes go through :class:`AthleteService.save`,
so per-group RBAC, the propose flow, validation and file re-encoding are the same as in
the athlete form.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.modules.athletes.disciplines import name_lookup
from app.modules.athletes.domain import fold
from app.modules.athletes.handlers import parent_text
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import (
    CONTACTS,
    CORE,
    DOCUMENTS,
    FIELD_GROUPS,
    IDENTITY,
    AthleteService,
    PhotoUpload,
    SaveResult,
    snapshot,
)
from app.modules.exchange.extensions import (
    Applied,
    DiffRow,
    ExchangeContext,
    Exported,
    FieldHandler,
    FileCategory,
)

PHOTO = FileCategory("photo", "exchange.files.photo", CORE, sensitive=False)
CONSENT_SCAN = FileCategory("consent_doc", "exchange.files.consent_doc", DOCUMENTS)

# Report column key -> athlete fields it carries.
CORE_COLUMNS: dict[str, tuple[str, ...]] = {
    "full_name": ("last_name", "first_name", "patronymic"),
    "last_name": ("last_name",),
    "first_name": ("first_name",),
    "patronymic": ("patronymic",),
    "nickname": ("nickname",),
    "birth_date": ("birth_date",),
    "sex": ("sex",),
    "status": ("status",),
    "joined": ("joined_date",),
    "disciplines": ("disciplines",),
    "weight_class": ("weight_class_target",),
}
CONTACT_COLUMNS: dict[str, tuple[str, ...]] = {
    "phone": ("phone",),
    "email": ("email",),
    "emergency": ("emergency_name", "emergency_relationship"),
    "emergency_phone": ("emergency_phone",),
    # The entries travel whole (without the coach's mark: it belongs to this club).
    "parents": ("parents",),
    "parents_phone": ("parents",),
}
CONSENT_COLUMNS: dict[str, tuple[str, ...]] = {"consent": ("consent_given", "consent_date")}
IDENTITY_COLUMNS: dict[str, tuple[str, ...]] = {"id_doc_type": FIELD_GROUPS[IDENTITY]}
# Always exported with core read access: needed to recognise the athlete on import.
IDENTITY_KEYS = ("last_name", "first_name", "patronymic", "birth_date")


def _service(xc: ExchangeContext) -> AthleteService:
    return AthleteService(xc.session, xc.ctx, xc.perms, xc.storage, max_upload_mb=xc.max_upload_mb)


def _fields(columns_map: Mapping[str, tuple[str, ...]], columns: set[str]) -> list[str]:
    out: list[str] = []
    for col, fields in columns_map.items():
        if col in columns:
            out += [f for f in fields if f not in out]
    return out


def _display(value: Any, t: Translator) -> str:
    if value is None or value == "" or value == []:
        return ""
    if isinstance(value, bool):
        return "✓" if value else "—"
    if isinstance(value, list):
        if all(isinstance(v, dict) for v in value):  # the parents' entries
            return "; ".join(parent_text(v, t) for v in value)
        return ", ".join(str(v) for v in value)
    if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
        try:
            return date.fromisoformat(value).strftime("%d.%m.%Y")
        except ValueError:
            return value
    return str(value)


def _current(xc: ExchangeContext, athlete: Athlete | None) -> dict[str, Any]:
    state = snapshot(athlete)
    if athlete is not None:
        state["disciplines"] = sorted(d.name for d in athlete.disciplines if d.is_active)
    return state


def _discipline_ids(xc: ExchangeContext, names: Any) -> list[str]:
    """Map discipline names/codes from the package to this installation's ids
    (unknown ones are dropped: disciplines are configuration, not athlete data).
    Names the built-ins had before their variants came still match."""
    lookup = name_lookup(_service(xc).disciplines.list(), fold)
    return sorted({lookup[fold(str(n))] for n in names or [] if fold(str(n)) in lookup})


def _outcome(result: SaveResult) -> Applied:
    athlete_id = result.athlete.id if result.athlete is not None else None
    if result.applied:
        return Applied("applied", athlete_id)
    if result.proposed:
        return Applied("proposed", athlete_id)
    return Applied("skipped", athlete_id)


def _make(
    key: str,
    label_key: str,
    resource: str,
    columns_map: Mapping[str, tuple[str, ...]],
    *,
    files: tuple[FileCategory, ...] = (),
    sensitive: bool = False,
    creates: bool = False,
    order: int = 100,
) -> FieldHandler:
    def export(
        xc: ExchangeContext, athlete: Athlete, columns: set[str], categories: set[str]
    ) -> Exported | None:
        state = snapshot(athlete)
        state["disciplines"] = sorted(d.name for d in athlete.disciplines if d.is_active)
        fields = _fields(columns_map, columns)
        if creates:
            fields = list(dict.fromkeys([*IDENTITY_KEYS, *fields]))
        out = Exported({f: state.get(f) for f in fields})
        for cat in files:
            if cat.key not in categories:
                continue
            stored = athlete.photo_key if cat is PHOTO else athlete.consent_doc_key
            blob = xc.storage.get(stored) if stored else None
            if blob is not None:
                out.files[cat.key] = blob
        return out if out.data or out.files else None

    def preview(
        xc: ExchangeContext, athlete: Athlete | None, data: Mapping[str, Any]
    ) -> list[DiffRow]:
        current = _current(xc, athlete)
        rows = []
        for f, value in data.items():
            label = xc.t.gettext(f"athletes.field.{f}")
            rows.append(DiffRow(f, label, _display(current.get(f), xc.t), _display(value, xc.t)))
        return rows

    def apply(
        xc: ExchangeContext,
        athlete: Athlete | None,
        data: Mapping[str, Any],
        blobs: Mapping[str, bytes],
        columns: set[str],
    ) -> Applied:
        wanted = set(_fields(columns_map, columns))
        if creates and athlete is None:
            wanted |= set(IDENTITY_KEYS)
        raw: dict[str, Any] = {f: v for f, v in data.items() if f in wanted}
        if "disciplines" in raw:
            raw["disciplines"] = _discipline_ids(xc, raw["disciplines"])
        if athlete is None:
            raw["member_club"] = xc.target_member_club_id
        photo = PhotoUpload(blobs[PHOTO.key]) if PHOTO in files and PHOTO.key in blobs else None
        consent = blobs.get(CONSENT_SCAN.key) if CONSENT_SCAN in files else None
        if not raw and photo is None and consent is None:
            return Applied("skipped", athlete.id if athlete else None)
        try:
            # The person chose the action of the row with its warning in the preview
            # (a row with possible duplicates is skipped unless they say otherwise).
            result = _service(xc).save(
                athlete, raw, photo=photo, consent_doc=consent, confirm_duplicate=True
            )
        except ValidationFailed as e:
            return Applied("error", athlete.id if athlete else None, next(iter(e.errors.values())))
        except PermissionDenied:
            return Applied("error", athlete.id if athlete else None, "exchange.error.permission")
        return _outcome(result)

    def writable(xc: ExchangeContext, create: bool) -> bool:
        action = "create" if create else "update"
        return xc.perms.decision(f"{resource}.{action}") != Decision.DENY

    return FieldHandler(
        key=key,
        module="athletes",
        label_key=label_key,
        resource=resource,
        columns=frozenset(columns_map),
        export=export,
        preview=preview,
        apply=apply,
        writable=writable,
        file_categories=files,
        sensitive=sensitive,
        creates_athlete=creates,
        order=order,
    )


HANDLERS = [
    _make(
        "athletes.core",
        "perm.athlete.core",
        CORE,
        CORE_COLUMNS,
        files=(PHOTO,),
        creates=True,
        order=10,
    ),
    _make("athletes.contacts", "perm.athlete.contacts", CONTACTS, CONTACT_COLUMNS, order=20),
    _make(
        "athletes.consent",
        "perm.athlete.documents",
        DOCUMENTS,
        CONSENT_COLUMNS,
        files=(CONSENT_SCAN,),
        sensitive=True,
        order=30,
    ),
    _make(
        "athletes.identity",
        "perm.athlete.identity",
        IDENTITY,
        IDENTITY_COLUMNS,
        sensitive=True,
        order=40,
    ),
]
