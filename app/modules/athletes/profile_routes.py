"""The athlete profile: page, progress, photo, consent file, weight and lifecycle."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Query, Request
from fastapi.responses import Response
from sqlalchemy import or_, select

from app.core.audit.labels import HIDDEN_COLUMNS, field_key
from app.core.audit.privacy import AuditEntry, visible_entry
from app.core.audit.retention import kept_text
from app.core.audit.service import record_download
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import AuditLog, ChangeRequest, ChangeStatus
from app.core.numbers import fmt_number
from app.core.purge import PurgeKept
from app.core.rbac.admin_rights import DENIED_MESSAGE, has_admin_right
from app.core.rbac.permissions import Level
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import StorageDep, file_response
from app.core.storage.names import document_name
from app.core.watch import count_card
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes import documents, history
from app.modules.athletes.basket import basket_state
from app.modules.athletes.charts import LineChart, line_chart
from app.modules.athletes.coach_contacts import staff_chat
from app.modules.athletes.extensions import (
    HEADER_BADGES,
    PROFILE_SECTION,
    PROGRESS,
    TIMELINE,
    BlockSummary,
    HeaderBadge,
    HeaderBadgeProvider,
    ProfileSection,
    ProgressBlock,
    TimelineEntry,
    TimelineProvider,
)
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import (
    CORE,
    DOCUMENTS,
    WEIGHT,
    AgeGroupService,
)
from app.modules.athletes.trash import documents_note, purge_refusal
from app.modules.athletes.views import AthleteView, _service, _visible, verifier_names

web = APIRouter(include_in_schema=False)

# The entity type of change requests to the core record (athletes/service.py).
ATHLETE_ENTITY = "athlete"


@dataclass(frozen=True)
class ProfileBlock:
    """A module block as the profile renders it: the section, its context, whether it
    starts open and its head line."""

    section: ProfileSection
    ctx: dict[str, Any]
    open: bool
    summary: BlockSummary | None


def _block(section: ProfileSection, sctx: dict[str, Any], t: Translator) -> ProfileBlock:
    summary = section.summary(sctx, t) if section.summary is not None else None
    is_open = bool(sctx.get("block_open", section.default_open))
    return ProfileBlock(section, sctx, is_open or not section.collapsible, summary)


def _sections(
    db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete, t: Translator
) -> list[ProfileBlock]:
    out = [
        _block(item, sctx, t)
        for item in _visible(db, ctx, perms, PROFILE_SECTION)
        if isinstance(item, ProfileSection) and (sctx := item.context(db, ctx, a)) is not None
    ]
    return sorted(out, key=lambda b: b.section.order)


def _header_badges(
    db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete
) -> list[HeaderBadge]:
    out: list[HeaderBadge] = []
    for item in _visible(db, ctx, perms, HEADER_BADGES):
        if isinstance(item, HeaderBadgeProvider):
            out.extend(item.badges(db, ctx, a))
    return out


TIMELINE_LIMIT = 40


def _timeline(
    db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete, t: Any, weights: list[Any]
) -> list[TimelineEntry]:
    entries: list[TimelineEntry] = []
    for item in _visible(db, ctx, perms, TIMELINE):
        if isinstance(item, TimelineProvider) and item.progress:
            entries.extend(history.opened(db, ctx, perms, e) for e in item.entries(db, ctx, a, t))
    if a.joined_date:
        entries.append(
            TimelineEntry(
                a.joined_date,
                "joined",
                t.gettext("athletes.timeline.joined"),
                icon="star",
                color="violet",
            )
        )
    # Weigh-ins: only the first one of each month keeps the timeline readable.
    seen: set[tuple[int, int]] = set()
    for w in weights:
        key = (w.measured_on.year, w.measured_on.month)
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            TimelineEntry(
                w.measured_on,
                "weight",
                t.gettext("athletes.kg", value=fmt_number(w.weight_kg)),
                w.note or "",
                icon="scale",
                color="sky",
            )
        )
    entries.sort(key=lambda e: e.on, reverse=True)
    return entries[:TIMELINE_LIMIT]


@dataclass(frozen=True)
class WeightProgress:
    """The weight block of the progress history: chart and summary over all weigh-ins."""

    chart: LineChart | None
    count: int
    first: Any = None  # WeightEntry
    last: Any = None
    lowest: Decimal | None = None
    highest: Decimal | None = None

    @property
    def delta(self) -> Decimal | None:
        if self.count < 2:
            return None
        return Decimal(self.last.weight_kg) - Decimal(self.first.weight_kg)


def weight_progress(weights: Sequence[Any]) -> WeightProgress:
    """Summarise weigh-ins ordered oldest first."""
    if not weights:
        return WeightProgress(None, 0)
    values = [w.weight_kg for w in weights]
    chart = line_chart([(w.measured_on, w.weight_kg) for w in weights])
    return WeightProgress(chart, len(weights), weights[0], weights[-1], min(values), max(values))


def _progress(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    a: Athlete,
    t: Any,
    weights: list[Any] | None,
    *,
    with_timeline: bool = True,
) -> dict[str, Any]:
    """Context of the progress history; ``weights`` is None without weight permission. The
    profile has no timeline in it: the history next to it says the same."""
    blocks = sorted(
        (
            (item, item.context(db, ctx, a))
            for item in _visible(db, ctx, perms, PROGRESS)
            if isinstance(item, ProgressBlock)
        ),
        key=lambda x: x[0].order,
    )
    return {
        "weight": weight_progress(weights) if weights is not None else None,
        "blocks": blocks,
        "timeline": _timeline(db, ctx, perms, a, t, weights or []) if with_timeline else [],
    }


@web.get("/athletes/{athlete_id}/progress")
def athlete_progress(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    """Progress history: a fragment for the dialog (HTMX) or a page of its own."""
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=ctx.actor.is_admin)
    weights = list(svc.weight_history(a)) if perms.can_read(WEIGHT) else None
    progress = _progress(db, ctx, perms, a, page.t, weights)
    template = "athletes/_progress_dialog.html" if page.is_htmx else "athletes/progress.html"
    return page.render(template, a=a, progress=progress)


@web.get("/athletes/{athlete_id}/history")
def athlete_history(
    athlete_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    kind: str = "",
    n: str = "",
) -> Response:
    """The athlete's history: the block alone for HTMX, or a page of its own."""
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=ctx.actor.is_admin)
    events = history.staff(db, ctx, perms, a, page.t, kind, n)
    template = "athletes/_events.html" if page.is_htmx else "athletes/events.html"
    response: Response = page.render(template, a=a, events=events, base=f"/athletes/{a.id}/history")
    own = f"/athletes/{a.id}"
    return history.unkept(request, response, events, own, f"{own}/history")


