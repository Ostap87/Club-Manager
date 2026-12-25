"""Every change reaches the change log (owner's decision of 23.12.2026).

The one list of what stays out on purpose, each with its reason: ``UNAUDITED`` (tables the
hook of ``app/core/audit/service.py`` does not watch) and ``DIRECT_WRITES`` (statements that
go past the ORM, and so past the hook). A new table, a new association and a new direct
write are either recorded or named here."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from app.core.audit import kinds
from app.core.audit.labels import audited_models, entities, recorded_columns
from app.core.audit.service import linked_lists
from app.core.db import Base

ROOT = Path(__file__).resolve().parents[2] / "app"

# ---- tables ---------------------------------------------------------------------------------

LOG = "the change log itself"
EXPLICIT = "its code records the change in words"
QUEUE = "the state of a queue or of a delivery; what was sent is recorded when it is ordered"
MESSAGE = "a message: who wrote it and when is in the row, the text never goes to the log"
MARK = "a mark of what a person has read or seen"
CACHE = "a copy of what another service holds, or a passing state of the program"

UNAUDITED = {
    "audit_log": LOG,
    "audit_removal": LOG,
    "audit_retention_run": "the last run of the job that removes old entries",
    "trash_retention_run": "the last run of the job that removes deleted records",
    "access_tally": "numbers per account and hour for two weeks; every export is recorded",
    # Accounts: sign-in, sign-out, sessions ended, passwords, links and codes.
    "user_session": EXPLICIT,
    "password_reset": EXPLICIT,
    "user_recovery_code": EXPLICIT,
    "login_attempt": EXPLICIT,
    "known_device": EXPLICIT,
    "device_pass": EXPLICIT,
    "sign_in_change": "addresses and encrypted keys kept 30 days to undo a stranger's change",
    "shop_basket_line": "what an account is choosing: nothing is asked for until the order",
    "installation_mark": "a moment the program itself notes, once",
    "change_request": EXPLICIT,
    # Who belongs to what, written at once for the whole list.
    "member_club_coach": EXPLICIT,
    "athlete_tag_link": EXPLICIT,
    "team_leg_person": EXPLICIT,
    "attendance_mark": EXPLICIT,
    # A person's own list for the next report; its export is recorded.
    "athlete_basket_item": "a working list of one person, emptied after use",
    # Messages, mail and Telegram.
    "admin_contact_message": "a coach may write about those who read the log",
    "mail_message": MESSAGE,
    "mail_attachment": MESSAGE,
    "mail_link": EXPLICIT,
    "mail_folder": CACHE,
    "mail_outbox": QUEUE,
    "tg_chat": EXPLICIT,
    "tg_post": EXPLICIT,
    "tg_broadcast": EXPLICIT,
    "tg_conversation": EXPLICIT,
    "tg_message": MESSAGE,
    "tg_request": EXPLICIT,
    "tg_link_code": EXPLICIT,
    "tg_broadcast_recipient": QUEUE,
    "tg_state": CACHE,
    "notification": QUEUE,
    "notification_delivery": QUEUE,
    "notification_state": CACHE,
    "attention_trouble": CACHE,
    "broadcast_recipient": QUEUE,
    # Polls are anonymous: a log of the votes would name the voters.
    "poll_message": QUEUE,
    "poll_recipient": "a vote is anonymous",
    "poll_tally": "a vote is anonymous",
    "lesson_view": MARK,
    # Files on their way.
    "cloud_account": EXPLICIT,
    "cloud_settings": EXPLICIT,
    "cloud_object": QUEUE,
    "shop_stock_move": "a history of its own; the number itself is recorded with the size",
    "exchange_upload": CACHE,
    "exchange_installation": "the number of this installation, made once by the program",
}


def _tables() -> set[str]:
    """The tables of the program's own models and associations."""
    return {
        name
        for name, table in Base.metadata.tables.items()
        if not name.startswith("test_") and table is not None
    }


