"""Photos of new policies from the personal cabinet. How they are sent, taken back, looked
at and declined is the same for every document (``app.modules.portal.uploads``); here is
the end date the family may add and what confirming one means: only then an
``InsurancePolicy`` is written."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from app.core.db import begin_write
from app.core.errors import ValidationFailed
from app.modules.athletes.models import Athlete
from app.modules.insurance.events import PolicyUploadDecided
from app.modules.insurance.models import InsurancePolicy, PolicyUpload
from app.modules.insurance.service import INSURANCE, InsuranceService
from app.modules.portal import uploads
from app.modules.portal.models import ACCEPTED

KIND = uploads.UploadKind(
    model=PolicyUpload,
    area="insurance_uploads",
    final_area="insurance",
    resource=INSURANCE,
    texts="insurance.upload",
    decided=PolicyUploadDecided,
)


class CabinetUploads(uploads.CabinetUploads[PolicyUpload]):
    kind = KIND

    def _until(self, raw: Any) -> date | None:
        value = str(raw or "").strip()
        if not value:
            return None
        try:
            day = date.fromisoformat(value)
        except ValueError:
            raise ValidationFailed({"valid_until": "athletes.error.date"}) from None
        if day < self.ctx.today():
            raise ValidationFailed({"valid_until": "insurance.upload.error.over"})
        return day

    def send_policy(self, athlete: Athlete, data: bytes, until: Any, max_mb: int) -> PolicyUpload:
        """The photo, and the last day of the policy when the family wrote it."""
        return self.send(athlete, data, max_mb, valid_until=self._until(until))


class StaffUploads(uploads.StaffUploads[PolicyUpload]):
    kind = KIND

    def accept(self, upload_id: str, raw: Mapping[str, Any]) -> InsurancePolicy:
        """Enter the policy as the staff read it on the photo, with the same checks as one
        added on the profile; the file becomes its scan."""
        begin_write(self.session)
        found = self.get(upload_id, hold=True)
        svc = InsuranceService(self.session, self.ctx, self.perms)
        values = svc.clean(svc.from_first_day(raw), found.athlete)
        if values["valid_until"] < self.ctx.today():
            raise ValidationFailed({"valid_until": "insurance.upload.error.expired"})
        policy = svc.insert(found.athlete, {**values, "scan_key": self._keep_file(found.upload)})
        self._decided(found.upload, status=ACCEPTED, policy_id=policy.id)
        return policy
