from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class AdminContactIn(BaseModel):
    subject: str = ""
    text: str = ""


class AdminContactOut(BaseModel):
    # "sent": stored; the administrator reads it in the program (nothing is mailed).
    status: Literal["sent"]
