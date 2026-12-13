"""Přesune importované poslechy (Spotify / Apple / YouTube Music historie)
z živé / demo / jiné verze na studiovou se stejným názvem u téhož
interpreta (13. 12.: "Fake You Out" ze Spotify ležel u živé verze z Intuit
Dome, která nejde stáhnout, a denní mix ji pak nabízel). Import páruje podle
interpreta a názvu; dřív vybral nahodilou z verzí se stejným názvem
(teď `matching._prefer_canonical`). Nic se nemaže, jen se mění recording_id
u Listen a PlayEvent z importu.

    python -m app.tools.fix_variant_imports            # jen výpis
    python -m app.tools.fix_variant_imports --apply    # zápis (předtím záloha DB)
"""

from __future__ import annotations

import sys

from sqlalchemy import func
from sqlmodel import Session, select

from app.db import engine
from app.library.matching import is_variant
from app.models import Listen, PlayEvent, Recording

SOURCES = ("spotify-history", "applemusic-history", "ytmusic-history")


def plan(session: Session) -> dict[str, str]:
    """recording_id verze -> recording_id studiové (jen kde studiová existuje)."""
    ids = set(session.exec(select(Listen.recording_id).where(Listen.source.in_(SOURCES)).distinct()).all())
    ids |= set(session.exec(select(PlayEvent.recording_id).where(PlayEvent.origin.in_(SOURCES)).distinct()).all())
    out: dict[str, str] = {}
    id_list = list(ids)
    for i in range(0, len(id_list), 900):
        for rec in session.exec(select(Recording).where(Recording.id.in_(id_list[i : i + 900]))).all():
            if not is_variant(rec):
                continue
            siblings = session.exec(
                select(Recording).where(
                    Recording.artist_id == rec.artist_id,
                    func.lower(Recording.title) == (rec.title or "").lower(),
                    Recording.id != rec.id,
                )
            ).all()
            canon = [s for s in siblings if not is_variant(s)]
            if canon:
                # Přednost má ta, kterou katalog zná líp (délka, MusicBrainz).
                canon.sort(key=lambda s: (s.duration_ms is None, s.mbid is None))
                out[rec.id] = canon[0].id
    return out


def main(apply: bool) -> None:
    with Session(engine) as session:
        mapping = plan(session)
        listens = events = 0
        for old, new in mapping.items():
            rows = session.exec(select(Listen).where(Listen.recording_id == old, Listen.source.in_(SOURCES))).all()
            evs = session.exec(select(PlayEvent).where(PlayEvent.recording_id == old, PlayEvent.origin.in_(SOURCES))).all()
            listens += len(rows)
            events += len(evs)
            rec = session.get(Recording, old)
            print(f"{rec.title!r} [{(rec.external_refs or {}).get('mbDisambiguation') or 'jiná edice'}] -> {new[:8]}: {len(rows)} poslechů, {len(evs)} přehrání")
            if apply:
                for row in rows:
                    row.recording_id = new
                    session.add(row)
                for ev in evs:
                    ev.recording_id = new
                    session.add(ev)
        if apply:
            session.commit()
        print(f"{'přesunuto' if apply else 'k přesunu'}: {len(mapping)} verzí, {listens} poslechů, {events} přehrání")


if __name__ == "__main__":
    main(apply="--apply" in sys.argv)
