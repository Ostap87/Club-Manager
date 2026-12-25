"""Records read for a whole page at once, with the records they belong to. As long as
somebody holds them, the session gives them back by their identifier without a query: the
trash and the change log name each of their rows by such records."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import Base
from app.core.models import Club

# Records asked about in one query.
CHUNK = 500


def read(session: Session, model: Any, ids: Sequence[str]) -> list[Any]:
    """The records of ``model`` with these identifiers, deleted ones too."""
    return [
        row
        for i in range(0, len(ids), CHUNK)
        for row in session.scalars(select(model).where(model.id.in_(ids[i : i + CHUNK]))).unique()
    ]


def relatives(session: Session, rows: Sequence[Any]) -> list[Any]:
    """The records the foreign keys of ``rows`` name, each kind asked for once."""
    models = {m.local_table: m.class_ for m in Base.registry.mappers}
    ask: dict[Any, set[str]] = {}
    for model in {type(row) for row in rows}:
        mapper = sa_inspect(model)
        for column in mapper.local_table.columns:
            target = next((models.get(fk.column.table) for fk in column.foreign_keys), None)
            if target is None or target is Club or not hasattr(target, "id"):
                continue
            name = mapper.get_property_by_column(column).key
            values = {getattr(r, name) for r in rows if type(r) is model}
            ask.setdefault(target, set()).update(v for v in values if v)
    return [row for model, ids in ask.items() for row in read(session, model, sorted(ids))]
