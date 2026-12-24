"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from typing import Any

from sqlalchemy.orm import Session

from app.core.audit.describe import Summary
from app.core.audit.labels import (
    AuditEntity,
    choice,
    money,
    named,
    number,
    owned,
    path,
    record_title,
)
from app.core.i18n import Translator
from app.modules.membership.models import DiscountGroup, DiscountMember
from app.modules.membership.payment_details import grouped, shown_purpose

_joined_person = owned("membership_discount_member", "athlete_id", "athlete")
_group_name = named("membership_discount_group", "name")


def group_title(session: Session, entity_id: str) -> str | None:
    """The name; of the discount of a family also whose it is: they all have one name."""
    name, group = _group_name(session, entity_id), session.get(DiscountGroup, entity_id)
    if group is None or group.percent is None:
        return name
    people = [record_title(session, "athlete", i) for i in group.athlete_ids]
    return " · ".join(p for p in (name, ", ".join(sorted(p for p in people if p))) if p) or None


def _joined_to(session: Session, entity_id: str) -> str | None:
    row = session.get(DiscountMember, entity_id)
    return _group_name(session, row.group_id) if row is not None else None


def _member(session: Session, entity_id: str) -> str | None:
    """«<athlete> · <family or group>»: adding and removing both say where."""
    parts = (_joined_person(session, entity_id), _joined_to(session, entity_id))
    return " · ".join(p for p in parts if p) or None


def _renewed(t: Translator, entry: Any) -> Any:
    """«Продовжено абонементів: 20»; the entry of a request leads to it."""
    changes = entry.changes or {}

    def value(column: str) -> Any:
        change = changes.get(column)
        return change[1] if isinstance(change, list | tuple) and len(change) == 2 else None

    kind, _, request_id = (entry.summary or "").partition(":")
    if kind == "change_request" and request_id:
        n = len(value("athletes") or [])
        return Summary(
            t.gettext("membership.renewals.audit.request", n=n), url=f"/changes/{request_id}"
        )
    if value("batch_count") is None:
        return None
    return Summary(t.gettext("membership.renewals.audit.made", n=value("batch_count")))


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "membership_batch",
        "entity.membership_batch",
        important=True,
        fields={
            f: f"membership.renewals.field.{f}"
            for f in ("batch_count", "batch_skipped", "athletes")
        },
        refs={"athletes": "athlete"},
        lists=frozenset({"athletes"}),
        summary=_renewed,
    ),
    AuditEntity(
        "membership",
        "entity.membership",
        important=True,
        values={
            "price": money(),
            "base_price": money(),
            "discount_amount": money(),
            "discount_percent": number(),
        },
        title=owned("membership", "athlete_id", "athlete", "start_date"),
        url=path("/membership/{id}"),
    ),
    AuditEntity(
        "membership_freeze",
        "entity.membership_freeze",
        important=True,
        fields={"membership_id": "entity.membership", "reason": "membership.freeze.field.reason"},
        title=owned("membership_freeze", "membership_id", "membership", "start_date"),
    ),
    AuditEntity(
        "membership_payment",
        "entity.membership_payment",
        important=True,
        fields={
            "membership_id": "entity.membership",
            "paid_on": "membership.payment.paid_on",
            "amount": "membership.payment.amount",
            "method": "membership.payment.method",
        },
        values={"amount": money(), "method": choice("membership.method.")},
        title=owned("membership_payment", "athlete_id", "athlete", "paid_on"),
    ),
    AuditEntity(
        "membership_plan",
        "entity.membership_plan",
        important=True,
        fields={
            "duration_months": "membership.field.duration_months",
            "sessions_count": "membership.field.sessions_count",
            "counts_private": "membership.plans.counts_private",
        },
        values={"price": money()},
        title=named("membership_plan", "name"),
    ),
    AuditEntity(
        "membership_payment_details",
        "entity.membership_payment_details",
        important=True,
        fields={
            f: f"membership.pay.field.{f}"
            for f in (
                "recipient",
                "iban",
                "tax_code",
                "bank",
                "purpose",
                "card_number",
                "pay_url",
                "note",
            )
        },
        values={
            "iban": lambda _t, v: grouped(v) or None,
            "card_number": lambda _t, v: grouped(v) or None,
            "purpose": lambda t, v: shown_purpose(v, t) or None,
        },
        title=owned("membership_payment_details", "member_club_id", "member_club"),
        url=path("/admin/payment-details?id={id}"),
    ),
    AuditEntity(
        "membership_discount_rule",
        "entity.membership_discount_rule",
        important=True,
        fields={
            f: f"membership.discount.field.{f}"
            for f in (
                "name",
                "basis",
                "min_people",
                "kind",
                "value",
                "currency",
                "plan_ids",
                "starts_on",
                "ends_on",
            )
        }
        | {"is_active": "membership.discount.active"},
        values={
            "basis": choice("membership.discount.basis."),
            "kind": choice("membership.discount.kind_name."),
            "value": money(),
        },
        title=named("membership_discount_rule", "name"),
        refs={"plan_ids": "membership_plan"},
        lists=frozenset({"plan_ids"}),
    ),
    AuditEntity(
        "membership_discount_group",
        "entity.membership_discount_group",
        important=True,
        fields={
            "name": "membership.discount.field.name",
            "basis": "membership.discount.field.basis",
            "percent": "membership.field.discount_percent",
        },
        values={"basis": choice("membership.discount.basis."), "percent": number()},
        title=group_title,
        url=path("/admin/membership-discounts/groups/{id}"),
    ),
    AuditEntity(
        "membership_discount_member",
        "entity.membership_discount_member",
        important=True,
        fields={"group_id": "entity.membership_discount_group"},
        title=_member,
    ),
]
