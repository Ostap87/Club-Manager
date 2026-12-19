"""Storage space monitoring: overview for the admin page, the admin banner, the dashboard
widget and the daily "storage low" notification.

Disk numbers come from :mod:`app.core.storage.space` (cached ~5 min, no directory walk);
the size breakdown walks ``data/`` and is computed only for the admin page and the API.
Cloud quotas come from the ``storage.quota`` extension point (cached numbers, no network).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.core.config import Settings
from app.core.models import Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.storage.space import (
    QUOTA_EXTENSION_POINT,
    Breakdown,
    QuotaInfo,
    SpaceStatus,
    breakdown,
    space_status,
)

log = logging.getLogger("scm.storage_monitor")

MODULE = "storage_monitor"
NOTIFICATION_KIND = "storage_low"
CACHE_SECONDS = 300


def quotas(session: Session, club_id: str) -> list[QuotaInfo]:
    """Cloud quotas of the modules enabled for the club (cached numbers only)."""
    access = ModuleAccess(session, club_id)
    out: list[QuotaInfo] = []
    for module, fn in registry.extensions(QUOTA_EXTENSION_POINT):
        if not access.is_enabled(module):
            continue
        try:
            info = fn(session, club_id)
        except Exception as e:  # a broken provider must not break the page
            log.error("Quota source %s failed: %s", module, type(e).__name__)
            continue
        if info is not None:
            out.append(info)
    return out


@dataclass(frozen=True)
class Overview:
    status: SpaceStatus
    breakdown: Breakdown
    quotas: list[QuotaInfo]
    warn_percent: float
    min_free_mb: int

    @property
    def largest_areas(self) -> list[tuple[str, int, int]]:
        rows = [(k, v.bytes, v.files) for k, v in self.breakdown.areas.items()]
        return sorted(rows, key=lambda r: r[1], reverse=True)


def overview(session: Session, settings: Settings, club_id: str) -> Overview:
    return Overview(
        status=space_status(settings, fresh=True),
        breakdown=breakdown(settings, club_id),
        quotas=quotas(session, club_id),
        warn_percent=settings.storage_warn_percent,
        min_free_mb=settings.storage_min_free_mb,
    )


# ---- banner (cached; no disk walk and at most one cheap query per club per 5 minutes) ----


@dataclass(frozen=True)
class BannerState:
    status: SpaceStatus
    enabled: bool
    low_quotas: tuple[QuotaInfo, ...]
    at: float

    @property
    def show(self) -> bool:
        return self.enabled and (self.status.low or bool(self.low_quotas))


_banner_cache: dict[tuple[str, str], BannerState] = {}
_banner_lock = threading.Lock()


def banner_state(session_factory: object, settings: Settings, club_id: str) -> BannerState:
    """State of the admin banner for a club, cached for :data:`CACHE_SECONDS`.

    ``session_factory`` is a zero-argument callable returning a new ``Session`` (used only
    when the cache is cold)."""
    key = (str(settings.data_dir), club_id)
    with _banner_lock:
        cached = _banner_cache.get(key)
    if cached and time.time() - cached.at < CACHE_SECONDS:
        return cached
    status = space_status(settings)
    session: Session = session_factory()  # type: ignore[operator]
    try:
        enabled = ModuleAccess(session, club_id).is_enabled(MODULE)
        low = tuple(q for q in quotas(session, club_id) if q.low) if enabled else ()
    finally:
        session.close()
    state = BannerState(status, enabled, low, time.time())
    with _banner_lock:
        _banner_cache[key] = state
    return state


def clear_banner_cache() -> None:
    with _banner_lock:
        _banner_cache.clear()


# ---- daily check: "storage low" notification for admins -------------------------------------


def _admins(session: Session, club_id: str) -> list[str]:
    """The super-administrators in the club: the details page is theirs alone."""
    rows = session.scalars(
        select(UserClub.user_id)
        .join(User, User.id == UserClub.user_id)
        .where(
            UserClub.club_id == club_id,
            UserClub.role == Role.ADMIN.value,
            User.is_superadmin.is_(True),
            User.is_active.is_(True),
        )
    )
    return list(rows)


def daily_check(session: Session, settings: Settings, today: date | None = None) -> int:
    """Queue one "storage low" notification per super-administrator, channel and day while
    the disk (or a connected cloud) is low. De-duplicated by the notifications delivery
    log. Returns the number of queued deliveries; commits."""
    if "notifications" not in registry:
        return 0
    from app.core.i18n import get_translator
    from app.core.models import Club
    from app.core.storage.space import format_size
    from app.modules.notifications import delivery as nd
    from app.modules.notifications.messages import Rendered

    status = space_status(settings, fresh=True)
    t = get_translator(settings.default_locale)
    n = 0
    for club in session.scalars(select(Club)):
        access = ModuleAccess(session, club.id)
        if not access.is_enabled(MODULE) or not access.is_enabled("notifications"):
            continue
        low_quotas = [q for q in quotas(session, club.id) if q.low]
        if not status.low and not low_quotas:
            continue
        lines = []
        if status.low:
            lines.append(
                t.gettext(
                    "storage_monitor.notify.disk",
                    free=format_size(status.free, t.gettext),
                    percent=status.free_percent,
                )
            )
        for q in low_quotas:
            lines.append(
                t.gettext(
                    "storage_monitor.notify.cloud",
                    provider=t.gettext(q.provider_label_key),
                    free=format_size(q.free, t.gettext),
                )
            )
        rendered = Rendered(title=t.gettext("storage_monitor.notify.title"), body="\n".join(lines))
        day = today or club_today(session, club.id)  # one notice a day, by the club's day
        for user_id in _admins(session, club.id):
            pref = nd.pref_of(session, user_id)
            for channel, address in nd.user_channels(pref):
                recipient = nd.Recipient(
                    channel, address or user_id, user_id=user_id, role=Role.ADMIN
                )
                key = nd.dedup_key(NOTIFICATION_KIND, club.id, day, channel, recipient.address)
                if nd.queue(
                    session,
                    club_id=club.id,
                    kind=NOTIFICATION_KIND,
                    recipient=recipient,
                    rendered=rendered,
                    key=key,
                    path="/admin/storage",
                ):
                    n += 1
    session.commit()
    return n
