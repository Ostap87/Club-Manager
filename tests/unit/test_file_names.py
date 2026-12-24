"""Names of saved files, whole and cut PDFs, and the reader of uploaded tables."""

from __future__ import annotations

import io
from email.message import Message
from urllib.parse import unquote

import pytest
from PIL import Image

from app.core.csvfile import csv_rows, refuse_not_csv
from app.core.errors import ValidationFailed
from app.core.reports import csv_plain, csv_safe
from app.core.storage.images import document
from app.core.storage.names import MAX_NAME_BYTES, clean_name, content_disposition

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
_HEAD = b"%PDF-1.4\n1 0 obj<</Linearized 1/L 5000/N 1>>endobj\nstartxref\n0\n%%EOF\n"
WEB = _HEAD + b"0" * (5000 - len(_HEAD) - 6) + b"%%EOF\n"  # made to open while it loads


def _saved_as(header: str) -> str:
    """The name a program that knows RFC 6266 saves the file under."""
    header.encode("latin-1")  # goes into a header as it is
    assert "\n" not in header and "\r" not in header
    if "filename*=UTF-8''" in header:
        return unquote(header.split("filename*=UTF-8''")[1])
    m = Message()
    m["Content-Disposition"] = header
    return str(m.get_filename())


@pytest.mark.parametrize(
    "name",
    [
        "звіт за березень (копія).pdf",
        "Довідка Д'яченко Ґалина.pdf",
        "report 2026.xlsx",
        "100% явка; підсумок, №1.csv",
        "без розширення",
    ],
)
def test_the_name_stays_as_it_was(name: str) -> None:
    assert clean_name(name) == name
    assert _saved_as(content_disposition(name)) == name


def test_a_name_that_could_harm_is_made_plain() -> None:
    assert clean_name("..\\..\\дані/звіт.pdf") == "_.._дані_звіт.pdf"
    assert clean_name('a"b\r\nSet-Cookie: x.pdf') == "a_b_Set-Cookie_ x.pdf"
    # Turned with an invisible character, this one looked like a PDF.
    assert clean_name("рахунок\u202efdp.exe") == "рахунокfdp.exe"
    assert clean_name("\ud800лист.pdf") == "лист.pdf"
    assert clean_name(" . ") == "file" and clean_name("", "photo") == "photo"
    # A letter written as two signs (macOS) becomes one.
    assert clean_name("и\u0306.pdf") == "й.pdf"


def test_a_long_name_keeps_its_extension() -> None:
    name = clean_name("Дуже довга назва документа " * 20 + ".pdf")
    assert name.startswith("Дуже довга") and name.endswith(".pdf")
    assert len(name.encode()) <= MAX_NAME_BYTES


def test_a_program_without_cyrillic_gets_a_name_too() -> None:
    assert 'filename="file.pdf"' in content_disposition("звіт.pdf")
    header = content_disposition("Чек 10.02.2026.pdf", "receipt-2026-02-10.pdf")
    assert 'filename="receipt-2026-02-10.pdf"' in header
    assert _saved_as(header) == "Чек 10.02.2026.pdf"
    assert content_disposition("a.pdf") == 'attachment; filename="a.pdf"'


def test_a_pdf_is_kept_byte_for_byte_and_a_cut_one_is_refused() -> None:
    for whole in (PDF, WEB, PDF + b"\0" * 9000, PDF + b"added by a scanner"):
        assert document(whole) == (whole, "pdf")
    for cut in (PDF[:20], PDF.replace(b"%%EOF", b""), WEB[:-500]):
        with pytest.raises(ValidationFailed) as e:
            document(cut)
        assert e.value.errors == {"file": "error.upload.damaged"}


def test_a_picture_cut_short_is_called_damaged() -> None:
    out = io.BytesIO()
    Image.effect_noise((300, 300), 60).convert("RGB").save(out, "JPEG")
    with pytest.raises(ValidationFailed) as e:
        document(out.getvalue()[:2000])
    assert e.value.errors == {"file": "error.upload.damaged"}


def test_a_png_broken_in_the_middle_is_called_damaged() -> None:
    out = io.BytesIO()
    Image.effect_noise((400, 400), 60).save(out, "PNG")
    data = out.getvalue()
    second = data.index(b"IDAT", data.index(b"IDAT") + 4)
    with pytest.raises(ValidationFailed) as e:
        document(data[:second] + b"\x00\xff\x01\x02" + data[second + 4 :])
    assert e.value.errors == {"file": "error.upload.damaged"}


@pytest.mark.parametrize(
    "data",
    [b"PK\x03\x04" + b"x" * 50, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "а;б".encode("utf-16")],
)
def test_a_workbook_is_not_csv(data: bytes) -> None:
    with pytest.raises(ValidationFailed) as e:
        refuse_not_csv(data)
    assert e.value.errors == {"file": "error.upload.workbook"}


def test_quotes_and_line_breaks_inside_a_cell() -> None:
    text = 'назва;нотатка\r\n"СК ""Лідер""; Київ";"рядок\r\nдругий"\r\n'
    assert list(csv_rows(text)) == [["назва", "нотатка"], ['СК "Лідер"; Київ', "рядок\r\nдругий"]]
    assert list(csv_rows("a,b\n1,2\n")) == [["a", "b"], ["1", "2"]]
    assert list(csv_rows("a\tb\n1\t2\n")) == [["a", "b"], ["1", "2"]]
    assert list(csv_rows('a, b\n1, "2, 3"\n')) == [["a", "b"], ["1", "2, 3"]]
    assert list(csv_rows('a;"b, c, d"\n1;2\n')) == [["a", "b, c, d"], ["1", "2"]]
    assert list(csv_rows("")) == []


@pytest.mark.parametrize("text", ["=1+1", "+cmd", "-a", "@x", "\t=1", "звичайний", "'60", "-5"])
def test_a_cell_comes_back_as_it_was(text: str) -> None:
    safe = csv_safe(text)
    assert safe == text if text in ("звичайний", "'60", "-5") else safe == "'" + text
    assert csv_plain(safe) == text
