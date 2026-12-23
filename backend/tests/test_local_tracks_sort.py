"""OA1-03-1/03-3: Knihovna › Skladby řadí a filtruje Oblíbené na serveru po
stránkách (dřív appka stahovala celou knihovnu po 500). Bez parametrů
beze změny pro starší appky."""
import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.auth import get_current_user
from app.db import engine
from app.library.spotify_import import LIKED_SONGS_SOURCE
from app.main import app
from app.models import Artist, LibraryEntry, MediaAsset, MediaAssetStatus, Playlist, PlaylistItem, PlaylistKind, Recording

_RUN = uuid.uuid4().hex[:8]
USER = "lt-" + _RUN


def _seed():
    with Session(engine) as s:
        artists = {n: Artist(name=n) for n in ("Žlutý pes", "Abba", "Čechomor")}
        s.add_all(artists.values())
        s.commit()
        recs = []
        for title, artist, ms in [("Zebra", "Abba", 300), ("Čerešně", "Žlutý pes", 100), ("Cesta", "Čechomor", 200)]:
            r = Recording(title=title, artist_id=artists[artist].id, duration_ms=ms)
            s.add(r)
            s.commit()
            s.add(MediaAsset(recording_id=r.id, status=MediaAssetStatus.AVAILABLE))
            s.add(LibraryEntry(user_id=USER, recording_id=r.id))
            recs.append(r.id)
        liked = Playlist(title="Oblíbené", owner_user_id=USER, kind=PlaylistKind.USER, source=LIKED_SONGS_SOURCE)
        s.add(liked)
        s.commit()
        s.add(PlaylistItem(playlist_id=liked.id, recording_id=recs[0]))
        s.commit()


def _get(**params):
    app.dependency_overrides[get_current_user] = lambda: (USER, "dev")
    try:
        r = TestClient(app).get("/api/v1/library/local-tracks", params=params)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200, r.text
    return r.json()


def test_sort_title_artist_duration_and_liked():
    _seed()
    titles = lambda body: [i["title"] for i in body["items"]]  # noqa: E731
    assert titles(_get(sort="title")) == ["Čerešně", "Cesta", "Zebra"]  # č mezi c, ne za z
    assert titles(_get(sort="artist")) == ["Zebra", "Cesta", "Čerešně"]  # Abba, Čechomor, Žlutý pes
    assert titles(_get(sort="duration")) == ["Čerešně", "Cesta", "Zebra"]
    assert titles(_get(sort="title", reverse="true")) == ["Zebra", "Cesta", "Čerešně"]
    assert titles(_get(reverse="true")) == list(reversed(titles(_get())))
    liked = _get(liked="true")
    assert liked["total"] == 1 and titles(liked) == ["Zebra"]
    # Bez parametrů: všechny tři, stránkování drží součet.
    assert _get()["total"] == 3
    page = _get(sort="title", limit=2, offset=2)
    assert titles(page) == ["Zebra"] and page["total"] == 3


def test_unknown_sort_is_rejected():
    app.dependency_overrides[get_current_user] = lambda: (USER, "dev")
    try:
        r = TestClient(app).get("/api/v1/library/local-tracks", params={"sort": "drop table"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 422


def test_fold_name_extra_letters():
    from app.db import fold_name

    assert fold_name("Łona") == "lona"
    assert fold_name("Øresund") == "oresund"
    assert fold_name("Čechomor") == "cechomor"
