"""Photos of documents from the personal cabinet (a medical certificate, an insurance
policy): sending and taking back by the family, looking at and declining by the staff.

Nothing sent counts before the staff has confirmed it: the photo is a row of its own
(``models.DocumentUpload``) in an area of its own, and only the module's ``accept`` writes
a record. A module subclasses both services with an ``UploadKind`` and adds ``accept``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from app.core.context import ClubContext
from app.core.db import BusinessModel, begin_write, lately, savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import Storage, delete_after_commit, new_key, put_for_row
from app.core.storage.images import document
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.portal.models import DECLINED, PENDING, WITHDRAWN, DocumentUpload

if TYPE_CHECKING:
    from app.modules.portal.minors import MinorMarks

NOTE_MAX = 300
DAILY_LIMIT = 10  # photos of one kind an account may send in a day
SHOWN_DAYS = 30  # how long the cabinet shows why a photo was declined


@dataclass(frozen=True)
class UploadKind[U: DocumentUpload]:
    model: type[U]
    # The folder of the photos nobody has checked yet. The cloud copies do not know it, so
    # such a photo stays on this server; confirmed, it moves to ``final_area``.
    area: str
    final_area: str
    resource: str  # whoever may create records of it alone checks the photos
    texts: str  # the prefix of the locale keys: "<texts>.error.limit", ...
    decided: Callable[..., DomainEvent]  # published with ``upload_id`` after a decision


@dataclass(frozen=True, kw_only=True)
class UploadSent(DomainEvent):
    """A cabinet sent a photo of a document (ids only). ``area``: whose document it is,
    the ``final_area`` of its kind ("medical", "insurance")."""

    athlete_id: str
    upload_id: str
    area: str


async def read_file(up: object, max_mb: int) -> bytes:
    """The sent file, never more of it than is needed to see that it is too large."""
    if not isinstance(up, UploadFile) or not up.filename:
        return b""
    return await up.read(max_mb * 1024 * 1024 + 1)


def is_image(key: str | None) -> bool:
    return bool(key) and str(key).rsplit(".", 1)[-1] in ("jpg", "jpeg", "png", "webp")


def latest[U: DocumentUpload](
    session: Session,
    model: type[U],
    club_id: str,
    athlete_id: str,
    since: BusinessModel | None = None,
) -> U | None:
    """What the cabinet shows by the document: the photo that waits, or the last one when
    it was declined lately. ``since`` is the document that counts now: entered after the
    answer, it settles the matter, and nobody is asked for another photo."""
    row = session.scalar(
        select(model)
        .where(
            model.club_id == club_id,
            model.athlete_id == athlete_id,
            model.deleted_at.is_(None),
            model.status != WITHDRAWN,
        )
        .order_by(model.created_at.desc(), model.id.desc())
        .limit(1)
    )
    if row is None or row.status == PENDING:
        return row
    if row.status != DECLINED or row.decided_at is None:
        return None
    decided = row.decided_at.replace(tzinfo=None)
    if since is not None and since.created_at.replace(tzinfo=None) > decided:
        return None
    return row if decided > utcnow().replace(tzinfo=None) - timedelta(days=SHOWN_DAYS) else None


class CabinetUploads[U: DocumentUpload]:
    """The family's side. The caller has checked the ownership of the athlete."""

    kind: ClassVar[UploadKind[Any]]

    def __init__(self, session: Session, ctx: ClubContext, storage: Storage) -> None:
        self.session = session
        self.ctx = ctx
        self.storage = storage
        self.repo: TenantRepository[U] = TenantRepository(session, ctx)
        self.repo.model = self.kind.model

    def _pending(self, athlete_id: str) -> U | None:
        """The waiting photo as it is now, held until the end of the transaction."""
        model = self.kind.model
        stmt = (
            self.repo.query()
            .where(model.athlete_id == athlete_id, model.status == PENDING)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return cast("U | None", self.session.scalars(stmt).first())

    def _drop(self, row: U) -> None:
        delete_after_commit(self.session, self.storage, [row.file_key] if row.file_key else [])
        self.repo.update(row, {"status": WITHDRAWN, "file_key": None})
        self.session.flush()

    def send(self, athlete: Athlete, data: bytes, max_mb: int, **values: Any) -> U:
        """Keep a photo or a PDF until the staff looks at it. What it is, is read from its
        content; a picture is written anew, so nothing hidden in it (the place, the
        phone) is kept. A photo that still waits is replaced. ``values`` are columns of
        the module's own, checked by the module."""
        model = self.kind.model
        # Before the lock: reading a large picture takes a second.
        content, ext = document(data, max_mb=max_mb, field="file")
        begin_write(self.session)
        sent = self.session.scalar(
            select(func.count(model.id)).where(
                model.club_id == self.ctx.club_id,
                model.created_by == self.ctx.actor.user_id,
                lately(model.created_at, timedelta(days=1), utcnow()),
            )
        )
        if int(sent or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"file": f"{self.kind.texts}.error.limit"})
        old = self._pending(athlete.id)
        if old is not None:
            self._drop(old)
        key = new_key(self.ctx.club_id, self.kind.area, ext)
        row: U = model(
            athlete_id=athlete.id,
            file_key=key,
            status=PENDING,
            author_name=(self.ctx.actor.display_name or "")[:200],
            **values,
        )
        try:
            with savepoint(self.session):
                put_for_row(self.session, self.storage, key, content)
                self.repo.add(row)
                self.session.flush()
        except IntegrityError as exc:  # the other parent sent one at the same moment
            raise ValidationFailed({"file": f"{self.kind.texts}.error.again"}) from exc
        bus.publish(
            self.session,
            UploadSent(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=athlete.id,
                upload_id=row.id,
                area=self.kind.final_area,
            ),
        )
        return row

    def withdraw(self, athlete: Athlete) -> bool:
        """Take the waiting photo back; False when none waits (it was decided already)."""
        begin_write(self.session)
        row = self._pending(athlete.id)
        if row is None:
            return False
        self._drop(row)
        return True


