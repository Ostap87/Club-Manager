"""athletes_0011: the search text and the sort key of the athletes there are get the form
new ones are saved with; the downgrade gives the former one back."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command

from app.core import migrate
from app.core.names import fold_name, sort_key
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"
ROWS = (
    ("A1", "Яценко", "Мар’яна", None, None),
    ("A2", "Ґудзь-Іваненко", "Олег", "Їжакович", "Кіт"),
    ("A3", "Smith", "Zoë", None, None),
)


def test_forms_are_rebuilt_and_come_back(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "athletes_0010")
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'C1', 'c1', '{}', ?, ?)",
            (NOW, NOW),
        )
        for aid, last, first, patronymic, nick in ROWS:
            c.execute(
                "INSERT INTO athlete (id, club_id, first_name, last_name, patronymic, nickname,"
                " birth_date, status, consent_given, search_text, sort_name, created_at,"
                " updated_at) VALUES (?, 'C1', ?, ?, ?, ?, '1990-01-01', 'active', 0, 'x', 'x',"
                " ?, ?)",
                (aid, first, last, patronymic, nick, NOW, NOW),
            )

    def forms() -> dict[str, tuple[str, str]]:
        with sqlite3.connect(db) as c:
            found = c.execute("SELECT id, search_text, sort_name FROM athlete")
            return {i: (s, k) for i, s, k in found}

    command.upgrade(cfg, "heads")
    for aid, last, first, patronymic, nick in ROWS:
        words = [w for w in (last, first, patronymic) if w]
        found = forms()[aid]
        assert found[0] == fold_name(" ".join([*words, nick or ""]))
        assert found[1] == sort_key(" ".join(words))
    command.downgrade(cfg, "athletes_0010")
    assert forms()["A1"] == ("яценко мар’яна", "яценко мар’яна")
    assert forms()["A2"][0] == "ґудзь-іваненко олег їжакович кіт"
    command.upgrade(cfg, "heads")
    assert forms()["A1"][0] == "яценко маряна"
