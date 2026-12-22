"""A contact for the phone's address book: vCard 3.0 (.vcf) and its QR code.

Version 3.0 (RFC 2426) and not 4.0 (RFC 6350): the address books of iPhone and Android
both read it. The caller puts in only what the viewer may see; a vCard holds what is
needed to call or write to the person (no address, birth date, photo or notes).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

import segno

from app.core.phones import is_landline

MEDIA_TYPE = "text/vcard; charset=utf-8"
FOLD_AT = 75  # octets of a line without its line break
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\x85\u2028\u2029]")


@dataclass(frozen=True)
class Contact:
    """One person. ``family`` / ``given`` / ``middle`` when they are known apart;
    otherwise the whole ``name`` goes into the given name."""

    name: str
    phone: str
    family: str = ""
    given: str = ""
    middle: str = ""
    email: str = ""
    organization: str = ""
    title: str = ""

    @property
    def shown_name(self) -> str:
        """The name is required in a vCard: a nameless contact is called by the number."""
        return self.name.strip() or self.phone


def _escape(value: str) -> str:
    text = value.strip().replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub(" ", text)
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\n", "\\n")


def _fold(line: str) -> str:
    """Lines of at most 75 octets; a character of several octets is never split."""
    parts: list[str] = []
    current, size = "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > FOLD_AT:
            parts.append(current)
            current, size = " ", 1  # the space that marks a continuation counts too
        current += char
        size += width
    return "\r\n".join([*parts, current])


def vcard(contact: Contact, *, work: bool = True) -> str:
    """The text of the .vcf file; ``work=False`` leaves out the organization and the
    position."""
    name = contact.shown_name
    known = contact.family or contact.given
    parts = (contact.family, contact.given, contact.middle) if known else ("", name, "")
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "N:" + ";".join(_escape(p) for p in (*parts, "", "")),
        "FN:" + _escape(name),
        f"TEL;TYPE={'VOICE' if is_landline(contact.phone) else 'CELL'}:" + _escape(contact.phone),
    ]
    if contact.email:
        lines.append("EMAIL;TYPE=INTERNET:" + _escape(contact.email))
    if work and contact.organization:
        lines.append("ORG:" + _escape(contact.organization))
    if work and contact.title:
        lines.append("TITLE:" + _escape(contact.title))
    lines.append("END:VCARD")
    return "".join(_fold(line) + "\r\n" for line in lines)


def qr_svg(contact: Contact) -> str:
    """The QR code of the contact as an SVG image, black on white in every theme (a camera
    needs the contrast). Without the organization and the position: the fewer squares, the
    easier a camera reads them from a screen."""
    code = segno.make_qr(vcard(contact, work=False), error="m", encoding="utf-8")
    out = io.BytesIO()
    code.save(out, kind="svg", border=4, dark="#000", light="#fff", omitsize=True, xmldecl=False)
    return out.getvalue().decode("utf-8")