@dataclass(frozen=True)
class Waiting[U: DocumentUpload]:
    upload: U
    athlete: Athlete
    marks: MinorMarks | None = field(default=None, repr=False, compare=False)  # of the list

    @property
    def by_minor(self) -> bool:
        """Sent by the athlete's own account while under 18 (the staff's mark)."""
        from app.modules.portal.minors import sent_by_minor

        return self.marks.has(self.upload) if self.marks else sent_by_minor(self.upload)


class StaffUploads[U: DocumentUpload]:
    """The staff's side: only for those who may enter such documents themselves, about the
    athletes they see."""

    kind: ClassVar[UploadKind[Any]]

    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService, storage: Storage | None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.storage = storage

    def allowed(self) -> bool:
        return self.perms.decision(f"{self.kind.resource}.create") == Decision.ALLOW

    def require(self) -> None:
        if not self.allowed():
            raise PermissionDenied(f"{self.kind.resource}.create")

    def _query(self) -> Any:
        model = self.kind.model
        return scoped(
            select(model, Athlete)
            .join(Athlete, Athlete.id == model.athlete_id)
            .where(
                model.club_id == self.ctx.club_id,
                model.deleted_at.is_(None),
                model.status == PENDING,
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
            ),
            self.ctx,
        )

    def waiting(self) -> list[Waiting[U]]:
        """The photos to look at, the oldest first; none without the right."""
        if not self.allowed():
            return []
        model = self.kind.model
        from app.modules.portal.minors import MinorMarks

        rows = self.session.execute(self._query().order_by(model.created_at, model.id)).all()
        marks = MinorMarks(u for u, _a in rows)
        return [Waiting(u, a, marks) for u, a in rows]

    def get(self, upload_id: str, *, hold: bool = False) -> Waiting[U]:
        """A photo that still waits; one that was decided or taken back is gone. ``hold``
        keeps it from being decided or taken back by somebody else meanwhile."""
        self.require()
        model = self.kind.model
        stmt = self._query().where(model.id == upload_id)
        if hold:
            stmt = stmt.with_for_update(of=model).execution_options(populate_existing=True)
        row = self.session.execute(stmt).first()
        if row is None:
            raise NotFound(f"{model.__name__} {upload_id}")
        return Waiting(row[0], row[1])

    def _decided(self, row: U, **values: Any) -> None:
        for name, value in {**values, "decided_at": utcnow(), "file_key": None}.items():
            setattr(row, name, value)
        self.session.flush()
        bus.publish(
            self.session,
            self.kind.decided(
                club_id=self.ctx.club_id, actor_id=self.ctx.actor.user_id, upload_id=row.id
            ),
        )

    def _keep_file(self, row: U) -> str | None:
        """Move the file to the folder of the confirmed documents; its new key."""
        old = row.file_key
        content = self.storage.get(old) if self.storage is not None and old else None
        if self.storage is None or old is None or content is None:
            return None
        key = new_key(self.ctx.club_id, self.kind.final_area, old.rsplit(".", 1)[-1])
        put_for_row(self.session, self.storage, key, content)
        delete_after_commit(self.session, self.storage, [old])
        return key

    def decline(self, upload_id: str, note: Any) -> U:
        """Say why the photo does not do; its file is removed."""
        begin_write(self.session)
        row = self.get(upload_id, hold=True).upload
        text = " ".join(str(note or "").split())
        if not text or len(text) > NOTE_MAX:
            key = "athletes.error.too_long" if text else f"{self.kind.texts}.error.note"
            raise ValidationFailed({"decision_note": key})
        if self.storage is not None and row.file_key:
            delete_after_commit(self.session, self.storage, [row.file_key])
        self._decided(row, status=DECLINED, decision_note=text)
        return row
