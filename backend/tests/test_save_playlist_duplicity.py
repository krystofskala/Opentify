"""Jeden zdroj = jeden playlist: staré zdvojené kopie (Blend 8. 10.) se
při dalším uložení smažou a zůstane jen nejnovější (Kryštof 15. 12.)."""

import uuid
from datetime import timedelta

from sqlmodel import Session, select

from app.db import engine
from app.home import generators as g
from app.models import Artist, Playlist, PlaylistItem, PlaylistKind, Recording
from app.utils import utcnow


def test_save_playlist_smaze_zdvojene_kopie() -> None:
    owner = "dup-" + uuid.uuid4().hex[:6]
    source = f"blend:{uuid.uuid4().hex}:best"
    with Session(engine) as s:
        a = Artist(name="Dup " + uuid.uuid4().hex[:6])
        s.add(a)
        s.flush()
        r = Recording(title="Dup song", artist_id=a.id)
        s.add(r)
        s.flush()
        rid = r.id
        old = utcnow() - timedelta(days=60)
        for gen in (old, old, utcnow() - timedelta(days=1)):
            p = Playlist(owner_user_id=owner, title="x", kind=PlaylistKind.GENERATED_RECOMMENDATION, source=source, generated_at=gen)
            s.add(p)
            s.flush()
            s.add(PlaylistItem(playlist_id=p.id, recording_id=rid, position=0))
        s.commit()
        newest = s.exec(select(Playlist).where(Playlist.source == source).order_by(Playlist.generated_at.desc())).first().id  # type: ignore[union-attr]
    kept = g._save_playlist(
        owner=owner, source=source, title="Vaše best of", description=None,
        kind=PlaylistKind.GENERATED_RECOMMENDATION, section="blends", recording_ids=[rid], cover_urls=[], ttl=timedelta(days=1),
    )
    with Session(engine) as s:
        rows = s.exec(select(Playlist).where(Playlist.owner_user_id == owner, Playlist.source == source)).all()
        assert [p.id for p in rows] == [newest] == [kept]
        assert len(s.exec(select(PlaylistItem).where(PlaylistItem.playlist_id == newest)).all()) == 1
