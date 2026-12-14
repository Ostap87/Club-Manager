"""Crawl every reachable web page with demo data and fail on missing translation keys.

Templates build many keys dynamically (``"athletes.status." ~ value``), so a static scan is
not enough: rendering real pages with every module's demo data catches enum values that have
no translation yet.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import i18n
from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.models import Role
from app.core.modules.registry import registry
from tests.conftest import Seed

HREF_RE = re.compile(r'href="(/[^"#]*)"')
ID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
SKIP_PREFIXES = ("/static/", "/api/", "/logout", "/files/", "/uploads/")
SKIP_SUFFIXES = (".csv", ".zip", ".pdf", ".png", ".jpg", ".webp", ".txt", "/download")
MAX_PER_PATTERN = 2
MAX_PAGES = 400


def _seed_demo(db: Session, seed: Seed) -> None:
    actor = Actor(seed.admin.id, "seed", seed.club.id, Role.ADMIN)
    bind_actor(db, actor)
    ctx = ClubContext(club_id=seed.club.id, actor=actor)
    for spec in registry.all():
        if spec.seed:
            spec.seed(db, ctx, 12)
            db.commit()


BOOLEAN_ATTRS = (
    "checked",
    "required",
    "disabled",
    "selected",
    "readonly",
    "multiple",
    "autofocus",
    "novalidate",
)


class _GluedAttrs(HTMLParser):
    """Finds attributes that ran together: with ``trim_blocks`` the line break between
    two ``{% if %}`` blocks inside a tag vanishes, so ``checked`` + ``@change="..."``
    becomes one meaningless attribute ``checked@change`` and both are lost."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, _value in attrs:
            glued = "@" in name[1:] or any(
                name != b and name.startswith(b) and name[len(b)].isalpha() for b in BOOLEAN_ATTRS
            )
            if glued:
                self.found.append(f"<{tag} {name}>")


def glued_attributes(html: str) -> list[str]:
    parser = _GluedAttrs()
    parser.feed(html)
    return parser.found


def _crawl(client: TestClient) -> tuple[list[str], list[str]]:
    seen: set[str] = set()
    per_pattern: dict[str, int] = {}
    errors: list[str] = []
    queue: deque[str] = deque(["/"])
    while queue and len(seen) < MAX_PAGES:
        path = queue.popleft()
        if path in seen:
            continue
        seen.add(path)
        r = client.get(path, follow_redirects=True)
        if r.status_code >= 500:
            errors.append(f"{r.status_code} {path}")
            continue
        if "text/html" not in r.headers.get("content-type", ""):
            continue
        errors += [f"glued attribute {g} on {path}" for g in glued_attributes(r.text)]
        for href in HREF_RE.findall(r.text):
            href = href.replace("&amp;", "&")
            if href.startswith(SKIP_PREFIXES) or href.split("?")[0].endswith(SKIP_SUFFIXES):
                continue
            pattern = ID_RE.sub("{id}", href)
            if href in seen:
                continue
            if per_pattern.get(pattern, 0) >= MAX_PER_PATTERN and href != pattern:
                continue
            per_pattern[pattern] = per_pattern.get(pattern, 0) + 1
            queue.append(href)
    return sorted(seen), errors


def test_every_page_has_translations(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_demo(db, seed)
    for t in i18n._translators.values():
        t._missing.clear()
    with caplog.at_level(logging.WARNING, logger="app.core.i18n"):
        pages, errors = _crawl(admin_client)
    missing = sorted(
        {r.getMessage() for r in caplog.records if "Missing translation key" in r.getMessage()}
    )
    assert len(pages) > 40, pages
    assert not errors, errors
    assert not missing, missing
