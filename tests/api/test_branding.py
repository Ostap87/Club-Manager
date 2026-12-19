"""The club's logo, the standard mark and the program's mark
(docs/development/design/shell-and-home.md, sections 2.5 and 2.6; task C of stage 2).

Every picture here is drawn by Pillow in the test; none is a photo or a real logo."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import branding
from app.core.config import Settings
from app.core.models import AuditLog, Club, PermissionGrant, Role
from app.core.web.templating import templates
from tests.api.test_files_follow_transaction import _commit_refused, _refused
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, web_login
from tests.unit.test_shell_contract import _oklab, contrast_with_white

UPLOAD = "/admin/branding/logo"
DELETE = "/admin/branding/logo/delete"
LOGO_URL = re.compile(r'<img src="(/branding/logo\?v=[0-9a-f]+)"')

# Tailwind's -700 shades (oklch: lightness, chroma, hue) of the standard mark's families.
SHADES_700 = {
    "blue": (0.488, 0.243, 264.376),
    "indigo": (0.457, 0.24, 277.023),
    "violet": (0.491, 0.27, 292.581),
    "fuchsia": (0.518, 0.253, 323.949),
    "pink": (0.525, 0.223, 3.958),
    "rose": (0.514, 0.222, 16.935),
    "orange": (0.553, 0.195, 38.402),
    "emerald": (0.508, 0.118, 165.612),
    "teal": (0.511, 0.096, 186.391),
    "sky": (0.5, 0.134, 242.749),
}


def picture(fmt: str = "PNG", size: tuple[int, int] = (300, 120), *, exif: bool = False) -> bytes:
    """A drawn picture: a dark bar on transparency (PNG) or on white (JPEG, WebP)."""
    mode = "RGBA" if fmt == "PNG" else "RGB"
    img = Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else (255, 255, 255))
    img.paste(
        (20, 20, 60, 255)[: len(mode)],
        (size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4),
    )
    out = io.BytesIO()
    if exif:
        tags = Image.Exif()
        tags[0x010F] = "SecretCam"  # Make
        tags[0x8825] = {2: (50.0, 27.0, 0.0)}  # GPS
        img.save(out, fmt, exif=tags)
    else:
        img.save(out, fmt)
    return out.getvalue()


def upload(
    client: TestClient, data: bytes | None, plate: str = "light", name: str = "logo.png"
) -> Any:
    files = {"file": (name, data, "image/png")} if data is not None else {"file": ("", b"")}
    return client.post(UPLOAD, data={"plate": plate}, files=files, follow_redirects=False)


def stored(db: Session, club: Club) -> dict[str, Any] | None:
    db.expire_all()
    fresh = db.get(Club, club.id)
    assert fresh is not None
    return branding.stored_logo(fresh)


def file_of(settings: Settings, key: str) -> Path:
    return settings.uploads_dir / key


# ---- The standard mark -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "letters"),
    [
        ("Гарда", "Г"),
        ("СК „Гарда“", "Г"),
        ("Gracie Barra Київ", "GB"),
        ("Спортивний клуб", "СК"),
        ("спортклуб «Ком'юніті» бокс", "КБ"),
        ("Sport Club Titan", "T"),
        ("  ГО  «Тигр»  ", "Т"),
        ("123 Fight", "1F"),
        ("«»", "«"),
    ],
)
def test_letters_of_the_standard_mark(name: str, letters: str) -> None:
    assert branding.letters(name) == letters


def test_colour_is_fixed_by_the_name() -> None:
    assert branding.color("Гарда") == branding.color("  гарда ")
    assert {branding.color(f"Club {n}") for n in range(200)} == set(branding.COLORS)
    # The documented formula, so that a club keeps its colour after an upgrade.
    import hashlib

    digest = hashlib.sha256("гарда".encode()).digest()
    assert branding.color("Гарда") == branding.COLORS[int.from_bytes(digest[:4], "big") % 10]


def test_white_letters_are_readable_on_every_colour() -> None:
    css = (Path(__file__).resolve().parents[2] / "static" / "src" / "brand.css").read_text(
        encoding="utf-8"
    )
    for family in branding.COLORS:
        # The class the macro uses has exactly that -700 background.
        assert f".club-mark-{family} {{ @apply bg-{family}-700; }}" in css, family
        assert contrast_with_white(_oklab(SHADES_700[family])) >= 4.5, family


def test_brand_without_a_logo_is_the_standard_mark(
    db: Session, seed: Seed, admin_client: TestClient
) -> None:
    expected = branding.Brand(name="Test Club", letters="T", color=branding.color("Test Club"))
    assert branding.brand_for(db, seed.club) == expected
    assert admin_client.get("/").context["brand"] == expected
    html = admin_client.get("/").text
    mark = re.search(
        r'<span class="club-mark club-mark-(\w+) [^"]*" data-club-mark="generated"'
        r' aria-hidden="true">T</span>',
        html,
    )
    assert mark and mark.group(1) == expected.color


def test_marks_render_at_their_sizes() -> None:
    env = templates().env
    source = (
        '{% from "core/partials/_brand.html" import club_mark, app_mark with context %}'
        '{{ club_mark("sm") }}|{{ club_mark("md") }}|{{ club_mark("lg") }}|'
        '{{ app_mark("xs") }}|{{ app_mark("md") }}|{{ app_mark("lg") }}'
    )
    generated = branding.Brand(name="Гарда", letters="Г", color="teal")
    drawn = env.from_string(source).render(brand=generated).split("|")
    for mark, size in zip(drawn[:3], ("size-8", "size-10", "size-14"), strict=True):
        assert 'data-club-mark="generated"' in mark and "club-mark-teal" in mark and size in mark
        assert ">Г</span>" in mark and 'aria-hidden="true"' in mark
    for mark, size in zip(drawn[3:], ("size-4", "size-10", "size-14"), strict=True):
        assert "data-app-mark" in mark and size in mark and "bg-brand" in mark
        # The octagon and the check, not the old shield.
        assert "M12.17 6.76" in mark and "M11.2 16.4" in mark and "M12 3 4 6v6" not in mark
    logo = branding.Brand(name="Гарда", logo_url="/branding/logo?v=abc", plate="dark")
    mark = env.from_string(source).render(brand=logo).split("|")[1]
    assert 'data-club-mark="logo"' in mark and "club-plate-dark" in mark
    assert '<img src="/branding/logo?v=abc" alt=""' in mark
    # No club to show: the program's mark in its place.
    assert "data-app-mark" in env.from_string(source).render(brand=None).split("|")[0]


# ---- Upload, replacement, removal --------------------------------------------------------


def test_admin_uploads_a_logo_that_is_kept_whole(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    r = upload(admin_client, picture("PNG", (300, 120)), plate="dark")
    assert r.status_code == 303 and r.headers["location"] == "/admin/options#logo"
    found = stored(db, seed.club)
    assert found is not None and found["plate"] == "dark"
    assert found["key"].startswith(f"{seed.club.id}/branding/") and found["key"].endswith(".png")
    path = file_of(settings, found["key"])
    assert path.is_file()
    # Not cropped: a square as wide as the picture, the picture centred, the rest
    # transparent.
    img = Image.open(path)
    assert img.format == "PNG" and img.mode == "RGBA" and img.size == (300, 300)
    assert img.getpixel((150, 150))[3] == 255  # the bar
    assert img.getpixel((150, 10))[3] == 0  # above the picture: transparent
    assert img.getpixel((80, 150))[3] == 255  # the bar's left end is still there
    html = admin_client.get("/").text
    assert 'data-club-mark="logo"' in html and "club-plate-dark" in html
    url = LOGO_URL.search(html)
    assert url and url.group(1) == f"/branding/logo?v={found['v']}"
    served = admin_client.get(url.group(1))
    assert served.status_code == 200 and served.headers["content-type"] == "image/png"
    assert served.content == path.read_bytes()
    assert "max-age=31536000" in served.headers["cache-control"]
    assert "private" in served.headers["cache-control"]
    assert served.headers["x-content-type-options"] == "nosniff"
    card = admin_client.get("/admin/options").text
    assert 'data-logo-state="own"' in card and "data-logo-delete" in card


def test_large_jpeg_is_scaled_down_and_its_metadata_is_gone(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    data = picture("JPEG", (1600, 900), exif=True)
    assert b"SecretCam" in data
    assert upload(admin_client, data, name="logo.jpg").status_code == 303
    found = stored(db, seed.club)
    assert found is not None
    raw = file_of(settings, found["key"]).read_bytes()
    img = Image.open(io.BytesIO(raw))
    assert img.size == (512, 512)
    assert b"SecretCam" not in raw and len(img.getexif()) == 0
    assert not {"exif", "icc_profile", "XML:com.adobe.xmp"} & set(img.info)


def test_webp_is_accepted(admin_client: TestClient, db: Session, seed: Seed) -> None:
    assert upload(admin_client, picture("WEBP", (200, 200)), name="l.webp").status_code == 303
    assert stored(db, seed.club) is not None


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"", "Файл порожній"),
        (b"just some text, not a picture at all" * 20, "Файл не є зображенням"),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="300"></svg>',
            "Файл не є зображенням",
        ),
        ("small", "Зображення замале"),
    ],
)
def test_refused_files_keep_the_previous_logo(
    admin_client: TestClient, db: Session, seed: Seed, data: bytes | str, error: str
) -> None:
    assert upload(admin_client, picture()).status_code == 303
    before = stored(db, seed.club)
    sent = picture("PNG", (100, 100)) if data == "small" else data
    assert not isinstance(sent, str)
    r = upload(admin_client, sent, plate="dark")
    assert r.status_code == 422
    assert error in r.text
    assert 'id="f-logo-error"' in r.text and 'aria-invalid="true"' in r.text
    assert stored(db, seed.club) == before


def test_no_file_without_a_logo_is_refused(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    r = upload(admin_client, None)
    assert r.status_code == 422 and "Оберіть файл із логотипом." in r.text
    assert stored(db, seed.club) is None
    # The page of options is whole around the error.
    assert "data-option-group" in r.text


def test_file_over_the_size_limit_is_refused(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    app.state.settings.max_upload_mb = 1
    # A noisy PNG over a megabyte (noise does not compress).
    import os

    img = Image.frombytes("RGB", (700, 700), os.urandom(700 * 700 * 3))
    out = io.BytesIO()
    img.save(out, "PNG", compress_level=0)
    assert len(out.getvalue()) > 1024 * 1024
    r = upload(admin_client, out.getvalue())
    assert r.status_code == 422 and "Файл завеликий" in r.text
    assert stored(db, seed.club) is None


def test_plate_alone_can_be_changed(admin_client: TestClient, db: Session, seed: Seed) -> None:
    assert upload(admin_client, picture(), plate="light").status_code == 303
    first = stored(db, seed.club)
    assert first is not None
    assert upload(admin_client, None, plate="dark").status_code == 303
    second = stored(db, seed.club)
    assert second == {**first, "plate": "dark"}
    # Anything else than "dark" is the light plate.
    assert upload(admin_client, None, plate="purple").status_code == 303
    assert (stored(db, seed.club) or {})["plate"] == "light"


def test_replacing_deletes_the_old_file(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    assert upload(admin_client, picture("PNG", (300, 120))).status_code == 303
    first = stored(db, seed.club)
    assert first is not None
    assert upload(admin_client, picture("PNG", (200, 200))).status_code == 303
    second = stored(db, seed.club)
    assert second is not None and second["key"] != first["key"] and second["v"] != first["v"]
    assert not file_of(settings, first["key"]).exists()
    assert file_of(settings, second["key"]).is_file()


def test_removal_brings_the_standard_mark_back(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    assert upload(admin_client, picture()).status_code == 303
    found = stored(db, seed.club)
    assert found is not None
    card = admin_client.get("/admin/options").text
    # The removal asks first (static/js/app.js shows the dialog for data-confirm).
    assert re.search(
        r'action="/admin/branding/logo/delete" id="logo-delete" data-confirm="[^"]+"', card
    )
    r = admin_client.post(DELETE, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/options#logo"
    assert stored(db, seed.club) is None
    assert not file_of(settings, found["key"]).exists()
    html = admin_client.get("/").text
    assert 'data-club-mark="generated"' in html and "/branding/logo" not in html
    assert admin_client.get("/branding/logo").status_code == 404
    card = admin_client.get("/admin/options").text
    assert 'data-logo-state="generated"' in card and "data-logo-delete" not in card
    # Removing again is harmless.
    assert admin_client.post(DELETE, follow_redirects=False).status_code == 303


def _logo_files(settings: Settings, seed: Seed) -> set[str]:
    folder = settings.uploads_dir / seed.club.id / branding.AREA
    return {p.name for p in folder.iterdir() if p.is_file()} if folder.is_dir() else set()


def test_a_replace_whose_commit_fails_keeps_the_old_logo_and_no_new_file(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    assert upload(admin_client, picture("PNG", (300, 120))).status_code == 303
    first = stored(db, seed.club)
    assert first is not None
    before = _logo_files(settings, seed)
    with _commit_refused():
        _refused(lambda: upload(admin_client, picture("PNG", (200, 200))))
    assert stored(db, seed.club) == first
    assert _logo_files(settings, seed) == before
    assert file_of(settings, first["key"]).is_file()


def test_a_removal_whose_commit_fails_keeps_the_logo(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    assert upload(admin_client, picture()).status_code == 303
    found = stored(db, seed.club)
    assert found is not None
    with _commit_refused():
        _refused(lambda: admin_client.post(DELETE, follow_redirects=False))
    assert stored(db, seed.club) == found
    assert file_of(settings, found["key"]).is_file()


def test_upload_and_removal_are_audited_without_the_file(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert upload(admin_client, picture(), plate="dark").status_code == 303
    assert admin_client.post(DELETE, follow_redirects=False).status_code == 303
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "club.logo").order_by(AuditLog.created_at)
    ).all()
    assert [r.action for r in rows] == ["update", "delete"]
    assert all(r.actor_id == seed.admin.id and r.club_id == seed.club.id for r in rows)
    assert rows[0].changes is not None and rows[0].changes["plate"] == [None, "dark"]
    assert rows[1].changes is not None and rows[1].changes["logo"][1] is None
    assert all("PNG" not in str(r.changes) and "key" not in str(r.changes) for r in rows)


# ---- Who may ---------------------------------------------------------------------------------


def test_coach_may_neither_upload_nor_remove(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    assert upload(coach_client, picture()).status_code == 403
    assert stored(db, seed.club) is None
    assert upload(admin_client, picture()).status_code == 303
    before = stored(db, seed.club)
    assert coach_client.post(DELETE, follow_redirects=False).status_code == 403
    assert stored(db, seed.club) == before
    # No card and no way to it; the coach still sees the club's logo in the shell.
    assert coach_client.get("/admin/options", follow_redirects=False).status_code == 403
    page = coach_client.get("/").text
    assert "data-logo-card" not in page and 'data-club-mark="logo"' in page
    assert coach_client.get("/branding/logo").status_code == 200


def test_cabinet_account_sees_the_logo_and_may_not_change_it(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert upload(admin_client, picture()).status_code == 303
    aid = _athlete(admin_client, "Логотипний", _born(20))
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "logo_self")
    page = cabinet.get("/my").text
    assert 'data-club-mark="logo"' in page
    assert cabinet.get("/branding/logo").status_code == 200
    token = cabinet.get("/api/v1/auth/me").json()["csrf_token"]
    cabinet.headers["X-CSRF-Token"] = token
    before = stored(db, seed.club)
    assert upload(cabinet, picture("PNG", (200, 200))).status_code == 403
    assert cabinet.post(DELETE, follow_redirects=False).status_code == 403
    assert stored(db, seed.club) == before


def test_nobody_signed_in_may_not_upload(client: TestClient, db: Session, seed: Seed) -> None:
    r = upload(client, picture())
    assert r.status_code in (303, 401, 403)
    assert stored(db, seed.club) is None


# ---- Two clubs in one installation ---------------------------------------------------------


@pytest.fixture
def second(app: FastAPI, db: Session, seed: Seed) -> tuple[Club, TestClient]:
    club = Club(name="Друга Академія", slug="second")
    db.add(club)
    db.flush()
    admin2 = add_user(db, club, "admin2", ADMIN_PASSWORD, Role.ADMIN)
    # The logo is among the club's settings: not an administrator's default right (Q8).
    db.add(
        PermissionGrant(club_id=club.id, user_id=admin2.id, resource="admin.options", level="write")
    )
    db.commit()
    c = TestClient(app)
    web_login(c, "admin2", ADMIN_PASSWORD)
    return club, c


def test_logo_of_one_club_is_never_served_for_another(
    admin_client: TestClient, second: tuple[Club, TestClient], db: Session, seed: Seed
) -> None:
    club_b, admin_b = second
    assert upload(admin_client, picture("PNG", (300, 120))).status_code == 303
    logo_a = admin_client.get("/branding/logo").content
    # Club B has none: nothing, also with club A's own version in the address.
    v_a = (stored(db, seed.club) or {})["v"]
    assert admin_b.get(f"/branding/logo?v={v_a}").status_code == 404
    page_b = admin_b.get("/").text
    assert 'data-club-mark="generated"' in page_b and "/branding/logo" not in page_b
    assert ">ДА</span>" in page_b
    # B uploads its own: each club gets only its own picture.
    assert upload(admin_b, picture("PNG", (200, 200)), plate="dark").status_code == 303
    assert admin_b.get("/branding/logo").content != logo_a
    assert admin_client.get("/branding/logo").content == logo_a
    found_a, found_b = stored(db, seed.club), stored(db, club_b)
    assert found_a is not None and found_b is not None
    assert found_b["key"].startswith(f"{club_b.id}/") and found_a["key"].startswith(
        f"{seed.club.id}/"
    )
    # B's removal does not touch A's logo.
    assert admin_b.post(DELETE, follow_redirects=False).status_code == 303
    assert stored(db, seed.club) == found_a and stored(db, club_b) is None


def test_sign_in_page_of_several_clubs_shows_only_the_program(
    client: TestClient, second: tuple[Club, TestClient], admin_client: TestClient
) -> None:
    assert upload(admin_client, picture()).status_code == 303
    r = client.get("/login")
    assert r.context["brand"] is None
    assert 'data-login-brand="app"' in r.text and "data-club-mark" not in r.text
    assert "Test Club" not in r.text and "Друга Академія" not in r.text
    assert "data-app-mark" in r.text
    # Without a session the picture is nobody's.
    assert client.get("/branding/logo").status_code == 404


# ---- One club: the sign-in page ---------------------------------------------------------------


def test_the_club_name_line_is_shown_by_the_sign_in_pages_only(
    app: FastAPI, client: TestClient, admin_client: TestClient
) -> None:
    gone = client.get("/invite/" + "x" * 43)
    assert gone.status_code == 404 and "data-invite-gone" in gone.text
    assert re.search(r"data-auth-club>Test Club</p>", gone.text)
    # The public trial form names the club itself: the frame adds no second line.
    r = admin_client.post("/api/v1/trials/links", json={"member_club_id": None})
    assert r.status_code == 201, r.text
    token = str(r.json()["url"]).rsplit("/", 1)[-1]
    with TestClient(app) as guest:
        trial = guest.get(f"/trial/{token}")
    assert trial.status_code == 200 and "data-trial-public-club" in trial.text
    assert "data-auth-club" not in trial.text
    body = trial.text.split("<body", 1)[1]
    assert body.count("Test Club") == 1


def test_sign_in_page_of_one_club_shows_its_mark(
    client: TestClient, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    r = client.get("/login")
    assert r.context["brand"] == branding.describe(seed.club)
    assert 'data-login-brand="club"' in r.text and 'data-club-mark="generated"' in r.text
    assert "Test Club</h1>" in r.text
    # The program's name stays, small, under the form.
    assert re.search(r"data-login-app><span[^>]*data-app-mark", r.text)
    assert client.get("/branding/logo").status_code == 404  # no logo yet
    assert upload(admin_client, picture()).status_code == 303
    html = client.get("/login").text
    url = LOGO_URL.search(html)
    assert url and 'data-club-mark="logo"' in html
    served = client.get(url.group(1))
    assert served.status_code == 200 and served.headers["content-type"] == "image/png"


def test_other_pages_without_a_session_show_the_program(client: TestClient) -> None:
    # Before the first club: the first-run setup carries the program's mark.
    html = client.get("/setup").text
    assert "data-app-mark" in html and "M12 3 4 6v6" not in html
    offline = client.get("/offline").text
    assert "M12.17 6.76" in offline and "M12 3 4 6v6" not in offline


def test_club_page_form_points_to_the_logo_card(admin_client: TestClient) -> None:
    html = admin_client.get("/club/edit").text
    assert re.search(
        r'<p class="field-hint[^"]*" data-logo-link><a [^>]*href="/admin/options#logo">', html
    )


def test_the_top_bar_shows_the_club_logo(admin_client: TestClient) -> None:
    """The top bar (under 1024 px) and the head of the sidebar both carry the club's mark:
    the uploaded logo once there is one (core/layout.html)."""
    bar = re.compile(r'<a href="/" class="topbar-brand[^"]*"[^>]*>\s*(<span[^>]*>)', re.S)
    before = bar.search(admin_client.get("/").text)
    assert before and 'data-club-mark="generated"' in before.group(1)
    assert upload(admin_client, picture("PNG", (200, 200))).status_code == 303
    after = bar.search(admin_client.get("/").text)
    assert after and 'data-club-mark="logo"' in after.group(1)
