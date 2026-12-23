"""Photos of new certificates from the personal cabinet. How they are sent, taken back,
looked at and declined is the same for every document (``app.modules.portal.uploads``);
here is what confirming one means: only then a ``MedicalCertificate`` is written."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.db import begin_write
from app.core.errors import ValidationFailed
from app.modules.medical.events import CertificateUploadDecided
from app.modules.medical.models import CertificateUpload, MedicalCertificate
from app.modules.medical.service import MEDICAL, MedicalService
from app.modules.portal import uploads
from app.modules.portal.models import ACCEPTED

KIND = uploads.UploadKind(
    model=CertificateUpload,
    area="medical_uploads",
    final_area="medical",
    resource=MEDICAL,
    texts="medical.upload",
    decided=CertificateUploadDecided,
)


class CabinetUploads(uploads.CabinetUploads[CertificateUpload]):
    kind = KIND


class StaffUploads(uploads.StaffUploads[CertificateUpload]):
    kind = KIND

    def accept(self, upload_id: str, raw: Mapping[str, Any]) -> MedicalCertificate:
        """Enter the certificate with the dates the staff read on the photo; the file
        becomes its scan."""
        begin_write(self.session)
        row = self.get(upload_id, hold=True).upload
        svc = MedicalService(self.session, self.ctx, self.perms, self.storage)
        data = svc.clean({**raw, "athlete_id": row.athlete_id}, None, self.ctx.today())
        if str(data["valid_until"]) < self.ctx.today().isoformat():
            raise ValidationFailed({"valid_until": "medical.upload.error.expired"})
        cert = svc.apply({**data, "file_key": self._keep_file(row)}, None)
        self._decided(row, status=ACCEPTED, certificate_id=cert.id)
        return cert
