from __future__ import annotations

from pydantic import BaseModel, Field


class ContactPerson(BaseModel):
    name: str = Field(default="", max_length=300)
    role: str = Field(default="", max_length=300)
    phone: str = Field(default="", max_length=100)


class ClubInfoIn(BaseModel):
    """Full replacement of the club page (administrators only)."""

    name: str = Field(max_length=300)
    about: str = Field(default="", max_length=30000)
    history: str = Field(default="", max_length=30000)
    address: str = Field(default="", max_length=600)
    phone: str = Field(default="", max_length=100)
    phone2: str = Field(default="", max_length=100)
    email: str = Field(default="", max_length=300)
    website: str = Field(default="", max_length=600)
    telegram: str = Field(default="", max_length=600)
    instagram: str = Field(default="", max_length=600)
    facebook: str = Field(default="", max_length=600)
    youtube: str = Field(default="", max_length=600)
    viber: str = Field(default="", max_length=100)
    contacts: list[ContactPerson] = Field(default_factory=list, max_length=50)


class ClubInfoOut(BaseModel):
    name: str
    about: str
    history: str
    address: str
    phone: str
    phone2: str
    email: str
    website: str
    telegram: str
    instagram: str
    facebook: str
    youtube: str
    viber: str
    contacts: list[ContactPerson]
    can_edit: bool
