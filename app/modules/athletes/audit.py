"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from typing import Any

from app.core.audit.describe import Summary, contact_summary
from app.core.audit.labels import AuditEntity, choice, joined, named, number, owned, path
from app.core.contact_ways import WAY_LABELS
from app.core.i18n import Translator

_ATHLETE = named("athlete", "last_name", "first_name")
_KG = number("admin.audit.unit.kg")


def _shared_fields(t: Translator, value: Any) -> str | None:
    """The fields a share shows, by the labels of their report columns."""
    from app.core.modules.registry import registry
    from app.core.reports import EXTENSION_POINT, DatasetExtension
    from app.modules.athletes.reports import DATASET
    from app.modules.athletes.sharing import FULL_NAME

    if isinstance(value, str):  # the column itself: comma-separated keys
        value = [k for k in value.split(",") if k]
    if not isinstance(value, list | tuple):
        return None
    columns = [FULL_NAME, *DATASET.columns]
    for _module, ext in registry.extensions(EXTENSION_POINT):
        if isinstance(ext, DatasetExtension) and ext.dataset == DATASET.key:
            columns += ext.columns
    labels = {c.key: c.label_key for c in columns}
    words = [t.gettext(labels[k]) if k in labels and t.has(labels[k]) else str(k) for k in value]
    return ", ".join(words) or None


def _matched_by(t: Translator, value: Any) -> str | None:
    if not isinstance(value, list | tuple):
        return None
    return ", ".join(t.gettext(f"athletes.duplicate.by.{v}") for v in value)


def _summary(t: Translator, entry: Any) -> Any:
    """«Це інша людина» said to the warning about a possible duplicate; a contact saved
    to a phone."""
    if entry.action != "duplicate_confirmed":
        return contact_summary(t, entry)
    kind, _, change = (entry.summary or "").partition(":")
    url = f"/changes/{change}" if kind == "change_request" and change else None
    return Summary(t.gettext("athletes.duplicate.audit.summary"), url=url)


def _bulk_action(t: Translator, value: Any) -> str | None:
    """The name of the action, also of one whose module is switched off now."""
    from app.core.modules.registry import registry
    from app.modules.athletes.extensions import BULK_ACTIONS

    found = next((a for _m, a in registry.extensions(BULK_ACTIONS) if a.key == value), None)
    return t.gettext(found.label_key) if found is not None else None


def _bulk_summary(t: Translator, entry: Any) -> Any:
    """«Змінити групу: Діти 7-10 (20 спортсменів)»; the entry of a request leads to it."""
    changes = entry.changes or {}

    def value(column: str) -> Any:
        change = changes.get(column)
        return change[1] if isinstance(change, list | tuple) and len(change) == 2 else None

    if value("batch_action") is None:
        return None
    kind, _, request_id = (entry.summary or "").partition(":")
    is_request = kind == "change_request" and bool(request_id)
    count = len(value("athletes") or []) if is_request else int(value("batch_count") or 0)
    text = t.gettext(
        "athletes.bulk.audit.summary",
        action=_bulk_action(t, value("batch_action")) or value("batch_action"),
        target=value("batch_target") or "",
        count=t.ngettext("athletes.list.count", count),
    )
    return Summary(text, url=f"/changes/{request_id}" if is_request else None)


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "athlete_batch",
        "entity.athlete_batch",
        fields={
            "batch_action": "athletes.bulk.field.batch_action",
            "batch_target": "athletes.bulk.field.batch_target",
            "batch_count": "athletes.bulk.field.batch_count",
            "batch_skipped": "athletes.bulk.field.batch_skipped",
            "athletes": "athletes.bulk.field.athletes",
        },
        values={"batch_action": _bulk_action},
        refs={"athletes": "athlete"},
        lists=frozenset({"athletes"}),
        summary=_bulk_summary,
    ),
    AuditEntity(
        "athlete",
        "entity.athlete",
        important_fields=frozenset({"consent_given", "consent_date", "consent_doc_key"}),
        fields={
            "consent_doc_key": "athletes.field.consent_doc_key",
            "current_weight_kg": "athletes.field.current_weight",
            "duplicate_of": "athletes.duplicate.audit.of",
            "duplicate_by": "athletes.duplicate.audit.by",
        },
        values={
            "sex": choice("athletes.sex."),
            "status": choice("athletes.status."),
            "id_doc_type": choice("athletes.id_doc_type."),
            "current_weight_kg": _KG,
            "duplicate_by": _matched_by,
            "contact_ways": joined(choice(WAY_LABELS)),
        },
        title=_ATHLETE,
        url=path("/athletes/{id}"),
        refs={"duplicate_of": "athlete"},
        lists=frozenset({"duplicate_of", "duplicate_by"}),
        summary=_summary,
    ),
    AuditEntity(
        "athlete_parent",
        "entity.athlete_parent",
        fields={
            "relation": "athletes.parents.relation",
            "telegram": "athletes.parents.telegram",
            "contact_ways": "athletes.field.contact_ways",
            "verified_at": "athletes.field.verified_at",
            "verified_by": "athletes.field.verified_by",
        },
        values={
            "relation": choice("athletes.parents.relation."),
            "contact_ways": joined(choice(WAY_LABELS)),
        },
        title=owned("athlete_parent", "athlete_id", "athlete", "name"),
        refs={"verified_by": "user"},
        summary=contact_summary,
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
        important=True,
        fields={
            "from_member_club_id": "athletes.sharing.from_club",
            "all_athletes": "athletes.field.all_athletes",
            "fields": "athletes.sharing.fields",
            "expires_on": "athletes.sharing.expires_on",
            "targets": "athletes.audit.field.targets",
            "athletes": "athletes.sharing.athletes",
        },
        values={"fields": _shared_fields},
        title=named("athlete_share", "title"),
        url=path("/sharing/{id}"),
        refs={"targets": "member_club", "athletes": "athlete"},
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
        important=True,
        fields={
            "short_name": "athletes.clubs.short_name",
            "city": "athletes.clubs.city",
            "coaches": "athletes.audit.field.coaches",
        },
        refs={"coaches": "user"},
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
