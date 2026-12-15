"""What a lesson link may be: an https address of YouTube or Google Drive, kept in one
canonical form.

The host is compared exactly against a short list (no suffix matching, so
``youtube.com.evil.example`` is refused), a link with a user name, a password, a port
other than 443 or any blank or backslash inside is refused, and the parameters that only
track where the link came from (``si``, ``usp``, ``utm_*``, ``feature``...) are dropped.
What is kept is enough to open the video: YouTube's video or playlist id (and the start
time), Drive's file, folder or document id with its ``resourcekey``. The stored address
is always built here from a constant and the checked pieces, never copied from the input.

Decisions about the forms people paste:

* A video opened inside a playlist (``watch?v=X&list=PL...``, ``youtu.be/X?list=...``)
  is the lesson of that one video: the list is dropped. It is often a private one
  ("watch later", a mix) that others cannot open, and a lesson names one thing to watch.
  A whole playlist is a lesson by its own address, ``playlist?list=PL...``; the embed
  form of a playlist, ``embed/videoseries?list=PL...``, is read as the same.
* Google's ``resourcekey`` is a part of the address, not tracking: files shared before
  Google's 2021 security update open for other people only with it. It is kept when it
  looks like a key and dropped otherwise.
* The account number of whoever copied the link (``/u/1/``) is not a part of it,
  wherever it stands in the path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

URL_MAX = 2000  # a longer "link" is not something a person pasted from a browser
YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"})
GOOGLE_HOSTS = frozenset({"drive.google.com", "docs.google.com"})
HOSTS = YOUTUBE_HOSTS | GOOGLE_HOSTS

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_LIST_ID = re.compile(r"[A-Za-z0-9_-]{10,64}")
_FILE_ID = re.compile(r"[A-Za-z0-9_-]{10,128}")
_RESOURCE_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
_START = re.compile(r"(?:(\d{1,2})h)?(?:(\d{1,3})m)?(?:(\d{1,5})s?)?")
_DOC_KINDS = ("document", "presentation", "spreadsheets")


class LinkRefused(ValueError):
    """The link cannot be a lesson; ``key`` is the message for the person."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass(frozen=True)
class LessonLink:
    url: str  # canonical, what is stored and opened
    provider: str  # youtube | drive
    ref: str  # "video:<id>", "playlist:<id>", "file:<id>", "folder:<id>", "document:<id>"...


def _start_seconds(raw: str) -> int | None:
    """YouTube's "t" (90, 90s, 1m30s, 1h2m3s) as seconds; None for anything else."""
    found = _START.fullmatch(raw.strip()) if raw else None
    if found is None or not any(found.groups()):
        return None
    h, m, s = (int(g) if g else 0 for g in found.groups())
    total = h * 3600 + m * 60 + s
    return total if 0 < total < 24 * 3600 else None


def _youtube(host: str, path: str, query: dict[str, list[str]]) -> LessonLink:
    parts = [p for p in path.split("/") if p]
    video: str | None = None
    if host == "youtu.be":
        video = parts[0] if len(parts) == 1 else None
    elif parts == ["watch"]:
        video = (query.get("v") or [""])[0]
    elif parts in (["playlist"], ["embed", "videoseries"]):
        playlist = (query.get("list") or [""])[0]
        if _LIST_ID.fullmatch(playlist):
            return LessonLink(
                f"https://www.youtube.com/playlist?list={playlist}",
                "youtube",
                f"playlist:{playlist}",
            )
        raise LinkRefused("lessons.error.url_form")
    elif len(parts) == 2 and parts[0] in ("shorts", "live", "embed", "v"):
        video = parts[1]
    if not video or not _VIDEO_ID.fullmatch(video):
        raise LinkRefused("lessons.error.url_form")
    url = f"https://www.youtube.com/watch?v={video}"
    start = _start_seconds((query.get("t") or query.get("start") or [""])[0])
    if start:
        url += f"&t={start}s"
    return LessonLink(url, "youtube", f"video:{video}")


def _without_account(parts: list[str]) -> list[str]:
    """The path without "u/<number>", the account of whoever copied the link:
    drive.google.com/u/0/file/..., drive.google.com/drive/u/1/folders/...,
    docs.google.com/document/u/1/d/... No id is one letter, so nothing else is lost."""
    out: list[str] = []
    skip = False
    for i, part in enumerate(parts):
        if skip:
            skip = False
        elif part == "u" and i + 1 < len(parts) and parts[i + 1].isdigit():
            skip = True
        else:
            out.append(part)
    return out


def _with_key(url: str, query: dict[str, list[str]]) -> str:
    """The address with Google's resource key when the link has one."""
    key = (query.get("resourcekey") or [""])[0]
    return f"{url}?resourcekey={key}" if _RESOURCE_KEY.fullmatch(key) else url


def _google(host: str, path: str, query: dict[str, list[str]]) -> LessonLink:
    parts = _without_account([p for p in path.split("/") if p])
    if len(parts) >= 3 and parts[0] == "file" and parts[1] == "d":
        return _drive_file(parts[2], query)
    if parts in (["open"], ["uc"]) and host == "drive.google.com":
        return _drive_file((query.get("id") or [""])[0], query)
    if host == "drive.google.com" and len(parts) >= 3 and parts[:2] == ["drive", "folders"]:
        folder = parts[2]
        if _FILE_ID.fullmatch(folder):
            url = f"https://drive.google.com/drive/folders/{folder}"
            return LessonLink(_with_key(url, query), "drive", f"folder:{folder}")
    if host == "docs.google.com" and len(parts) >= 3 and parts[0] in _DOC_KINDS and parts[1] == "d":
        doc = parts[2]
        if _FILE_ID.fullmatch(doc):
            url = f"https://docs.google.com/{parts[0]}/d/{doc}"
            return LessonLink(_with_key(url, query), "drive", f"{parts[0]}:{doc}")
    raise LinkRefused("lessons.error.url_form")


def _drive_file(file_id: str, query: dict[str, list[str]]) -> LessonLink:
    if not _FILE_ID.fullmatch(file_id):
        raise LinkRefused("lessons.error.url_form")
    url = f"https://drive.google.com/file/d/{file_id}/view"
    return LessonLink(_with_key(url, query), "drive", f"file:{file_id}")


def parse_link(raw: object) -> LessonLink:
    """The canonical lesson link, or :class:`LinkRefused` with what is wrong."""
    text = str(raw or "").strip()
    if not text:
        raise LinkRefused("lessons.error.url_empty")
    if len(text) > URL_MAX:
        raise LinkRefused("lessons.error.url_long")
    if any(c.isspace() or c == "\\" or ord(c) < 32 or ord(c) == 127 for c in text):
        raise LinkRefused("lessons.error.url_form")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise LinkRefused("lessons.error.url_form") from exc
    if parts.scheme.lower() != "https":
        raise LinkRefused("lessons.error.url_https")
    host = (parts.hostname or "").lower()
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise LinkRefused("lessons.error.url_host")
    if host not in HOSTS or port not in (None, 443):
        raise LinkRefused("lessons.error.url_host")
    query = parse_qs(parts.query, keep_blank_values=False)
    if host in YOUTUBE_HOSTS:
        return _youtube(host, parts.path, query)
    return _google(host, parts.path, query)
