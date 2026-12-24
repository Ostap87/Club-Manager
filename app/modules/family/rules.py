"""Who can be whom: the rules by the cards of the two people (no I/O).

They stop jokes ("my friend is my father"), not lies: whether it is true is for the staff
to say. A parent is an adult and at least 16 years older than the child; so two people
under 18 can only be a brother, a sister or another relative. A guardian is an adult; a
smaller difference of age needs a word of the staff."""

from __future__ import annotations

from datetime import date
from typing import Protocol

from app.modules.athletes.domain import ADULT_AGE, age_on

PARENT_GAP = 16

FATHER, MOTHER, GUARDIAN, PARENT = "father", "mother", "guardian", "parent"
SIBLING, RELATIVE = "sibling", "relative"
CHILD, WARD = "child", "ward"

# What a relation is stored as. ``parent``: a father or a mother whose card has no sex.
PARENTAL = (FATHER, MOTHER, GUARDIAN, PARENT)
KINDS = (*PARENTAL, SIBLING, RELATIVE)
# What a person says the other one is.
CHOICES = (FATHER, MOTHER, GUARDIAN, CHILD, WARD, SIBLING, RELATIVE)
DOWNWARD = (CHILD, WARD)  # the one who asks is the parent

GUARDIAN_GAP = "family.error.guardian_gap"  # the one error the staff's tick answers


class Person(Protocol):
    @property
    def birth_date(self) -> date: ...

    @property
    def sex(self) -> str | None: ...


def kind_of(choice: str, asker: Person) -> str:
    """The stored kind of "the other one is my ``choice``"."""
    if choice == WARD:
        return GUARDIAN
    if choice == CHILD:
        return {"male": FATHER, "female": MOTHER}.get(asker.sex or "", PARENT)
    return choice


def is_adult(p: Person, today: date) -> bool:
    return age_on(p.birth_date, today) >= ADULT_AGE


def choices_for(asker: Person, today: date) -> tuple[str, ...]:
    """What the person may say: nobody under 18 has a child."""
    if is_adult(asker, today):
        return CHOICES
    return tuple(c for c in CHOICES if c not in DOWNWARD)


def problem(kind: str, child: Person, parent: Person, today: date) -> str | None:
    """Why the two cannot be this to each other (a message key); None when they can. For a
    brother, a sister and a relative the order does not matter."""
    if kind not in KINDS:
        return "family.error.choice"
    if kind not in PARENTAL:
        return None
    if not is_adult(parent, today):
        return "family.error.parent_minor"
    if (kind, parent.sex) in ((FATHER, "female"), (MOTHER, "male")):
        return "family.error.sex"
    if age_on(parent.birth_date, child.birth_date) < PARENT_GAP:
        return GUARDIAN_GAP if kind == GUARDIAN else "family.error.gap"
    return None


def word(kind: str, *, of_child: bool, sex: str | None) -> str:
    """The message key of what somebody is in a relation. ``of_child``: it is the child of
    a parent's relation; ``sex``: of the one who is named."""
    if kind in PARENTAL:
        if not of_child:
            return f"family.word.{kind}"
        base = WARD if kind == GUARDIAN else CHILD
    else:
        base = kind
    return f"family.word.{base}" + (f".{sex}" if sex in ("male", "female") else "")
