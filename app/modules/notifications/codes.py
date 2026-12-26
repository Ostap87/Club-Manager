"""One-time codes a person sends to the bot (``/start CODE``) to connect a chat.

Two modules make them: this one (a user's own notifications, ``NotificationPref``) and the
Telegram module (an athlete, guardian or helper, ``TgLinkCode``). Both use :func:`new_code`;
a code is known by the table that holds it, not by its look. Codes made by earlier versions
(8 hex digits, or ``T`` and 8 hex digits) are read by the same :func:`read_code`.

:data:`tries` counts the codes nobody knew, per chat, for the poll loop.
"""

from __future__ import annotations

import base64
import secrets
import threading
from datetime import datetime, timedelta

CODE_BYTES = 10  # 80 bits
CODE_LENGTH = 16  # what they take in base32, and what both columns hold

# Letters and digits a person may mix up. A new code has no 0, 1 or 8 (earlier ones do).
_ALIKE = str.maketrans("018", "OIB")

MAX_TRIES = 5
TRIES_WINDOW = timedelta(hours=1)
TRIES_PAUSE = timedelta(minutes=10)
MAX_CHATS = 10_000


def new_code() -> str:
    """80 random bits as 16 characters A-Z, 2-7: valid in a ``t.me/bot?start=`` link and
    the same in capital and small letters, so it can also be dictated and typed."""
    return base64.b32encode(secrets.token_bytes(CODE_BYTES)).decode("ascii")


def read_code(text: str) -> str:
    """The code as it is stored: typed in small letters, in groups of four (as the pages
    show it), with spaces or hyphens."""
    code = "".join(c for c in text.upper() if c.isalnum())
    return code.translate(_ALIKE) if len(code) == CODE_LENGTH else code


class CodeTries:
    """Unknown codes of each chat. After ``MAX_TRIES`` in ``TRIES_WINDOW`` the chat's codes
    are not looked up for ``TRIES_PAUSE``.

    Counted in the memory of the process: the poll job is run by one worker at a time and
    the application is started with one. A restart forgets the count; with several workers
    each has its own."""

    def __init__(self) -> None:
        self._chats: dict[int, tuple[int, datetime]] = {}  # tries, when they are forgotten
        self._lock = threading.Lock()

    def paused(self, chat_id: int, now: datetime) -> bool:
        with self._lock:
            count, until = self._chats.get(chat_id, (0, now))
            return count >= MAX_TRIES and now < until

    def wrong(self, chat_id: int, now: datetime) -> bool:
        """Count an unknown code; True when it was the last one before the pause."""
        with self._lock:
            self._chats = {c: v for c, v in self._chats.items() if now < v[1]}
            count, until = self._chats.pop(chat_id, (0, now + TRIES_WINDOW))
            count += 1
            last = count >= MAX_TRIES
            while len(self._chats) >= MAX_CHATS:
                del self._chats[next(iter(self._chats))]
            self._chats[chat_id] = (count, now + TRIES_PAUSE if last else until)
            return last

    def reset(self) -> None:
        with self._lock:
            self._chats.clear()


tries = CodeTries()
