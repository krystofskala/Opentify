"""VAN2 (Kryštof 28. 12.: "vánoční písně nepatří do ne-vánočních playlistů –
hlavně typické koledy; normální písnička s vánočním textem může"): koledy
ven z Objevů, Denních mixů, Kam dál, kategorií a blendů; běžná zimní píseň
projde; uložený vánoční playlist (personal:vanoce) zůstane, jak je; rádio
a Procházet mají vlastní pravidla."""

import ast
import asyncio
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from app.db import engine
from app.home import generators as g
from app.home import guard
from app.home.guard import Guard, is_seasonal, seasonal_ids
from app.models import Artist, Listen, Playlist, PlaylistItem, PlaylistKind, Recording, Release
from app.utils import utcnow

APP = Path(__file__).resolve().parents[1] / "app"


def _rec(title: str, artist: str = "Interpret", album: str | None = None) -> str:
    with Session(engine) as s:
        a = Artist(name=f"{artist}")
        s.add(a)
        s.flush()
        rel_id = None
        if album:
            rel = Release(title=album, artist_id=a.id)
            s.add(rel)
            s.flush()
            rel_id = rel.id
        r = Recording(title=title, artist_id=a.id, release_id=rel_id)
        s.add(r)
        s.commit()
        return r.id


@pytest.fixture()
def songs():
    guard.forget_seasonal()
    return {
        "carol": _rec("Tichá noc", "Sbor"),
        "carol_en": _rec("Jingle Bells", "Choir"),
        "carol_album": _rec("Půlnoční", "Někdo", album="Sváteční"),
        "winter": _rec("Winter Song", "Sara Bareilles", album="Little Voice"),
        "snow": _rec("Snowdrop", "Někdo jiný"),
        "driving": _rec("Driving Home For Christmas", "Chris Rea"),
        "grinch": _rec("You're a Mean One, Mr. Grinch", "Thurl Ravenscroft"),
    }


# --- Co je koleda -----------------------------------------------------------


@pytest.mark.parametrize(
    "title, album, artist",
    [("Tichá noc", None, None), ("Jingle Bells", None, None), ("Last Christmas", None, "Wham!"),
     ("Půlnoční", "Sváteční", "Čechomor"), ("Pulnocni", None, "Václav Neckář")],
)
def test_koledy_a_typicke_vanocni(title, album, artist):
    assert is_seasonal(title, album, artist)


@pytest.mark.parametrize(
    "title", ["Winter Song", "Snowdrop", "Winter Is Near", "Hallelujah", "Joy to the World", "Zima", "Let It Go"]
)
def test_bezna_zimni_pisen_projde(title):
    assert not is_seasonal(title, "Album", "Někdo")


@pytest.mark.parametrize("out", [True, False])
def test_hranice_jedno_prepnuti(monkeypatch, out):
    """BOUNDARY_OUT: True = Driving Home For Christmas i Grinch ven,
    False = obě projdou (i z vánočního alba); na koledy nemá vliv."""
    monkeypatch.setattr(guard, "BOUNDARY_OUT", out)
    assert is_seasonal("Driving Home For Christmas", "New Light Through Old Windows", "Chris Rea") is out
    assert is_seasonal("Driving Home For Christmas", "Christmas Hits", "Chris Rea") is out
    assert is_seasonal("You're a Mean One, Mr. Grinch", None, "Thurl Ravenscroft") is out
    assert is_seasonal("Tichá noc") and is_seasonal("Jingle Bells")
    assert not is_seasonal("Winter Song")


# --- Společný filtr (guard) ----------------------------------------------------


def test_guard_seasonal_koledy_ven_zname_i_nove(songs):
    gd = Guard(seasonal=True)
    for key in ("carol", "carol_en", "carol_album"):
        assert not gd.allowed(songs[key], None) and not gd.allowed(songs[key], None, new=True)
    for key in ("winter", "snow"):
        assert gd.allowed(songs[key], None) and gd.allowed(songs[key], None, new=True)
    ids = list(songs.values())
    assert set(gd.filter(ids, {})) == {songs["winter"], songs["snow"]}  # hranice: BOUNDARY_OUT = True
    assert seasonal_ids(ids) == {songs[k] for k in ("carol", "carol_en", "carol_album", "driving", "grinch")}


def test_bez_prepinace_beze_zmeny(songs):
    """Rádio a ostatní volající bez seasonal=True dostanou koledy jako dřív."""
    gd = Guard()
    assert all(gd.allowed(r, None) for r in songs.values())


def test_blend_merge_drzi_seasonal(songs):
    m = Guard(seasonal=True).merge(Guard())
    assert m.seasonal and not m.allowed(songs["carol"], None)
    assert Guard().merge(Guard(seasonal=True)).seasonal


