"""Reading a table somebody uploads as CSV: the same checks for every import."""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from app.core.errors import ValidationFailed

WORKBOOK = "error.upload.workbook"
BROKEN = "error.upload.csv_broken"
# An Excel workbook (.xlsx is a ZIP, .xls an OLE file) renamed or chosen by mistake.
_WORKBOOKS = (b"PK\x03\x04", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")


def refuse_not_csv(data: bytes, field: str = "file") -> None:
    """A workbook, a picture or a text in UTF-16 is not CSV; say what to do instead."""
    if data.startswith(_WORKBOOKS) or b"\0" in data:
        raise ValidationFailed({field: WORKBOOK})


def csv_rows(text: str) -> Any:
    """A reader of ``text``; the separator is the one its first line has most of, outside
    quotes. Only the separator is guessed: quotes always work as Excel writes them."""
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    delimiter = max(";,\t", key=re.sub(r'"[^"]*"', "", first).count)
    # A space after the separator, as people write by hand, is not a part of the cell.
    return csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=True)