def test_every_table_is_audited_or_named_here(app: FastAPI) -> None:
    models = audited_models()
    audited = {str(m.local_table.name) for m in models}  # type: ignore[attr-defined]
    lists = {
        str(m.relationships[key].secondary.name)  # type: ignore[union-attr]
        for m in models
        for key in linked_lists(m)
    }
    covered = audited | lists
    assert sorted(_tables() - covered - set(UNAUDITED)) == [], "audit it, or say why not"
    assert sorted(set(UNAUDITED) & covered) == [], "audited now: take it off the list"
    assert sorted(set(UNAUDITED) - _tables()) == [], "gone: take it off the list"


# Columns of audited tables that are left out (``__audit_exclude__``).
TECHNICAL = "a mark of the program itself, a cache or what is derived from other columns"
SECRET = "a secret, or what is made of one"
WORDS = "recorded in words by the code that changes it"
EXCLUDED = {
    "athlete": TECHNICAL,
    "user_profile": TECHNICAL,
    "shop_item": TECHNICAL,
    "shop_photo": TECHNICAL,
    "attendance_code": f"{TECHNICAL}; {SECRET}",
    "attendance_device": f"{TECHNICAL}; {SECRET}",
    "attendance_session": WORDS,
    "attention_mark": TECHNICAL,
    "broadcast": f"{TECHNICAL}; {WORDS}",
    "cabinet_message": MESSAGE,
    "club": WORDS,
    "family_invite": SECRET,
    "family_relation": TECHNICAL,
    "helper": "a person in somebody's private list: the names of the fields only",
    "invitation": SECRET,
    "mailbox": f"{SECRET}; {WORDS}",
    "membership": TECHNICAL,
    "membership_discount_group": TECHNICAL,
    "notification_pref": f"{SECRET}; the link itself shows as ``telegram_linked_at``",
    "poll_answer": TECHNICAL,
    "reminder_rule": TECHNICAL,
    "training_session_change": f"{TECHNICAL}; the notice is recorded as ``session_notice``",
    "user": f"{SECRET}; {TECHNICAL}",
}


def test_every_table_with_columns_left_out_is_named_here(app: FastAPI) -> None:
    found = {
        str(m.local_table.name)  # type: ignore[attr-defined]
        for m in audited_models()
        if getattr(m.class_, "__audit_exclude__", None)
    }
    assert found == set(EXCLUDED)


# ---- statements that go past the hook -------------------------------------------------------

RECORDED = "the same function records the change"
CALLER = "its caller records the change"
DEMO = "the demo data of an empty installation"

