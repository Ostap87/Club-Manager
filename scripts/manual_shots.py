"""Take the pictures of the user manual, and optionally save the manual as a PDF.

Starts a temporary copy of the application with demo data (nothing of a real club is
touched), signs in and takes every picture of ``SHOTS`` into ``static/manual/uk/``.

Usage:
    python scripts/manual_shots.py                  # every picture
    python scripts/manual_shots.py login home-admin # only these
    python scripts/manual_shots.py --pdf manual.pdf # every picture, then the PDF
    python scripts/manual_shots.py --only-pdf manual.pdf

Needs the development dependencies (Playwright with Chromium) and the built style sheet
(``python scripts/tailwind.py build``). See docs/manual.md.
"""

from __future__ import annotations

import argparse
import io
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "manual" / "uk"
PASSWORD = "Manual-Shots-2026!"  # noqa: S105 - of a throw-away demo installation
ADMIN = ("olena", "Олена Коваль")
COACH = ("taras", "Тарас Мельник")
CABINET = ("mama", "Ірина Шевченко")
CLUB = "Garda"
DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 390, "height": 844}

# Addresses may name a record of the demo data: {athlete} is replaced by an id.
RECORDS = {
    "athlete": "select id from athlete where deleted_at is null order by sort_name limit 1",
    # A teenager with a photo and a confirmed parent contact: the «до 18» mark and the
    # confirmation show on the profile picture of the manual.
    "minor": "select id from athlete where deleted_at is null and photo_key is not null"
    " and birth_date > date('now', '-18 years') and birth_date <= date('now', '-12 years')"
    " order by not exists (select 1 from athlete_parent p where p.athlete_id = athlete.id"
    " and p.verified_at is not null and p.deleted_at is null), sort_name limit 1",
    # Somebody under 15: the cabinet of such an athlete belongs to a parent.
    "child": "select id from athlete where deleted_at is null"
    " and birth_date > date('now', '-13 years') order by sort_name limit 1",
    "tournament": "select id from tournament where deleted_at is null"
    " order by starts_on desc limit 1",
    "next_tournament": "select id from tournament where deleted_at is null"
    " and starts_on >= date('now') order by starts_on limit 1",
    "past_tournament": "select id from tournament where deleted_at is null"
    " and starts_on < date('now') order by starts_on desc limit 1",
    "group": "select id from training_group where deleted_at is null order by name limit 1",
    "team": "select id from team where deleted_at is null limit 1",
    "item": "select id from shop_item where deleted_at is null order by name limit 1",
    "membership": "select id from membership where deleted_at is null limit 1",
    "change": "select id from change_request order by rowid desc limit 1",
}


@dataclass(frozen=True)
class Shot:
    """One picture: ``name``.webp of the page ``path`` as ``role`` sees it.

    ``steps`` are done before the picture: ("click", selector), ("tap", selector),
    ("fill", selector, text), ("wait", selector), ("hide", selector), ("scroll", selector),
    ("js", script).
    ``clip`` cuts out one element (a CSS selector); ``full`` takes the whole page, not
    only the window. ``before`` names a preparation in ``PREPARATIONS`` that is done once,
    right before the picture, for what the demo data lacks.
    """

    name: str
    path: str
    role: str = "admin"  # admin | coach | cabinet | guest
    phone: bool = False
    steps: tuple[tuple[str, ...], ...] = ()
    clip: str = ""
    full: bool = False
    height: int = 0  # another window height, for a long page that is not taken whole
    before: str = ""


DATA = "_data"  # in the ids of a run: the data directory of the temporary installation

# Opens the training of the day that has the most athletes (the last number of its line).
BUSIEST_TRAINING = """() => {
  const count = (a) => Number((a.textContent.match(/\\d+/g) || [0]).pop());
  const all = [...document.querySelectorAll('[data-training]')];
  if (all.length) all.sort((a, b) => count(a) - count(b)).pop().click();
}"""

