"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, money, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "membership",
        "entity.membership",
        values={"price": money()},
        title=owned("membership", "athlete_id", "athlete", "start_date"),
        url=path("/membership/{id}"),
    ),
    AuditEntity(
        "membership_freeze",
        "entity.membership_freeze",
        fields={"membership_id": "entity.membership", "reason": "membership.freeze.field.reason"},
        title=owned("membership_freeze", "membership_id", "membership", "start_date"),
    ),
    AuditEntity(
        "membership_payment",
        "entity.membership_payment",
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
        fields={
            "duration_months": "membership.field.duration_months",
            "sessions_count": "membership.field.sessions_count",
            "counts_private": "membership.plans.counts_private",
        },
        values={"price": money()},
        title=named("membership_plan", "name"),
    ),
]