# Tabs of the athlete profile: key, label, icon. Modules place their sections with
# ``ProfileSection.tab``; a tab without anything to show for this viewer is left out.
PROFILE_TABS = (
    ("overview", "athletes.tab.overview", "user"),
    ("training", "athletes.tab.training", "calendar"),
    ("health", "athletes.tab.health", "heart"),
    ("sport", "athletes.tab.sport", "trophy"),
    ("competitions", "athletes.tab.competitions", "star"),
    ("contact", "athletes.tab.contact", "send"),
    ("history", "athletes.tab.history", "history"),
)
_TAB_KEYS = frozenset(key for key, _label, _icon in PROFILE_TABS)
# Old tab keys still accepted from modules (``ProfileSection.tab``) and in ``?tab=``.
TAB_ALIASES = {"payments": "training"}


def _tab_key(tab: str) -> str:
    return TAB_ALIASES.get(tab, tab)


def _sections_by_tab(blocks: list[ProfileBlock]) -> dict[str, list[ProfileBlock]]:
    out: dict[str, list[ProfileBlock]] = {}
    for b in blocks:
        tab = _tab_key(b.section.tab)
        tab = tab if tab in _TAB_KEYS else "overview"
        out.setdefault(tab, []).append(b)
    return out


def _weight_summary(weights: Sequence[Any], t: Translator) -> BlockSummary:
    if not weights:
        return BlockSummary(t.gettext("athletes.weight.empty"))
    last = weights[-1]
    text = t.gettext(
        "athletes.summary.weight",
        value=fmt_number(last.weight_kg),
        date=last.measured_on.strftime("%d.%m.%Y"),
    )
    return BlockSummary(text)