# Opens a profile block that is closed by default (its id is the section key).
OPEN_BLOCK = "() => { const b = document.getElementById('%s'); if (b) b.open = true; }"

SHOTS: tuple[Shot, ...] = (
    # ---- core chapters ----
    Shot("login", "/login", role="guest", height=640),
    Shot("home-admin", "/"),
    Shot("account", "/account/password", height=900),
    Shot("phone-home", "/", phone=True),
    Shot("admin-users", "/admin/users"),
    Shot("admin-permissions", "/admin/permissions"),
    Shot("change-requests-detail", "/changes/{change}"),
    Shot("modules-interface-interface", "/admin/interface"),
    Shot("audit-list", "/admin/audit"),
    Shot("trash-list", "/admin/trash", before="trash"),
    # ---- athletes ----
    Shot("athletes-list", "/athletes?view=grid"),
    Shot("athlete-profile-tabs", "/athletes/{minor}"),
    Shot("athlete-profile-progress", "/athletes/{athlete}?tab=history", clip="#progress"),
    Shot("reference-lists-clubs", "/admin/member-clubs"),
    Shot("grading-profile", "/athletes/{athlete}?tab=sport", clip="#regalia"),
    Shot("grading-list", "/grading?show=all"),
    Shot("medical-list", "/medical?tab=all"),
    Shot("insurance-list", "/insurance"),
    Shot(
        "insurance-profile",
        "/athletes/{athlete}?tab=health",
        steps=(("js", OPEN_BLOCK % "insurance"),),
        clip="#insurance",
    ),
    Shot(
        "restrictions-profile",
        "/athletes/{athlete}?tab=health",
        steps=(("js", OPEN_BLOCK % "restrictions"),),
        clip="#restrictions",
    ),
    # ---- trainings, memberships, the club ----
    Shot("attendance-sheet", "/attendance", steps=(("js", BUSIEST_TRAINING),)),
    Shot("attendance-phone", "/attendance", phone=True, steps=(("js", BUSIEST_TRAINING),)),
    Shot("schedule-group", "/schedule/groups/{group}"),
    Shot("schedule-week", "/schedule"),
    Shot("membership-list", "/membership?tab=debtors"),
    # "/" opens the coach's «Сьогодні»; the dashboard is the first entry of the menu.
    Shot("home-coach", "/?home=1", role="coach"),
    Shot("home-customize", "/dashboard/customize"),
    Shot("coaches-list", "/coaches"),
    Shot("coaches-card", "/coaches", steps=(("click", "main a[href^='/coaches/']"),)),
    Shot("my-profile-form", "/me", height=1000),
    Shot("club-page-view", "/club"),
    Shot("club-page-edit", "/club/edit"),
    Shot("shop-catalogue", "/shop"),
    Shot("shop-import-form", "/shop/import"),
    Shot("lessons-library", "/lessons"),
    Shot("shop-orders", "/shop/orders?status=all"),
    # ---- competitions, reports, exchange ----
    Shot("tournaments-list", "/tournaments"),
    Shot("tournaments-page", "/tournaments/{next_tournament}"),
    Shot("results-form", "/tournaments/{past_tournament}", height=1000),
    Shot("results-list", "/results"),
    Shot("teams-page", "/teams/{team}"),
    Shot("teams-print", "/teams/{team}/print"),
    Shot("reports-builder", "/reports?k=roster"),
    Shot("sharing-form", "/sharing/new"),
    Shot("exchange-export", "/exchange/export"),
    Shot("contacts-list", "/helpers"),
    Shot("contacts-access", "/helpers/access", phone=True),
    # ---- messages, the cabinet, the system ----
    Shot("my-cabinet-cards", "/my", role="cabinet"),
    Shot("my-data-form", "/my/edit?a={child}", role="cabinet", phone=True),
    Shot("my-messages-thread", "/my/messages", role="cabinet"),
    Shot("my-lessons-list", "/my/lessons", role="cabinet"),
    Shot("my-shop-catalogue", "/my/shop", role="cabinet"),
    Shot(
        "my-notifications-page",
        "/my/notifications",
        role="cabinet",
        height=1000,
        before="notices",
    ),
    Shot("cabinet-accounts-access", "/athletes/{child}/account"),
    Shot("messages-thread", "/messages/{child}"),
    Shot("notifications-inbox", "/notifications"),
    Shot("mail-inbox", "/mail"),
    Shot(
        "telegram-conversation",
        "/telegram",
        steps=(("click", "[data-tg-conversations] li a"),),
        clip="main .grid:has([data-tg-conversations])",
    ),
    Shot("storage-disk", "/admin/storage"),
    Shot("cloud-copies-areas", "/admin/cloud", clip="form[action='/admin/cloud/settings']"),
)


