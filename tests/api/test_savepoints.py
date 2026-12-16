"""Savepoints belong to the caller's transaction (``app.core.db.savepoint``).

Each place of the application that writes inside a savepoint, asked the way a request
asks it: through a session that has only read so far. On SQLite such a savepoint, opened
with a plain ``begin_nested()``, was committed for good when it was released. So for
every place: nobody else sees what the block wrote before the caller commits; the
caller's rollback undoes it; and a block that is refused gives up its own writes only,
the caller's earlier ones stay uncommitted and ready to commit.

The database is looked at through another connection (``_count``, ``_values``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import trash
from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.db import get_db, savepoint
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest, ChangeStatus, Role, User
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage
from app.core.trash import TrashError, TrashService
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import AthleteService, PhotoUpload
from app.modules.competitions.models import Tournament
from app.modules.exchange.extensions import Applied, FieldHandler
from app.modules.exchange.models import ExchangeLink, ImportRecord
from app.modules.exchange.service import ExchangeService
from app.modules.groups.models import TrainingGroup, TrainingPlan
from app.modules.groups.plans import PlanService
from app.modules.lessons.models import Lesson, LessonView
from app.modules.lessons.service import mark_watched
from app.modules.medical.models import MedicalCertificate
from app.modules.notifications import delivery
from app.modules.notifications.messages import Rendered
from app.modules.notifications.models import Channel, Delivery
from app.modules.portal.models import PortalLink
from app.modules.portal.service import PortalService
from app.modules.shop.models import ShopItem
from app.modules.shop.service import ShopService
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_competitions import _tournament
from tests.api.test_exchange import _export, _preview, _rich_athlete, other_installation
from tests.api.test_groups import _group
from tests.api.test_lessons import _lesson
from tests.api.test_member_clubs import _club
from tests.api.test_notifications import _deliveries, _now, _rule, _set_birthday
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_shop_import import _png
from tests.conftest import Seed

TODAY = date.today()


@contextmanager
def _request(seed: Seed) -> Iterator[tuple[Session, ClubContext]]:
    """The administrator's session as a request has it: nothing written yet."""
    actor = Actor(seed.admin.id, seed.admin.display_name, seed.club.id, Role.ADMIN)
    session = get_db().session()
    bind_actor(session, actor)
    try:
        yield session, ClubContext(seed.club.id, actor)
    finally:
        session.close()


def _values(column: Any, *where: Any) -> list[Any]:
    """What is committed: the column as another connection reads it."""
    with get_db().session() as other:
        return sorted(other.scalars(select(column).where(*where)), key=str)


