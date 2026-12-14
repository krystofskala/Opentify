"""PREV1 (14. 12.): energie a tempo nestažených skladeb z úryvku YouTube,
ne z ukázek Deezeru."""
from __future__ import annotations

import asyncio
import uuid

from sqlmodel import Session

from app import preview_features as pf
from app.db import engine
from app.models import Artist, Recording, TrackFeatures


def _rec() -> str:
    with Session(engine) as s:
        a = Artist(id=str(uuid.uuid4()), name="A " + uuid.uuid4().hex[:6])
        r = Recording(id=str(uuid.uuid4()), title="T", artist_id=a.id)
        s.add(a)
        s.add(r)
        s.commit()
        return r.id


def test_stary_rozbor_z_deezeru_se_pocita_jako_chybejici():
    old, yt, full, none = _rec(), _rec(), _rec(), _rec()
    with Session(engine) as s:
        s.add(TrackFeatures(recording_id=old, version=0, energy=0.2))  # ukázka Deezeru
        s.add(TrackFeatures(recording_id=yt, version=0, energy=0.2, source="yt"))
        s.add(TrackFeatures(recording_id=full, version=3, energy=0.2))
        s.commit()
    assert set(pf.missing([old, yt, full, none])) == {old, none}


def test_store_oznaci_youtube_a_neprepise_soubor():
    rid = _rec()
    pf._store(rid, {"energy": 0.4, "bpm": 100})
    with Session(engine) as s:
        row = s.get(TrackFeatures, rid)
        assert row.source == "yt" and row.version == 0


def test_ensure_neceka_a_dava_dopredu_fronty(monkeypatch):
    from app import style_clips

    got = []
    monkeypatch.setattr(style_clips, "enqueue", lambda ids, front=False: got.append((list(ids), front)))
    rid = _rec()
    assert asyncio.run(pf.ensure([rid])) == 0
    assert got == [([rid], True)]
