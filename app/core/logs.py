"""One format for everything the server writes to its log.

The program's own lines, uvicorn's messages and its access log all begin with the date, the
time and the offset from UTC: a container usually runs in UTC, a club's computer does not.
Only the formatters are set here. The filters that keep tokens and personal data out of the
access log (``app.core.web.log_mask``, ``app.core.invitations.links`` and the modules')
stand on the loggers and work as before.
"""

from __future__ import annotations

import logging

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S%z"


def configure_logging(*, debug: bool) -> None:
    """Called when the application is made. uvicorn has set up its own loggers by then; run
    in another way (tests, a script) they have no handlers and nothing is changed there."""
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(level=level, format=FORMAT, datefmt=DATE_FORMAT)
    formatter = logging.Formatter(FORMAT, DATE_FORMAT)
    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)
    # APScheduler writes two lines about every run, each minute; ``app.core.jobs`` says what
    # is worth knowing. A run that was missed or failed is a warning or an error there too.
    logging.getLogger("apscheduler.executors").setLevel(level if debug else logging.WARNING)
