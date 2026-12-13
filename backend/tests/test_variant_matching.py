"""Import páruje na studiovou verzi, ne na živou se stejným názvem (13. 12.)."""
from __future__ import annotations

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.library.matching import find_or_create_recording, is_variant
from app.models import Artist, Recording


def test_zivou_verzi_preskoci():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(e)
    s = Session(e)
    a = Artist(name="twenty one pilots", sort_name="twenty one pilots")
    s.add(a)
    s.commit()
    live = Recording(artist_id=a.id, title="Fake You Out", external_refs={"mbDisambiguation": "live, 2024-08-28: Intuit Dome"})
    s.add(live)
    s.commit()
    studio = Recording(artist_id=a.id, title="Fake You Out", duration_ms=231320)
    s.add(studio)
    s.commit()
    assert is_variant(live) and not is_variant(studio)
    assert find_or_create_recording(s, a, "Fake You Out").id == studio.id
    assert find_or_create_recording(s, a, "fake you out").id == studio.id