def _count(model: Any, *where: Any) -> int:
    with get_db().session() as other:
        return int(other.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _blind_once(monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """The next lookup of the session finds nothing, although the row is there: another
    request wrote it right after this one looked."""
    real = session.scalar

    def scalar(*_args: Any, **_kw: Any) -> None:
        monkeypatch.setattr(session, "scalar", real)

    monkeypatch.setattr(session, "scalar", scalar)


# ---- the trash --------------------------------------------------------------------------


def _in_trash(*ids: str) -> list[bool]:
    with get_db().session() as other:
        found = [other.get(Tournament, id_) for id_ in ids]
        return [t is not None and t.deleted_at is not None for t in found]


def test_a_restore_from_the_trash_waits_for_the_callers_commit(
    admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    cup = _tournament(admin_client, name="Кубок Дніпра")["id"]
    league = _tournament(admin_client, name="Ліга Львова")["id"]
    for id_ in (cup, league):
        assert admin_client.delete(f"/api/v1/tournaments/{id_}").status_code == 204
    with _request(seed) as (session, ctx):
        svc = TrashService(session, ctx)
        assert svc.restore("tournament", cup).id == cup
        assert _in_trash(cup) == [True]  # restored for the caller only
        session.rollback()
        assert _in_trash(cup) == [True]  # and not at all after its rollback

        # A restore the module refuses half way gives up itself, not the caller's
        # earlier restore.
        svc.restore("tournament", league)
        restore_row = trash.restore_row

        def refused(session: Session, ctx: ClubContext, row: Any) -> None:
            restore_row(session, ctx, row)
            session.flush()
            raise ValidationFailed({"_": "trash.error.conflict"})

        monkeypatch.setattr(trash, "restore_row", refused)
        with pytest.raises(TrashError):
            svc.restore("tournament", cup)
        assert _in_trash(cup, league) == [True, True]
        session.commit()
        assert _in_trash(cup, league) == [True, False]


# ---- exchange: the rows of an import ------------------------------------------------------


def test_an_import_that_breaks_on_a_later_row_imports_nothing(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every row is applied in a savepoint of one transaction. When a row raises, the
    request fails, and the rows before it must not stay behind without the import record
    and the audit entry."""
    ids = [_rich_athlete(admin_client, last) for last in ("Перший", "Другий")]
    data = _export(admin_client, ids)
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        body = {
            "token": prev["token"],
            "actions": {row["source_id"]: "create" for row in prev["rows"]},
            "columns": prev["importable_columns"],
            "target_member_club_id": target,
        }
        assert len(body["actions"]) == 2
        link = ExchangeService._link
        linked: list[str] = []

        def breaking(self: ExchangeService, source: str, source_id: str, athlete_id: str) -> None:
            if linked:
                raise RuntimeError("the second row breaks")
            linked.append(source_id)
            link(self, source, source_id, athlete_id)

        monkeypatch.setattr(ExchangeService, "_link", breaking)
        with pytest.raises(RuntimeError, match="the second row breaks"):
            b.post("/api/v1/exchange/import/commit", json=body)
        assert len(linked) == 1  # the first row was applied in full before the second broke
        for model in (Athlete, MedicalCertificate, ExchangeLink, ImportRecord):
            assert _count(model) == 0, model.__name__

        # Nothing was lost either: the package still waits, and the same import goes
        # through whole.
        monkeypatch.setattr(ExchangeService, "_link", link)
        r = b.post("/api/v1/exchange/import/commit", json=body)
        assert r.status_code == 200 and r.json()["created"] == 2, r.text
        assert _values(Athlete.last_name) == sorted(["Другий", "Перший"])
        assert _count(ExchangeLink) == 2 and _count(ImportRecord) == 1
        session.rollback()


def test_a_refused_row_of_an_import_gives_up_what_it_wrote(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row whose athlete the handler refuses after writing counts as an error and
    leaves nothing behind; the rows around it are imported, and so is the record."""
    ids = [_rich_athlete(admin_client, last) for last in ("Перший", "Другий", "Третій")]
    data = _export(admin_client, ids)
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        handlers = ExchangeService.handlers
        applied: list[str | None] = []

        def refusing_the_second(self: ExchangeService) -> list[FieldHandler]:
            found = list(handlers(self))
            core = next(h for h in found if h.creates_athlete)

            def apply(*args: Any) -> Applied:
                result = core.apply(*args)  # the athlete is written...
                applied.append(result.athlete_id)
                if len(applied) == 2:  # ...and then the row is refused
                    return Applied("error", None, "exchange.error.field")
                return result

            return [replace(h, apply=apply) if h is core else h for h in found]

        monkeypatch.setattr(ExchangeService, "handlers", refusing_the_second)
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev["token"],
                "actions": {row["source_id"]: "create" for row in prev["rows"]},
                "columns": prev["importable_columns"],
                "target_member_club_id": target,
            },
        )
        assert r.status_code == 200, r.text
        counts = r.json()
        assert (counts["created"], counts["errors"]) == (2, 1)
        assert len(applied) == 3 and all(applied)  # each athlete was written by the handler
        kept = _values(Athlete.id)
        assert kept == sorted([applied[0], applied[2]])  # the refused one is gone
        assert _count(MedicalCertificate) == 2 and _count(ExchangeLink) == 2
        assert _count(ImportRecord) == 1
        session.rollback()


def test_a_proposed_row_of_an_import_keeps_its_proposal(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """A coach who may only propose: the row leaves its savepoint early, and what it
    wrote (the change request) stays."""
    mine = _club(admin_client, "Моя", [seed.coach.id])
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": mine}).json()["id"]
    data = _export(
        admin_client, [aid], columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=TODAY))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    body = {
        "token": prev["token"],
        "actions": {prev["rows"][0]["source_id"]: "create"},
        "columns": [],
        "target_member_club_id": mine,
    }
    r = coach_client.post("/api/v1/exchange/import/commit", json=body)
    assert r.status_code == 200 and r.json()["proposed"] == 1, r.text
    waiting = ChangeRequest.status == ChangeStatus.PENDING.value
    assert _count(ChangeRequest, waiting, ChangeRequest.requested_by == seed.coach.id) == 1
    assert _count(Athlete, Athlete.deleted_at.is_(None)) == 0 and _count(ImportRecord) == 1


# ---- training plans -----------------------------------------------------------------------


def test_the_first_plan_of_a_week_waits_for_the_callers_commit(
    admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Північ")
    adults = _group(admin_client, home, "Дорослі")["id"]
    kids = _group(admin_client, home, "Діти")["id"]
    with _request(seed) as (session, ctx):
        svc = PlanService(session, ctx, PermissionService(session, ctx.actor))

        def save(group_id: str, theme: str) -> TrainingPlan | None:
            group = session.get(TrainingGroup, group_id)
            assert group is not None
            return svc.save(group, TODAY, {"theme": theme})

        assert save(adults, "Проходи гарду") is not None
        assert _count(TrainingPlan) == 0
        session.rollback()
        assert _count(TrainingPlan) == 0
        save(adults, "Перший")
        session.commit()
        assert _values(TrainingPlan.theme) == ["Перший"]

        # Two coaches at the same moment: the second found no plan, the unique index
        # refuses its insert, and it changes the plan of the first. What it wrote before
        # (the other group) is still its own to commit.
        save(kids, "Інша група")
        row = PlanService._row
        missed: list[str] = []

        def blind(self: PlanService, group: TrainingGroup, monday: date) -> TrainingPlan | None:
            if not missed:
                missed.append(group.id)
                return None
            return row(self, group, monday)

        monkeypatch.setattr(PlanService, "_row", blind)
        saved = save(adults, "Другий")
        assert saved is not None and saved.theme == "Другий" and missed == [adults]
        assert _values(TrainingPlan.theme) == ["Перший"]
        session.commit()
        assert _values(TrainingPlan.theme) == sorted(["Другий", "Інша група"])


# ---- video lessons: the "watched" mark ----------------------------------------------------


def test_a_watched_mark_waits_for_the_callers_commit(
    admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    kid = _athlete(admin_client, "Глядач", _born(20))
    lesson_id = _lesson(admin_client, "Захват зі стійки")["id"]
    with _request(seed) as (session, ctx):

        def mark(user: User) -> None:
            who, what = session.get(Athlete, kid), session.get(Lesson, lesson_id)
            assert who is not None and what is not None
            mark_watched(session, ctx.club_id, user.id, who, what, True)

        mark(seed.admin)
        assert _count(LessonView) == 0
        session.rollback()
        assert _count(LessonView) == 0
        mark(seed.admin)
        session.commit()
        assert _values(LessonView.user_id) == [seed.admin.id]

        # Marked from another tab at the same moment: the unique index refuses the
        # second mark and nothing else happens; the caller's earlier mark is kept.
        mark(seed.coach)
        _blind_once(monkeypatch, session)
        mark(seed.admin)
        assert _values(LessonView.user_id) == [seed.admin.id]
        session.commit()
        assert _values(LessonView.user_id) == sorted([seed.admin.id, seed.coach.id])


# ---- notifications: the queue -------------------------------------------------------------


def test_a_queued_notification_waits_for_the_callers_commit(
    admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = delivery.Recipient(Channel.IN_APP.value, seed.admin.id, user_id=seed.admin.id)
    text = Rendered("Нагадування", "Текст")
    with _request(seed) as (session, ctx):

        def queue(key: str) -> Delivery | None:
            return delivery.queue(
                session, club_id=ctx.club_id, kind="birthday", recipient=who, rendered=text, key=key
            )

        assert queue("one") is not None
        assert _count(Delivery) == 0
        session.rollback()
        assert _count(Delivery) == 0
        assert queue("one") is not None
        session.commit()
        assert _values(Delivery.dedup_key) == ["one"]
        assert queue("one") is None  # the usual way: it is there already

        # Queued by another worker at the same moment: the unique key refuses the second
        # one, the caller goes on, and what it queued before is still its own.
        assert queue("two") is not None
        _blind_once(monkeypatch, session)
        assert queue("one") is None
        assert _values(Delivery.dedup_key) == ["one"]
        session.commit()
        assert _values(Delivery.dedup_key) == ["one", "two"]


def test_a_rule_that_breaks_half_way_queues_nothing(
    admin_client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan rolls a broken rule back ("one broken rule must not stop the others"):
    the reminders it queued before it broke go with it, and come whole at the next scan."""
    day = date(2024, 6, 10)
    for last in ("Перший", "Другий"):
        _set_birthday(db, athlete(admin_client, last, None), date(2010, 6, 10))
    _rule(db, seed, user_ids=[seed.admin.id])
    render = delivery.render
    rendered: list[str] = []

    def breaking(kind: str, **context: Any) -> Rendered:
        rendered.append(kind)
        if len(rendered) == 2:
            raise RuntimeError("the second reminder breaks")
        return render(kind, **context)

    monkeypatch.setattr(delivery, "render", breaking)
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 0
    assert len(rendered) == 2 and _deliveries(db) == []
    monkeypatch.setattr(delivery, "render", render)
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 2
    assert len(_deliveries(db)) == 2


def test_a_rule_that_breaks_after_queueing_is_not_counted(
    admin_client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count the job logs is what is stored. A rule whose second half breaks is
    rolled back whole, so the notice its first half queued is neither stored nor counted."""
    day = date(2024, 6, 10)
    _set_birthday(db, athlete(admin_client, "Перший", None), date(2010, 6, 10))
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=True)
    queue_rule = delivery.cabinet.queue_rule
    queued_before: list[int] = []

    def breaking(session: Session, *_args: Any, **_kw: Any) -> int:
        queued_before.append(len(session.new))
        raise RuntimeError("the cabinets break")

    monkeypatch.setattr(delivery.cabinet, "queue_rule", breaking)
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 0
    assert queued_before == [0] and _deliveries(db) == []  # flushed, then rolled back
    monkeypatch.setattr(delivery.cabinet, "queue_rule", queue_rule)
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 1
    assert len(_deliveries(db)) == 1


# ---- athletes: the files a change replaces ------------------------------------------------


def test_a_replaced_photo_is_removed_by_the_commit_and_not_by_a_savepoint(
    admin_client: TestClient, seed: Seed
) -> None:
    """The old photo goes once the change that replaced it is stored. Releasing a
    savepoint stores nothing: the change can still be rolled back, and then the athlete
    names the old files again."""
    athlete_id = athlete(admin_client, "Перший", None)
    storage = current_storage()
    with _request(seed) as (session, ctx):
        svc = AthleteService(session, ctx, PermissionService(session, ctx.actor), storage)
        person = svc.repo.get(athlete_id)

        def new_photo(color: tuple[int, int, int]) -> set[str]:
            svc.save(person, {}, photo=PhotoUpload(_png(color)))
            assert person.photo_key and person.photo_thumb_key
            return {person.photo_key, person.photo_thumb_key}

        def stored(keys: set[str]) -> list[bool]:
            return [storage.exists(key) for key in sorted(keys)]

        first = new_photo((200, 30, 30))
        session.commit()
        with savepoint(session):
            second = new_photo((30, 200, 30))
        assert not first & second and stored(first) == [True, True]  # released, not stored
        session.rollback()
        assert {person.photo_key, person.photo_thumb_key} == first
        assert stored(first) == [True, True]  # and still served

        with savepoint(session):
            third = new_photo((30, 30, 200))
        assert stored(first) == [True, True]
        session.commit()
        assert stored(first) == [False, False] and stored(third) == [True, True]


# ---- the shop: the photo written for an item ----------------------------------------------


def test_the_photo_of_an_item_goes_with_its_transaction_and_not_with_a_savepoint(
    admin_client: TestClient, seed: Seed
) -> None:
    """The files written for an item are removed when the item is rolled back, and only
    then. Another savepoint of the same transaction decides nothing about them:
    released, it does not make them permanent; rolled back, it does not take them."""
    storage = current_storage()
    with _request(seed) as (session, ctx):
        svc = ShopService(session, ctx, PermissionService(session, ctx.actor), storage)

        def item(name: str) -> list[str]:
            saved = svc.save_item({"name": name, "price": "950"}, photo=_png())
            assert saved.photo_key and saved.photo_thumb_key
            return [saved.photo_key, saved.photo_thumb_key]

        def stored(keys: list[str]) -> list[bool]:
            return [storage.exists(key) for key in keys]

        given_up = item("Rashguard")
        with savepoint(session):  # something else the request does, and keeps
            pass
        assert stored(given_up) == [True, True]
        session.rollback()
        assert stored(given_up) == [False, False] and _count(ShopItem) == 0

        kept = item("Belt")
        with savepoint(session) as nested:  # something else the request gives up
            nested.rollback()
        assert stored(kept) == [True, True]
        session.commit()
        assert stored(kept) == [True, True] and _values(ShopItem.photo_key) == kept[:1]


# ---- the personal cabinet: one more athlete for an account --------------------------------


def test_linking_an_account_waits_for_the_callers_commit(
    app: FastAPI, admin_client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = (
        _athlete(admin_client, last, _born(years))
        for last, years in (("Перша", 10), ("Другий", 12), ("Третя", 8))
    )
    _join(app, _invite(admin_client, first, "parent")["url"], "parent1")
    parent = db.scalar(select(User).where(User.username == "parent1"))
    assert parent is not None
    with _request(seed) as (session, ctx):
        svc = PortalService(session, ctx)

        def link(athlete_id: str) -> PortalLink:
            child = session.get(Athlete, athlete_id)
            assert child is not None
            return svc.link_account(child, parent.id, "parent", TODAY)

        assert link(second).id
        assert _count(PortalLink, PortalLink.athlete_id == second) == 0
        session.rollback()
        assert _count(PortalLink, PortalLink.athlete_id == second) == 0
        link(second)
        session.commit()
        assert _count(PortalLink, PortalLink.athlete_id == second) == 1

        # The same form sent twice: the second link is refused with the form's own
        # message, and the link the caller made before it is kept.
        link(third)
        monkeypatch.setattr(PortalService, "candidates", lambda self, athlete: [parent])
        with pytest.raises(ValidationFailed) as refused:
            link(second)
        assert refused.value.errors == {"user_id": "portal.error.account"}
        assert _values(PortalLink.athlete_id) == sorted([first, second])
        session.commit()
        assert _values(PortalLink.athlete_id) == sorted([first, second, third])
