"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, named, number, owned, path

_ATHLETE = named("athlete", "last_name", "first_name")
_KG = number("admin.audit.unit.kg")

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "athlete",
        "entity.athlete",
        fields={
            "consent_doc_key": "athletes.field.consent_doc_key",
            "current_weight_kg": "athletes.field.current_weight",
        },
        values={
            "sex": choice("athletes.sex."),
            "status": choice("athletes.status."),
            "id_doc_type": choice("athletes.id_doc_type."),
            "current_weight_kg": _KG,
        },
        title=_ATHLETE,
        url=path("/athletes/{id}"),
    ),
    AuditEntity(
        "athlete_parent",
        "entity.athlete_parent",
        fields={
            "relation": "athletes.parents.relation",
            "telegram": "athletes.parents.telegram",
            "verified_at": "athletes.field.verified_at",
            "verified_by": "athletes.field.verified_by",
        },
        values={"relation": choice("athletes.parents.relation.")},
        title=owned("athlete_parent", "athlete_id", "athlete", "name"),
        refs={"verified_by": "user"},
    ),
    AuditEntity(
        "athlete_weight",
        "entity.athlete_weight",
        values={"weight_kg": _KG},
        title=owned("athlete_weight", "athlete_id", "athlete", "measured_on"),
    ),
    AuditEntity(
        "athlete_share",
        "entity.athlete_share",
        fields={
            "from_member_club_id": "athletes.sharing.from_club",
            "all_athletes": "athletes.field.all_athletes",
            "fields": "athletes.sharing.fields",
            "expires_on": "athletes.sharing.expires_on",
        },
        title=named("athlete_share", "title"),
        url=path("/sharing/{id}"),
    ),
    AuditEntity(
        "discipline",
        "entity.discipline",
        fields={"attire": "athletes.disciplines.attire", "parent_id": "athletes.field.parent_id"},
        values={"attire": choice("athletes.attire.")},
    ),
    AuditEntity(
        "member_club",
        "entity.member_club",
        fields={"short_name": "athletes.clubs.short_name", "city": "athletes.clubs.city"},
    ),
    AuditEntity(
        "age_group",
        "entity.age_group",
        fields={
            "min_age": "athletes.age_groups.min_age",
            "max_age": "athletes.age_groups.max_age",
        },
    ),
]