DIRECT_WRITES = {
    ("modules/cloud/service.py", "retry_errors"): RECORDED,
    ("modules/cloud/sync.py", "_copy_is_there"): QUEUE,
    ("cli.py", "_record_as_stored"): LOG,
    ("core/audit/retention.py", "_remove_chunk"): RECORDED,
    ("core/audit/retention.py", "_delete_named"): CALLER,
    ("core/auth/device_pass.py", "allow"): RECORDED,
    ("core/auth/device_pass.py", "offer"): "requests older than a day; the refusal is recorded",
    ("core/auth/devices.py", "_settle"): CALLER,
    ("core/auth/devices.py", "not_mine"): RECORDED,
    ("core/auth/service.py", "end_answer_links"): CALLER,
    ("core/auth/devices.py", "raise_alarm"): RECORDED,
    ("core/auth/reset_channels.py", "forget_channels"): CALLER,
    ("core/auth/reset.py", "_drop"): CALLER,
    ("core/auth/reset.py", "complete"): RECORDED,
    ("core/auth/service.py", "create_session"): "sessions that ended by themselves",
    ("core/auth/service.py", "drop_session"): CALLER,
    ("core/auth/service.py", "revoke_all"): CALLER,
    ("core/auth/service.py", "cancel_resets"): CALLER,
    ("core/auth/service.py", "clear_lockout"): CALLER,
    ("core/auth/service.py", "begin_try"): "a count; ``record_failure`` writes the wrong answer",
    ("core/auth/service.py", "take_back"): "a count: the answer was right",
    ("core/auth/service.py", "authenticate"): "a count: the try was right",
    ("core/auth/service.py", "clear_tries"): "a count: the sign-in was right",
    ("core/auth/service.py", "forget_answers"): CALLER,
    ("core/auth/sign_in_changes.py", "drop_old"): UNAUDITED["sign_in_change"],
    ("core/auth/sign_in_changes.py", "adopt"): UNAUDITED["sign_in_change"],
    ("core/auth/sign_in_changes.py", "undo"): RECORDED,
    ("core/auth/sign_in_changes.py", "refuse"): UNAUDITED["sign_in_change"],
    ("core/auth/sign_in_changes.py", "vouch"): UNAUDITED["sign_in_change"],
    ("core/auth/twofactor.py", "_store_codes"): CALLER,
    ("core/auth/twofactor.py", "_use_recovery_code"): RECORDED,
    ("core/auth/twofactor.py", "_clear"): CALLER,
    ("core/invitations/service.py", "accept"): RECORDED,
    ("core/watch.py", "_add"): UNAUDITED["access_tally"],
    ("core/watch.py", "_tell"): UNAUDITED["access_tally"],
    ("core/watch.py", "run"): UNAUDITED["access_tally"],
    ("modules/athletes/basket.py", "remove"): UNAUDITED["athlete_basket_item"],
    ("modules/athletes/basket.py", "clear"): UNAUDITED["athlete_basket_item"],
    ("modules/athletes/invite.py", "_apply"): RECORDED,
    ("modules/athletes/seed.py", "_assign_coaches"): DEMO,
    ("modules/athletes/service.py", "set_coaches"): RECORDED,
    ("modules/athletes/sharing.py", "_set_links"): RECORDED,
    ("modules/attention/troubles.py", "_take_back"): QUEUE,
    ("modules/broadcast/engine.py", "claim"): QUEUE,
    ("modules/broadcast/engine.py", "_again"): QUEUE,
    ("modules/broadcast/engine.py", "_take_back"): QUEUE,
    ("modules/cloud/sync.py", "run_sync"): QUEUE,
    ("modules/exchange/service.py", "_finish"): CACHE,
    ("modules/exchange/service.py", "_import_row"): CACHE,
    ("modules/insurance/models.py", "_keep_event"): "the removal of the tournament is recorded",
    ("modules/lessons/service.py", "mark_watched"): MARK,
    ("modules/mail/retention.py", "purge_club"): RECORDED,
    ("modules/mail/service.py", "_pause_letters"): QUEUE,
    ("modules/mail/service.py", "_requeue_after_login_fix"): QUEUE,
    ("modules/mail/service.py", "_take_over"): QUEUE,
    ("modules/mail/service.py", "retry"): RECORDED,
    ("modules/mail/sync.py", "apply_pending"): QUEUE,
    ("modules/mail/sync.py", "send_outbox"): QUEUE,
    ("modules/mail/sync.py", "run_test"): "the answer of a connection test",
    ("modules/notifications/cabinet.py", "on_orders_ready"): QUEUE,
    ("modules/notifications/delivery.py", "_mark_scanned"): TECHNICAL,
    ("modules/notifications/delivery.py", "dispatch"): QUEUE,
    ("modules/notifications/service.py", "mark_all_read"): MARK,
    ("modules/polls/voting.py", "_count"): UNAUDITED["poll_tally"],
    ("modules/shop/cabinet.py", "cancel"): RECORDED,
    ("modules/tags/service.py", "change"): RECORDED,
    ("modules/teams/service.py", "_bind"): RECORDED,
    ("modules/telegram_hub/worker.py", "_claim"): QUEUE,
    ("modules/telegram_hub/worker.py", "_recover"): QUEUE,
    ("modules/telegram_hub/worker.py", "_chat_checks"): QUEUE,
    ("modules/telegram_hub/worker.py", "_check_chat"): QUEUE,
    ("modules/trials/service.py", "sync_conversions"): RECORDED,
}
_VERBS = {"insert", "update", "delete"}