def test_novelty_filter_new_bez_koled(songs):
    from app.home import novelty

    act = SimpleNamespace(total=set(), heard_keys=set())
    ids = [songs["carol"], songs["winter"], songs["carol_en"], songs["snow"]]
    assert novelty.filter_new("van2-u", ids, act, guard=Guard(seasonal=True)) == [songs["winter"], songs["snow"]]
    assert novelty.filter_new("van2-u", ids, act, guard=Guard()) == ids
    assert novelty.filter_new("van2-u", ids, act, seasonal=True) == [songs["winter"], songs["snow"]]


# --- Každý z ne-vánočních playlistů -----------------------------------------

# Zdroj playlistu, jak ho ukládá generátor.
NON_XMAS = {
    "Objevy týdne": "personal:discover-weekly",
    "Denní mix": "personal:daily-mix:1",
    "Kam dál": "personal:kamdal-vedle",
    "kategorie": "personal:category-mix:pop",
    "blend": f"blend:{uuid.uuid4().hex}:blend",
}


def _items(pid: str) -> list[str]:
    with Session(engine) as s:
        return [
            i.recording_id
            for i in s.exec(select(PlaylistItem).where(PlaylistItem.playlist_id == pid).order_by(PlaylistItem.position)).all()
        ]


def _save(owner: str, source: str, ids: list[str], **kw) -> str:
    return g._save_playlist(
        owner=owner, source=source, title=source, description=None, kind=PlaylistKind.PERSONAL_MIX,
        section="mixes", recording_ids=ids, cover_urls=[], ttl=timedelta(days=1), **kw,
    )


def test_koleda_vypadne_z_kazdeho_playlistu_a_vanoce_beze_zmeny(songs):
    owner = "van2-" + uuid.uuid4().hex[:6]
    xmas = [songs["carol"], songs["carol_en"], songs["carol_album"], songs["winter"]]
    with Session(engine) as s:
        p = Playlist(owner_user_id=owner, title="Vánoce po tvém", kind=PlaylistKind.PERSONAL_MIX, source="personal:vanoce")
        s.add(p)
        s.flush()
        for pos, rid in enumerate(xmas):
            s.add(PlaylistItem(playlist_id=p.id, recording_id=rid, position=pos))
        s.commit()
        vanoce = p.id
    mix = [songs["carol"], songs["winter"], songs["carol_en"], songs["snow"], songs["carol_album"]]
    for name, source in NON_XMAS.items():
        pid = _save(owner, source, mix, seasonal=True)
        assert _items(pid) == [songs["winter"], songs["snow"]], name
    assert _items(vanoce) == xmas  # vánoční playlist nikdo nepřestavěl
    # Bez seasonal (Na opakování, Návrat do minulosti, skript Vánoc) beze změny.
    assert _items(_save(owner, "personal:on-repeat", mix)) == mix


