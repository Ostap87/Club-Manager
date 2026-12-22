""" "Save to the phone": the page with the QR code of a contact, the .vcf file and the API
answers. A module checks the rights and the visibility of the record, builds the
:class:`~app.core.vcard.Contact` and logs the export; the drawing is shared here."""

from __future__ import annotations

from typing import Literal

from fastapi.responses import Response
from markupsafe import Markup

from app.core.vcard import MEDIA_TYPE, Contact, qr_svg, vcard
from app.core.web.templating import Page

ContactFormat = Literal["vcf", "svg"]
# The answers of ``GET .../contact.{fmt}`` for the OpenAPI document.
CONTACT_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {
        "description": "vcf: the contact as vCard 3.0; svg: its QR code",
        "content": {"text/vcard": {}, "image/svg+xml": {}},
    }
}


def contact_response(contact: Contact, fmt: ContactFormat) -> Response:
    # Personal data: never kept by a browser or a proxy.
    headers = {"Cache-Control": "no-store"}
    if fmt == "svg":
        return Response(qr_svg(contact), media_type="image/svg+xml", headers=headers)
    # The name of the person stays out of the file name (download lists, server logs).
    headers["Content-Disposition"] = 'attachment; filename="contact.vcf"'
    return Response(vcard(contact).encode("utf-8"), media_type=MEDIA_TYPE, headers=headers)


def contact_page(
    page: Page, contact: Contact, *, vcf: str, back: str, shown_phone: str
) -> Response:
    return page.render(
        "core/contact.html",
        contact=contact,
        shown_phone=shown_phone,
        # Drawn by segno: nothing a person typed is markup in it.
        qr=Markup(qr_svg(contact)),  # noqa: S704
        vcf=vcf,
        back=back,
    )
