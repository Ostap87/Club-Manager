"""Saved report templates."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.reports import ReportState
from app.core.tenancy import TenantRepository
from app.modules.reports.models import ReportTemplate

NAME_MAX = 120
DESCRIPTION_MAX = 500


class ReportTemplateRepository(TenantRepository[ReportTemplate]):
    model = ReportTemplate


class ReportTemplateService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.repo = ReportTemplateRepository(session, ctx)

    def list(self, dataset: str | None = None) -> Sequence[ReportTemplate]:
        stmt = self.repo.query().order_by(ReportTemplate.name)
        if dataset:
            stmt = stmt.where(ReportTemplate.dataset == dataset)
        return self.repo.list(stmt)

    def get(self, template_id: str) -> ReportTemplate:
        return self.repo.get(template_id)

    def save(self, name: str, description: str | None, state: ReportState) -> ReportTemplate:
        name = name.strip()
        if not name:
            raise ValidationFailed({"name": "reports.error.name_required"})
        if len(name) > NAME_MAX:
            raise ValidationFailed({"name": "reports.error.name_too_long"})
        desc = (description or "").strip()[:DESCRIPTION_MAX] or None
        definition = state.to_dict()
        existing = self.session.scalars(
            self.repo.query().where(
                ReportTemplate.dataset == state.dataset, ReportTemplate.name == name
            )
        ).first()
        if existing is not None:
            # Saving under an existing name overwrites it (audited as an update).
            return self.repo.update(existing, {"description": desc, "definition": definition})
        return self.repo.add(
            ReportTemplate(
                name=name, description=desc, dataset=state.dataset, definition=definition
            )
        )

    def delete(self, template: ReportTemplate) -> None:
        self.repo.soft_delete(template)
