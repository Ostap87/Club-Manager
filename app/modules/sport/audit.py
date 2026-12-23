"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, joined, named, number

_KG = number("admin.audit.unit.kg")

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "federation",
        "entity.federation",
        fields={
            "disciplines": "sport.federations.disciplines",
            "rank_scales": "sport.federations.rank_scales",
        },
        values={"scope": choice("sport.scope."), "rank_scales": joined(choice("sport.scale."))},
        title=named("federation", "name"),
    ),
    AuditEntity(
        "federation_membership",
        "entity.federation_membership",
        important_fields=frozenset({"fee_amount", "fee_paid", "fee_paid_on"}),
        title=named("federation_membership", "member_number"),
    ),
    AuditEntity(
        "sport_rank",
        "entity.sport_rank",
        values={"scale": choice("sport.scale.")},
        title=named("sport_rank", "name"),
    ),
    AuditEntity(
        "weight_category",
        "entity.weight_category",
        values={"min_kg": _KG, "max_kg": _KG},
        title=named("weight_category", "name"),
    ),
]