def _calls(module: Path):
    """(cíl, klíčová slova, zdroj) všech volání guard.load / novelty.filter_new /
    g._save_playlist, i přes asyncio.to_thread."""
    tree = ast.parse(module.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = ast.unparse(node.func)
        if func == "asyncio.to_thread" and node.args:
            func = ast.unparse(node.args[0])
        if func in {"guard.load", "novelty.filter_new", "g._save_playlist"}:
            kws = {k.arg: ast.unparse(k.value) for k in node.keywords}
            yield func, kws


@pytest.mark.parametrize(
    "path", ["home/objevy_v2.py", "home/daily_v2.py", "home/kam_dal.py", "home/category_mixes.py", "blends.py", "home/personal_mixes.py"]
)
def test_generatory_zapnou_filtr_vsude(path):
    """Objevy, Denní mixy, Kam dál, kategorie a blendy: společný filtr,
    filtr nových i uložení playlistu s seasonal=True (blend: Guard(seasonal=True))."""
    found = 0
    for func, kws in _calls(APP / path):
        if path.endswith("personal_mixes.py") and func == "g._save_playlist" and kws.get("source") in (
            "'personal:on-repeat'", "'personal:throwback'",
        ):
            continue  # Na opakování a Návrat do minulosti nejsou v zadání
        if path == "blends.py" and func == "guard.load":
            continue  # slučuje se do Guard(seasonal=True), merge přepínač drží
        assert kws.get("seasonal") == "True", (path, func, kws)
        found += 1
    assert found >= 2
    if path == "blends.py":
        assert "guard.Guard(seasonal=True)" in (APP / path).read_text()


def test_radio_a_prochazet_beze_zmeny():
    for path in ("home/radio_station.py", "browse.py"):
        assert "seasonal" not in (APP / path).read_text(), path


def test_objevy_build_koleda_z_radia_vypadne(monkeypatch):
    """Celé Objevy v2 s podvrženými zdroji: Deezer rádio přinese koledu,
    skutečný Guard(seasonal=True) ji vyřadí, i když filtr nových projde."""
    from collections import Counter
    import random

    from app.home import daily_v2, novelty, objevy_v2
    from app.home import personal_mixes as pm
    import app.home.taste_bridge as tb

    guard.forget_seasonal()
    carol = f"k1-xmas{uuid.uuid4().hex[:8]}"
    with Session(engine) as s:
        a = Artist(name="Vánoční sbor")
        s.add(a)
        s.flush()
        s.add(Recording(id=carol, title="Jingle Bell Rock", artist_id=a.id))
        s.commit()
    taste = SimpleNamespace(artist_weight={"k1": 5.0, "k2": 3.0}, artist_of={}, artist_name={}, known=set(), activation={})
    monkeypatch.setattr(pm, "load_taste", lambda u: taste)
    monkeypatch.setattr(daily_v2, "year_listens", lambda u: ({}, {}))
    monkeypatch.setattr(daily_v2, "artist_weights", lambda t, c=None, l=None: Counter(t.artist_weight))

    async def fake_clusters(t, w, order=None):
        return [pm.Cluster(artists=[k], radio_seeds=[f"dz{k}"]) for k in ("k1", "k2")]

    monkeypatch.setattr(daily_v2, "clusters_v1", fake_clusters)
    monkeypatch.setattr(objevy_v2.random, "Random", random.Random)

    class _DZ:
        async def artist_radio(self, seed):
            k = seed[2:]
            out = [{"id": f"{k}-{i}", "rank": 1000} for i in range(10)]
            if k == "k1":
                out.insert(0, {"id": carol, "rank": 1000})
            return out

    monkeypatch.setattr(pm, "get_deezer_client", lambda: _DZ())
    monkeypatch.setattr(pm, "_is_junk", lambda t: False)
    monkeypatch.setattr(g, "_ingest_tracks", lambda raw: [t["id"] for t in raw])
    monkeypatch.setattr(pm, "_artists_of", lambda ids: {r: r for r in ids})
    monkeypatch.setattr(novelty, "filter_new", lambda u, ids, act, **k: ids)
    loads = []

    def fake_load(u, **kw):
        loads.append(kw)
        return Guard(seasonal=kw.get("seasonal", False))

    monkeypatch.setattr(guard, "load", fake_load)

    async def no_styles(ids):
        return {}

    monkeypatch.setattr(tb, "artist_styles", no_styles)
    saved = {}
    monkeypatch.setattr(g, "_save_playlist", lambda **kw: saved.update(kw))
    monkeypatch.setattr(g, "_covers_for", lambda ids: [])

    async def no_prov(ids, personal=False):
        return None

    monkeypatch.setattr(g, "_preprovision", no_prov)
    n = asyncio.run(objevy_v2.build("demo-user", "2026-W52"))
    assert loads == [{"seasonal": True}] and saved["seasonal"] is True
    assert n > 0 and carol not in saved["recording_ids"]


def test_blend_bez_koled(monkeypatch):
    """Skutečný Blend: koleda, kterou jeden z dvojice poslouchá nejvíc, do
    žádného z blend playlistů nejde; ostatní jeho skladby ano."""
    from app import blends
    from app.home import taste_cache
    from app.models import Blend

    guard.forget_seasonal()
    a_user, b_user = "van2-a-" + uuid.uuid4().hex[:6], "van2-b-" + uuid.uuid4().hex[:6]
    ids_a = [_rec(f"Song A {i}", f"A {i} {uuid.uuid4().hex[:6]}") for i in range(30)]
    ids_b = [_rec(f"Song B {i}", f"B {i} {uuid.uuid4().hex[:6]}") for i in range(30)]
    carol = _rec("Narodil se Kristus Pán", "Sbor " + uuid.uuid4().hex[:6])
    t = (utcnow() - timedelta(days=2)).replace(tzinfo=None)
    with Session(engine) as s:
        for user, ids in ((a_user, ids_a + [carol] * 5), (b_user, ids_b + [carol] * 5)):
            for rid in ids:
                s.add(Listen(user_id=user, recording_id=rid, played_at=t, source="Výsledky hledání"))
        bl = Blend(user_a=a_user, user_b=b_user, created_by=a_user, status="active")
        s.add(bl)
        s.commit()
        blend_id = bl.id
    taste_cache.invalidate()

    async def no_similar(seeds, users, exclude, rng, want):
        return []

    monkeypatch.setattr(blends, "_similar_for", no_similar)
    asyncio.run(blends.build_async(blend_id))
    with Session(engine) as s:
        pls = s.exec(select(Playlist).where(Playlist.source.like(f"blend:{blend_id}:%"))).all()
    assert pls
    items = [r for p in pls for r in _items(p.id)]
    assert items and carol not in items
    assert set(items) & set(ids_a) and set(items) & set(ids_b)
