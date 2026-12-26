"""Mail: web pages (three-pane reader, compose, mailbox settings, access), the sandboxed
message frame, attachment downloads, the athlete profile section, the dashboard widget
and the JSON API. Every route goes through :class:`MailService` (privacy rules); network
work is queued and done by :mod:`app.modules.mail.sync` after the commit."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import parse_qs, urlencode

from fastapi import Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from jinja2 import pass_context
from markupsafe import Markup
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core import mail_errors
from app.core.audit.service import record_download
from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.storage import StorageDep
from app.core.storage.names import clean_name, content_disposition
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.mail import sync
from app.modules.mail.models import BodyState, Mailbox, MailMessage, MailOutbox
from app.modules.mail.presets import PRESETS, SECURITY
from app.modules.mail.sanitize import frame_csp, frame_document
from app.modules.mail.service import (
    BY_HAND,
    LEVELS,
    MOVE_TARGETS,
    OWNER,
    PAGE_SIZE,
    LetterGone,
    MailService,
    UnsentLetters,
    Upload,
    addresses_label,
    current_size,
    mailbox_problem,
    outbox_view,
)
from app.modules.mail.settings import mail_env

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["mail"])
MAX_UPLOADS = 10
MAX_OFFSET = 999_999  # of a list of letters
SHOWN_NAME = 80  # characters of a file name on the page


def _svc(db: Session, ctx: ClubContext, settings: Settings) -> MailService:
    svc = MailService(db, ctx, settings)
    svc.require_module()
    return svc


def _kick(mailbox_id: str, settings: Settings) -> None:
    sync.kick(mailbox_id, settings)


@dataclass(frozen=True)
class CheckPart:
    stage: str  # imap | smtp
    state: str  # ok | failed | skipped
    problem: mail_errors.MailProblem | None


def _test_parts(mb: Mailbox) -> list[CheckPart]:
    """The result of "Test connection" per check: receiving (IMAP) and sending (SMTP)."""
    parts = mail_errors.parse_test(mb.test_result)
    if mb.test_status == "ok" and not mb.test_result:  # before the two-part result
        parts = {"imap": "ok", "smtp": "ok"}
    if parts.get("unknown"):  # a legacy single code: the first check is the one that failed
        parts = {"imap": parts["unknown"], "smtp": None}
    out = []
    for stage in ("imap", "smtp"):
        value = parts.get(stage)
        if value == "ok":
            out.append(CheckPart(stage, "ok", None))
        elif value:
            out.append(CheckPart(stage, "failed", mail_errors.classify(value, stage)))
        else:
            out.append(CheckPart(stage, "skipped", None))
    return out


def _test_context(svc: MailService, mb: Mailbox) -> dict[str, Any]:
    return {"mb": mb, "queued_n": svc.queued_counts([mb]).get(mb.id, 0)}


def _qs(**params: Any) -> str:
    clean = {k: v for k, v in params.items() if v not in (None, "", False)}
    return ("?" + urlencode(clean)) if clean else ""


_ID = re.compile(r"[0-9A-Z]{26}")


@dataclass(frozen=True)
class ListPlace:
    """Where in the list of letters a person is: the mailbox, the folder, the filters and
    the page. A letter carries it as the query of its list (``list``), and nothing in it is
    ever used as an address: only the known parts are read, each one checked."""

    mb: str = ""
    folder: str = ""
    q: str = ""
    unread: bool = False
    flagged: bool = False
    offset: int = 0

    @classmethod
    def parse(cls, raw: object) -> ListPlace:
        try:
            got = {k: v[-1] for k, v in parse_qs(str(raw or "")[:4000], max_num_fields=20).items()}
        except ValueError:
            return cls()
        offset = got.get("offset", "")
        if not _ID.fullmatch(got.get("mb", "")):
            return cls()
        return cls(
            **{k: got[k] for k in ("mb", "folder") if _ID.fullmatch(got.get(k, ""))},
            q=got.get("q", "")[:200],
            unread=got.get("unread") == "True",
            flagged=got.get("flagged") == "True",
            offset=int(offset) if re.fullmatch(r"[0-9]{1,6}", offset) else 0,
        )

    def of(self, msg: MailMessage) -> ListPlace:
        """The same place, or the letter's own folder when the list is not known (it was
        opened from a profile, a notice...) or is of another mailbox."""
        return (
            self
            if self.mb == msg.mailbox_id
            else ListPlace(mb=msg.mailbox_id, folder=msg.folder_id)
        )

    @property
    def query(self) -> str:
        return urlencode({k: v for k, v in asdict(self).items() if v})

    def url(self, row: str = "", *, keep: bool = False) -> str:
        """The list, at the row of a letter; ``keep``: it stays there even when it no longer
        fits the filter (it has just been read)."""
        kept = row if keep and (self.unread or self.flagged) else ""
        return f"/mail{_qs(**asdict(self), keep=kept)}" + (f"#m-{row}" if row else "")

    def letter(self, message_id: str, **more: Any) -> str:
        return f"/mail{_qs(**asdict(self), m=message_id, **more)}"


def _render(page: Page, name: str, status_code: int = 200, **extra: Any) -> HTMLResponse:
    extra.setdefault("test_parts", _test_parts)
    extra.setdefault("qs", _qs)
    extra.setdefault("addresses_label", addresses_label)
    return page.render(name, status_code=status_code, **extra)


# ---- web: reader -------------------------------------------------------------------------


@web.get("/mail")
def mail_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    mb: Annotated[str, Query()] = "",
    folder: Annotated[str, Query()] = "",
    q: Annotated[str, Query(max_length=200)] = "",
    unread: Annotated[bool, Query()] = False,
    flagged: Annotated[bool, Query()] = False,
    m: Annotated[str, Query()] = "",
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
    keep: Annotated[str, Query(max_length=26)] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    boxes = svc.mailboxes()
    message = svc.message(m) if m else None
    current = (
        svc.mailbox(mb)
        if mb
        else (svc.mailbox(message.mailbox_id) if message else (boxes[0] if boxes else None))
    )
    folders = svc.folders(current) if current else []
    if folder and all(f.id != folder for f in folders):
        # The list a letter was opened from is gone (other settings, a renamed folder).
        folder, offset = "", 0
    fold = (
        svc.folder(current, folder or (message.folder_id if message else None)) if current else None
    )
    rows, more = (
        svc.messages(
            current,
            fold,
            q=q,
            unread=unread,
            flagged=flagged,
            offset=offset,
            keep=message.id if message else keep,
        )
        if current
        else ([], False)
    )
    reading: dict[str, Any] = {}
    if message is not None:
        if svc.request_body(message):
            db.commit()
            _kick(message.mailbox_id, settings)
        svc.mark_seen_on_open(message)
        db.commit()
        reading = _reading_context(svc, message)
    return _render(
        page,
        "mail/index.html",
        boxes=boxes,
        names=svc.owner_names(boxes),
        levels=svc.levels(),
        current=current,
        folders=folders,
        folder=fold,
        rows=rows,
        more=more,
        q=q,
        unread=unread,
        flagged=flagged,
        offset=offset,
        place=ListPlace(
            mb=current.id if current else "",
            folder=fold.id if fold else "",
            q=q,
            unread=unread,
            flagged=flagged,
            offset=offset,
        ),
        message=message,
        can_write=svc.can_write(current.id) if current else False,
        can_connect=svc.perms.can("mail.create"),
        outbox=[(o, outbox_view(o, current)) for o in svc.outbox(current)] if current else [],
        queued=svc.queued_counts(boxes),
        unsent=svc.unsent_letters(current) if current else None,
        show_codes=_shows_codes(ctx),
        **reading,
    )


def _reading_context(svc: MailService, msg: MailMessage) -> dict[str, Any]:
    attachments = svc.attachments(msg)
    return {
        "attachments": attachments,
        "links": svc.links(msg),
        "thread": svc.thread(msg),
        "msg_can_write": svc.can_write(msg.mailbox_id),
        "waiting": msg.body_state == BodyState.REQUESTED.value
        or any(a.requested and not a.storage_key for a in attachments),
    }


@web.get("/mail/messages/{message_id}/state")
def message_state(message_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    """Polled while a body or attachment is downloading: refresh the page when done."""
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    pending = msg.body_state == BodyState.REQUESTED.value or any(
        a.requested and not a.storage_key for a in svc.attachments(msg)
    )
    if pending:
        return Response(status_code=204)
    return Response(status_code=204, headers={"HX-Refresh": "true"})


@web.get("/mail/messages/{message_id}/body")
def message_body(
    message_id: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    images: Annotated[bool, Query()] = False,
) -> Response:
    """The message for the sandboxed frame: own strict CSP, no scripts, never cached."""
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    doc = frame_document(msg.html_body, msg.text_body or msg.snippet, images=images)
    return HTMLResponse(
        doc,
        headers={
            "Content-Security-Policy": frame_csp(images=images),
            "X-Frame-Options": "SAMEORIGIN",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


@web.post("/mail/messages/{message_id}/flags")
async def message_flags(
    message_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    form = await request.form()
    seen = form.get("seen")
    flagged = form.get("flagged")
    svc.mark(
        msg,
        seen=None if seen is None else seen == "1",
        flagged=None if flagged is None else flagged == "1",
    )
    db.commit()
    _kick(msg.mailbox_id, settings)
    place = ListPlace.parse(form.get("list")).of(msg)
    # Marked unread: back to the list (an open letter is read again at once).
    return redirect(place.url(msg.id, keep=True) if seen == "0" else place.letter(msg.id))


@web.post("/mail/messages/{message_id}/move")
async def message_move(
    message_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    form = await request.form()
    target = str(form.get("target") or "")
    place = ListPlace.parse(form.get("list")).of(msg)
    beside = _row_beside(svc, place, msg)
    svc.move(msg, target)
    db.commit()
    _kick(msg.mailbox_id, settings)
    if place.offset and _rows(svc, place) == []:  # it was the only one on its page
        place = replace(place, offset=_last_page(svc, place))
    return redirect(
        place.url(beside),
        flash=("success", f"mail.flash.moved.{target}"),
    )


def _last_page(svc: MailService, place: ListPlace) -> int:
    """Where the last page of that list begins, by one count."""
    mb = svc.mailbox(place.mb)
    folder = next((f for f in svc.folders(mb) if f.id == place.folder), None)
    total = svc.count(mb, folder, q=place.q, unread=place.unread, flagged=place.flagged)
    return max(0, total - 1) // PAGE_SIZE * PAGE_SIZE


def _rows(svc: MailService, place: ListPlace, keep: str = "") -> list[str] | None:
    """The letters of that page of the list; None when there is no such list any more."""
    if svc.access(place.mb) is None:
        return None
    mb = svc.mailbox(place.mb)
    folder = next((f for f in svc.folders(mb) if f.id == place.folder), None)
    if folder is None and place.folder:
        return None
    rows, _more = svc.messages(
        mb,
        folder,
        q=place.q,
        unread=place.unread,
        flagged=place.flagged,
        offset=place.offset,
        keep=keep,
    )
    return [r.id for r in rows]


def _row_beside(svc: MailService, place: ListPlace, msg: MailMessage) -> str:
    """The letter that takes this one's row in the list once it is gone: the next one, or
    the one before it at the end of the page."""
    ids = _rows(svc, place, msg.id) or []
    if msg.id not in ids:
        return ""
    at = ids.index(msg.id)
    return next(iter([*ids[at + 1 : at + 2], *ids[max(0, at - 1) : at]]), "")


@web.post("/mail/messages/{message_id}/body/retry")
async def message_body_retry(
    message_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    place = ListPlace.parse((await request.form()).get("list")).of(msg)
    svc.request_body(msg)
    db.commit()
    _kick(msg.mailbox_id, settings)
    return redirect(place.letter(msg.id))


@web.post("/mail/messages/{message_id}/links")
async def message_link_add(
    message_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    form = await request.form()
    svc.add_link(msg, str(form.get("entity_type") or ""), str(form.get("entity_id") or ""))
    db.commit()
    place = ListPlace.parse(form.get("list")).of(msg)
    return redirect(place.letter(msg.id), flash=("success", "mail.flash.linked"))


@web.post("/mail/links/{link_id}/delete")
async def message_link_delete(
    link_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    from app.modules.mail.models import MailLink

    row = db.get(MailLink, link_id)
    message_id = row.message_id if row else ""
    svc.remove_link(link_id)
    db.commit()
    place = ListPlace.parse((await request.form()).get("list")).of(svc.message(message_id))
    return redirect(place.letter(message_id))


@web.get("/mail/link-options")
def link_options(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, q: Annotated[str, Query()] = ""
) -> Response:
    """Athletes the viewer may see, for the manual "link to athlete" picker: by name, and
    by e-mail address (the sender's) or phone for a viewer who may read contacts."""
    svc = _svc(db, ctx, settings)
    if not svc.perms.can_read("athlete.core"):
        return JSONResponse([])
    from app.modules.athletes.queries import search
    from app.modules.athletes.service import AthleteRepository

    repo = AthleteRepository(db, ctx)
    stmt = repo.query()
    if q.strip():
        stmt = stmt.where(
            search(
                q,
                contacts=svc.perms.can_read("athlete.contacts"),
                births=svc.perms.can_read("athlete.core"),
            )
        )
    stmt = stmt.order_by(Athlete.sort_name).limit(20)
    return JSONResponse([{"id": a.id, "name": a.full_name} for a in repo.list(stmt)])


# ---- web: attachments --------------------------------------------------------------------


def _attachment_response(data: bytes, filename: str) -> Response:
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(filename),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@web.get("/mail/attachments/{attachment_id}")
def attachment_download(
    attachment_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
    listing: Annotated[str, Query(alias="list")] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    att, msg = svc.attachment(attachment_id)
    data = storage.get(att.storage_key) if att.storage_key else None
    if data is not None:
        response = _attachment_response(data, att.filename)
        return record_download(db, request, response, "mailbox", msg.mailbox_id)
    att.storage_key = None
    svc.request_attachment(att)
    db.commit()
    _kick(msg.mailbox_id, settings)
    place = ListPlace.parse(listing).of(msg)
    return redirect(place.letter(msg.id), flash=("info", "mail.flash.attachment_preparing"))


# ---- web: compose ------------------------------------------------------------------------


def _compose_page(
    page: Page,
    svc: MailService,
    mb: Mailbox,
    values: dict[str, Any],
    *,
    source: MailMessage | None,
    athlete: Athlete | None,
    errors: dict[str, str] | None = None,
    status: int = 200,
    chosen: Collection[str] = (),
    lost_files: Sequence[str] = (),
    letter: MailOutbox | None = None,
    kept: Collection[int] | None = None,
    place: ListPlace | None = None,
    gone: bool = False,
) -> Response:
    """``chosen``: the documents ticked, ``lost_files``: the names of the files a browser
    does not send again, ``letter``: the unsent letter written anew, ``kept``: which of its
    files go on (None: all), ``place``: the list to come back to, ``gone``: the letter it
    was made from is not unsent any more."""
    documents = svc.athlete_documents(athlete.id) if athlete else []
    files = list(enumerate(letter.attachments or [])) if letter is not None else []
    offered = {d["key"] for d in documents}
    writable = [b for b in svc.mailboxes() if svc.can_write(b.id)]
    return _render(
        page,
        "mail/compose.html",
        status_code=status,
        mb=mb,
        writable=writable,
        v=values,
        source=source,
        athlete=athlete,
        documents=documents,
        chosen=chosen,
        lost_files=lost_files,
        letter=letter,
        letter_files=[(i, a, kept is None or i in kept) for i, a in files if a.get("own")],
        hidden_documents=sum(not a.get("own") and a.get("key") not in offered for _i, a in files),
        hidden_copy=letter is not None and bool(letter.bcc_addrs) and letter.created_by != svc.me,
        place=place or ListPlace(),
        gone=gone,
        errors=errors or {},
        max_mb=mail_env().max_send_mb,
    )


@web.get("/mail/compose")
def compose_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    mb: Annotated[str, Query()] = "",
    reply: Annotated[str, Query()] = "",
    mode: Annotated[str, Query()] = "new",
    to: Annotated[str, Query(max_length=254)] = "",
    athlete: Annotated[str, Query()] = "",
    helper: Annotated[str, Query()] = "",
    letter: Annotated[str, Query()] = "",
    listing: Annotated[str, Query(alias="list")] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    place = ListPlace.parse(listing)
    if letter:
        return _rewrite_page(page, svc, letter)
    source = svc.message(reply) if reply else None
    if source is not None:
        mailbox = svc.mailbox(source.mailbox_id)
    elif mb:
        mailbox = svc.mailbox(mb)
    else:
        writable = [b for b in svc.mailboxes() if svc.can_write(b.id)]
        if not writable:
            return redirect("/mail", flash=("error", "mail.flash.no_writable"))
        mailbox = writable[0]
    svc.require_write(mailbox.id)
    person = svc.visible_athlete(athlete) if athlete else None
    if person is not None and not to and person.email and svc.perms.can_read("athlete.contacts"):
        to = person.email
    if helper and not to and svc.perms.can_read("helper"):
        try:
            from app.modules.helpers.service import HelperService

            h = HelperService(db, ctx).get(helper)
            to = h.email or ""
        except Exception:  # hidden or missing helper: nothing prefilled
            to = ""
    values = svc.compose_defaults(mailbox, source=source, mode=mode, to=to)
    values["athlete_id"] = person.id if person else ""
    return _compose_page(page, svc, mailbox, values, source=source, athlete=person, place=place)


def _rewrite_page(page: Page, svc: MailService, letter_id: str) -> Response:
    """A failed or paused letter opened as a new one: its text, its files, and the
    athlete's documents this person may read."""
    try:
        item = svc.rewritable(letter_id)
    except LetterGone:
        return redirect("/mail", flash=("info", "mail.flash.retry_noop"))
    linked = next((i for t, i in item.link_to or [] if t == "athlete"), None)
    person = svc.visible_athlete(linked)
    values = svc.letter_values(item)
    values["athlete_id"] = person.id if person else ""
    chosen = {str(a.get("key")) for a in item.attachments or [] if not a.get("own")}
    return _compose_page(
        page,
        svc,
        svc.mailbox(item.mailbox_id),
        values,
        source=None,
        athlete=person,
        chosen=chosen,
        letter=item,
    )


def _file_names(form: FormData) -> list[str]:
    """The names of the files a person chose, short enough to show."""
    names = [
        clean_name(str(f.filename))
        for f in form.getlist("files")
        if not isinstance(f, str) and f.filename
    ]
    return [n if len(n) <= SHOWN_NAME else n[: SHOWN_NAME - 1] + "…" for n in names]


async def _uploads(form: FormData) -> list[Upload]:
    out: list[Upload] = []
    for item in form.getlist("files"):
        if isinstance(item, str) or not getattr(item, "filename", None):
            continue
        up: UploadFile = item  # type: ignore[assignment]
        data = await up.read()
        if not data:  # the letter would go without it
            raise ValidationFailed({"attachments": "error.upload.empty"})
        out.append(Upload(up.filename or "file", up.content_type or "", data))
    if len(out) > MAX_UPLOADS:
        raise ValidationFailed({"attachments": "mail.error.too_many_files"})
    return out


def _athlete_files(
    svc: MailService, athlete_id: str, keys: list[str]
) -> list[tuple[str, str, int]]:
    if not athlete_id or not keys:
        return []
    allowed = {d["key"]: d for d in svc.athlete_documents(athlete_id)}
    out: list[tuple[str, str, int]] = []
    for key in keys:
        doc = allowed.get(key)
        if doc is None:
            raise ValidationFailed({"documents": "mail.error.document"})
        out.append((key, doc["name"], current_size(key) or 0))
    return out


@web.post("/mail/compose")
async def compose_send(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    mailbox = svc.mailbox(str(form.get("mailbox_id") or ""))
    # Before any validation: a read-only user must get 403, not the form with its errors.
    svc.require_write(mailbox.id)
    reply = str(form.get("reply") or "")
    source = svc.message(reply) if reply else None
    athlete_id = str(form.get("athlete_id") or "")
    person = svc.visible_athlete(athlete_id) if athlete_id else None
    values = {k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"}
    chosen = [str(k) for k in form.getlist("documents")]
    kept = [int(k) for k in map(str, form.getlist("kept")) if re.fullmatch(r"[0-9]{1,3}", k)]
    letter_id = str(form.get("letter") or "")
    place = ListPlace.parse(form.get("list"))
    # Each address the form showed, with its mailbox: the click is good for that one only.
    shown = dict(str(s).split(" ", 1) for s in form.getlist("sender") if " " in str(s))

    def gone() -> Response:
        """The letter was sent or replaced meanwhile: by the first of two clicks, or by
        somebody else, and then what was written here must not be lost."""
        again = _file_names(form)
        if svc.is_written(mailbox, values, len(kept) + len(again) + len(chosen)):
            return redirect(f"/mail{_qs(mb=mailbox.id)}", flash=("info", "mail.flash.retry_noop"))
        try:
            old = enumerate(svc.outbox_item(letter_id).attachments or [])
        except NotFound:
            old = enumerate(())
        names = [str(a.get("name")) for i, a in old if i in kept and a.get("own")]
        return _compose_page(
            page,
            svc,
            mailbox,
            values,
            source=source,
            athlete=person,
            status=409,
            chosen=chosen,
            lost_files=[*names, *again],
            place=place,
            gone=True,
        )

    try:
        letter = svc.rewritable(letter_id) if letter_id else None
    except (LetterGone, NotFound):
        return gone()
    try:
        uploads = await _uploads(form)
        files = _athlete_files(svc, person.id if person else "", chosen)
        raw: dict[str, Any] = dict(values)
        if person is not None:
            raw["link_to"] = [["athlete", person.id]]
        item = svc.queue_send(
            mailbox,
            raw,
            uploads,
            storage,
            source=source,
            athlete_files=files,
            replaces=letter,
            kept=kept,
            sender=shown.get(mailbox.id),
        )
    except LetterGone:
        db.rollback()
        return gone()
    except ValidationFailed as exc:
        db.rollback()
        return _compose_page(
            page,
            svc,
            mailbox,
            values,
            source=source,
            athlete=person,
            errors=exc.errors,
            status=422,
            chosen=chosen,
            lost_files=_file_names(form),
            letter=letter,
            kept=kept,
            place=place,
        )
    db.commit()
    _kick(item.mailbox_id, settings)
    return redirect(f"/mail{_qs(mb=mailbox.id)}", flash=("success", "mail.flash.queued"))


@web.post("/mail/outbox/{outbox_id}/retry")
async def outbox_retry(
    outbox_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    item = svc.outbox_item(outbox_id)
    form = await request.form()
    # The button names the address the letter goes from: the click is good for it only.
    sender = str(form.get("sender") or "")
    if not svc.retry(item, confirm=form.get("confirm") == "1", sender=sender):
        db.rollback()
        if item.last_error == "unconfirmed" and form.get("confirm") != "1":
            return redirect(
                f"/mail{_qs(mb=item.mailbox_id)}", flash=("error", "mail.error.retry_unconfirmed")
            )
        if item.status in BY_HAND and sender != svc.mailbox(item.mailbox_id).address:
            return redirect(
                f"/mail{_qs(mb=item.mailbox_id)}", flash=("error", "mail.error.retry_sender")
            )
        return redirect(f"/mail{_qs(mb=item.mailbox_id)}", flash=("info", "mail.flash.retry_noop"))
    db.commit()
    _kick(item.mailbox_id, settings)
    return redirect(f"/mail{_qs(mb=item.mailbox_id)}", flash=("success", "mail.flash.retry_queued"))


# ---- web: mailbox settings ---------------------------------------------------------------


def _mailbox_form(
    page: Page,
    mb: Mailbox | None,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    status: int = 200,
    *,
    just_saved: bool = False,
    can_write: bool = True,
    queued_n: int = 0,
    unsent: UnsentLetters | None = None,
) -> Response:
    return _render(
        page,
        "mail/mailbox_form.html",
        status_code=status,
        mb=mb,
        just_saved=just_saved,
        can_write=can_write,
        queued_n=queued_n,
        unsent=unsent,
        v=values,
        errors=errors or {},
        presets=list(PRESETS.values()),
        saves={k: p.saves_sent for k, p in PRESETS.items()},
        security=SECURITY,
    )


def _mailbox_values(mb: Mailbox) -> dict[str, Any]:
    return {
        k: getattr(mb, k)
        for k in (
            "provider",
            "display_name",
            "address",
            "username",
            "imap_host",
            "imap_port",
            "imap_security",
            "smtp_host",
            "smtp_port",
            "smtp_security",
            "signature",
            "append_sent",
        )
    }


@web.get("/mail/mailboxes/new")
def mailbox_new(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.perms.require("mail.create")
    return _mailbox_form(
        page, None, {"provider": "gmail", "append_sent": not PRESETS["gmail"].saves_sent}
    )


def _form_dict(form: FormData) -> dict[str, Any]:
    values: dict[str, Any] = {
        k: v for k, v in form.items() if isinstance(v, str) and k not in ("csrf_token",)
    }
    values["append_sent"] = form.get("append_sent") == "1"
    return values


@web.post("/mail/mailboxes")
async def mailbox_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    values = _form_dict(form)
    if "append_sent" in values and form.get("append_sent_present") is None:
        values.pop("append_sent")
    try:
        mb = svc.connect(values)
    except ValidationFailed as exc:
        db.rollback()
        values.pop("password", None)
        return _mailbox_form(page, None, values, exc.errors, 422)
    db.commit()
    _kick(mb.id, settings)
    # No "saved" toast: the page shows one status, "saved, checking", then the result.
    return redirect(f"/mail/mailboxes/{mb.id}?saved=1")


@web.get("/mail/mailboxes/{mailbox_id}")
def mailbox_settings(
    mailbox_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    saved: bool = False,
) -> Response:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    svc.require_owner(mb.id)
    return _mailbox_form(
        page,
        mb,
        _mailbox_values(mb),
        just_saved=saved,
        can_write=svc.module_write,
        queued_n=svc.queued_counts([mb]).get(mb.id, 0),
        unsent=svc.unsent_letters(mb),
    )


@web.get("/mail/mailboxes/{mailbox_id}/test")
def mailbox_test_state(
    mailbox_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    saved: bool = False,
) -> Response:
    """Polled partial with the result of "Test connection"."""
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    svc.require_owner(mb.id)
    return _render(
        page,
        "mail/_test.html",
        **_test_context(svc, mb),
        show_codes=_shows_codes(ctx),
        just_saved=saved,
        can_write=svc.module_write,
    )


@web.post("/mail/mailboxes/{mailbox_id}/test")
def mailbox_test(
    mailbox_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    svc.request_test(mb)
    db.commit()
    _kick(mb.id, settings)
    if page.is_htmx:
        return _render(
            page,
            "mail/_test.html",
            **_test_context(svc, mb),
            show_codes=_shows_codes(ctx),
            can_write=True,
        )
    return redirect(f"/mail/mailboxes/{mb.id}")


@web.post("/mail/mailboxes/{mailbox_id}")
async def mailbox_update(
    mailbox_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    values = _form_dict(await request.form())
    try:
        svc.update_mailbox(mb, values)
    except ValidationFailed as exc:
        db.rollback()
        values.pop("password", None)
        return _mailbox_form(page, mb, values, exc.errors, 422, unsent=svc.unsent_letters(mb))
    db.commit()
    _kick(mb.id, settings)
    return redirect(f"/mail/mailboxes/{mb.id}?saved=1")


@web.post("/mail/mailboxes/{mailbox_id}/delete")
async def mailbox_delete(
    mailbox_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    form = await request.form()
    try:
        svc.disconnect(mb, shown=set(str(form.get("letters") or "").split()))
    except ValidationFailed as exc:  # letters not shown, or one on its way
        db.rollback()
        return redirect(
            f"/mail/mailboxes/{mailbox_id}#del-h", flash=("error", exc.errors["mailbox"])
        )
    db.commit()
    return redirect("/mail", flash=("success", "mail.flash.disconnected"))


# ---- web: access -------------------------------------------------------------------------


def _access_page(
    page: Page,
    svc: MailService,
    mb: Mailbox,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    shares = svc.shares_of(mb)
    candidates = svc.share_candidates()
    shared_ids = {s.grantee_user_id for s in shares}
    return _render(
        page,
        "mail/access.html",
        status_code=status,
        mb=mb,
        shares=shares,
        names=svc.share_names(shares),
        can_write=svc.module_write,
        candidates=[u for u in candidates if u.id not in shared_ids],
        levels=LEVELS,
        errors=errors or {},
    )


@web.get("/mail/mailboxes/{mailbox_id}/access")
def mailbox_access(
    mailbox_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    return _access_page(page, svc, svc.mailbox(mailbox_id))


@web.post("/mail/mailboxes/{mailbox_id}/access")
async def mailbox_share(
    mailbox_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    form = await request.form()
    try:
        svc.share(mb, str(form.get("grantee_user_id") or ""), str(form.get("level") or ""))
    except ValidationFailed as exc:
        db.rollback()
        return _access_page(page, svc, mb, exc.errors, 422)
    db.commit()
    return redirect(f"/mail/mailboxes/{mb.id}/access", flash=("success", "mail.flash.shared"))


@web.post("/mail/shares/{share_id}/revoke")
def mailbox_revoke(share_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    row = svc.get_share(share_id)
    svc.revoke(row)
    db.commit()
    return redirect(
        f"/mail/mailboxes/{row.mailbox_id}/access", flash=("success", "mail.flash.revoked")
    )


# ---- extension points --------------------------------------------------------------------


def profile_section(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    from app.core.config import get_settings

    svc = MailService(session, ctx, get_settings())
    rows = svc.messages_for("athlete", athlete.id, limit=10)
    can_write = any(svc.can_write(b) for b in svc.levels())
    return {
        "mail_rows": rows,
        "mail_can_write": can_write,
        "mail_athlete": athlete,
        "addresses_label": addresses_label,
    }


def widget_context(session: Session, ctx: ClubContext) -> dict[str, Any]:
    from app.core.config import get_settings

    svc = MailService(session, ctx, get_settings())
    boxes = svc.mailboxes()
    if not boxes:  # nobody connected a mailbox: no block on the dashboard
        return {}
    from app.modules.mail.models import FolderRole, MailFolder

    inboxes = {
        f.mailbox_id: f.unread
        for f in svc.session.query(MailFolder).filter(
            MailFolder.mailbox_id.in_([b.id for b in boxes] or [""]),
            MailFolder.role == FolderRole.INBOX.value,
        )
    }
    queued = svc.queued_counts(boxes)
    rows = [
        {
            "id": b.id,
            "display_name": b.display_name,
            "unread": inboxes.get(b.id, 0),
            "queued": queued.get(b.id, 0),
            "last_sync_at": b.last_sync_at,
            "problem": problem.category if (problem := mailbox_problem(b)) else None,
        }
        for b in boxes
    ]
    return {
        "mail_boxes": rows,
        "warning": any(row["problem"] for row in rows),
        "mail_unread": sum(inboxes.values()),
    }


def unread_count(session: Session, ctx: ClubContext) -> int:
    from app.core.config import get_settings

    return MailService(session, ctx, get_settings()).unread_total()


@pass_context
def compose_link(context: Any, email: str | None, helper_id: str | None = None) -> Markup:
    """ "Написати" link for templates of other modules (helpers), only while the mail
    module is enabled for the viewer and the viewer may send from some mailbox."""
    actor = context.get("actor")
    perms = context.get("perms")
    if not email or actor is None or perms is None or actor.club_id is None:
        return Markup("")
    from app.core.db import get_db
    from app.core.modules.registry import ModuleAccess

    try:
        session = get_db().session()
        try:
            if not ModuleAccess(session, actor.club_id).is_enabled("mail", actor.role):
                return Markup("")
        finally:
            session.close()
    except Exception:  # never break a page because of an optional link
        return Markup("")
    if not perms.can("mail.update"):
        return Markup("")
    href = "/mail/compose" + _qs(to=email, helper=helper_id or "")
    tpl = context.environment.get_template("mail/_compose_link.html")
    return Markup(tpl.render(_=context["_"], href=href))  # noqa: S704 - autoescaped template


def install_template_globals() -> None:
    from app.core.web.templating import templates

    templates().env.globals["mail_compose_link"] = compose_link


# ---- API ------------------------------------------------------------------------------


class MailboxIn(BaseModel):
    provider: str = "other"
    display_name: str = ""
    address: str = ""
    username: str = ""
    password: str = ""
    imap_host: str = ""
    imap_port: int | None = None
    imap_security: str = ""
    smtp_host: str = ""
    smtp_port: int | None = None
    smtp_security: str = ""
    signature: str | None = None
    append_sent: bool | None = None


class MailboxOut(BaseModel):
    id: str
    display_name: str
    address: str
    provider: str
    access: str
    owner_name: str
    status: str
    last_error: str | None
    last_sync_at: datetime | None
    test_status: str | None
    test_result: str | None
    # owner only: each check of "Test connection" (ok | code | None = not checked)
    test_imap: str | None = None
    test_smtp: str | None = None
    # the hint category of the connection error (mail_error.hint.<category>)
    category: str | None = None
    unread: int = 0
    # owner only
    username: str | None = None
    imap_host: str | None = None
    imap_port: int | None = None
    imap_security: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_security: str | None = None
    signature: str | None = None
    append_sent: bool | None = None


def _mailbox_out(svc: MailService, mb: Mailbox, names: dict[str, str] | None = None) -> MailboxOut:
    level = svc.access(mb.id) or ""
    names = names if names is not None else svc.owner_names([mb])
    unread = sum(f.unread for f in svc.folders(mb) if f.role == "inbox")
    parts = mail_errors.parse_test(mb.test_result)
    if mb.test_status == "ok" and not mb.test_result:
        parts = {"imap": "ok", "smtp": "ok"}
    problem = mailbox_problem(mb)
    out = MailboxOut(
        id=mb.id,
        display_name=mb.display_name,
        address=mb.address,
        provider=mb.provider,
        access=level,
        owner_name=names.get(mb.owner_user_id, ""),
        status=mb.status,
        last_error=mb.last_error,
        last_sync_at=mb.last_sync_at,
        test_status=mb.test_status if level == OWNER else None,
        test_result=mail_errors.first_failure(parts) if level == OWNER else None,
        category=problem.category if problem else None,
        unread=unread,
    )
    if level == OWNER:
        out.test_imap = parts.get("imap")
        out.test_smtp = parts.get("smtp")
        for k in (
            "username",
            "imap_host",
            "imap_port",
            "imap_security",
            "smtp_host",
            "smtp_port",
            "smtp_security",
            "signature",
            "append_sent",
        ):
            setattr(out, k, getattr(mb, k))
    return out


class FolderOut(BaseModel):
    id: str
    name: str
    role: str
    unread: int
    total: int


class MessageOut(BaseModel):
    id: str
    mailbox_id: str
    folder_id: str
    subject: str | None
    from_name: str | None
    from_addr: str | None
    to: list[list[str]]
    cc: list[list[str]]
    date: datetime | None
    snippet: str | None
    seen: bool
    flagged: bool
    answered: bool
    has_attachments: bool
    body_state: str


class AttachmentOut(BaseModel):
    id: str
    filename: str
    content_type: str
    size: int
    downloaded: bool


class LinkOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    label: str
    source: str


class MessageDetailOut(MessageOut):
    text: str | None
    has_html: bool
    has_remote_images: bool
    attachments: list[AttachmentOut]
    links: list[LinkOut]


def _message_out(m: MailMessage) -> MessageOut:
    return MessageOut(
        id=m.id,
        mailbox_id=m.mailbox_id,
        folder_id=m.folder_id,
        subject=m.subject,
        from_name=m.from_name,
        from_addr=m.from_addr,
        to=m.to_addrs or [],
        cc=m.cc_addrs or [],
        date=m.sent_at,
        snippet=m.snippet,
        seen=m.seen,
        flagged=m.flagged,
        answered=m.answered,
        has_attachments=m.has_attachments,
        body_state=m.body_state,
    )


class MessagePatch(BaseModel):
    seen: bool | None = None
    flagged: bool | None = None


class MoveIn(BaseModel):
    target: str


class SendIn(BaseModel):
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    subject: str = ""
    body: str = ""
    mode: str = "new"
    reply_to_message_id: str | None = None


class OutboxOut(BaseModel):
    id: str
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime
    sent_at: datetime | None
    recipients: int
    # What happened and what next (codes only); "To" only, never Bcc.
    to: list[str] = Field(default_factory=list)
    state: str = "queued"  # queued | accepted | error | paused
    category: str | None = None
    held_by_mailbox: bool = False
    auto_retry: bool = False
    next_attempt_at: datetime | None = None
    smtp_code: int | None = None  # administrators only


def _shows_codes(ctx: ClubContext) -> bool:
    """The technical code (e.g. «SMTP 535») is for administrators; others get the hint."""
    return ctx.actor.is_admin or ctx.actor.is_superadmin


def _outbox_out(o: MailOutbox, mb: Mailbox, ctx: ClubContext) -> OutboxOut:
    v = outbox_view(o, mb)
    return OutboxOut(
        id=o.id,
        status=o.status,
        attempts=o.attempts,
        last_error=o.last_error,
        created_at=o.created_at,
        sent_at=o.sent_at,
        recipients=len(o.to_addrs or []) + len(o.cc_addrs or []) + len(o.bcc_addrs or []),
        to=v.to,
        state=v.state,
        category=v.category,
        held_by_mailbox=v.held_by_mailbox,
        auto_retry=v.auto_retry,
        next_attempt_at=v.next_attempt_at,
        smtp_code=v.problem.smtp_code if v.problem and _shows_codes(ctx) else None,
    )


class ShareIn(BaseModel):
    grantee_user_id: str
    level: str


class ShareOut(BaseModel):
    id: str
    grantee_user_id: str
    level: str


class LinkIn(BaseModel):
    entity_type: str
    entity_id: str


@api.get("/mail/presets")
def api_presets(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> list[dict[str, Any]]:
    _svc(db, ctx, settings)
    return [
        {
            "key": p.key,
            "imap_host": p.imap_host,
            "imap_port": p.imap_port,
            "imap_security": p.imap_security,
            "smtp_host": p.smtp_host,
            "smtp_port": p.smtp_port,
            "smtp_security": p.smtp_security,
            "saves_sent": p.saves_sent,
        }
        for p in PRESETS.values()
    ]


@api.get("/mail/mailboxes", response_model=list[MailboxOut])
def api_mailboxes(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    boxes = svc.mailboxes()
    names = svc.owner_names(boxes)
    return [_mailbox_out(svc, b, names) for b in boxes]


@api.post("/mail/mailboxes", response_model=MailboxOut, status_code=201)
def api_mailbox_create(body: MailboxIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.connect(body.model_dump(exclude_none=True))
    db.commit()
    _kick(mb.id, settings)
    return _mailbox_out(svc, mb)


@api.get("/mail/mailboxes/{mailbox_id}", response_model=MailboxOut)
def api_mailbox(mailbox_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    return _mailbox_out(svc, svc.mailbox(mailbox_id))


@api.patch("/mail/mailboxes/{mailbox_id}", response_model=MailboxOut)
def api_mailbox_update(
    mailbox_id: str,
    body: MailboxIn,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    raw = {**_mailbox_values(mb), **body.model_dump(exclude_unset=True)}
    svc.update_mailbox(mb, raw)
    db.commit()
    _kick(mb.id, settings)
    return _mailbox_out(svc, mb)


@api.delete("/mail/mailboxes/{mailbox_id}", status_code=204)
def api_mailbox_delete(
    mailbox_id: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
    letter: Annotated[list[str] | None, Query()] = None,
) -> Response:
    """Unsent letters exist only in the program and go with the mailbox: each is named by
    ``?letter=<id>``. While there is another one the answer is 409 with all their ids
    (``letters``), and also while a letter is being sent."""
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    try:
        svc.disconnect(mb, shown=letter or ())
    except ValidationFailed as exc:
        db.rollback()
        ids = list(svc.unsent_letters(mb).ids)
        return JSONResponse({"detail": exc.errors["mailbox"], "letters": ids}, status_code=409)
    db.commit()
    return Response(status_code=204)


@api.post("/mail/mailboxes/{mailbox_id}/test", response_model=MailboxOut, status_code=202)
def api_mailbox_test(mailbox_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    svc.request_test(mb)
    db.commit()
    _kick(mb.id, settings)
    return _mailbox_out(svc, mb)


@api.get("/mail/mailboxes/{mailbox_id}/folders", response_model=list[FolderOut])
def api_folders(mailbox_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    return [
        FolderOut(id=f.id, name=f.name, role=f.role, unread=f.unread, total=f.total)
        for f in svc.folders(svc.mailbox(mailbox_id))
    ]


@api.get("/mail/mailboxes/{mailbox_id}/messages", response_model=list[MessageOut])
def api_messages(
    mailbox_id: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    folder: Annotated[str, Query()] = "",
    q: Annotated[str, Query(max_length=200)] = "",
    unread: Annotated[bool, Query()] = False,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    rows, _more = svc.messages(
        mb, svc.folder(mb, folder or None), q=q, unread=unread, offset=offset, limit=limit
    )
    return [_message_out(m) for m in rows]


@api.get("/mail/messages/{message_id}", response_model=MessageDetailOut)
def api_message(message_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    """The message with its plain text; the sanitized HTML is served only to the
    sandboxed frame (``/mail/messages/{id}/body``). A body not downloaded yet is
    requested (``body_state`` = ``requested``): poll again."""
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    if svc.request_body(msg):
        db.commit()
        _kick(msg.mailbox_id, settings)
    base = _message_out(msg).model_dump()
    return MessageDetailOut(
        **base,
        text=msg.text_body,
        has_html=bool(msg.html_body),
        has_remote_images=msg.has_remote_images,
        attachments=[
            AttachmentOut(
                id=a.id,
                filename=a.filename,
                content_type=a.content_type,
                size=a.size,
                downloaded=a.storage_key is not None,
            )
            for a in svc.attachments(msg)
        ],
        links=[
            LinkOut(
                id=v.id,
                entity_type=v.entity_type,
                entity_id=v.entity_id,
                label=v.label,
                source=v.source,
            )
            for v in svc.links(msg)
        ],
    )


@api.patch("/mail/messages/{message_id}", response_model=MessageOut)
def api_message_patch(
    message_id: str, body: MessagePatch, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Any:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    svc.mark(msg, seen=body.seen, flagged=body.flagged)
    db.commit()
    _kick(msg.mailbox_id, settings)
    return _message_out(msg)


@api.post("/mail/messages/{message_id}/move", status_code=204)
def api_message_move(
    message_id: str, body: MoveIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    if body.target not in MOVE_TARGETS:
        raise ValidationFailed({"target": "mail.error.target"})
    svc.move(msg, body.target)
    db.commit()
    _kick(msg.mailbox_id, settings)
    return Response(status_code=204)


@api.get("/mail/attachments/{attachment_id}")
def api_attachment(
    attachment_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Response:
    """The file (``Content-Disposition: attachment``), or 202 while it is downloaded."""
    svc = _svc(db, ctx, settings)
    att, msg = svc.attachment(attachment_id)
    data = storage.get(att.storage_key) if att.storage_key else None
    if data is not None:
        response = _attachment_response(data, att.filename)
        return record_download(db, request, response, "mailbox", msg.mailbox_id)
    att.storage_key = None
    svc.request_attachment(att)
    db.commit()
    _kick(msg.mailbox_id, settings)
    return JSONResponse({"status": "requested"}, status_code=202)


@api.post("/mail/mailboxes/{mailbox_id}/send", response_model=OutboxOut, status_code=202)
def api_send(
    mailbox_id: str,
    body: SendIn,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    source = svc.message(body.reply_to_message_id) if body.reply_to_message_id else None
    if source is not None and source.mailbox_id != mb.id:
        raise ValidationFailed({"reply_to_message_id": "mail.error.source"})
    item = svc.queue_send(mb, body.model_dump(), [], storage, source=source)
    db.commit()
    _kick(mb.id, settings)
    return _outbox_out(item, mb, ctx)


@api.get("/mail/mailboxes/{mailbox_id}/outbox", response_model=list[OutboxOut])
def api_outbox(mailbox_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    mb = svc.mailbox(mailbox_id)
    return [_outbox_out(o, mb, ctx) for o in svc.outbox(mb)]


@api.post("/mail/outbox/{outbox_id}/retry", response_model=OutboxOut)
def api_outbox_retry(
    outbox_id: str,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    confirm: Annotated[bool, Query()] = False,
) -> Any:
    """The same row back in the queue; a second call, or a row no longer failed, changes
    nothing (200 with the row as it is). A letter the server may have taken already
    (``unconfirmed``) and one paused by a change of the mailbox settings (it goes from the
    present address) need ``?confirm=true``."""
    svc = _svc(db, ctx, settings)
    item = svc.outbox_item(outbox_id)
    if svc.retry(item, confirm=confirm):
        db.commit()
        _kick(item.mailbox_id, settings)
    else:
        db.rollback()
        db.refresh(item)
        if item.status in BY_HAND and item.last_error == "unconfirmed":
            return JSONResponse({"detail": "mail.error.retry_unconfirmed"}, status_code=409)
        if item.status == "paused":
            return JSONResponse({"detail": "mail.error.retry_paused"}, status_code=409)
    return _outbox_out(item, svc.mailbox(item.mailbox_id), ctx)


@api.get("/mail/mailboxes/{mailbox_id}/shares", response_model=list[ShareOut])
def api_shares(mailbox_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Any:
    svc = _svc(db, ctx, settings)
    return [
        ShareOut(id=s.id, grantee_user_id=s.grantee_user_id, level=s.level)
        for s in svc.shares_of(svc.mailbox(mailbox_id))
    ]


@api.post("/mail/mailboxes/{mailbox_id}/shares", response_model=ShareOut, status_code=201)
def api_share(
    mailbox_id: str, body: ShareIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Any:
    svc = _svc(db, ctx, settings)
    row = svc.share(svc.mailbox(mailbox_id), body.grantee_user_id, body.level)
    db.commit()
    return ShareOut(id=row.id, grantee_user_id=row.grantee_user_id, level=row.level)


@api.delete("/mail/shares/{share_id}", status_code=204)
def api_revoke(share_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.revoke(svc.get_share(share_id))
    db.commit()
    return Response(status_code=204)


@api.post("/mail/messages/{message_id}/links", response_model=LinkOut, status_code=201)
def api_link(
    message_id: str, body: LinkIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Any:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    row = svc.add_link(msg, body.entity_type, body.entity_id)
    db.commit()
    label = next((v.label for v in svc.links(msg) if v.id == row.id), "")
    return LinkOut(
        id=row.id,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        label=label,
        source=row.source,
    )


@api.delete("/mail/links/{link_id}", status_code=204)
def api_unlink(link_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.remove_link(link_id)
    db.commit()
    return Response(status_code=204)


@api.get("/mail/unread")
def api_unread(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> dict[str, int]:
    svc = _svc(db, ctx, settings)
    return {"unread": svc.unread_total()}
