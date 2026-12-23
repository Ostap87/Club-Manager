"""Core's own entities in the change log (settings specification 4.5): the users and
their access, the club's settings, and the explicit entries core writes (a backup, the
deleted records, the log's own export). Their section is «Користувачі й доступ»."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.audit.labels import (
    AuditEntity,
    Formatter,
    choice,
    load,
    named,
    number,
    path,
    titled,
)
from app.core.i18n import Translator


def _in_words(_t: Translator, e: Any) -> Any:
    """The summary was written as a sentence: shown as it is."""
    from app.core.audit.describe import Summary  # it imports this module

    return Summary(e.summary) if e.summary else None


def _module_label(t: Translator, value: Any) -> str | None:
    from app.core.modules.registry import registry

    spec = registry.get(str(value))
    return t.gettext(spec.label_key) if spec is not None else None


def _resource_label(t: Translator, value: Any) -> str | None:
    from app.core.rbac.permissions import resources

    res = resources.get(str(value))
    return t.gettext(res.label_key) if res is not None and t.has(res.label_key) else None


def _option_title(session: Session, entity_id: str) -> str | None:
    """A club's setting is named by its label (``Налаштування: Часовий пояс``)."""
    from app.core.config import get_settings
    from app.core.i18n import get_translator
    from app.core.options import declared

    obj = load(session, "club_option", entity_id)
    key = getattr(obj, "key", None)
    found = declared().get(key) if key else None
    if found is None:
        return key
    return get_translator(get_settings().default_locale).gettext(found.option.label_key)


def _preset_label(t: Translator, value: Any) -> str | None:
    key = f"admin.presets.{value}"
    return t.gettext(key) if value and t.has(key) else None


def _logo(t: Translator, value: Any) -> str | None:
    """A logo's version (a hash) is no word: there was an own logo."""
    return t.gettext("admin.audit.value.logo") if value else None


def _membership_title(session: Session, entity_id: str) -> str | None:
    """A club membership is named by its person."""
    user_id = entity_id.split(":", 1)[0]
    user = load(session, "user", user_id)
    return getattr(user, "display_name", None)


_ROLE: Formatter = choice("role.")
_LEVEL: Formatter = choice("level.")

USER_FIELDS = {
    "username": "admin.users.username",
    "display_name": "admin.users.name",
    "role": "admin.users.role",
    "club_role": "admin.users.role",
    "appointed_by": "admin.users.appointed_by",
    "level": "admin.permissions.level",
    "resource": "admin.permissions.resource",
    "expires_at": "invite.admin.expires",
    "is_superadmin": "admin.audit.field.is_superadmin",
    "must_change_password": "admin.audit.field.must_change_password",
    "totp_enabled": "admin.audit.field.totp_enabled",
    "inherit_defaults": "admin.audit.field.inherit_defaults",
    "admin_rights": "admin.audit.field.admin_rights",
    "preset": "admin.audit.field.preset",
    "options": "admin.audit.field.options",
    "accepted_at": "admin.audit.field.accepted_at",
    "accepted_user_id": "admin.audit.field.accepted_user_id",
    "revoked_at": "admin.audit.field.revoked_at",
    "module": "admin.audit.field.module",
    "element": "admin.audit.field.element",
    "visible": "admin.audit.field.visible",
    "key": "admin.audit.field.key",
    "value": "admin.audit.field.value",
    "club": "admin.audit.field.club",
    "appointees": "admin.audit.field.appointees",
}

CORE_ENTITIES: tuple[AuditEntity, ...] = (
    AuditEntity(
        "user",
        "entity.user",
        fields=USER_FIELDS,
        title=named("user", "display_name"),
        url=path("/admin/users/{id}"),
        refs={"appointees": "user"},
        lists=frozenset({"appointees"}),
    ),
    AuditEntity(
        "user_club",
        "entity.user_club",
        fields=USER_FIELDS,
        values={"role": _ROLE, "club_role": _ROLE},
        title=_membership_title,
        refs={"appointed_by": "user"},
    ),
    AuditEntity(
        "invitation",
        "entity.invitation",
        fields=USER_FIELDS,
        values={"role": _ROLE, "club_role": _ROLE, "preset": _preset_label},
        title=named("invitation", "display_name"),
        refs={"accepted_user_id": "user"},
    ),
    AuditEntity(
        "permission_grant",
        "entity.permission_grant",
        fields=USER_FIELDS,
        values={"level": _LEVEL, "resource": _resource_label},
        refs={"user_id": "user"},
    ),
    AuditEntity(
        "role_grant",
        "entity.role_grant",
        fields=USER_FIELDS,
        values={"level": _LEVEL, "resource": _resource_label, "role": _ROLE},
    ),
    AuditEntity(
        "module_setting",
        "entity.module_setting",
        fields=USER_FIELDS,
        values={"module": _module_label, "role": _ROLE},
        title=titled("module_setting", lambda r: r.module),
    ),
    AuditEntity("ui_setting", "entity.ui_setting", fields=USER_FIELDS, refs={"user_id": "user"}),
    AuditEntity("club_option", "entity.club_option", fields=USER_FIELDS, title=_option_title),
    AuditEntity("club", "entity.club", fields=USER_FIELDS, title=named("club", "name")),
    AuditEntity(
        "club.logo",
        "branding.logo.title",
        fields={"logo": "admin.audit.field.logo", "plate": "branding.logo.plate"},
        values={"logo": _logo, "plate": choice("branding.logo.plate.")},
    ),
    AuditEntity("backup", "entity.backup"),
    # The limits and periods of personal data, and a removal of records past their period
    # (its records have their own entries): the summary is written in words.
    AuditEntity("personal_data", "entity.personal_data", summary=_in_words),
    AuditEntity(
        "trash",
        "entity.trash",
        fields={
            "days": "admin.audit.field.retention_days",
            "channel": "admin.audit.field.channel",
            "count": "admin.audit.field.expiring",
        },
        values={
            "days": number("admin.audit.unit.days"),
            "channel": choice("admin.audit.value.channel."),
        },
    ),
    AuditEntity(
        "audit_log",
        "entity.audit_log",
        fields={"rows": "audit.private.field.rows", "fields": "audit.private.field.fields"},
    ),
)