# ---- a temporary installation with demo data ------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def child_env(data: Path) -> dict[str, str]:
    """The environment of the temporary installation. Nothing of the developer's own
    setup gets in: every SCM_ variable of the shell is dropped, and the database, which
    a ``.env`` file could point elsewhere, is named outright."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SCM_")}
    env.update(
        {
            "SCM_DATA_DIR": str(data),
            "SCM_DATABASE_URL": f"sqlite:///{(data / 'scm.db').as_posix()}",
            "SCM_SECRET_KEY": "manual-" + "x" * 44,
            "SCM_ENV": "dev",
            "SCM_COOKIE_SECURE": "false",
            "SCM_TOURS_AUTO": "false",
            "SCM_BACKUP_ENABLED": "false",
            "SCM_PUBLIC_URL": "",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return env


def must_be_empty(data: Path) -> None:
    """Refuse to go on when the database already has a club: it is not ours."""
    with sqlite3.connect(data / "scm.db") as db:
        if db.execute("select count(*) from club").fetchone()[0]:
            raise RuntimeError("the temporary database is not empty: refusing to touch it")


@contextmanager
def demo_server(count: int) -> Iterator[tuple[str, Path]]:
    with tempfile.TemporaryDirectory(prefix="scm-manual-", ignore_cleanup_errors=True) as tmp:
        data = Path(tmp)
        env = child_env(data)

        def cli(*args: str, stdin: bytes | None = None) -> None:
            subprocess.run(  # noqa: S603
                [sys.executable, "-m", "app.cli", *args],
                cwd=ROOT,
                env=env,
                input=stdin,
                check=True,
                capture_output=True,
            )

        cli("db", "upgrade")
        must_be_empty(data)
        cli(
            "create-admin",
            "--username",
            ADMIN[0],
            "--display-name",
            ADMIN[1],
            "--club-name",
            CLUB,
            "--password-stdin",
            "--no-email",
            stdin=f"{PASSWORD}\n".encode(),
        )
        cli("seed-demo", "--count", str(count))
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--port",
                str(port),
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(240):
                try:
                    with urllib.request.urlopen(f"{url}/healthz") as r:  # noqa: S310
                        if r.status == 200:
                            break
                except OSError:
                    time.sleep(0.25)
            else:
                raise RuntimeError("the demo server did not start")
            yield url, data
        finally:
            proc.terminate()
            proc.wait(timeout=15)


def record_ids(data: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    with sqlite3.connect(data / "scm.db") as db:
        for key, query in RECORDS.items():
            try:
                row = db.execute(query).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                found[key] = str(row[0])
    return found


# ---- people -----------------------------------------------------------------------------


def sign_in(page: Any, username: str) -> None:
    page.goto("/login")
    page.fill("[name=username]", username)
    page.fill("[name=password]", PASSWORD)
    page.click("form button[type=submit]")
    page.wait_for_load_state("networkidle")
    # The notice about the second step would stand on every picture: put it off.
    page.goto("/")
    later = page.locator("form[action='/account/2fa/later'] button")
    if later.count():
        later.first.click()
        page.wait_for_load_state("networkidle")


def api(page: Any, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.fetch(url, method=method, data=body, headers={"X-CSRF-Token": token})
    if not r.ok:
        raise RuntimeError(f"{method} {url}: {r.status} {r.text()[:300]}")
    return r.json() if r.text() else None


def join(browser: Any, base: str, link: str, username: str, name: str) -> None:
    """Accept an invitation link in a browser of its own: the account exists after it."""
    context = browser.new_context(base_url=base, locale="uk-UA", service_workers="block")
    page = context.new_page()
    page.goto(link)
    page.fill("[name=display_name]", name)
    page.fill("[name=username]", username)
    page.fill("[name=password]", PASSWORD)
    page.fill("[name=password2]", PASSWORD)
    page.click("form button[type=submit]")
    page.wait_for_load_state("networkidle")
    context.close()


def give_group(admin: Any, data: Path) -> None:
    """The coach of the pictures gets the largest group, its club and a training today."""
    with sqlite3.connect(data / "scm.db") as db:
        coach = db.execute("select id from user where username = ?", (COACH[0],)).fetchone()[0]
        group, club = db.execute(
            "select g.id, g.member_club_id from training_group g"
            " where g.deleted_at is null and g.member_club_id is not null"
            " order by (select count(*) from training_group_member m where m.group_id = g.id)"
            " desc, g.name limit 1"
        ).fetchone()
        db.execute(
            "insert into member_club_coach (member_club_id, user_id) values (?, ?)", (club, coach)
        )
        today = date.today()
        trains = db.execute(
            "select 1 from training_slot where group_id = ? and weekday = ? and deleted_at is null",
            (group, today.isoweekday()),
        ).fetchone()
    api(admin, "PATCH", f"/api/v1/groups/{group}", {"coach_user_id": coach})
    if trains:
        return
    slot = {"weekday": today.isoweekday(), "starts_at": "19:00", "ends_at": "20:30"}
    slot |= {"started_on": (today - timedelta(days=7)).isoformat()}
    api(admin, "POST", f"/api/v1/groups/{group}/slots", slot)


def make_people(browser: Any, base: str, ids: dict[str, str]) -> None:
    """A coach with the usual rights, a parent's cabinet, and a change request from it,
    so that the pictures of those pages have something to show."""
    context = browser.new_context(base_url=base, locale="uk-UA", service_workers="block")
    admin = context.new_page()
    sign_in(admin, ADMIN[0])
    invitation = api(
        admin,
        "POST",
        "/api/v1/admin/invitations",
        {"role": "coach", "display_name": COACH[1], "preset": "coach"},
    )
    join(browser, base, invitation["url"], *COACH)
    give_group(admin, Path(ids[DATA]))
    if "child" in ids:
        invitation = api(
            admin,
            "POST",
            f"/api/v1/athletes/{ids['child']}/account/invitations",
            {"relation": "parent", "display_name": CABINET[1]},
        )
        join(browser, base, invitation["url"], *CABINET)
        # The parent corrects a phone number: a change request waits for the staff.
        cabinet = browser.new_context(base_url=base, locale="uk-UA", service_workers="block")
        page = cabinet.new_page()
        sign_in(page, CABINET[0])
        page.goto(f"/my/edit?a={ids['child']}")
        page.fill("[name=phone]", "+380501234567")
        page.locator("main form button").last.click()
        page.wait_for_load_state("networkidle")
        # ... and asks the club a question, which the staff answer.
        page.goto(f"/my/messages?a={ids['child']}")
        page.fill("#m-body", "Добрий день. Чи буде тренування в суботу?")
        page.locator("[data-message-form] button").last.click()
        page.wait_for_load_state("networkidle")
        cabinet.close()
        admin.goto(f"/messages/{ids['child']}")
        admin.fill("#m-body", "Добрий день. Так, у суботу о 10:00, як завжди.")
        admin.locator("[data-message-form] button").last.click()
        admin.wait_for_load_state("networkidle")
    context.close()


def fill_trash(page: Any, ids: dict[str, str]) -> None:
    """A few records entered by mistake and deleted again: the trash has what to show."""
    soon = (date.today() + timedelta(days=30)).isoformat()
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    athlete = ids["athlete"]
    made = [
        (
            "/api/v1/tournaments",
            {"name": "Кубок міста (внесено двічі)", "starts_on": soon, "location": "Львів"},
            "/api/v1/tournaments/{id}",
        ),
        (
            f"/api/v1/athletes/{athlete}/results",
            {"event_name": "Відкритий килим", "event_date": week_ago, "place": 2},
            f"/api/v1/athletes/{athlete}/results/{{id}}",
        ),
        (
            f"/api/v1/athletes/{athlete}/insurance",
            {"provider": "Страхова компанія «Щит»", "valid_until": soon},
            f"/api/v1/athletes/{athlete}/insurance/{{id}}",
        ),
        (
            f"/api/v1/athletes/{athlete}/restrictions",
            {"title": "Розтягнення гомілки", "level": "limited", "since": week_ago},
            f"/api/v1/athletes/{athlete}/restrictions/{{id}}",
        ),
    ]
    for url, body, delete in made:
        record = api(page, "POST", url, body)
        api(page, "DELETE", delete.format(id=record["id"]))


def send_notices(page: Any, ids: dict[str, str]) -> None:
    """The temporary installation runs no scheduler: what waits for the cabinets (the
    club's answer to the parent's question) is delivered now."""
    env = child_env(Path(ids[DATA]))
    command = [sys.executable, "-m", "app.cli", "jobs", "run", "notifications.dispatch"]
    subprocess.run(command, env=env, check=True, capture_output=True, timeout=120)  # noqa: S603


PREPARATIONS = {"trash": fill_trash, "notices": send_notices}


# ---- pictures ---------------------------------------------------------------------------


def save_webp(png: bytes, path: Path) -> None:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "WEBP", quality=82, method=6)


def take(page: Any, shot: Shot, ids: dict[str, str]) -> None:
    try:
        path = shot.path.format(**ids)
    except KeyError as e:
        raise RuntimeError(f"the demo data has no {e.args[0]}") from e
    if shot.before:
        PREPARATIONS[shot.before](page, ids)
    response = page.goto(path)
    if response is None or response.status >= 400:
        raise RuntimeError(f"{path} answered {response.status if response else 'nothing'}")
    page.wait_for_load_state("networkidle")
    for step in shot.steps:
        kind, selector = step[0], step[1]
        if kind == "js":  # a script instead of a selector
            page.evaluate(selector)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(250)
            continue
        target = page.locator(selector).first
        if kind == "click":
            target.click()
        elif kind == "tap":
            target.tap()
        elif kind == "fill":
            target.fill(step[2])
        elif kind == "wait":
            target.wait_for()
        elif kind == "scroll":
            target.scroll_into_view_if_needed()
        elif kind == "hide":
            page.add_style_tag(content=f"{selector} {{ visibility: hidden !important; }}")
        else:
            raise RuntimeError(f"unknown step {kind}")
        page.wait_for_timeout(250)
    page.wait_for_timeout(350)  # fonts, pictures, the entrance animation
    if shot.clip:
        # The bar at the top stays in place while the page scrolls: it would lie over the part.
        still = "bars => bars.forEach(b => b.style.position = 'static')"
        page.eval_on_selector_all(".topbar", still)
        png = page.locator(shot.clip).first.screenshot(timeout=5000)
    else:
        png = page.screenshot(full_page=shot.full)
    save_webp(png, OUT / f"{shot.name}.webp")


def as_jpeg(route: Any) -> None:
    name = route.request.url.split("?")[0].rsplit("/", 1)[-1]
    try:
        image = Image.open(OUT / name).convert("RGB")
    except OSError:
        route.continue_()
        return
    body = io.BytesIO()
    image.save(body, "JPEG", quality=82, optimize=True)
    route.fulfill(status=200, content_type="image/jpeg", body=body.getvalue())


def run(names: list[str], pdf: Path | None, pictures: bool, count: int) -> int:
    from playwright.sync_api import sync_playwright

    wanted = [s for s in SHOTS if not names or s.name in names]
    unknown = set(names) - {s.name for s in SHOTS}
    if unknown:
        print(f"no such picture: {', '.join(sorted(unknown))}")
        return 2
    failed: list[str] = []
    with demo_server(count) as (base, data), sync_playwright() as p:
        # The date fields follow the browser's own language, not the context's locale.
        browser = p.chromium.launch(args=["--lang=uk-UA"])
        ids = record_ids(data)
        ids[DATA] = str(data)  # for the preparations that work on the installation itself
        make_people(browser, base, ids)
        ids = record_ids(data) | {DATA: str(data)}
        users = {"admin": ADMIN[0], "coach": COACH[0], "cabinet": CABINET[0]}
        pages: dict[tuple[str, bool, int], Any] = {}

        def page_for(role: str, phone: bool, height: int) -> Any:
            key = (role, phone, height)
            if key not in pages:
                size = dict(PHONE if phone else DESKTOP)
                if height:
                    size["height"] = height
                context = browser.new_context(
                    base_url=base,
                    locale="uk-UA",
                    viewport=size,  # type: ignore[arg-type]
                    device_scale_factor=2 if phone else 1,
                    is_mobile=phone,
                    has_touch=phone,
                    reduced_motion="reduce",
                    # Else the worker answers for the pictures, past ``as_jpeg``.
                    service_workers="block",
                )
                page = context.new_page()
                if role != "guest":
                    sign_in(page, users[role])
                pages[key] = page
            return pages[key]

        if pictures:
            for shot in wanted:
                try:
                    take(page_for(shot.role, shot.phone, shot.height), shot, ids)
                    print(f"ok    {shot.name}")
                except Exception as e:
                    failed.append(shot.name)
                    print(f"FAIL  {shot.name}: {str(e).splitlines()[0][:200]}")
        if pdf is not None:
            page = page_for("admin", False, 0)
            # Chromium keeps WebP pictures unpacked inside a PDF; as JPEG the file is a
            # third of the size.
            page.route("**/static/manual/**", as_jpeg)
            page.goto("/help/print")
            page.wait_for_load_state("networkidle")
            # Pictures load lazily: bring every one in before the pages are laid out.
            page.evaluate(
                "Promise.all([...document.images].map((i) => { i.loading = 'eager';"
                " return i.complete ? 0 : new Promise((r) => { i.onload = i.onerror = r }) }))"
            )
            page.emulate_media(media="print")
            margin = {"top": "16mm", "bottom": "16mm", "left": "15mm", "right": "15mm"}
            page.pdf(path=str(pdf), format="A4", print_background=True, margin=margin)
            print(f"ok    {pdf}")
        browser.close()
    if failed:
        print(f"{len(failed)} picture(s) failed: {', '.join(failed)}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("names", nargs="*", help="pictures to take (default: all)")
    parser.add_argument("--pdf", type=Path, help="also save the manual as this PDF file")
    parser.add_argument("--only-pdf", type=Path, help="save the PDF, take no pictures")
    parser.add_argument("--count", type=int, default=40, help="athletes in the demo data")
    args = parser.parse_args()
    pdf = args.only_pdf or args.pdf
    return run(args.names, pdf, pictures=args.only_pdf is None, count=args.count)


if __name__ == "__main__":
    sys.exit(main())
