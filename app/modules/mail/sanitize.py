"""HTML of incoming mail: allow-list sanitizing with ``nh3`` (ammonia), and the document
served to the sandboxed reading frame.

Layers of defence:

1. ``nh3`` keeps only formatting tags and attributes; scripts, styles, forms, iframes,
   objects, event handlers and ``javascript:`` URLs are removed. Links get
   ``target="_blank" rel="noopener noreferrer"``. Inline ``style`` keeps a short list of
   properties that cannot load anything (no ``background``, no ``url()``).
2. Remote images are replaced by a placeholder unless the reader pressed "show images".
3. The message is never part of an app page: it is served by its own URL with a strict
   CSP (no scripts at all, images only as allowed) and shown in an ``<iframe sandbox>``
   without ``allow-scripts`` / ``allow-same-origin``.
"""

from __future__ import annotations

import html as html_lib
import re

import nh3

TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "center", "code", "col", "colgroup",
    "dd", "del", "div", "dl", "dt", "em", "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr",
    "i", "img", "ins", "li", "ol", "p", "pre", "q", "s", "small", "span", "strike",
    "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "tt", "u",
    "ul",
}  # fmt: skip
COMMON = {"align", "valign", "dir", "lang", "title", "style", "width", "height"}
ATTRIBUTES = {
    "*": COMMON,
    "a": {"href", "name"},
    "img": {"src", "alt", "border"},
    "font": {"color", "face", "size"},
    "table": {"border", "cellpadding", "cellspacing", "bgcolor"},
    "td": {"colspan", "rowspan", "bgcolor", "nowrap"},
    "th": {"colspan", "rowspan", "bgcolor", "nowrap"},
    "tr": {"bgcolor"},
    "col": {"span"},
    "ol": {"start", "type"},
}
URL_SCHEMES = {"http", "https", "mailto", "tel", "cid", "data"}
STYLE_PROPERTIES = {
    "color", "background-color", "font", "font-family", "font-size", "font-style",
    "font-weight", "text-align", "text-decoration", "text-indent", "text-transform",
    "line-height", "letter-spacing", "white-space", "vertical-align", "width", "max-width",
    "min-width", "height", "margin", "margin-top", "margin-right", "margin-bottom",
    "margin-left", "padding", "padding-top", "padding-right", "padding-bottom",
    "padding-left", "border", "border-top", "border-right", "border-bottom", "border-left",
    "border-color", "border-style", "border-width", "border-collapse", "border-spacing",
    "border-radius", "display",
}  # fmt: skip
MAX_HTML = 2_000_000  # characters sanitized; larger bodies fall back to the text part
PLACEHOLDER = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='1' height='1'/%3E"
)
_REMOTE_IMG = re.compile(r'(<img\b[^>]*?\bsrc=")(https?://[^"]*)(")', re.IGNORECASE)
_DATA_URL = re.compile(r'\b(href|src)="data:(?!image/(?:png|gif|jpe?g|webp);)[^"]*"', re.I)
_URL_IN_STYLE = re.compile(r"url\s*\(|expression\s*\(|@import", re.IGNORECASE)
_STYLE_ATTR = re.compile(r'\sstyle="([^"]*)"', re.IGNORECASE)
_LINK = re.compile(r"(https?://[^\s<>\"']+)")


_HREF_OK = ("http://", "https://", "mailto:", "tel:", "#")
_SRC_OK = ("http://", "https://", "data:image/", "cid:")


def _attribute_filter(tag: str, attr: str, value: str) -> str | None:
    if attr == "style" and _URL_IN_STYLE.search(value):
        return None
    if attr in ("href", "src"):
        # Absolute URLs with an allowed scheme only: a relative or protocol-relative
        # URL would point at this application or bypass the remote image check.
        v = value.strip().lower()
        allowed = _HREF_OK if attr == "href" else _SRC_OK
        if not v.startswith(allowed):
            return None
    return value


def sanitize(raw_html: str) -> str:
    """Allow-listed HTML (no scripts, handlers, forms, styles blocks, remote CSS)."""
    cleaned = nh3.clean(
        raw_html[:MAX_HTML],
        tags=TAGS,
        clean_content_tags={"script", "style", "title", "head", "template", "noscript"},
        attributes=ATTRIBUTES,
        attribute_filter=_attribute_filter,
        url_schemes=URL_SCHEMES,
        link_rel="noopener noreferrer",
        set_tag_attribute_values={"a": {"target": "_blank"}},
        filter_style_properties=STYLE_PROPERTIES,
        strip_comments=True,
    )
    # Only raster data: images (an SVG data URL could carry script in some contexts).
    cleaned = _DATA_URL.sub("", cleaned)
    return _STYLE_ATTR.sub(
        lambda m: "" if _URL_IN_STYLE.search(html_lib.unescape(m.group(1))) else m.group(0),
        cleaned,
    )


def has_remote_images(clean_html: str) -> bool:
    return bool(_REMOTE_IMG.search(clean_html))


def block_remote_images(clean_html: str) -> str:
    return _REMOTE_IMG.sub(lambda m: f'{m.group(1)}{PLACEHOLDER}" data-blocked="1"', clean_html)


def text_to_html(text: str) -> str:
    """Plain text as escaped HTML with clickable http(s) links."""
    escaped = html_lib.escape(text)
    return _LINK.sub(
        lambda m: (
            f'<a href="{m.group(1)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>'
        ),
        escaped,
    )


FRAME_STYLE = (
    "html{color-scheme:light}body{margin:0;padding:16px;font:14px/1.5 system-ui,-apple-system,"
    "'Segoe UI',Roboto,sans-serif;color:#111;background:#fff;overflow-wrap:anywhere}"
    "img{max-width:100%;height:auto}pre.scm-text{white-space:pre-wrap;font:inherit;margin:0}"
    "blockquote{margin:0 0 0 .5em;padding-left:.75em;border-left:3px solid #ddd;color:#555}"
    "table{max-width:100%}"
)


def frame_document(html_body: str | None, text_body: str | None, *, images: bool) -> str:
    """The full document for the reading frame."""
    if html_body:
        body = html_body if images else block_remote_images(html_body)
    else:
        body = f'<pre class="scm-text">{text_to_html(text_body or "")}</pre>'
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="referrer" content="no-referrer">'
        f'<base target="_blank"><style>{FRAME_STYLE}</style></head>'
        f"<body>{body}</body></html>"
    )


def frame_csp(*, images: bool) -> str:
    img = "img-src data: https: http:" if images else "img-src data:"
    return "; ".join(
        [
            "default-src 'none'",
            img,
            "style-src 'unsafe-inline'",
            "font-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'self'",
            "sandbox allow-popups allow-popups-to-escape-sandbox",
        ]
    )
