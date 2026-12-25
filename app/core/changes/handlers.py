"""Change handler contract implemented by modules."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import NeedsConfirmation
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.modules.registry import registry


@dataclass(frozen=True)
class DiffRow:
    field: str
    label: str
    before: str  # value when the change was proposed
    current: str  # value now
    proposed: str
    # Why this row cannot be applied now, in words (a bulk request: one row per record).
    problem: str = ""

    @property
    def conflict(self) -> bool:
        return self.before != self.current

    @property
    def changed(self) -> bool:
        return self.current != self.proposed


class ChangeHandler(ABC):
    """Interprets the JSON payload of change requests for one entity type."""

    entity_type: str
    label_key: str  # i18n key of the entity kind, e.g. "athletes.entity"
    # The pages the records live under ("/athletes"). A coach from whom the administrator
    # hid that section does not decide (or see) other people's requests about them.
    section: str | None = None
    # Fields that hold identifiers of other records, besides those that end with ``_id``.
    # The list compares them as they are: no name is read for every row.
    links: frozenset[str] = frozenset()

    @abstractmethod
    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """Human title of the target, e.g. the athlete's full name: only what ``ctx.actor``
        may see, since the list is searched by it."""

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        """:meth:`title` of many requests, by the id of the request. The list searches in
        all of them: a handler of a kind there may be hundreds of asks the database once."""
        return {cr.id: self.title(session, ctx, cr) for cr in crs}

    @abstractmethod
    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        """Current JSON-safe values of the payload fields (empty for creates)."""

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        """:meth:`current` of the requests of one page of the list, by the id of the
        request; a handler whose requests come in numbers asks the database once."""
        return {cr.id: self.current(session, ctx, cr) for cr in crs}

    @abstractmethod
    def field_label_key(self, field: str) -> str: ...

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value is None or value == "" or value == []:
            return "—"
        if isinstance(value, bool):
            return t.gettext("common.yes" if value else "common.no")
        if isinstance(value, list):
            return ", ".join(str(v) for v in value)
        return str(value)

    @abstractmethod
    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """Apply the payload as ``ctx.actor`` (who may decide it). Returns the entity id.
        Raise :class:`app.core.errors.ValidationFailed` when it no longer validates."""

    def confirmation(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> NeedsConfirmation | None:
        """What whoever decides must see and confirm before a pending request is approved
        (a possible duplicate), within what ``ctx.actor`` may see. None: nothing."""
        return None

    def url(self, cr: ChangeRequest) -> str | None:
        return None

    # A request about many records at once (a bulk action) is one request: it shows a row
    # per record instead of a row per field.
    row_head_key: str = "admin.audit.field"

    def rows(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest, t: Translator
    ) -> list[DiffRow] | None:
        """The rows of the review page when they are not the payload's fields; None: one
        row per field of the payload."""
        return None

    def caption(self, cr: ChangeRequest, t: Translator) -> str | None:
        """How much the request holds, for the list («20 спортсменів»); None: the number
        of its fields."""
        return None

    def decidable(self, session: Session, ctx: ClubContext) -> ColumnElement[bool] | None:
        """Requests of this entity type a non-admin actor may decide, as a condition on
        ``ChangeRequest`` (typically on ``entity_id``: the records of the coach's own
        member clubs). The actor must also hold the request's ``decide_permission``.
        None: only administrators decide."""
        return None

    def discard(  # noqa: B027 - optional hook
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> None:
        """Hook for rejected and withdrawn proposals, e.g. to delete a pending uploaded
        file. Runs inside the decision's transaction: remove files with
        ``app.core.storage.delete_after_commit``, never at once, so that a decision that
        is rolled back leaves the proposal's files in place."""


class HandlerRegistry:
    """Handlers are contributed by modules through the ``change.handler`` extension point
    (``ModuleSpec.extensions``), so they follow the loaded module set automatically."""

    POINT = "change.handler"

    def items(self) -> list[tuple[str, ChangeHandler]]:
        """(module name, handler) of every registered handler."""
        return [(m, h) for m, h in registry.extensions(self.POINT) if isinstance(h, ChangeHandler)]

    def all(self) -> list[ChangeHandler]:
        return [h for _module, h in self.items()]

    def get(self, entity_type: str) -> ChangeHandler | None:
        return next((h for h in self.all() if h.entity_type == entity_type), None)


handlers = HandlerRegistry()
