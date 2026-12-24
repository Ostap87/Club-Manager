"""What stands after all the answers «Це не я» does not depend on their order, whether they
come by the link of a letter, in the program or both. Random scenarios with a fixed seed:
two to three new devices, up to six changes of the address and of two-step sign-in from
them and from the person's own browser, every order of the answers."""

from __future__ import annotations

import itertools
import random
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.auth import devices
from app.core.auth import sign_in_changes as sic
from app.core.auth.passwords import hash_password
from app.core.auth.service import hash_token
from app.core.db import utcnow
from app.core.models import KnownDevice, RecoveryCode, Role, SignInChange, User, UserClub
from tests.conftest import Seed

Scenario = dict[str, Any]
Event = tuple[str, str]  # (device, "L": the link of the letter / "P": in the program)


@pytest.fixture(scope="module")
def stored_password() -> str:
    return hash_password("Quiet-Harbour-Lantern-41")


def build(
    db: Session, seed: Seed, sc: Scenario, n: int, stored: str
) -> tuple[User, dict[str, str]]:
    t0 = utcnow() - timedelta(hours=2)
    u = User(username=f"p{n}", display_name="P", password_hash=stored, email="own0@x.com")
    db.add(u)
    db.flush()
    db.add(
        UserClub(user_id=u.id, club_id=seed.club.id, role=Role.COACH.value, inherit_defaults=False)
    )
    devs = {}
    own = KnownDevice(user_id=u.id, token_hash=hash_token(f"{n}d1"), kind="own", created_at=t0)
    own.last_seen_at = t0
    db.add(own)
    devs["D1"] = own
    for i, (name, link) in enumerate(sc["devs"], start=1):
        at = t0 + timedelta(minutes=i)
        d = KnownDevice(user_id=u.id, token_hash=hash_token(f"{n}{name}"), kind=name, created_at=at)
        d.last_seen_at = d.noticed_at = at
        if link:
            d.alarm_hash = hash_token(f"alarm{n}{name}")
            d.alarm_expires_at = utcnow() + timedelta(days=3)
        db.add(d)
        devs[name] = d
    db.flush()
    t = t0 + timedelta(minutes=10)

    def codes() -> None:
        db.query(RecoveryCode).filter(RecoveryCode.user_id == u.id).delete()
        db.add(RecoveryCode(user_id=u.id, code_hash="h"))

    for who, op, val in sc["ops"]:
        t += timedelta(seconds=5)

        def note(kind: str, before: str | None = None, after: str | None = None) -> None:
            db.add(
                SignInChange(
                    user_id=u.id,
                    device_id=devs[who].id,  # noqa: B023
                    kind=kind,
                    before=before,
                    after=after,
                    created_at=t,  # noqa: B023
                )
            )

        if op == "email":
            note(sic.EMAIL, u.email, val)
            u.email = val
        elif op in ("enable", "replace"):
            note(sic.SECOND_STEP, sic.key_of(u), val)
            u.totp_secret = val
            u.totp_enabled = True
            codes()
        elif op == "disable":
            note(sic.SECOND_STEP, sic.key_of(u), None)
            u.totp_secret = None
            u.totp_enabled = False
            db.query(RecoveryCode).filter(RecoveryCode.user_id == u.id).delete()
        elif op == "regen":
            note(sic.CODES)
            codes()
        db.flush()
    return u, {k: v.id for k, v in devs.items()}


def answer(db: Session, u: User, devs: dict[str, str], name: str, mode: str) -> bool:
    """One answer, by the code the routes use; False: it cannot be given (any more)."""
    row = db.get(KnownDevice, devs[name])
    if row is None:
        return False
    if mode == "L":
        if not sic.link_works(row):
            return False
    elif not row.waiting:
        return False
    devices.turn_down(db, u, row, by_letter=mode == "L", second_step=mode == "P")
    db.flush()
    db.expire_all()
    return True


