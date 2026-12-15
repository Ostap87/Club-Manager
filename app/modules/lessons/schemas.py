"""API schemas of the lessons module."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class LessonOut(BaseModel):
    id: str
    title: str
    description: str | None
    url: str = Field(description="The canonical link; open it in a new tab")
    provider: str = Field(description="youtube | drive")
    section_id: str | None
    discipline_id: str | None
    level: str | None = Field(description="beginner | advanced | competitor, or null")
    duration_min: int | None
    sort_order: int
    audience: str = Field(description="all | club | group")
    audience_id: str | None
    is_active: bool
    created_at: datetime


class StaffLessonOut(LessonOut):
    watched: int = Field(description="Athletes whose cabinet marked it as watched (not who)")
    can_manage: bool = Field(description="The caller may change it")


class LessonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    url: str = Field(description="https link to YouTube or Google Drive")
    target: str = Field(description='"all" (administrators) or "<kind>:<id>", e.g. "group:01H..."')
    description: str | None = None
    section_id: str | None = None
    discipline_id: str | None = None
    level: str | None = None
    duration_min: int | None = None
    sort_order: int | None = None


class LessonPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    url: str | None = None
    target: str | None = None
    description: str | None = None
    section_id: str | None = None
    discipline_id: str | None = None
    level: str | None = None
    duration_min: int | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class SectionOut(BaseModel):
    id: str
    name: str
    sort_order: int
    is_active: bool
    can_manage: bool = Field(
        description="The caller may rename, reorder and take it off: an administrator, "
        "or a coach while every lesson in it is the coach's to change"
    )


class SectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    sort_order: int | None = None


class SectionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class BulkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(
        description='One lesson per line: "title | link | section"; at most 200 lines '
        "and 100 000 characters"
    )
    target: str = Field(description="Whom all the lessons are for, as in LessonIn")


class BulkLineOut(BaseModel):
    line: int
    title: str = Field(description="As it will be kept; of a refused line, cut when very long")
    url: str = Field(description="The canonical link; of a refused line, what was pasted (cut)")
    section: str
    new_section: bool
    error: str | None = Field(description="Why the line is refused (a message key), or null")


class BulkOut(BaseModel):
    rows: list[BulkLineOut]
    created: int = Field(description="Lessons created (0 with dry_run)")


class AudienceOptionOut(BaseModel):
    target: str
    name: str


class AudienceOut(BaseModel):
    kind: str
    options: list[AudienceOptionOut]


class MyLessonOut(BaseModel):
    id: str
    title: str
    description: str | None
    url: str
    provider: str
    section: str | None
    level: str | None
    duration_min: int | None
    watched: bool = Field(description="The caller marked it as watched for this athlete")
