from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class AdminContactIn(BaseModel):
    subject: str = ""
    text: str = ""


class AdminContactOut(BaseModel):
    # "sent": the letter went; "failed": it is kept, the mail did not take it now.
    status: Literal["sent", "failed"]
