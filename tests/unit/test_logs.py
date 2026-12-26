"""The format of the server log (``app.core.logs``) and what the jobs write into it."""

from __future__ import annotations

import copy
import logging
import logging.config
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from uvicorn.config import LOGGING_CONFIG

from app.core import jobs
from app.core.invitations.links import install_log_mask
from app.core.logs import configure_logging
from app.core.web.log_mask import install_query_mask
from tests.conftest import make_settings

DATED = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d{4} [A-Z]+ [\w.]+: ")
NAMES = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "apscheduler.executors")


@contextmanager
def as_in_uvicorn() -> Iterator[None]:
    """The loggers as uvicorn leaves them before it makes the application."""
    found = [logging.getLogger(name) for name in NAMES]
    kept = [(x, x.level, x.handlers[:], x.filters[:], x.propagate) for x in found]
    logging.getLogger().handlers[:] = []
    logging.config.dictConfig(copy.deepcopy(LOGGING_CONFIG))
    try:
        yield
    finally:
        for x, level, handlers, filters, propagate in kept:
            x.setLevel(level)
            x.handlers[:], x.filters[:], x.propagate = handlers, filters, propagate


def test_every_line_has_the_date_and_the_time(capsys: pytest.CaptureFixture[str]) -> None:
    line = '%s - "%s %s HTTP/%s" %d'
    with as_in_uvicorn():
        configure_logging(debug=False)
        install_log_mask()
        install_query_mask()
        logging.getLogger("scm.jobs").info("ours")
        logging.getLogger("uvicorn.error").info("Application startup complete.")
        access = logging.getLogger("uvicorn.access")
        access.info(line, "127.0.0.1:5000", "GET", "/invite/made-up-token", "1.1", 200)
        access.info(line, "127.0.0.1:5000", "GET", "/athletes?q=Somebody", "1.1", 200)
    captured = capsys.readouterr()
    lines = [*captured.err.splitlines(), *captured.out.splitlines()]
    assert len(lines) == 4 and all(DATED.match(x) for x in lines), lines
    assert lines[0].endswith(" INFO scm.jobs: ours")
    assert lines[1].endswith(" INFO uvicorn.error: Application startup complete.")
    # The masks of the access log work as before.
    assert lines[2].endswith('uvicorn.access: 127.0.0.1:5000 - "GET /invite/*** HTTP/1.1" 200')
    assert lines[3].endswith('"GET /athletes?q=*** HTTP/1.1" 200')


def test_the_scheduler_itself_tells_only_of_trouble(capsys: pytest.CaptureFixture[str]) -> None:
    runs = logging.getLogger("apscheduler.executors.default")
    with as_in_uvicorn():
        configure_logging(debug=False)
        runs.info("Running job")
        runs.warning("Run time of job was missed")
        assert "Running" not in (err := capsys.readouterr().err) and "missed" in err
        configure_logging(debug=True)
        assert runs.isEnabledFor(logging.INFO)


def test_a_quiet_run_of_a_frequent_job_is_a_detail(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> None:
        raise RuntimeError

    settings = make_settings(tmp_path)
    often = jobs.ScheduledJob("t.often", lambda: None, {"minute": "*/2"})
    bad = jobs.ScheduledJob("t.bad", boom, {"minute": "*"})
    night = jobs.ScheduledJob("t.night", lambda: None, {"hour": 4, "minute": 0})
    with caplog.at_level(logging.DEBUG, logger="scm.jobs"):
        for job in (often, often, bad, night):  # the second run of a moment is skipped
            jobs.run_job(settings, job)
    levels = [(r.args[0], r.levelname) for r in caplog.records if isinstance(r.args, tuple)]
    assert levels == [
        ("t.often", "DEBUG"),
        ("t.often", "DEBUG"),
        ("t.bad", "ERROR"),
        ("t.night", "INFO"),
    ]
