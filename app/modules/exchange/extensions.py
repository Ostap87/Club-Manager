"""Extension point ``exchange.field_handler``: how a module exports and imports its fields.

A module contributes :class:`FieldHandler` objects::

    extensions={"exchange.field_handler": [MY_HANDLER]}

* ``columns`` are keys of the "athletes" report dataset vocabulary (the same keys the
  club-to-club sharing uses). When the exporter selects any of them, the handler adds its
  raw, importable values for the selected columns to the package.
* ``export`` returns those raw values (JSON-safe) plus file contents for the selected file
  categories; ``preview`` describes current -> incoming values for the diff; ``apply``
  writes them through the module's own services, so RBAC and the propose flow apply
  exactly as in the UI (``write`` -> applied, ``propose`` -> change request, ``none`` -> the
  field is never offered).
* Columns no handler covers travel in the package for reference only (shown read-only on
  import, never written).
* Each handler's writes are atomic per row: ``apply`` runs in a savepoint of its own.
  Answering ``Applied("error")`` gives up everything the handler wrote for that row (files
  stored through ``xc.storage`` included); raising does the same, is logged by the
  exception's type and counts as ``"error"``. The other handlers of the row go on and
  keep their writes. The ``creates_athlete`` handler on a new athlete is the exception:
  without it there is no row, so its failure gives up the whole row.

All callables receive an :class:`ExchangeContext`. Handlers of a module that is not
installed or not enabled for the club/role are ignored on both sides.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.storage import Storage

EXTENSION_POINT = "exchange.field_handler"

Outcome = Literal["applied", "proposed", "skipped", "error"]


@dataclass
class ExchangeContext:
    session: Session
    ctx: ClubContext
    perms: PermissionService
    storage: Storage
    t: Translator
    max_upload_mb: int = 15
    # Member club new athletes are filed under (import only).
    target_member_club_id: str | None = None


@dataclass(frozen=True)
class FileCategory:
    """A kind of file (photo, scans) the exporter may include."""

    key: str
    label_key: str
    resource: str  # read permission needed to export it
    sensitive: bool = True  # personal documents / medical / insurance scans


@dataclass
class Exported:
    data: dict[str, Any] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)  # file category -> content


@dataclass
class DiffRow:
    column: str
    label: str
    current: str
    incoming: str

    @property
    def changed(self) -> bool:
        return self.current != self.incoming


@dataclass
class Applied:
    outcome: Outcome
    athlete_id: str | None = None  # set by the handler that creates the athlete
    error: str | None = None


ExportFn = Callable[[ExchangeContext, Any, set[str], set[str]], Exported | None]
PreviewFn = Callable[[ExchangeContext, Any | None, Mapping[str, Any]], list[DiffRow]]
ApplyFn = Callable[
    [ExchangeContext, Any | None, Mapping[str, Any], Mapping[str, bytes], set[str]], Applied
]
WritableFn = Callable[[ExchangeContext, bool], bool]


@dataclass(frozen=True)
class FieldHandler:
    """Export / import of one group of athlete fields owned by a module.

    * ``export(xc, athlete, columns, file_categories)`` -> :class:`Exported` or ``None``;
    * ``preview(xc, athlete_or_None, data)`` -> diff rows (current -> incoming);
    * ``apply(xc, athlete_or_None, data, files, columns)`` -> :class:`Applied`. Called with
      ``athlete=None`` only for the ``creates_athlete`` handler;
    * ``writable(xc, create)`` -> whether the user may write or propose these fields.
    """

    key: str
    module: str
    label_key: str
    resource: str  # read permission for exporting these columns
    columns: frozenset[str]
    export: ExportFn
    preview: PreviewFn
    apply: ApplyFn
    writable: WritableFn
    file_categories: tuple[FileCategory, ...] = ()
    sensitive: bool = False  # personal documents, medical or insurance data
    creates_athlete: bool = False  # the core handler: runs first, may create the athlete
    order: int = 100
