"""The document tiles of the athlete profile (spec 2.9): one tile per document with a
status, the facts, the notes and the actions. The template decides which edit actions the
actor may use (``DocAction.edit``); everything else is settled here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.athletes.models import Athlete
    from app.modules.athletes.views import AthleteView

SOON_DAYS = 30

IDENTITY = "athlete.identity"
DOCUMENTS = "athlete.documents"

ID_DOC_FIELDS = frozenset(
    {
        "id_doc_type",
        "id_doc_series",
        "id_doc_number",
        "id_doc_issued_by",
        "id_doc_issued_on",
        "id_doc_valid_until",
        "id_doc_record_no",
        "birth_cert_series",
        "birth_cert_number",
        "birth_cert_issued_by",
        "birth_cert_issued_on",
    }
)
PASSPORT_FIELDS = frozenset({"sport_passport_number", "sport_passport_issued_on"})
CONSENT_FIELDS = frozenset({"consent_given", "consent_date", "consent_doc", "consent_doc_key"})

ID_DOC_KINDS = ("passport_book", "id_card", "foreign")

# status -> (badge tone, icon)
STATUS_LOOK = {
    "present": ("success", "check"),
    "missing": ("muted", "x"),
    "expired": ("danger", "alert"),
    "unconfirmed": ("warning", "help"),
}


@dataclass(frozen=True)
class DocText:
    """A catalog key with its argument: a date (formatted by the template) or a count."""

    key: str
    date: date | None = None
    n: int | None = None


@dataclass(frozen=True)
class DocNote:
    text: DocText
    icon: str
    tone: str  # "amber" or "rose"


@dataclass(frozen=True)
class DocAction:
    key: str
    label_key: str
    href: str
    icon: str
    edit: bool = False  # needs write or propose on the tile's resource
    new_tab: bool = False
    hook: str = ""  # a data attribute without the "data-" prefix


@dataclass(frozen=True)
class DocTile:
    key: str
    title_key: str
    resource: str
    status: str
    status_key: str
    tone: str
    icon: str
    facts: tuple[DocText, ...]
    notes: tuple[DocNote, ...]
    actions: tuple[DocAction, ...]
    change_id: str | None = None


def _as_date(today: date | str) -> date:
    return today if isinstance(today, date) else date.fromisoformat(str(today)[:10])


def _pending_id(athlete: Athlete, pending: Sequence[Any], fields: frozenset[str]) -> str | None:
    """The first pending change request of this athlete that touches one of ``fields``.
    Takes change views (``.cr``) or the requests themselves."""
    for item in pending:
        cr = getattr(item, "cr", item)
        if getattr(cr, "entity_type", None) != "athlete" or cr.entity_id != athlete.id:
            continue
        if getattr(cr, "status", "pending") != "pending":
            continue
        payload = cr.payload if isinstance(cr.payload, dict) else {}
        if fields.intersection(payload):
            return str(cr.id)
    return None


def _status(present: bool, expired: bool, change_id: str | None) -> str:
    if change_id and (not present or expired):
        return "unconfirmed"
    if not present:
        return "missing"
    return "expired" if expired else "present"


def _tile(
    key: str,
    title_key: str,
    resource: str,
    status: str,
    status_key: str,
    facts: list[DocText],
    notes: list[DocNote],
    actions: list[DocAction],
    change_id: str | None,
) -> DocTile:
    tone, icon = STATUS_LOOK[status]
    if change_id:
        notes.append(DocNote(DocText("athletes.doc.pending"), "clock", "amber"))
    return DocTile(
        key=key,
        title_key=title_key,
        resource=resource,
        status=status,
        status_key=status_key,
        tone=tone,
        icon=icon,
        facts=tuple(facts),
        notes=tuple(notes),
        actions=tuple(actions),
        change_id=change_id,
    )


def _pending_action(change_id: str) -> DocAction:
    return DocAction("pending", "athletes.doc.pending_open", f"/changes/{change_id}", "clock")


def _status_key_m(status: str) -> str:
    if status == "unconfirmed":
        return "athletes.doc.status.unconfirmed"
    return f"athletes.doc.status.{status}.m"


def _identity_actions(a: Athlete, present: bool, change_id: str | None) -> list[DocAction]:
    edit_href = f"/athletes/{a.id}/edit#g-identity"
    actions: list[DocAction] = []
    if present:
        actions.append(DocAction("details", "athletes.doc.details_open", "#doc-details", "shield"))
    if change_id:
        actions.append(_pending_action(change_id))
    elif present:
        actions.append(DocAction("change", "athletes.doc.change", edit_href, "pencil", edit=True))
    else:
        actions.append(DocAction("enter", "athletes.doc.enter", edit_href, "plus", edit=True))
    return actions


def _identity(a: Athlete, today: date, pending: Sequence[Any]) -> DocTile:
    change_id = _pending_id(a, pending, ID_DOC_FIELDS)
    facts: list[DocText] = []
    notes: list[DocNote] = []
    expired = False
    if a.id_doc_number:
        kind = a.id_doc_type if a.id_doc_type in ID_DOC_KINDS else None
        facts.append(
            DocText(f"athletes.id_doc_type.{kind}" if kind else "athletes.identity.id_doc")
        )
        until = a.id_doc_valid_until
        if until is None:
            facts.append(DocText("athletes.doc.no_expiry"))
        else:
            facts.append(DocText("athletes.doc.valid_until", date=until))
            left = (until - today).days
            if left < 0:
                expired = True
                notes.append(
                    DocNote(DocText("athletes.doc.expired_note", date=until), "alert", "rose")
                )
            elif left == 0:
                notes.append(DocNote(DocText("athletes.doc.expires_today"), "clock", "amber"))
            elif left <= SOON_DAYS:
                notes.append(DocNote(DocText("athletes.doc.expires_in", n=left), "clock", "amber"))
        present = True
    elif a.birth_cert_number:
        facts += [DocText("athletes.identity.birth_cert"), DocText("athletes.doc.no_expiry")]
        present = True
    else:
        facts.append(DocText("athletes.doc.none"))
        present = False
    status = _status(present, expired, change_id)
    actions = _identity_actions(a, present, change_id)
    return _tile(
        "identity",
        "athletes.doc.identity",
        IDENTITY,
        status,
        _status_key_m(status),
        facts,
        notes,
        actions,
        change_id,
    )


def _passport(a: Athlete, pending: Sequence[Any]) -> DocTile:
    change_id = _pending_id(a, pending, PASSPORT_FIELDS)
    present = bool(a.sport_passport_number)
    facts: list[DocText] = []
    if present:
        issued = a.sport_passport_issued_on
        facts.append(
            DocText("athletes.doc.issued", date=issued)
            if issued
            else DocText("athletes.doc.no_date")
        )
        facts.append(DocText("athletes.doc.no_expiry"))
    else:
        facts.append(DocText("athletes.doc.none"))
    status = _status(present, False, change_id)
    return _tile(
        "sport_passport",
        "athletes.identity.sport_passport",
        IDENTITY,
        status,
        _status_key_m(status),
        facts,
        [],
        _identity_actions(a, present, change_id),
        change_id,
    )


def _consent(a: Athlete, view: AthleteView, pending: Sequence[Any]) -> DocTile:
    change_id = _pending_id(a, pending, CONSENT_FIELDS)
    present = bool(a.consent_given)
    edit_href = f"/athletes/{a.id}/edit#g-docs"
    # Always saved, never shown: a tab of its own would stay empty.
    scan = DocAction("scan", "athletes.doc.scan_open", f"/athletes/{a.id}/consent-doc", "download")
    form = DocAction(
        "form",
        "athletes.consent.form",
        f"/athletes/{a.id}/consent-form",
        "printer",
        hook="consent-form",
    )
    facts: list[DocText] = []
    notes: list[DocNote] = []
    actions: list[DocAction] = []
    if present:
        when = a.consent_date
        facts.append(
            DocText("athletes.doc.issued", date=when) if when else DocText("athletes.doc.no_date")
        )
        facts.append(DocText("athletes.doc.no_expiry"))
        if a.consent_doc_key:
            actions.append(scan)
            if change_id:
                actions.append(_pending_action(change_id))
            else:
                actions.append(
                    DocAction("change", "athletes.doc.change", edit_href, "pencil", edit=True)
                )
        else:
            facts.append(DocText("athletes.doc.no_scan"))
            if change_id:
                actions.append(_pending_action(change_id))
            actions.append(
                DocAction("scan_add", "athletes.doc.scan_add", edit_href, "plus", edit=True)
            )
            actions.append(replace(form, edit=True))
    else:
        facts.append(DocText("athletes.doc.none"))
        if view.minor:
            notes.append(DocNote(DocText("athletes.doc.required_minor"), "alert", "rose"))
        actions.append(form)
        if change_id:
            actions.append(_pending_action(change_id))
        else:
            actions.append(DocAction("enter", "athletes.doc.enter", edit_href, "plus", edit=True))
    status = _status(present, False, change_id)
    status_key = {
        "present": "athletes.consent_recorded",
        "missing": "athletes.consent_missing",
        "unconfirmed": "athletes.doc.status.unconfirmed",
    }[status]
    return _tile(
        "consent",
        "athletes.field.consent_given",
        DOCUMENTS,
        status,
        status_key,
        facts,
        notes,
        actions,
        change_id,
    )


def tiles(
    athlete: Athlete, view: AthleteView, pending: Sequence[Any], today: date | str
) -> list[DocTile]:
    """The tiles the actor may see, in the order identity, sport passport, consent.

    ``pending``: the change views (or requests) waiting for this athlete; ``today``: the
    club's date. An athlete in the trash gets no actions."""
    day = _as_date(today)
    out: list[DocTile] = []
    if view.can_identity:
        out += [_identity(athlete, day, pending), _passport(athlete, pending)]
    if view.can_documents:
        out.append(_consent(athlete, view, pending))
    if athlete.deleted_at is not None:
        out = [replace(t, actions=()) for t in out]
    return out
