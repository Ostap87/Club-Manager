"""Mail parsing: RFC 2047 Cyrillic headers, broken encodings, threading keys, oversized
and malformed messages, attachments, folder roles and IMAP names, and the crypto."""

from __future__ import annotations

from datetime import date

import pytest

from app.modules.mail import crypto
from app.modules.mail.fake import make_raw
from app.modules.mail.models import FolderRole
from app.modules.mail.parse import parse_headers, parse_message, safe_filename, snippet_of
from app.modules.mail.transport import RemoteFolder, decode_utf7, folder_role, imap_date


def test_rfc2047_cyrillic_headers() -> None:
    raw = (
        b"From: =?UTF-8?B?0J7Qu9C10L3QsCDQmtC+0LLQsNC70Yw=?= <olena@example.org>\r\n"
        b"To: =?koi8-u?Q?=F4=D2=C5=CE=C5=D2?= <coach@example.org>, b@example.org\r\n"
        b"Subject: =?UTF-8?Q?=D0=97=D0=B0=D1=8F=D0=B2=D0=BA=D0=B0?=\r\n"
        b" =?UTF-8?B?INC90LAg0YLRg9GA0L3RltGA?=\r\n"
        b"Date: Mon, 07 Dec 2026 10:00:00 +0200\r\n"
        b"Message-ID: <m1@example.org>\r\n\r\nbody"
    )
    h = parse_headers(raw)
    assert h.from_name == "Олена Коваль" and h.from_addr == "olena@example.org"
    assert h.subject == "Заявка на турнір"
    assert h.to[0] == ["Тренер", "coach@example.org"] and h.to[1][1] == "b@example.org"
    assert h.date is not None and h.date.isoformat().startswith("2026-12-07T08:00")
    assert h.thread_key == "<m1@example.org>"


def test_thread_key_follows_references() -> None:
    raw = (
        b"From: a@example.org\r\nSubject: Re: x\r\nMessage-ID: <c@x>\r\n"
        b"In-Reply-To: <b@x>\r\nReferences: <a@x> <b@x>\r\n\r\nt"
    )
    assert parse_headers(raw).thread_key == "<a@x>"


def test_broken_encodings_and_headers_do_not_crash() -> None:
    raw = (
        b"From: \xff\xfe broken <\r\n"
        b"Subject: =?UTF-8?B?invalid!!?= \xd0\r\n"
        b"Date: not a date\r\n"
        b"Content-Type: text/plain; charset=x-unknown-charset\r\n\r\n"
        b"\xd0\x9f\xd1\x80\xd0\xb8\xff\xfe"
    )
    h = parse_headers(raw)
    assert h.date is None
    _msg, body = parse_message(raw)
    assert body.text is not None and "При" in body.text


def test_cp1251_body_and_html_only() -> None:
    raw = (
        b"From: a@example.org\r\nSubject: x\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: text/html; charset=windows-1251\r\n\r\n"
        + "<p>Привіт, <b>світ</b></p><script>x()</script>".encode("cp1251")
    )
    _msg, body = parse_message(raw)
    assert body.html is not None and "<script" not in body.html and "Привіт" in body.html
    assert body.text is not None and "Привіт, світ" in body.text


def test_attachments_and_safe_names() -> None:
    raw = make_raw(
        subject="x",
        sender="a@example.org",
        to="b@example.org",
        text="t",
        attachment=('..\\..\\evil<>"name".exe', b"MZ", "application/octet-stream"),
    )
    _msg, body = parse_message(raw)
    [att] = body.attachments
    assert "\\" not in att.filename and "<" not in att.filename and att.size == 2
    assert safe_filename("", 3) == "attachment-4"
    assert safe_filename("звіт.pdf", 0) == "звіт.pdf"


def test_large_message_snippet() -> None:
    raw = make_raw(subject="x", sender="a@example.org", to="b@example.org", text="слово " * 200_000)
    _msg, body = parse_message(raw)
    assert body.text is not None and len(body.text) <= 1_000_000
    snip = snippet_of(body.text)
    assert snip is not None and len(snip) <= 201


def test_folder_roles_and_names() -> None:
    def role(name: str, *flags: str) -> FolderRole:
        return folder_role(RemoteFolder(name, decode_utf7(name), frozenset(flags)))

    assert role("INBOX") == FolderRole.INBOX
    assert role("[Gmail]/Sent Mail", "\\Sent") == FolderRole.SENT
    assert role("[Gmail]/All Mail", "\\All") == FolderRole.ARCHIVE
    assert role("Junk", "\\Junk") == FolderRole.SPAM
    assert role("Deleted Items") == FolderRole.TRASH
    assert role("&BB0EMAQ0BFYEQQQ7BDAEPQRW-") == FolderRole.SENT  # "Надіслані"
    assert decode_utf7("&BB0EMAQ0BFYEQQQ7BDAEPQRW-") == "Надіслані"
    assert decode_utf7("A&-B") == "A&B"
    assert role("Projects") == FolderRole.OTHER


def test_imap_date_is_locale_independent() -> None:
    assert imap_date(date(2026, 2, 1)) == "01-Feb-2026"
    assert imap_date(date(2026, 12, 31)) == "31-Dec-2026"


def test_password_crypto() -> None:
    sealed = crypto.seal("пароль-1234", "secret-a" * 6)
    assert sealed.startswith("m1:") and "пароль" not in sealed
    assert crypto.unseal(sealed, "secret-a" * 6) == "пароль-1234"
    with pytest.raises(crypto.PasswordUnreadable):
        crypto.unseal(sealed, "secret-b" * 6)
    with pytest.raises(crypto.PasswordUnreadable):
        crypto.unseal(None, "secret-a" * 6)
