"""How the program answers when many people come at once: a repeatable measurement.

    python scripts/load_test.py                 # about a minute
    python scripts/load_test.py --athletes 300 --families 50 --json out.json

Makes a database of its own in a temporary directory (invented people only; a working
database is never opened), starts the server as the container does (``deploy/entrypoint.sh``:
one uvicorn process, production settings, SQLite in WAL) and asks it over HTTP:

- 10, 20 and 30 visitors scan their codes at once, at one entrance and at two;
- a coach marks attendance while the door scans;
- 50 and 100 families open the cabinet at once, each for the first time;
- things that may happen once are asked for twice at the same moment.

For every step: the median, the 95th percentile, the slowest answer and the errors. Beside
them ``/healthz`` is asked ten times a second: the longest wait for it says whether the
whole program stood still. The numbers depend on the computer and on what else it does, so
the load of the computer is printed with them."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import chdir, contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DOOR_ROUNDS = (10, 20, 30)
DEMO = 40  # people of the demo data, who have photos (slow to make)
HALL = 70  # visitors of one hall: 10 + 20 + 30 scan alone, 10 scan while the coach marks
PATIENCE = 120.0  # seconds a client waits: longer than any limit inside the server


@dataclass
class World:
    """What the measurement needs to know about the database it made."""

    admin: str = ""  # sessions, as the browser's cookie holds them
    coach: str = ""
    families: list[str] = field(default_factory=list)
    doors: list[list[str]] = field(default_factory=list)  # links' tokens, by hall
    codes: list[list[str]] = field(default_factory=list)  # visitors' codes, by hall
    athletes: list[list[str]] = field(default_factory=list)
    source: str = ""  # the training of the first hall, as its marking sheet names it
    start: str = ""
    day: str = ""
    item: str = ""
    membership: str = ""


@dataclass
class Step:
    name: str
    requests: int
    median_ms: int
    p95_ms: int
    slowest_ms: int
    errors: dict[str, int]
    standstill_ms: int | None = None  # the longest wait for /healthz meanwhile


@dataclass
class Answer:
    seconds: float
    status: int  # 0: no answer
    body: Any = None


# ---- the database -------------------------------------------------------------------------


def _env(data: Path) -> dict[str, str]:
    """The settings of the measurement and nothing else: neither ``SCM_*`` of the computer
    nor the ``.env`` of an installation (its database, the token of its bot). That file is
    read from the working folder, so everything here works in ``data``, where there is none."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith("SCM_")}
    return {
        **kept,
        "SCM_ENV": "prod",
        "SCM_DATA_DIR": str(data),
        "SCM_SECRET_KEY": secrets.token_urlsafe(48),
        "SCM_BACKUP_ENABLED": "false",
        "SCM_STORAGE_MIN_FREE_MB": "0",  # the temporary disk may be a small one
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(ROOT),
    }


def _cli(env: dict[str, str], *args: str, stdin: bytes | None = None) -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "app.cli", *args],
        cwd=env["SCM_DATA_DIR"],
        env=env,
        input=stdin,
        capture_output=True,
    )
    if done.returncode:
        raise RuntimeError(f"{args[0]}: {done.stderr.decode(errors='replace')[-2000:]}")


def make_world(env: dict[str, str], athletes: int, families: int) -> World:
    _cli(env, "db", "upgrade")
    _cli(
        env,
        "create-admin",
        "--username",
        "load-admin",
        "--display-name",
        "Load Admin",
        "--club-name",
        "Load Club",
        "--password-stdin",
        "--no-email",
        stdin=f"{secrets.token_urlsafe(24)}\n".encode(),
    )
    # A little of everything; the rest of the club is written by ``_fill``, without photos.
    _cli(env, "seed-demo", "--count", str(min(athletes, DEMO)))
    os.environ.update({k: v for k, v in env.items() if k.startswith("SCM_")})
    return _fill(max(0, athletes - DEMO - 2 * HALL - families), families)


