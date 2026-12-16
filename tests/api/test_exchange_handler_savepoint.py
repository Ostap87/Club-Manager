"""Every exchange field handler of a row writes in a savepoint of its own: a handler
that answers "error" or raises gives up only its own section (its files included), and
the other handlers of the row keep theirs."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.core.db import get_db
from app.core.storage import new_key
from app.modules.athletes.models import Athlete
from app.modules.exchange.extensions import Applied, ExchangeContext, Exported, FieldHandler
from app.modules.exchange.service import ExchangeService
from tests.api.test_athletes import ADULT
from tests.api.test_exchange import _export, _preview
from tests.api.test_exchange_rows import COMMIT, _body, _stored_files

ApplyFn = Callable[..., Applied]


class Handlers:
    """Two test handlers, A and B, next to the athletes' own one. B runs before A unless
    ``a_first``. The
    athletes' handler writes nothing on an athlete who is there, so what the row counts
    is A's and B's doing. ``files`` lists the storage keys each handler stored."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.b: Callable[[], Applied] = lambda: Applied("applied")
        self.a_first = False
        self.files: dict[str, str] = {}
        handlers = ExchangeService.handlers
        test = self

        def write(key: str, xc: ExchangeContext, athlete: Any, field: str) -> None:
            setattr(athlete, field, f"written by {key}")
            xc.session.flush()
            stored = new_key(athlete.club_id, "exchangetest", "bin")
            xc.storage.put(stored, key.encode())
            test.files[key] = stored

        def apply_a(xc: ExchangeContext, athlete: Any, *_rest: Any) -> Applied:
            write("a", xc, athlete, "nickname")
            return Applied("applied")

        def apply_b(xc: ExchangeContext, athlete: Any, *_rest: Any) -> Applied:
            write("b", xc, athlete, "notes")
            return test.b()

        def with_test_handlers(self: ExchangeService) -> list[FieldHandler]:
            found = list(handlers(self))
            core = next(h for h in found if h.creates_athlete)
            core_apply = core.apply

            def quiet_core(xc: ExchangeContext, athlete: Any, *rest: Any) -> Applied:
                if athlete is not None:
                    return Applied("skipped")
                return core_apply(xc, athlete, *rest)

            def handler(key: str, apply: ApplyFn, order: int) -> FieldHandler:
                return replace(
                    core,
                    key=f"test.{key}",
                    columns=frozenset({"birth_date"}),
                    export=lambda *_a: Exported(data={"v": key}),
                    preview=lambda *_a: [],
                    apply=apply,
                    writable=lambda *_a: True,
                    file_categories=(),
                    creates_athlete=False,
                    order=order,
                )

            pair = [handler("b", apply_b, core.order + 1), handler("a", apply_a, core.order + 2)]
            return [replace(core, apply=quiet_core), *(pair[::-1] if test.a_first else pair)]

        monkeypatch.setattr(ExchangeService, "handlers", with_test_handlers)


@pytest.fixture
def two(monkeypatch: pytest.MonkeyPatch) -> Handlers:
    return Handlers(monkeypatch)


def _update_one(client: TestClient, status: int = 200) -> tuple[str, dict[str, Any]]:
    """An athlete exported and imported again into the same club, as an update."""
    r = client.post("/api/v1/athletes", json={**ADULT, "last_name": "Обмінний"})
    assert r.status_code == 201, r.text
    athlete_id = str(r.json()["id"])
    data = _export(client, [athlete_id], columns=["full_name", "birth_date"], files=[])
    prev = _preview(client, data)
    assert [row["status"] for row in prev["rows"]] == ["duplicate"]
    r = client.post(COMMIT, json=_body(prev, None, "update"))
    assert r.status_code == status, r.text
    return athlete_id, dict(r.json())


def _written(athlete_id: str) -> tuple[Any, Any]:
    """What A and B wrote, as another connection reads it."""
    with get_db().session() as other:
        found = other.get(Athlete, athlete_id)
        assert found is not None
        return found.nickname, found.notes


def test_a_handler_that_answers_error_gives_up_only_its_own_writes(
    admin_client: TestClient, settings: Settings, two: Handlers
) -> None:
    two.b = lambda: Applied("error", None, "exchange.error.field")
    athlete_id, counts = _update_one(admin_client)
    assert (counts["updated"], counts["errors"]) == (1, 0)
    assert _written(athlete_id) == ("written by a", None)
    stored = _stored_files(settings.uploads_dir)
    assert two.files["a"] in stored  # A's file is kept with its row
    assert two.files["b"] not in stored  # B's went with its savepoint


def test_a_handler_that_raises_is_logged_and_the_others_keep_their_writes(
    admin_client: TestClient,
    settings: Settings,
    two: Handlers,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "Secret " + "Surname"  # the frames logged quote this line, not the value

    def breaks() -> Applied:
        raise RuntimeError(secret)

    two.b = breaks
    with caplog.at_level(logging.ERROR, logger="app.modules.exchange.service"):
        athlete_id, counts = _update_one(admin_client)
    assert (counts["updated"], counts["errors"]) == (1, 0)  # not an error row as a whole
    assert _written(athlete_id) == ("written by a", None)
    stored = _stored_files(settings.uploads_dir)
    assert two.files["a"] in stored and two.files["b"] not in stored
    logged = [r.getMessage() for r in caplog.records if r.name == "app.modules.exchange.service"]
    assert len(logged) == 1
    first, *frames = logged[0].splitlines()
    assert first.startswith("Exchange import: the fields test.b of the row ")
    assert first.endswith(": RuntimeError")
    assert any("in breaks" in f for f in frames)  # where it broke
    assert secret not in caplog.text


def test_a_row_whose_only_handler_fails_is_an_error_row(
    admin_client: TestClient, settings: Settings, two: Handlers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With A gone the row has only B, which raises: the row counts as an error and
    keeps nothing."""
    handlers = ExchangeService.handlers

    def without_a(self: ExchangeService) -> list[FieldHandler]:
        return [h for h in handlers(self) if h.key != "test.a"]

    monkeypatch.setattr(ExchangeService, "handlers", without_a)

    def breaks() -> Applied:
        raise RuntimeError("broken")

    two.b = breaks
    athlete_id, counts = _update_one(admin_client)
    assert (counts["updated"], counts["errors"]) == (0, 1)
    assert _written(athlete_id) == (None, None)
    assert two.files["b"] not in _stored_files(settings.uploads_dir)


def test_a_handler_that_meets_a_locked_database_stops_the_import(
    admin_client: TestClient, settings: Settings, two: Handlers
) -> None:
    """A failure of the database is not the handler's: the import stops (503) and the
    row keeps nothing, A's writes and file included, though A ran before B."""

    def locked() -> Applied:
        raise OperationalError("INSERT", {}, sqlite3.OperationalError("database is locked"))

    two.a_first = True
    two.b = locked
    athlete_id, answer = _update_one(admin_client, status=503)
    assert answer["code"] == "exchange.import.stopped"
    assert (answer["counts"]["updated"], answer["counts"]["errors"]) == (0, 1)
    assert answer["done"] == {}
    assert _written(athlete_id) == (None, None)
    stored = _stored_files(settings.uploads_dir)
    assert two.files["a"] not in stored and two.files["b"] not in stored