def final(db: Session, u: User) -> tuple[str | None, str | None, bool]:
    db.refresh(u)
    n = db.scalar(
        select(func.count()).select_from(RecoveryCode).where(RecoveryCode.user_id == u.id)
    )
    return (u.email, sic.key_of(u), bool(n))


def gen(rng: random.Random) -> Scenario:
    ndev = rng.choice([2, 2, 3])
    names = [f"D{i}" for i in range(2, 2 + ndev)]
    devs = [(nm, rng.random() < 0.6) for nm in names]
    ops: list[tuple[str, str, str | None]] = []
    key_owner = None  # None: off; "own"; "att"
    for k in range(1, rng.randint(1, 6) + 1):
        who = rng.choice(["D1", *names, *names])
        side = "own" if who == "D1" else "att"
        choices = ["email"]
        if key_owner is None:
            choices.append("enable")
        elif key_owner == side:
            choices += ["replace", "disable", "regen"]
        op = rng.choice(choices)
        if op == "email":
            ops.append((who, op, f"{side}{k}@x.com"))
        elif op in ("enable", "replace"):
            ops.append((who, op, f"{side}key{k}"))
            key_owner = side
        elif op == "disable":
            ops.append((who, op, None))
            key_owner = None
        else:
            ops.append((who, op, None))
    modes = {nm: rng.choice(["P", "P", "L", "LP"]) for nm in names}
    events: list[Event] = []
    for nm, m in modes.items():
        events += [(nm, x) for x in m]
    return {"devs": devs, "ops": ops, "events": events}


def orders(events: list[Event]) -> Iterator[tuple[Event, ...]]:
    """Every order; the letter of a device is not pressed after its answer in the program."""
    for perm in itertools.permutations(events):
        if all([m for d, m in perm if d == nm] != ["P", "L"] for nm in {e[0] for e in events}):
            yield perm


def _owner_lost(sc: Scenario, finals: set[tuple[str | None, str | None, bool]]) -> bool:
    """The newest change of a kind was the person's own, and it does not stand."""
    for index, email in ((0, True), (1, False)):
        last = [o for o in sc["ops"] if (o[1] == "email") == email and o[1] != "regen"]
        if last and last[-1][0] == "D1" and any(f[index] != last[-1][2] for f in finals):
            return True
    return False


def _foreign(found: tuple[str | None, str | None, bool]) -> bool:
    return (found[0] or "").startswith("att") or (found[1] or "").startswith("att")


@pytest.mark.parametrize(
    ("seed_number", "count", "drain"),
    [(20261224, 100, False), (777, 60, True)],
    ids=["as answered", "then every notice answered in the program"],
)
def test_the_order_of_the_answers_does_not_matter(
    db: Session, seed: Seed, stored_password: str, seed_number: int, count: int, drain: bool
) -> None:
    """``drain``: afterwards every notice that is left is answered in the program, so
    nothing a new device set may stand at all."""
    rng = random.Random(seed_number)
    differ, unsafe = [], []
    n = 0
    for _ in range(count):
        sc = gen(rng)
        finals = set()
        answered = True
        for perm in orders(sc["events"]):
            n += 1
            u, devs = build(db, seed, sc, n, stored_password)
            given = [answer(db, u, devs, *event) for event in perm]
            answered = answered and (drain or any(given))
            if drain:
                for name in sorted(devs):
                    if name != "D1":
                        answer(db, u, devs, name, "P")
            finals.add(final(db, u))
            db.rollback()
        if len(finals) > 1:
            differ.append((sc, finals))
        everything = drain or all(mode == "P" for _device, mode in sc["events"])
        # The address goes back whichever way the answer came; the second step in the program.
        if answered and any((f[0] or "").startswith("att") for f in finals):
            unsafe.append(("address", sc, finals))
        if everything and any(_foreign(f) for f in finals):
            unsafe.append(("left", sc, finals))
        if _owner_lost(sc, finals):
            unsafe.append(("own", sc, finals))
    assert not differ, differ[:3]
    assert not unsafe, unsafe[:3]