def _changes_summary(rows: Sequence[AuditEntry], page: Any) -> BlockSummary:
    if not rows:
        return BlockSummary(page.t.gettext("athletes.profile.no_history"))
    return BlockSummary(
        page.t.gettext("athletes.summary.changes", when=page.fmt_dt(rows[0].created_at))
    )


def _pending_fields(pending: Sequence[ChangeRequest]) -> set[str]:
    """Core fields named in a pending request: they get the "awaits approval" mark."""
    out: set[str] = set()
    for cr in pending:
        if cr.entity_type == ATHLETE_ENTITY and cr.action == "update":
            out.update(cr.payload or {})
    return out


# Technical columns of a parent entry that say nothing to the reader of the history.
_PARENT_HIDDEN = frozenset({"id", "athlete_id", "club_id", "position"})
_EMPTY: tuple[Any, ...] = (None, "", [], {})


def _changed_fields(h: AuditEntry, t: Translator, hidden: frozenset[str]) -> list[str]:
    """The labels of what an entry changed, as the change log names them: no technical
    columns, no id next to the name it stands for, a new record's empty fields left out."""
    changes = h.changes or {}
    out: list[str] = []
    for column, change in changes.items():
        if column.startswith("_") or column in HIDDEN_COLUMNS or column in hidden:
            continue
        if column.endswith("_id") and column[:-3] in changes:
            continue
        after = change[1] if isinstance(change, list | tuple) and len(change) == 2 else change
        if h.action == "create" and after in _EMPTY:
            continue
        key = field_key(h.entity_type, column, t.has)
        label = t.gettext(key) if key else column
        if label not in out:
            out.append(label)
    return out


def _history(rows: list[AuditEntry], a: Athlete, t: Translator) -> list[dict[str, Any]]:
    """The profile's history entries: the athlete's own and their parent entries' ones,
    the latter labelled with the entry's number and without the technical columns."""
    numbers = {p.id: p.position + 1 for p in a.parent_rows}
    out = []
    for h in rows:
        label = ""
        hidden: frozenset[str] = frozenset()
        if h.entity_type == "athlete_parent":
            label = t.gettext("athletes.parents.history_entry", n=numbers.get(h.entity_id or "", 1))
            hidden = _PARENT_HIDDEN
        out.append({"h": h, "label": label, "fields": _changed_fields(h, t, hidden)})
    return out


