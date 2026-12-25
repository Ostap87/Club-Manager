"""Admin "Trash" tab and JSON API: deleted records of the modules, their restore and
their removal for good (one record, or everything that can go)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Annotated

from fastapi import Form, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.clock import club_context
from app.core.context import Actor
from app.core.filters import QUICK, Field, FilterBar, Option, back_to, multi_params
from app.core.i18n import Translator, get_translator
from app.core.search import matches, words
from app.core.tenancy import NotFound
from app.core.trash import (
    PAGE,
    PAGE_ROWS,
    PAGE_SIZE,
    Deleted,
    TrashError,
    TrashItem,
    TrashKind,
    TrashService,
)
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers: /admin/trash and /api/v1/admin/trash.
web = APIRouter(prefix="/trash", include_in_schema=False)
api = APIRouter(prefix="/trash", tags=["admin"])


class TrashKindOut(BaseModel):
    key: str
    label_key: str
    count: int
    # False: records of this kind cannot be removed for good from here (their module
    # gave no purge), and the daily job leaves them too.
    purgeable: bool = False


class TrashItemOut(BaseModel):
    kind: str
    id: str
    title: str
    deleted_at: datetime
    deleted_by: str | None = None
    # False while the record it belongs to is deleted itself: restore that one first.
    restorable: bool
    purgeable: bool = False
    # The day it is removed for good automatically and the days until then; null when it
    # is not (the club switched the removal off, or the kind cannot be purged).
    purge_on: date | None = None
    days_left: int | None = None
    # What goes with the record when it is purged, in words; empty when nothing.
    purge_note: str = ""
    # Why the record cannot be removed for good yet, in words; empty when it can.
    purge_refusal: str = ""


class RetentionOut(BaseModel):
    # What the club chose.
    enabled: bool
    days: int
    # True when records really are removed automatically: the option is on, the daily
    # job is scheduled and some kind of the club can be purged.
    automatic: bool = False


class TrashOut(BaseModel):
    kinds: list[TrashKindOut]
    items: list[TrashItemOut]
    retention: RetentionOut
    # Give it back to ``POST /purge-all`` as ``until``: «Очистити все» takes only the
    # records deleted up to this moment (null: nothing can go).
    purge_until: datetime | None = None


class PurgeAllOut(BaseModel):
    # Removed records by kind, and the records that could not be removed.
    purged: dict[str, int]
    failed: int
    # Records kept on purpose: ``purge_refusal`` of the list says why.
    kept: int = 0


def _until(value: str) -> datetime | None:
    """The moment the confirm was shown for, as the page sent it back; None when it is
    missing or not a moment."""
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _service(db: DbSession, actor: AdminActor) -> TrashService:
    assert actor.club_id is not None
    return TrashService(db, club_context(db, actor.club_id, actor))


def _item_out(item: TrashItem) -> TrashItemOut:
    return TrashItemOut(
        kind=item.kind.key,
        id=item.id,
        title=item.title,
        deleted_at=item.deleted_at,
        deleted_by=item.deleted_by,
        restorable=item.blocked_by is None,
        purgeable=item.purgeable,
        purge_on=item.purge_on,
        days_left=item.days_left,
        purge_note=item.purge_note,
        purge_refusal=item.purge_refusal,
    )


def _left(item: TrashItem, t: Translator) -> str:
    """When the record goes for good, in words."""
    if item.days_left is None:
        return t.gettext("trash.left.never")
    if item.days_left == 0:
        return t.gettext("trash.left.today")
    return t.ngettext("trash.left", item.days_left)


def _purge_confirm(item: TrashItem, t: Translator) -> str:
    """The question of the confirm dialog: which record, and what goes with it."""
    parts = [
        t.gettext("trash.purge.confirm", kind=t.gettext(item.kind.label_key), title=item.title),
        item.purge_note,
        t.gettext("trash.purge.no_way_back"),
    ]
    return " ".join(p for p in parts if p)


def _purge_all_confirm(kinds: list[TrashKind], counts: Mapping[str, int], t: Translator) -> str:
    """How many records of which kinds «Очистити все» removes."""
    items = ", ".join(f"{t.gettext(k.label_key)}: {counts[k.key]}" for k in kinds)
    total = sum(counts[k.key] for k in kinds)
    return " ".join(
        [
            t.ngettext("trash.purge_all.confirm", total, items=items),
            *(
                [t.gettext("trash.purge_all.kept")]
                if any(k.purge_refusal or k.purge_kept for k in kinds)
                else []
            ),
            t.gettext("trash.purge.no_way_back"),
        ]
    )


def _who(
    svc: TrashService, found: Sequence[Deleted], actor: Actor, t: Translator
) -> dict[str | None, tuple[str, str]]:
    """Who deleted records: by account the value of the filter and the name shown. The
    super-administrator is neither named nor told apart to anybody else."""
    ids = {d.by for d in found}
    names = svc.names({i for i in ids if i}, t)
    neutral = "" if actor.is_superadmin else t.gettext("trash.deleted_by.admin")
    out: dict[str | None, tuple[str, str]] = {}
    for user_id in ids:
        name = names.get(user_id) if user_id else None
        if user_id is None or name is None:
            out[user_id] = ("nobody", t.gettext("trash.nobody"))
        else:
            out[user_id] = ("admin" if name == neutral else user_id, name)
    return out


@web.get("")
def trash_page(
    request: Request, page: PageDep, db: DbSession, actor: AdminActor, kind: str = ""
) -> Response:
    svc = _service(db, actor)
    kinds = svc.kinds()
    current = kind if kind in {k.key for k in kinds} else ""
    everything = svc.deleted()
    params = multi_params(request.query_params.multi_items())
    who = _who(svc, everything, actor, page.t)
    options = sorted({(name, value) for value, name in who.values()})
    fields = []
    if len(options) > 1 or params.get("who"):
        found = tuple(Option(value, name) for name, value in options)
        fields.append(Field("who", page.t.gettext("trash.col.deleted_by"), "choice", found, QUICK))
    # The kind is the tab of the list.
    bar = FilterBar(
        "trash",
        PAGE,
        fields,
        params,
        page.t,
        page.t.gettext("trash.filter.search"),
        keep=[("kind", current)],
    )
    rows = [d for d in everything if not bar.one("who") or who[d.by][0] == bar.one("who")]
    if bar.q:
        terms = words(bar.q)
        titles = svc.titles(rows) if terms else {}
        rows = [d for d in rows if d.key in titles and matches(terms, titles[d.key])]
    counts = Counter(d.kind.key for d in rows)
    there = {d.kind.key for d in everything}
    pager = bar.paginate([d for d in rows if not current or d.kind.key == current], size=PAGE_ROWS)
    items = svc.load(pager.rows, page.t)
    purgeable = svc.purgeable_counts(everything)
    purge_kinds = [k for k in kinds if k.key in purgeable]
    return page.render(
        "core/admin/trash.html",
        kinds=[k for k in kinds if k.key in there],
        counts=counts,
        found_total=len(rows),
        total=len(everything),
        current=current,
        bar=bar,
        pager=pager,
        items=items,
        left={(i.kind.key, i.id): _left(i, page.t) for i in items},
        confirms={(i.kind.key, i.id): _purge_confirm(i, page.t) for i in items if i.purgeable},
        retention=svc.retention,
        automatic=svc.automatic,
        purge_total=sum(purgeable.values()),
        purge_until=cutoff.isoformat() if (cutoff := svc.purge_cutoff(everything)) else "",
        purge_all_confirm=_purge_all_confirm(purge_kinds, purgeable, page.t),
        kept_total=len(everything) - sum(purgeable.values()),
        tab="trash",
    )


@web.post("/purge-all")
def trash_purge_all(
    db: DbSession, actor: AdminActor, until: Annotated[str, Form(max_length=64)] = ""
) -> Response:
    # Only what the confirm counted: the records deleted up to the moment the page
    # was shown for. A form without it purges nothing.
    moment = _until(until)
    if moment is None:
        return redirect(PAGE, flash=("error", "trash.error.stale"))
    report = _service(db, actor).purge_all(moment)
    db.commit()
    if report.failed:
        return redirect(PAGE, flash=("error", "trash.purged_some"))
    if report.kept:
        return redirect(PAGE, flash=("info", "trash.purged_kept"))
    return redirect(PAGE, flash=("success", "trash.purged_all"))


@web.post("/{kind}/{item_id}/restore")
def trash_restore(
    kind: str, item_id: str, request: Request, db: DbSession, actor: AdminActor
) -> Response:
    try:
        _service(db, actor).restore(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        return redirect(back_to(request, PAGE), flash=("error", e.key))
    db.commit()
    return redirect(back_to(request, PAGE), flash=("success", "common.restored"))


@web.post("/{kind}/{item_id}/purge")
def trash_purge(
    kind: str, item_id: str, request: Request, db: DbSession, actor: AdminActor
) -> Response:
    try:
        _service(db, actor).purge(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        return redirect(back_to(request, PAGE), flash=("error", e.key))
    db.commit()
    return redirect(back_to(request, PAGE), flash=("success", "trash.purged"))


@api.get("", response_model=TrashOut)
def api_trash(
    db: DbSession, settings: SettingsDep, actor: AdminActor, kind: str | None = None
) -> TrashOut:
    """Deleted records of the club, the latest first (administrators only), with the
    club's retention: ``days_left`` says in how many days a record is removed for good
    automatically."""
    svc = _service(db, actor)
    try:
        only = svc.kind(kind).key if kind else ""
    except NotFound as e:
        raise HTTPException(404) from e
    everything = svc.deleted()
    found = [d for d in everything if not only or d.kind.key == only]
    items = svc.load(found[:PAGE_SIZE], get_translator(settings.default_locale))
    counts = Counter(d.kind.key for d in everything)
    keep = svc.retention
    return TrashOut(
        kinds=[
            TrashKindOut(
                key=k.key,
                label_key=k.label_key,
                count=counts[k.key],
                purgeable=k.purge is not None,
            )
            for k in svc.kinds()
        ],
        items=[_item_out(i) for i in items],
        retention=RetentionOut(enabled=keep.enabled, days=keep.days, automatic=svc.automatic),
        purge_until=svc.purge_cutoff(everything),
    )


@api.post("/purge-all", response_model=PurgeAllOut)
def api_trash_purge_all(
    db: DbSession, actor: AdminActor, until: Annotated[datetime, Query()]
) -> PurgeAllOut:
    """Remove for good every deleted record that can be removed (kinds with
    ``purgeable``) and was deleted at ``until`` or earlier: pass the ``purge_until`` of
    the list the decision was made on, so a record deleted since is not taken along. It
    cannot be undone. A record that could not be removed (something still refers to it,
    or its module's purge failed) stays whole and is counted in ``failed``; the audit
    log has an entry for each."""
    report = _service(db, actor).purge_all(until)
    db.commit()
    return PurgeAllOut(purged=report.counts, failed=report.failed, kept=report.kept)


@api.post("/{kind}/{item_id}/restore", status_code=204)
def api_trash_restore(kind: str, item_id: str, db: DbSession, actor: AdminActor) -> Response:
    try:
        _service(db, actor).restore(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": {"_": e.key}}) from e
    db.commit()
    return Response(status_code=204)


@api.delete("/{kind}/{item_id}", status_code=204)
def api_trash_purge(kind: str, item_id: str, db: DbSession, actor: AdminActor) -> Response:
    """Remove one deleted record for good, with what belongs to it. It cannot be undone.
    404: no such deleted record in the club; 422: its kind cannot be purged, another
    record still refers to it, or its module's purge failed (the record stays whole)."""
    try:
        _service(db, actor).purge(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": {"_": e.key}}) from e
    db.commit()
    return Response(status_code=204)
