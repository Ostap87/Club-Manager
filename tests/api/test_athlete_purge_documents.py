"""A deletion for good of an athlete takes the documents other modules keep for them.

* The page of a deleted athlete names those documents in the warning of the deletion
  for good (``athlete.files``): medical certificates and insurance policies, with their
  counts; deleted records count too.
* The deletion for good removes the rows and their scans; the files go once it is
  committed, and a deletion whose commit fails keeps them all.
* A deletion into the trash (an athlete who stopped coming for a while) keeps everything.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.storage import current_storage
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from tests.api.conftest_b import athlete
from tests.api.test_files_follow_transaction import _commit_refused, _refused
from tests.api.test_insurance import _policy
from tests.api.test_medical import PDF, _cert
from tests.conftest import club_day

TODAY = club_day()


def _with_documents(client: TestClient) -> tuple[str, list[str]]:
    """An athlete with two medical certificates (one with a scan, one deleted with a
    scan) and an insurance policy with a scan; returns the athlete and the scan keys."""
    athlete_id = athlete(client, "Документи", None)
    _cert(client, athlete_id, TODAY + timedelta(days=200), file=("c.pdf", PDF, "application/pdf"))
    old = _cert(
        client, athlete_id, TODAY + timedelta(days=20), file=("o.pdf", PDF, "application/pdf")
    )
    assert client.delete(f"/api/v1/medical/certificates/{old['id']}").status_code in (200, 204)
    policy = _policy(client, athlete_id)
    scan = f"/api/v1/athletes/{athlete_id}/insurance/{policy['id']}/scan"
    assert client.put(scan, files={"file": ("p.pdf", PDF, "application/pdf")}).status_code == 200
    return athlete_id, _keys(athlete_id)


def _keys(athlete_id: str) -> list[str]:
    from app.core.db import get_db

    with get_db().session() as session:
        medical = session.scalars(
            select(MedicalCertificate.file_key).where(MedicalCertificate.athlete_id == athlete_id)
        )
        insurance = session.scalars(
            select(InsurancePolicy.scan_key).where(InsurancePolicy.athlete_id == athlete_id)
        )
        return sorted(k for k in [*medical, *insurance] if k)


def _rows(db: Session, athlete_id: str) -> tuple[int, int]:
    db.expire_all()
    medical = db.scalar(select(func.count()).where(MedicalCertificate.athlete_id == athlete_id))
    insurance = db.scalar(select(func.count()).where(InsurancePolicy.athlete_id == athlete_id))
    return int(medical or 0), int(insurance or 0)


def _delete(client: TestClient, athlete_id: str) -> None:
    r = client.post(f"/athletes/{athlete_id}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text


def _purge(client: TestClient, athlete_id: str) -> object:
    return client.post(
        f"/athletes/{athlete_id}/purge",
        data={"confirm_name": "Документи"},
        follow_redirects=False,
    )


def test_the_trash_keeps_the_documents_and_the_page_names_them(
    admin_client: TestClient, db: Session
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    assert len(keys) == 3
    _delete(admin_client, athlete_id)
    storage = current_storage()
    assert all(storage.exists(k) for k in keys)
    assert _rows(db, athlete_id) == (2, 1)
    page = admin_client.get(f"/athletes/{athlete_id}").text
    assert "data-purge-documents" in page
    assert "медичні довідки: 2, страхові поліси: 1" in page
    assert 'data-confirm-title="Видалити спортсмена назавжди?"' in page


def test_a_deletion_for_good_removes_the_documents_and_their_scans(
    admin_client: TestClient, db: Session
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    _delete(admin_client, athlete_id)
    r = _purge(admin_client, athlete_id)
    assert r.status_code == 303  # type: ignore[attr-defined]
    assert r.headers["location"] == "/athletes?deleted=1"  # type: ignore[attr-defined]
    db.expire_all()
    assert db.get(Athlete, athlete_id) is None
    assert _rows(db, athlete_id) == (0, 0)
    storage = current_storage()
    assert [storage.exists(k) for k in keys] == [False, False, False]


def test_a_deletion_for_good_whose_commit_fails_keeps_the_documents(
    admin_client: TestClient, db: Session
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    _delete(admin_client, athlete_id)
    with _commit_refused():
        _refused(lambda: _purge(admin_client, athlete_id))  # type: ignore[arg-type,return-value]
    db.expire_all()
    assert db.get(Athlete, athlete_id) is not None
    assert _rows(db, athlete_id) == (2, 1)
    storage = current_storage()
    assert all(storage.exists(k) for k in keys)


def test_an_athlete_without_documents_gets_no_list(admin_client: TestClient) -> None:
    athlete_id = athlete(admin_client, "Документи", None)
    _delete(admin_client, athlete_id)
    page = admin_client.get(f"/athletes/{athlete_id}").text
    assert "data-purge-documents" not in page
    assert "/purge" in page