@web.get("/athletes/{athlete_id}")
def athlete_profile(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    tab: Annotated[str, Query(max_length=16)] = "",
    kind: str = "",
    n: str = "",
) -> Response:
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    a = svc.repo.get(athlete_id, include_deleted=ctx.actor.is_admin)
    today = ctx.today()
    chat = staff_chat(db, ctx, perms, a)
    view = AthleteView(a, today, perms, AgeGroupService(db, ctx).groups(), chat)
    weights = list(svc.weight_history(a)) if view.can_weight else []
    chart = line_chart([(w.measured_on, w.weight_kg) for w in weights[-60:]])
    changes = ChangeRequestService(db, ctx)
    pending, _ = changes.list(ChangeStatus.PENDING.value, entity_id=a.id)
    log_rows: list[dict[str, Any]] = []
    # The audit entries about the athlete: every administrator's short history (settings
    # specification 4.5); its link to the full log is the super-administrator's.
    can_audit = ctx.actor.is_admin
    if can_audit:
        rows = [
            visible_entry(row, page.t.gettext)
            for row in db.scalars(
                select(AuditLog)
                .where(
                    AuditLog.club_id == ctx.club_id,
                    or_(
                        (AuditLog.entity_type == "athlete") & (AuditLog.entity_id == a.id),
                        (AuditLog.entity_type == "athlete_parent")
                        & AuditLog.entity_id.in_([p.id for p in a.parent_rows]),
                    ),
                )
                .order_by(AuditLog.created_at.desc())
                .limit(15)
            )
        ]
        log_rows = _history(rows, a, page.t)
    by_tab = _sections_by_tab(_sections(db, ctx, perms, a, page.t))
    seen_weights = weights if view.can_weight else None
    progress = _progress(db, ctx, perms, a, page.t, seen_weights, with_timeline=False)
    has_progress = progress["weight"] is not None or progress["blocks"]
    events = history.staff(db, ctx, perms, a, page.t, kind, n)
    shown = {
        "overview": True,
        "training": bool(by_tab.get("training")),
        "health": view.can_documents or view.can_identity or bool(by_tab.get("health")),
        "sport": view.can_weight or bool(by_tab.get("sport")),
        "competitions": bool(by_tab.get("competitions")),
        "contact": bool(by_tab.get("contact")),
        "history": bool(has_progress or events.total) or can_audit or bool(by_tab.get("history")),
    }
    tabs = [t for t in PROFILE_TABS if shown[t[0]]]
    tab_keys = [t[0] for t in tabs]
    kept = svc.documents(a) if a.deleted_at else []
    response: Response = page.render(
        "athletes/profile.html",
        v=view,
        a=a,
        tabs=tabs,
        tab_keys=tab_keys,
        active_tab=tab if (tab := _tab_key(tab)) in tab_keys else "overview",
        sections_by_tab=by_tab,
        weights=list(reversed(weights))[:8],
        weight_count=len(weights),
        weight_delta=(weights[-1].weight_kg - weights[0].weight_kg) if len(weights) > 1 else None,
        weight_summary=_weight_summary(weights, page.t),
        chart=chart,
        weight_decision=perms.decision(f"{WEIGHT}.create").value,
        can_edit=svc.can_edit(),
        pending=changes.views(pending, page.t),
        pending_fields=_pending_fields(pending),
        doc_tiles=documents.tiles(a, view, pending, today),
        history=log_rows,
        can_audit=can_audit,
        history_kept=kept_text(db, ctx.club_id, page.t) if can_audit else "",
        changes_summary=_changes_summary([item["h"] for item in log_rows], page),
        has_progress=bool(has_progress),
        events=events,
        verifiers=verifier_names(db, view),
        header_badges=_header_badges(db, ctx, perms, a),
        progress=progress,
        today=today.isoformat(),
        purge_documents=documents_note(kept, page.t),
        purge_refusal=purge_refusal(kept, page.t, svc.kept_reason(a) if a.deleted_at else None),
        can_purge=has_admin_right(db, ctx.actor, "admin.purge", Level.WRITE),
        **basket_state(db, ctx, perms, a.id),
    )
    count_card(db, athlete_id)
    return response


@web.get("/athletes/{athlete_id}/photo")
def athlete_photo(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    size: str = "full",
) -> Response:
    perms.require(f"{CORE}.read")
    a = _service(db, ctx, perms, storage, 0).repo.get(athlete_id, include_deleted=True)
    return file_response(storage, a.photo_thumb_key if size == "thumb" else a.photo_key)