def _fill(others: int, families: int) -> World:
    """Two halls with a training that is on now, their visitors, the entrances, the
    parents' accounts, what can be had only once; ``others``: the rest of the club, with
    three months of attendance."""
    from sqlalchemy import insert, select

    from app.core import clock
    from app.core.audit.service import bind_actor, install_audit_hooks
    from app.core.auth.service import AuthService
    from app.core.config import get_settings
    from app.core.context import Actor
    from app.core.db import init_db
    from app.core.models import Club, Role, User, UserClub
    from app.core.modules.registry import registry
    from app.modules.athletes.models import Athlete, MemberClub, member_club_coach
    from app.modules.attendance import qr
    from app.modules.attendance.models import (
        AttendanceCode,
        AttendanceDevice,
        AttendanceMark,
        AttendanceSession,
    )
    from app.modules.groups.models import TrainingGroup, TrainingGroupMember, TrainingSlot
    from app.modules.membership.models import Membership, MembershipPlan
    from app.modules.portal.models import PortalLink
    from app.modules.shop.models import ShopItem, ShopSize

    settings = get_settings()
    database = init_db(settings.db_url)
    install_audit_hooks()
    registry.load(settings.modules)
    world = World()
    with database.session() as db:
        club = db.scalars(select(Club)).one()
        admin = db.scalars(select(User).where(User.username == "load-admin")).one()
        actor = Actor(admin.id, "load", club.id, Role.ADMIN)
        bind_actor(db, actor)
        now = clock.club_context(db, club.id, actor).local_now()
        today = now.date()
        # On now and for the next hours, also when the measurement runs near midnight.
        starts = max(now - timedelta(minutes=10), now.replace(hour=0, minute=0))
        world.start, world.day = starts.strftime("%H:%M"), today.isoformat()

        def account(name: str, role: Role) -> User:
            user = User(username=name, display_name=name, password_hash="-")  # noqa: S106
            db.add(user)
            db.flush()
            db.add(UserClub(user_id=user.id, club_id=club.id, role=role.value))
            return user

        coach = account("load-coach", Role.COACH)
        plan = MembershipPlan(
            club_id=club.id, name="Load", price=Decimal("1000"), duration_months=1
        )
        db.add(plan)
        db.flush()
        for hall in range(2):
            home = MemberClub(club_id=club.id, name=f"Load hall {hall + 1}")
            db.add(home)
            db.flush()
            db.execute(insert(member_club_coach).values(member_club_id=home.id, user_id=coach.id))
            group = TrainingGroup(
                club_id=club.id, member_club_id=home.id, name="Load", coach_user_id=coach.id
            )
            db.add(group)
            db.flush()
            db.add(
                TrainingSlot(
                    club_id=club.id,
                    group_id=group.id,
                    weekday=today.isoweekday(),
                    starts_at=world.start,
                    ends_at="23:59",
                    started_on=today - timedelta(days=28),
                )
            )
            if hall == 0:
                world.source = f"group:{group.id}"
            people, codes = [], []
            for n in range(HALL):
                person = Athlete(
                    club_id=club.id,
                    member_club_id=home.id,
                    first_name="Load",
                    last_name=f"Visitor{hall}{n:03}",
                    birth_date=today - timedelta(days=365 * 10),
                )
                db.add(person)
                db.flush()
                db.add(
                    TrainingGroupMember(
                        club_id=club.id,
                        group_id=group.id,
                        athlete_id=person.id,
                        joined_on=today - timedelta(days=28),
                    )
                )
                paid = Membership(
                    club_id=club.id,
                    athlete_id=person.id,
                    plan_id=plan.id,
                    start_date=today - timedelta(days=26),
                    end_date=today + timedelta(days=3),
                    price=plan.price,
                )
                db.add(paid)
                db.flush()
                world.membership = paid.id
                code = qr.new_code()
                db.add(AttendanceCode(club_id=club.id, athlete_id=person.id, token=code))
                people.append(person.id)
                codes.append(code)
            world.athletes.append(people)
            world.codes.append(codes)
            tokens = []
            for n in range(len(DOOR_ROUNDS) + 1):
                token = qr.new_device_token()
                db.add(
                    AttendanceDevice(
                        club_id=club.id,
                        member_club_id=home.id,
                        name=f"Door {hall}{n}",
                        token_hash=qr.hash_token(token),
                    )
                )
                tokens.append(token)
            world.doors.append(tokens)

        parents = []
        for n in range(families):
            # A child whose code nobody has asked for yet: the first view makes it.
            child = Athlete(
                club_id=club.id,
                member_club_id=home.id,
                first_name="Load",
                last_name=f"Child{n:03}",
                birth_date=today - timedelta(days=365 * 9),
            )
            parent = account(f"load-parent{n:03}", Role.ATHLETE)
            db.add(child)
            db.flush()
            db.add(
                PortalLink(
                    club_id=club.id, user_id=parent.id, athlete_id=child.id, relation="parent"
                )
            )
            parents.append(parent)

        crowd = [
            Athlete(
                club_id=club.id,
                member_club_id=home.id,
                first_name="Load",
                last_name=f"Member{n:04}",
                birth_date=today - timedelta(days=365 * (8 + n % 30)),
            )
            for n in range(others)
        ]
        db.add_all(crowd)
        db.flush()
        for person in crowd:
            db.add(
                Membership(
                    club_id=club.id,
                    athlete_id=person.id,
                    plan_id=plan.id,
                    start_date=today - timedelta(days=10),
                    end_date=today + timedelta(days=20),
                    price=plan.price,
                )
            )
        for week in range(1, 13):
            for part in range(0, others, 25):
                held = AttendanceSession(
                    club_id=club.id,
                    member_club_id=home.id,
                    held_on=today - timedelta(days=7 * week),
                    start_time=clock_time(8 + part // 25 % 12, part // 25 % 60),
                    coach_user_id=coach.id,
                )
                held.marks = [
                    AttendanceMark(club_id=club.id, athlete_id=p.id, status="present")
                    for p in crowd[part : part + 25]
                ]
                db.add(held)

        item = ShopItem(
            club_id=club.id,
            name="Load shirt",
            price=Decimal("500"),
            count_stock=True,
            availability="in_stock",
        )
        db.add(item)
        db.flush()
        db.add(ShopSize(club_id=club.id, item_id=item.id, name="", stock=1))
        db.commit()
        world.item = item.id

        auth = AuthService(db, settings)

        def session_of(user: User) -> str:
            return auth.create_session(user, club.id, "127.0.0.1", pending=False)

        world.admin, world.coach = session_of(admin), session_of(coach)
        world.families = [session_of(p) for p in parents]
    database.dispose()
    return world


# ---- the server ---------------------------------------------------------------------------


@contextmanager
def server(env: dict[str, str], log: Path, workers: int = 1) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    url = f"http://127.0.0.1:{port}"
    # As deploy/entrypoint.sh starts it: one process, unless asked for more.
    command = [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory"]
    command += ["--host", "127.0.0.1", "--port", str(port), "--proxy-headers"]
    if workers > 1:
        command += ["--workers", str(workers)]
    with log.open("wb") as out:
        proc = subprocess.Popen(  # noqa: S603
            command, cwd=env["SCM_DATA_DIR"], env=env, stdout=out, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 120
            while True:
                try:
                    if httpx.get(f"{url}/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("the server did not start")
                time.sleep(0.1)
            _settle(Path(env["SCM_DATA_DIR"]))
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:  # it stands still: the numbers say so
                proc.kill()


def _settle(data: Path) -> None:
    """The program begins with the files the demo data has just made (the queue of the copy
    in the cloud). A club has no such pile: let it be done before anything is measured."""
    spool = data / "cloud" / "spool"
    deadline = time.monotonic() + 120
    while spool.is_dir() and any(spool.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.5)
    time.sleep(3)  # the other jobs that run once at the start


# ---- asking -------------------------------------------------------------------------------


class Person:
    """One browser: a connection of its own, signed in or not."""

    def __init__(self, url: str, session: str = "") -> None:
        # The cookie is written by hand: a production cookie is "secure" and this is HTTP.
        cookie = {"Cookie": f"scm_session={session}"} if session else {}
        # A connection for each request: the server closes one that was idle for five
        # seconds, and a program, unlike a browser, does not ask again by itself.
        fresh = httpx.Limits(max_keepalive_connections=0)
        self.http = httpx.AsyncClient(base_url=url, headers=cookie, timeout=PATIENCE, limits=fresh)

    async def csrf(self) -> Person:
        me = await self.http.get("/api/v1/auth/me")
        me.raise_for_status()
        self.http.headers["X-CSRF-Token"] = me.json()["csrf_token"]
        return self

    async def ask(
        self, method: str, path: str, body: Any = None, form: dict[str, str] | None = None
    ) -> Answer:
        """``form``: sent as the page itself sends it (HTMX)."""
        headers = {"HX-Request": "true"} if form else None
        began = time.perf_counter()
        try:
            r = await self.http.request(method, path, json=body, data=form, headers=headers)
        except httpx.HTTPError:
            return Answer(time.perf_counter() - began, 0)
        spent = time.perf_counter() - began
        is_json = r.headers.get("content-type", "").startswith("application/json")
        return Answer(spent, r.status_code, r.json() if is_json else None)


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(share * len(ordered) + 0.5) - 1))]


async def _watch(url: str, stop: asyncio.Event) -> float:
    """The longest wait for an answer that needs next to nothing."""
    longest = 0.0
    async with httpx.AsyncClient(base_url=url, timeout=PATIENCE) as http:
        while not stop.is_set():
            began = time.perf_counter()
            with suppress(httpx.HTTPError):
                await http.get("/healthz")
            longest = max(longest, time.perf_counter() - began)
            await asyncio.sleep(0.1)
    return longest


def _said(answer: Answer, good: Callable[[Answer], bool]) -> str | None:
    if good(answer):
        return None
    result = answer.body.get("result") if isinstance(answer.body, dict) else None
    return f"{answer.status or 'no answer'}{f' {result}' if result else ''}"


async def step(
    url: str, name: str, asks: list[Awaitable[Answer]], good: Callable[[Answer], bool]
) -> Step:
    stop = asyncio.Event()
    watcher = asyncio.create_task(_watch(url, stop))
    await asyncio.sleep(0.05)
    answers = await asyncio.gather(*asks)
    stop.set()
    standstill = await watcher
    took = [a.seconds * 1000 for a in answers]
    errors = Counter(e for a in answers if (e := _said(a, good)))
    return Step(
        name,
        len(answers),
        round(percentile(took, 0.5)),
        round(percentile(took, 0.95)),
        round(max(took)),
        dict(errors),
        round(standstill * 1000),
    )


def _ok(answer: Answer) -> bool:
    return answer.status == 200


def _marked(answer: Answer) -> bool:
    return answer.status == 200 and answer.body["result"] == "marked"


async def measure(url: str, world: World, family_rounds: list[int]) -> tuple[list[Step], list[str]]:
    steps: list[Step] = []
    people = [Person(url) for _ in range(max(DOOR_ROUNDS))]
    coach = await Person(url, world.coach).csrf()
    admin = await Person(url, world.admin).csrf()

    def scan(person: Person, hall: int, door: int, visitor: int) -> Awaitable[Answer]:
        path = f"/attendance/device/{world.doors[hall][door]}/scan"
        return person.ask("POST", path, {"code": world.codes[hall][visitor]})

    first = await scan(people[0], 1, len(DOOR_ROUNDS), HALL - 1)  # nothing is warm yet
    if not _marked(first):
        raise RuntimeError(f"a scan does not work: {first.status} {first.body}")

    used = 0
    for door, count in enumerate(DOOR_ROUNDS):
        asks = [scan(people[n], 0, door, used + n) for n in range(count)]
        steps.append(await step(url, f"{count} scans at once, one entrance", asks, _marked))
        used += count
    used = 0
    for door, count in enumerate(DOOR_ROUNDS):
        # Half at each entrance. Of the first hall the visitors are used up: they are
        # "already" marked, which reads the same and writes the log.
        half = count // 2
        asks = [scan(people[n], 0, door, used + n) for n in range(half)]
        asks += [scan(people[half + n], 1, door, used + n) for n in range(count - half)]
        steps.append(
            await step(
                url,
                f"{count} scans at once, two entrances",
                asks,
                _marked_or_already,
            )
        )
        used += half

    # The coach marks one after another while ten more come in.
    spoken: list[Answer] = []
    fresh = range(sum(DOOR_ROUNDS), HALL)

    async def marks() -> None:
        for athlete in world.athletes[0][:10]:
            form = {
                "date": world.day,
                "source": world.source,
                "time": world.start,
                "athlete_id": athlete,
                "status": "absent",
            }
            spoken.append(await coach.ask("POST", "/attendance/mark", form=form))

    marking = asyncio.create_task(marks())
    asks = [scan(people[n], 0, len(DOOR_ROUNDS), v) for n, v in enumerate(fresh)]
    steps.append(await step(url, "10 scans while the coach marks: the door", asks, _marked))
    await marking
    steps.append(_told("10 scans while the coach marks: the coach", spoken, _ok))

    begin = 0
    for count in family_rounds:
        group = [Person(url, s) for s in world.families[begin : begin + count]]
        asks = [p.ask("GET", "/my") for p in group]
        door = asyncio.create_task(_one_by_one(scan, people))
        steps.append(await step(url, f"{count} families open the cabinet at once", asks, _ok))
        steps.append(_told(f"{SCANS} scans meanwhile, one by one", await door, _marked_or_already))
        asks = [p.ask("GET", "/my/training") for p in group]
        steps.append(await step(url, f"{count} families open the next page", asks, _ok))
        begin += count
        for p in group:
            await p.http.aclose()

    once = [
        await _scan_twice(scan, people),
        await _last_item(admin, world),
        await _renew_twice(admin, world),
    ]
    for p in (*people, coach, admin):
        await p.http.aclose()
    return steps, once


SCANS = 8


async def _one_by_one(scan: Callable[..., Awaitable[Answer]], people: list[Person]) -> list[Answer]:
    """Somebody comes in every third of a second."""
    found = []
    for n in range(SCANS):
        await asyncio.sleep(0.3)
        found.append(await scan(people[n], 1, len(DOOR_ROUNDS), n))
    return found


def _marked_or_already(a: Answer) -> bool:
    return a.status == 200 and a.body["result"] in ("marked", "already")


def _told(name: str, answers: list[Answer], good: Callable[[Answer], bool]) -> Step:
    """What was asked one after another, beside a step that measures the standstill."""
    took = [a.seconds * 1000 for a in answers]
    return Step(
        name,
        len(answers),
        round(percentile(took, 0.5)),
        round(percentile(took, 0.95)),
        round(max(took)),
        dict(Counter(e for a in answers if (e := _said(a, good)))),
    )


# ---- what may happen once -----------------------------------------------------------------


def _verdict(name: str, got: list[Any], want: list[Any]) -> str:
    good = sorted(map(str, got)) == sorted(map(str, want))
    return f"{'ok ' if good else 'BAD'} {name}: {', '.join(map(str, got))}"


async def _scan_twice(scan: Callable[..., Awaitable[Answer]], people: list[Person]) -> str:
    last = len(DOOR_ROUNDS)
    both = await asyncio.gather(*(scan(p, 1, last, HALL - 2) for p in people[:2]))
    got = [a.body["result"] if a.status == 200 else a.status for a in both]
    return _verdict("one code scanned twice at once", got, ["marked", "already"])


async def _last_item(admin: Person, world: World) -> str:
    orders = []
    for n in range(2):
        body = {"item_id": world.item, "customer": f"Load {n}"}
        made = await admin.ask("POST", "/api/v1/shop/orders", body)
        if made.status != 201:
            return f"BAD the last thing in stock: an order was refused ({made.body})"
        orders.append(made.body["id"])
    both = await asyncio.gather(
        *(admin.ask("PATCH", f"/api/v1/shop/orders/{o}", {"status": "ready"}) for o in orders)
    )
    return _verdict("the last thing in stock put aside twice at once", _codes(both), [200, 422])


async def _renew_twice(admin: Person, world: World) -> str:
    url = "/api/v1/membership/renewals"
    seen = await admin.ask("POST", f"{url}/preview", {"membership_ids": [world.membership]})
    if seen.status != 200 or not seen.body["rows"]:
        return f"BAD a membership renewed twice: no preview ({seen.status})"
    row = seen.body["rows"][0]
    body = {"rows": [{"membership_id": row["membership_id"], "token": row["token"]}]}
    both = await asyncio.gather(*(admin.ask("POST", url, body) for _ in range(2)))
    return _verdict("one membership renewed twice at once", _codes(both), [200, 409])


def _codes(answers: list[Answer]) -> list[int]:
    return [a.status for a in answers]


# ---- the report ---------------------------------------------------------------------------

TROUBLE = re.compile(r"QueuePool limit|database is locked|TimeoutError|OperationalError")


def _load() -> str:
    try:
        busy = f"{os.getloadavg()[0]:.1f}"
    except (AttributeError, OSError):  # Windows
        busy = "?"
    return f"load of the computer {busy} on {os.cpu_count()} processors"


def table(steps: list[Step]) -> str:
    lines = [
        "| step | requests | median, ms | 95 %, ms | slowest, ms | errors | standstill, ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in steps:
        errors = ", ".join(f"{k}: {v}" for k, v in sorted(s.errors.items())) or "0"
        lines.append(
            f"| {s.name} | {s.requests} | {s.median_ms} | {s.p95_ms} | {s.slowest_ms} "
            f"| {errors} | {'' if s.standstill_ms is None else s.standstill_ms} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--athletes", type=int, default=1000)
    parser.add_argument("--families", type=int, nargs="+", default=[50, 100])
    parser.add_argument("--workers", type=int, default=1, help="processes of the server")
    parser.add_argument("--json", type=Path, help="write the numbers here too")
    args = parser.parse_args()
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="scm-load-", ignore_cleanup_errors=True) as tmp:
        data, log = Path(tmp) / "data", Path(tmp) / "server.log"
        data.mkdir()
        env = _env(data)
        with chdir(data):
            world = make_world(env, args.athletes, sum(args.families))
        print(f"database ready in {time.monotonic() - began:.0f} s; {_load()}", flush=True)
        with server(env, log, args.workers) as url:
            steps, once = asyncio.run(measure(url, world, args.families))
        trouble = Counter(TROUBLE.findall(log.read_text(encoding="utf-8", errors="replace")))
    print(table(steps))
    print("\n".join(once))
    print(f"in the server's log: {dict(trouble) or 'no trouble'}")
    print(f"{datetime.now():%d.%m.%Y %H:%M}; {_load()}; {time.monotonic() - began:.0f} s in all")
    if args.json:
        kept = {"steps": [asdict(s) for s in steps], "once": once, "log": dict(trouble)}
        args.json.write_text(json.dumps(kept, indent=2), encoding="utf-8")
    failed = any(s.errors for s in steps) or any(line.startswith("BAD") for line in once)
    return 1 if failed or trouble else 0


if __name__ == "__main__":
    sys.exit(main())