def _direct(call: ast.Call) -> bool:
    """``insert(Model)``, ``Model.__table__.update()``, ``query(...).delete()``,
    ``session.bulk_...`` or a raw statement in ``text(...)``."""
    func = call.func
    if isinstance(func, ast.Name):
        if func.id in _VERBS | {"sqlite_insert", "pg_insert"}:
            return True
        if func.id == "text" and call.args:
            words = ast.unparse(call.args[0]).upper().replace("'", " ").replace('"', " ").split()
            return bool({"INSERT", "UPDATE", "DELETE", "REPLACE"} & set(words))
        return False
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr.startswith("bulk_"):
        return "session" in ast.unparse(func.value) or ast.unparse(func.value) == "db"
    on = ast.unparse(func.value)
    if func.attr in _VERBS and isinstance(func.value, ast.Name) and on in ("sa", "sqlalchemy"):
        return True
    return func.attr in _VERBS and ("query(" in on or on.endswith("__table__"))


def _writes(tree: ast.AST, function: str = "") -> Iterator[tuple[str, ast.Call]]:
    for child in ast.iter_child_nodes(tree):
        inside = function
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            inside = child.name
        if isinstance(child, ast.Call) and _direct(child):
            yield inside, child
        yield from _writes(child, inside)


def _sources() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(ROOT.rglob("*.py")):
        if "migrations" not in path.parts:
            yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_every_direct_write_is_recorded_or_named_here() -> None:
    found = {(where, function) for where, tree in _sources() for function, _ in _writes(tree)}
    assert len(found) > 20  # the scan finds them
    assert sorted(found - set(DIRECT_WRITES)) == [], "call record(), then name it here"
    assert sorted(set(DIRECT_WRITES) - found) == [], "gone: take it off the list"


def test_what_says_it_records_does() -> None:
    """``RECORDED``: the function calls ``record`` (or a wrapper named ``..audit..``)."""
    silent = []
    for where, tree in _sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if DIRECT_WRITES.get((where, node.name)) is not RECORDED:
                continue
            calls = [ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)]
            if not any(c.split(".")[-1] == "record" or "audit" in c for c in calls):
                silent.append(f"{where}:{node.name}")
    assert silent == []


HOOK = "it changes an audited record in the same transaction, which the hook records"
# Who calls a silent write and has no ``record`` near: what tells about it instead.
TOLD_OTHERWISE = {
    ("core/admin/service.py", "update"): HOOK,
    ("core/admin/service.py", "soft_delete"): HOOK,
    ("core/admin/service.py", "set_admin_powers"): HOOK,
    ("core/auth/reset_router.py", "_change_email"): HOOK,
    ("modules/notifications/delivery.py", "_handle_update"): HOOK,
    ("modules/notifications/delivery.py", "_stop"): HOOK,
    ("modules/notifications/service.py", "unlink"): HOOK,
    ("core/auth/twofactor.py", "finish_forced_setup"): "``create_session`` records the sign-in",
    ("core/auth/twofactor_router.py", "login_2fa_cancel"): "the sign-in was not finished",
}


def _records(node: ast.AST) -> bool:
    calls = [ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)]
    return any(c.split(".")[-1] == "record" or "audit" in c for c in calls)


def test_whoever_calls_a_silent_write_records() -> None:
    """``CALLER``: every function that calls it records, or is called by one that does."""
    functions = [
        (where, node)
        for where, tree in _sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]

    def callers(where: str, name: str) -> list[tuple[str, ast.AST]]:
        private = name.startswith("_")  # used inside its own file only
        return [
            (w, node)
            for w, node in functions
            if (w == where or not private)
            and node.name != name
            and any(
                isinstance(c, ast.Call) and ast.unparse(c.func).split(".")[-1] == name
                for c in ast.walk(node)
            )
        ]

    silent = []
    for (where, name), reason in DIRECT_WRITES.items():
        if reason is not CALLER:
            continue
        found = callers(where, name)
        assert found, f"nobody calls {where}:{name}"
        for w, node in found:
            above = callers(w, node.name)  # type: ignore[attr-defined]
            if not _records(node) and not (above and all(_records(n) for _, n in above)):
                silent.append((w, node.name))  # type: ignore[attr-defined]
    assert set(silent) == set(TOLD_OTHERWISE)