@web.get("/athletes/{athlete_id}/consent-doc")
def athlete_consent_doc(
    athlete_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    perms.require(f"{DOCUMENTS}.read")
    a = _service(db, ctx, perms, storage, 0).repo.get(athlete_id, include_deleted=True)
    ext = (a.consent_doc_key or "").rsplit(".", 1)[-1]
    response = file_response(
        storage,
        a.consent_doc_key,
        download_name=document_name(a.consent_doc_key, "athletes.file.consent", a.full_name),
        plain_name=f"consent-{a.id}.{ext}",
    )
    return record_download(db, request, response, "athlete", a.id)


# ---- web: weight ----------------------------------------------------------------------


@web.post("/athletes/{athlete_id}/weight")
async def athlete_weight_add(
    athlete_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    form = await request.form()
    try:
        out = svc.add_weight(
            a, form.get("measured_on"), form.get("weight_kg"), str(form.get("note") or "")
        )
    except ValidationFailed as exc:
        db.rollback()
        key = next(iter(exc.errors.values()))
        return redirect(f"/athletes/{a.id}#weight", flash=("error", key))
    db.commit()
    proposed = not hasattr(out, "weight_kg")
    flash = (
        ("info", "athletes.flash.proposed") if proposed else ("success", "athletes.flash.weight")
    )
    return redirect(f"/athletes/{a.id}#weight", flash=flash)


@web.post("/athletes/{athlete_id}/weight/{entry_id}/delete")
def athlete_weight_delete(
    athlete_id: str,
    entry_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    svc.delete_weight(a, entry_id)
    db.commit()
    return redirect(f"/athletes/{a.id}#weight", flash=("success", "athletes.flash.weight_deleted"))


# ---- web: parents' contact verification -----------------------------------------------


def _parent_verify(
    athlete_id: str,
    parent_id: str,
    verified: bool,
    page: Page,
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    storage: Any,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    try:
        p = svc.set_parent_verified(a, parent_id, verified)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(
            f"/athletes/{a.id}#parents",
            flash=("error", next(iter(exc.errors.values()))),
            htmx=page.is_htmx,
        )
    db.commit()
    if page.is_htmx:
        view = AthleteView(a, ctx.today(), perms, AgeGroupService(db, ctx).groups())
        return page.render(
            "athletes/_parent_verify.html", v=view, a=a, p=p, verifiers=verifier_names(db, view)
        )
    key = "athletes.flash.parent_verified" if verified else "athletes.flash.parent_unverified"
    return redirect(f"/athletes/{a.id}#parents", flash=("success", key))


@web.post("/athletes/{athlete_id}/parents/{parent_id}/verify")
def athlete_parent_verify(
    athlete_id: str,
    parent_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    return _parent_verify(athlete_id, parent_id, True, page, db, ctx, perms, storage)


@web.post("/athletes/{athlete_id}/parents/{parent_id}/unverify")
def athlete_parent_unverify(
    athlete_id: str,
    parent_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    return _parent_verify(athlete_id, parent_id, False, page, db, ctx, perms, storage)


# ---- web: lifecycle (admin) -----------------------------------------------------------


@web.post("/athletes/{athlete_id}/delete")
def athlete_delete(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    svc.delete(svc.repo.get(athlete_id))
    db.commit()
    return redirect("/athletes", flash=("success", "athletes.flash.deleted"))


@web.post("/athletes/{athlete_id}/restore")
def athlete_restore(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=True)
    svc.restore(a)
    db.commit()
    return redirect(f"/athletes/{a.id}", flash=("success", "athletes.flash.restored"))


@web.post("/athletes/{athlete_id}/purge")
async def athlete_purge(
    athlete_id: str,
    request: Request,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    if not has_admin_right(db, _admin, "admin.purge", Level.WRITE):
        raise PermissionDenied("admin.purge", DENIED_MESSAGE)
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=True)
    form = await request.form()
    if a.deleted_at is None or form.get("confirm_name", "") != a.last_name:
        return redirect(f"/athletes/{a.id}", flash=("error", "athletes.flash.purge_confirm"))
    try:
        svc.purge(a)
    except PurgeKept as e:
        return redirect(f"/athletes/{a.id}#danger", flash=("error", e.errors["_"]))
    db.commit()
    return redirect("/athletes?deleted=1", flash=("success", "athletes.flash.purged"))
