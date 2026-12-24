"""The lock that puts the marks of a member club in order: on PostgreSQL the row of the
member club, locked so that rows which refer to it (a new athlete, a new sheet) are not
held up; on SQLite nothing in the statement (``savepoint`` has the write lock)."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql, sqlite

from app.modules.attendance.service import marks_lock


def test_the_lock_does_not_block_rows_that_refer_to_the_member_club() -> None:
    held = str(marks_lock("M1").compile(dialect=postgresql.dialect()))
    assert held.rstrip().endswith("FOR NO KEY UPDATE")
    assert "FOR " not in str(marks_lock("M1").compile(dialect=sqlite.dialect()))
