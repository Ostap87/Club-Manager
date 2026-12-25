"""API schemas of the relationships between athletes."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

CHOICE = "father | mother | guardian | child | ward | sibling | relative"


class RelativeOut(BaseModel):
    id: str
    athlete_id: str = Field(description="Whose list it is")
    other_id: str
    other_name: str
    word: str = Field(description="Who the other one is, in words")
    kind: str = Field(description="father | mother | guardian | parent | sibling | relative")
    other_is_child: bool = Field(description="Of a parent's relation: the other is the child")
    status: str = Field(description="waiting (for the staff) | confirmed")
    member_club: str | None
    disciplines: list[str]
    may_end: bool


class StaffRelativeOut(RelativeOut):
    asked_name: str
    agreed_name: str
    gives_access: bool = Field(
        description="Confirmed, it gives the parent's own account the child's cabinet"
    )
    access: str = Field(description="open | closed (by the staff) | no_account | empty")
    may_answer: bool = Field(description="It waits, and you may confirm or decline it")
    waits_for: str = Field(description="Who confirms it instead of you (a message key) | empty")
    needs_documents: bool = Field(description="Confirm it with `documents`")
    documents_seen: bool
    problem: str | None = Field(description="Why it cannot be confirmed (a message key)")
    child_alone: bool = Field(description="A child under 18 spoke by an own account, no parent")
    doubt: bool = Field(description="Confirmed, but the cards no longer allow it")


class FamilyOut(BaseModel):
    choices: list[str] = Field(description=f"Who the other person can be called: {CHOICE}")
    relatives: list[RelativeOut]


class InviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: str = Field(description=f"Who the other person is to the athlete: {CHOICE}")


class InviteOut(BaseModel):
    url: str = Field(description="What the QR code says; given once")
    expires_at: datetime


class CodeIn(BaseModel):
    # Any QR code there is: a foreign one is an answer in words, not an error of the request.
    code: str = Field(max_length=8000, description="What the QR code says")


class ReadOut(BaseModel):
    result: str = Field(description="found | unknown")
    tone: str
    name: str = ""
    message: str
    training: str = ""
    notice: str = ""
    href: str | None = Field(default=None, description="The page with the question")


class PersonOut(BaseModel):
    id: str
    name: str


class OfferOut(BaseModel):
    asker_name: str
    word: str = Field(description="Who the asker would be to you, in words")
    expires_at: datetime
    athletes: list[PersonOut] = Field(description="Of your cabinet, about whom it can be")
    problem: str | None = Field(description="Why it can be about nobody (a message key)")


class AnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(max_length=8000)
    agree: bool
    athlete_id: str = Field(default="", max_length=26, description="From `athletes`")


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checked: bool = Field(
        default=False, description="A guardian less than 16 years older: the documents were seen"
    )
    documents: bool = Field(
        default=False,
        description="The administrator saw the documents: asked for a parent or a guardian when "
        "the club has them confirmed by an administrator only. Kept: that it was said, by whom "
        "and when; nothing of the documents",
    )


class CreateIn(ConfirmIn):
    other_id: str = Field(max_length=26)
    choice: str = Field(description=f"Who the other one is to the athlete: {CHOICE}")


class StaffFamilyOut(BaseModel):
    can_edit: bool = Field(description="You may write a relation down")
    relatives: list[StaffRelativeOut]