def test_a_table_recorded_in_words_has_code_that_records(app: FastAPI) -> None:
    """``EXPLICIT``: some file that works with the table's model writes an entry."""
    names = {str(m.local_table.name): m.class_.__name__ for m in Base.registry.mappers}  # type: ignore[attr-defined]
    trees = [(_names(tree), _records(tree)) for _, tree in _sources()]
    silent = [
        table
        for table, reason in UNAUDITED.items()
        if reason is EXPLICIT
        and not any(records and names.get(table, table) in used for used, records in trees)
    ]
    assert silent == []


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("insert(Athlete)", True),
        ("session.execute(update(Athlete).values(x=1))", True),
        ("sa.delete(Athlete)", True),
        ("Athlete.__table__.update()", True),
        ("session.query(Athlete).filter(a == 1).delete()", True),
        ("session.bulk_save_objects(rows)", True),
        ("session.execute(text('DELETE FROM athlete'))", True),
        ("session.execute(text('SELECT 1'))", False),
        ("values.update(a=1)", False),
        ("repo.update(obj, values)", False),
        ("storage.delete(key)", False),
    ],
)
def test_the_scan_knows_a_direct_write(code: str, expected: bool) -> None:
    assert bool(list(_writes(ast.parse(code)))) is expected


# ---- the one path by which an entry leaves ----------------------------------------------------


def _names(tree: ast.AST) -> set[str]:
    found = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    found |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    return found | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}


def test_only_the_retention_names_the_entries_to_remove() -> None:
    """The database lets an entry go only while ``audit_removal`` names it: one module
    writes that table, and no page and no API runs the removal."""
    writers = {w for w, tree in _sources() if "AuditRemoval" in _names(tree)}
    assert writers <= {"core/models.py", "core/audit/retention.py"} and writers
    raw = {
        w
        for w, tree in _sources()
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and n.value == "audit_removal"
    }
    assert raw == {"core/models.py"}
    runners = {
        w for w, tree in _sources() if {"run_retention", "remove_expired"} & _names(tree)
    } - {"core/audit/retention.py", "core/trash.py"}  # the trash has a job of its own
    assert runners == set()


# ---- the class of an entry --------------------------------------------------------------------

IMPORTANT = {
    # Accounts, rights and the club's settings.
    "user",
    "user_club",
    "invitation",
    "permission_grant",
    "role_grant",
    "module_setting",
    "ui_setting",
    "club_option",
    "club",
    "member_club",
    "portal_link",
    "mailbox_share",
    "helper_share",
    "athlete_share",
    "club_mail",
    "personal_data",
    # The log, the trash and the copies.
    "audit_log",
    "trash",
    "backup",
    "cloud",
    # Money.
    "membership",
    "membership_batch",
    "membership_freeze",
    "membership_payment",
    "membership_plan",
    "membership_payment_details",
    "membership_discount_rule",
    "membership_discount_group",
    "membership_discount_member",
    "expense",
    "expense_category",
    "shop_order",
    # Medical and insurance documents.
    "medical_certificate",
    "medical_certificate_upload",
    "insurance_policy",
    "insurance_policy_upload",
    "restriction",
    # What a family asks the club for.
    "tournament_request",
    # Who sees a child's cabinet.
    "family_invite",
    "family_relation",
}
IMPORTANT_COLUMNS = {
    "athlete": {"consent_given", "consent_date", "consent_doc_key"},
    "trial": {"consent_at", "price"},
    "federation_membership": {"fee_amount", "fee_paid", "fee_paid_on"},
    "tg_chat": {"post_user_ids", "post_roles"},
    "tg_club_settings": {"unlinked_user_ids"},
    "equipment_issue": {"deposit"},
    "shop_item": {"price"},
}
# Entities that sound like money, rights or documents and are ordinary all the same.
_SOUNDS = ("pay", "price", "discount", "expense", "grant", "medical", "insur", "consent", "share")


