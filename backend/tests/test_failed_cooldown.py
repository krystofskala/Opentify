"""Čerstvě selhaná skladba se hned znovu nestahuje (13. 12., Fake You Out 4×)."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.models import MediaAsset, MediaAssetStatus, ProvisioningJob, ProvisioningJobStatus, Recording
from app.routes.provisioning import recent_failure
from app.utils import utcnow


def _db(minutes_ago: float, asset_status=MediaAssetStatus.FAILED, job_status=ProvisioningJobStatus.FAILED):
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(e)
    s = Session(e)
    s.add(Recording(id="r1", title="Fake You Out"))
    s.add(MediaAsset(recording_id="r1", status=asset_status))
    s.add(
        ProvisioningJob(
            recording_id="r1",
            requested_by_user_id="u",
            status=job_status,
            finished_at=utcnow() - timedelta(minutes=minutes_ago),
        )
    )
    s.commit()
    return s


def test_cerstve_selhani_nestahuje_znovu():
    s = _db(5)
    assert recent_failure(s, "r1", interactive=False) is not None
    assert recent_failure(s, "r1", interactive=True) is not None


def test_klepnuti_po_10_min_zkusi_znovu_prednacteni_ne():
    s = _db(30)
    assert recent_failure(s, "r1", interactive=True) is None
    assert recent_failure(s, "r1", interactive=False) is not None


def test_po_6_h_vse_znovu_a_jen_u_failed():
    assert recent_failure(_db(7 * 60), "r1", interactive=False) is None
    assert recent_failure(_db(5, asset_status=MediaAssetStatus.MISSING), "r1", interactive=False) is None
    assert recent_failure(_db(5, job_status=ProvisioningJobStatus.SUCCEEDED), "r1", interactive=False) is None
