"""Storage monitor: thresholds (fake disk), admin page and API, banner (the
super-administrator only,
cached), dashboard widget, hard upload guard, "storage low" notification de-duplicated,
cloud quota warning, module toggle."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role
from app.core.storage import space
from app.core.storage.space import MB, DiskUsage, evaluate
from app.modules.notifications.models import Delivery
from app.modules.storage_monitor import service as monitor
from tests.api.conftest_b import athlete, club, disable_module
from tests.conftest import Seed, add_user, make_settings, web_login

GB = 1024 * MB


class FakeDisk:
    def __init__(self, total: int, free: int) -> None:
        self.total, self.free = total, free

    def __call__(self, _path: object) -> DiskUsage:
        return DiskUsage(self.total, self.total - self.free, self.free)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDisk]:
    fake = FakeDisk(100 * GB, 60 * GB)
    monkeypatch.setattr(space, "disk_usage_provider", fake)
    space.clear_cache()
    monitor.clear_banner_cache()
    yield fake
    space.clear_cache()
    monitor.clear_banner_cache()


def _low(disk: FakeDisk, free: int) -> None:
    disk.free = free
    space.clear_cache()
    monitor.clear_banner_cache()


def test_thresholds(tmp_path: object) -> None:
    s = make_settings(tmp_path)  # type: ignore[arg-type]
    assert evaluate(s, DiskUsage(100 * GB, 50 * GB, 50 * GB)).level == "ok"
    assert evaluate(s, DiskUsage(100 * GB, 86 * GB, 14 * GB)).level == "warn"
    assert evaluate(s, DiskUsage(100 * GB, 100 * GB - 500 * MB, 500 * MB)).level == "critical"
    assert evaluate(s, None).level == "unknown"
    st = evaluate(s, DiskUsage(200 * GB, 150 * GB, 50 * GB))
    assert st.free_percent == 25.0 and st.used_percent == 75.0 and not st.low


def test_admin_page_and_api_show_numbers(
    admin_client: TestClient, coach_client: TestClient, disk: FakeDisk
) -> None:
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Місце", home)
    from tests.api.test_cloud import _cert

    _cert(admin_client, a)
    r = admin_client.get("/admin/storage")
    assert r.status_code == 200
    assert 'data-storage-level="ok"' in r.text and "60,0 ГБ" in r.text
    assert 'data-area="medical"' in r.text and 'data-part="database"' in r.text
    body = admin_client.get("/api/v1/storage").json()
    assert body["disk"]["free"] == 60 * GB and body["disk"]["free_percent"] == 60.0
    assert body["database"] > 0 and body["uploads_files"] >= 1
    assert [x["area"] for x in body["areas"]] == ["medical"]
    assert coach_client.get("/admin/storage").status_code == 403
    assert coach_client.get("/api/v1/storage").status_code == 403


def test_banner_for_the_superadmin_only_and_cached(
    app: FastAPI,
    db: Session,
    seed: Seed,
    admin_client: TestClient,
    coach_client: TestClient,
    disk: FakeDisk,
) -> None:
    assert "data-storage-banner" not in admin_client.get("/").text
    _low(disk, 10 * GB)
    page = admin_client.get("/").text
    assert "data-storage-banner" in page and "Закінчується місце на диску" in page
    assert 'data-storage-level="warn"' in page  # dashboard widget
    assert "data-storage-banner" not in coach_client.get("/").text
    # The disk is the whole installation's: an administrator of the club sees nothing.
    add_user(db, seed.club, "clubadmin", "Club-Admin-Pass-2026!", Role.ADMIN)
    with TestClient(app) as deputy:
        web_login(deputy, "clubadmin", "Club-Admin-Pass-2026!")
        home = deputy.get("/").text
        assert "data-storage-banner" not in home and "data-storage-level" not in home
        assert 'href="/admin/storage"' not in home
        assert deputy.get("/admin/storage").status_code == 403
        assert deputy.get("/api/v1/storage").status_code == 403
    # cached: a recovered disk is not re-checked on every request
    disk.free = 80 * GB
    assert "data-storage-banner" in admin_client.get("/athletes").text
    space.clear_cache()
    monitor.clear_banner_cache()
    assert "data-storage-banner" not in admin_client.get("/athletes").text


def test_upload_refused_below_hard_minimum(admin_client: TestClient, disk: FakeDisk) -> None:
    a = athlete(admin_client, "Повний", club(admin_client, "Дім"))
    _low(disk, 900 * MB)  # below the default SCM_STORAGE_MIN_FREE_MB=1024
    from tests.api.test_cloud import _png

    data = {"athlete_id": a, "issued_on": "2026-01-10", "valid_until": "2027-01-10"}
    r = admin_client.post(
        "/api/v1/medical/certificates", data=data, files={"file": ("s.png", _png(), "image/png")}
    )
    assert r.status_code == 422
    assert r.json()["errors"]["file"] == "storage.error.disk_full"
    page = admin_client.get("/").text
    assert "Місце на диску майже закінчилося" in page
    # a web form that does not render field errors still explains the refusal
    r = admin_client.post(
        "/me", data={"display_name": "Boss"}, files={"photo": ("p.png", _png(), "image/png")}
    )
    assert r.status_code in (422, 507) and "На диску закінчується місце" in r.text
    # without a file the app keeps working
    r = admin_client.post("/api/v1/medical/certificates", data=data)
    assert r.status_code == 201


def test_storage_low_notification_deduplicated(
    admin_client: TestClient, db: Session, seed: Seed, disk: FakeDisk
) -> None:
    from app.core.storage import storage_settings

    # An administrator of the club who is not the super-administrator gets no notice.
    add_user(db, seed.club, "clubadmin", "Club-Admin-Pass-2026!", Role.ADMIN)
    assert monitor.daily_check(db, storage_settings()) == 0
    _low(disk, 5 * GB)
    today = date(2026, 12, 12)
    n = monitor.daily_check(db, storage_settings(), today)
    assert n == 1  # the admin, in-app channel; the coach gets nothing
    assert monitor.daily_check(db, storage_settings(), today) == 0
    rows = db.scalars(select(Delivery).where(Delivery.kind == "storage_low")).all()
    assert [r.recipient_user_id for r in rows] == [seed.admin.id]
    assert "5,0 ГБ" in rows[0].body and rows[0].link == "/admin/storage"
    assert monitor.daily_check(db, storage_settings(), date(2026, 12, 13)) == 1


def test_cloud_quota_low_warns(
    admin_client: TestClient, db: Session, seed: Seed, disk: FakeDisk
) -> None:
    from app.modules.cloud.models import CloudAccount

    db.add(
        CloudAccount(
            club_id=seed.club.id,
            provider="google_drive",
            status="connected",
            folder_ids={},
            quota_used=15 * GB - 200 * MB,
            quota_total=15 * GB,
            account_email="club@example.org",
        )
    )
    db.commit()
    page = admin_client.get("/admin/storage").text
    assert "менше 5%" in page and "club@example.org" in page
    assert "Google Диск: вільно лише" in admin_client.get("/").text


def test_module_disabled(admin_client: TestClient, disk: FakeDisk) -> None:
    _low(disk, 5 * GB)
    disable_module(admin_client, "storage_monitor")
    monitor.clear_banner_cache()
    assert admin_client.get("/admin/storage").status_code == 404
    assert admin_client.get("/api/v1/storage").status_code == 404
    assert "data-storage-banner" not in admin_client.get("/").text


def test_low_storage_is_not_a_quiet_day(admin_client: TestClient, disk: FakeDisk) -> None:
    athlete(admin_client, "Перший", club(admin_client, "Південь"))
    r = admin_client.put("/api/v1/dashboard/widgets", json={"enabled": []})
    assert r.status_code == 200, r.text
    page = admin_client.get("/").text
    assert 'data-storage-level="ok"' in page and 'data-home-empty="quiet"' in page
    _low(disk, 10 * GB)
    page = admin_client.get("/").text
    assert 'data-storage-level="warn"' in page and 'data-home-empty="quiet"' not in page