def test_the_class_of_every_entity(app: FastAPI) -> None:
    known = entities()
    assert {t for t, e in known.items() if e.important} == IMPORTANT
    assert {
        t: set(e.important_fields) for t, e in known.items() if e.important_fields
    } == IMPORTANT_COLUMNS
    for table, entity in known.items():
        assert kinds.is_important(table, "update", {"name": ["a", "b"]}) is entity.important
        always = table not in kinds.ORDINARY_ENTITIES
        assert kinds.is_important(table, "purge", {}) is always
        assert kinds.is_important(table, "export", None) is always
        for column in entity.important_fields:
            assert kinds.is_important(table, "update", {column: [None, "x"]}) is True


def test_a_table_that_sounds_important_is_looked_at(app: FastAPI) -> None:
    missed = {t for t in entities() if any(s in t for s in _SOUNDS)} - IMPORTANT
    assert missed == set(), "mark it important, or change the sound list"


# Columns of ordinary tables that sound like money, rights, consents or secrets.
_COLUMN = re.compile(
    r"fee|price|amount|deposit|cost|paid|pay_|iban|card_|consent|post_|_user_ids$|roles?$"
    r"|rights|permission|level|token|secret|password|totp"
)
ORDINARY_COLUMNS = {
    ("lesson", "level"): "how hard the lesson is",
    ("tournament", "level"): "of the competition: a region, the country",
    ("team_member", "role"): "a role in a team at a competition, not a right",
    ("team_staff", "role"): "a role in a team at a competition, not a right",
    ("trial_link", "token"): "the address of a public form, which the club itself hands out",
}


def test_a_column_that_sounds_important_is_looked_at(app: FastAPI) -> None:
    """Money, rights, consents and secrets inside a table that is ordinary as a whole."""
    known = entities()
    columns = {str(m.local_table.name): set(recorded_columns(m)) for m in audited_models()}  # type: ignore[attr-defined]
    found = set()
    for table in {*known, *columns} - IMPORTANT - kinds.ORDINARY_ENTITIES:
        entity = known.get(table)
        named = columns.get(table, set()) | set(entity.fields if entity else ())
        important = entity.important_fields if entity else frozenset()
        found |= {(table, c) for c in named - important if _COLUMN.search(c)}
    assert sorted(found - set(ORDINARY_COLUMNS)) == [], (
        "name it in important_fields, or say why not"
    )
    assert sorted(set(ORDINARY_COLUMNS) - found) == [], "gone: take it off the list"


@pytest.mark.parametrize("action", ["create", "update", "purge", "delete"])
def test_a_personal_setting_is_ordinary_whatever_is_done(app: FastAPI, action: str) -> None:
    assert kinds.is_important("user_pref", action, {"value": ["dark", None]}) is False


@pytest.mark.parametrize(
    ("action", "important"),
    [
        ("login", True),
        ("login_failed", True),
        ("2fa_disabled", True),
        ("password_change", True),
        ("permission_preset", True),
        ("backup", True),
        ("cloud_settings_changed", True),
        ("export", True),
        ("download", True),
        ("view", True),
        ("print", True),
        ("redact", True),
        ("retention", True),
        ("import", False),
        ("create", False),
        ("restore", False),
        ("approve", False),
        ("mail_send", False),
        ("unknown_action", False),
    ],
)
def test_the_class_of_an_action(app: FastAPI, action: str, important: bool) -> None:
    assert kinds.is_important("tournament", action) is important


def test_a_new_card_is_important_only_with_a_consent(app: FastAPI) -> None:
    empty: dict[str, Any] = {"last_name": [None, "Тест"], "consent_given": [None, False]}
    assert kinds.is_important("athlete", "create", empty) is False
    given = empty | {"consent_given": [None, True]}
    assert kinds.is_important("athlete", "create", given) is True
