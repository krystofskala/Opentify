"""Objevy týdne v2 (OBJ1, Kryštof 23. 12.): ze stejného základu jako Denní
mixy v2, po kolech ze skupin, jeden interpret jednou, staré jako záloha."""

import asyncio
from types import SimpleNamespace

import pytest

from app.home import daily_v2, objevy_v2
from app.home import generators as g
from app.home import personal_mixes as pm


def test_po_kolech_ze_skupin_bez_bloku():
    got = objevy_v2.pick_round_robin([["a1", "a2", "a3"], ["b1"], ["c1", "c2"]], 10, 2)
    assert got == ["a1", "b1", "c1", "a2", "c2"]


def test_neznami_interpreti_napred():
    artist_of = {"r1": "known", "r2": "new1", "r3": "new2"}
    assert objevy_v2.prefer_unknown(["r1", "r2", "r3"], artist_of, {"known"}) == ["r2", "r3", "r1"]


class _OldPath(Exception):
    pass


def _setup_live(monkeypatch, result):
    saved = []
    monkeypatch.setattr(g, "home_user", lambda: "demo-user")
    monkeypatch.setattr(objevy_v2, "LIVE", {"demo-user"})
    monkeypatch.setattr(pm, "_already_built", lambda *a: None)
    monkeypatch.setattr(g, "_save_snapshot", lambda key, payload: saved.append((key, payload)))

    async def fake_build(user_id, week):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(objevy_v2, "build", fake_build)

    def old_path(_user):
        raise _OldPath

    monkeypatch.setattr(pm, "load_taste", old_path)
    return saved


def test_live_bere_v2(monkeypatch):
    saved = _setup_live(monkeypatch, 30)
    assert asyncio.run(pm.build_discover_weekly()) == 30
    assert saved[0][0] == "personal:discover-weekly"


@pytest.mark.parametrize("result", [0, RuntimeError("v2 spadla")])
def test_bez_v2_stare(monkeypatch, result):
    _setup_live(monkeypatch, result)
    with pytest.raises(_OldPath):
        asyncio.run(pm.build_discover_weekly())


def test_build_sklada_z_vice_skupin_jeden_interpret_jednou(monkeypatch):
    """Celý build s podvrženými zdroji: 3 skupiny, z každé rádio 12 skladeb
    od 6 interpretů; výsledek bez opakovaného interpreta, ze všech skupin,
    nic známého, velké hity ven."""
    taste = SimpleNamespace(
        artist_weight={"k1": 5.0, "k2": 3.0, "k3": 2.0},
        artist_of={"old": "k1"},
        artist_name={"k1": "K1", "k2": "K2", "k3": "K3"},
        known={"old"},
        activation={},
    )
    monkeypatch.setattr(pm, "load_taste", lambda u: taste)
    monkeypatch.setattr(daily_v2, "year_listens", lambda u: ({}, {}))
    monkeypatch.setattr(daily_v2, "artist_weights", lambda t, c=None, l=None: __import__("collections").Counter(t.artist_weight))
    clusters = [pm.Cluster(artists=[k], radio_seeds=[f"dz{k}"]) for k in ("k1", "k2", "k3")]

    async def fake_clusters(t, w, order=None):
        return clusters

    monkeypatch.setattr(daily_v2, "clusters_v1", fake_clusters)
    monkeypatch.setattr(objevy_v2.random, "Random", __import__("random").Random)

    class _DZ:
        async def artist_radio(self, seed):
            k = seed[2:]
            out = [{"id": f"{k}-{i}", "artist": f"{k}-a{i % 6}", "rank": 1000} for i in range(12)]
            out.append({"id": f"{k}-hit", "artist": f"{k}-hit", "rank": 900_000})
            out.append({"id": "old", "artist": "k1", "rank": 10})
            return out

    monkeypatch.setattr(pm, "get_deezer_client", lambda: _DZ())
    monkeypatch.setattr(pm, "_is_junk", lambda t: False)
    monkeypatch.setattr(g, "_ingest_tracks", lambda raw: [t["id"] for t in raw])
    monkeypatch.setattr(pm, "_artists_of", lambda ids: {r: ("k1" if r == "old" else r.split("-")[0] + "-a" + (str(int(r.split("-")[1]) % 6) if r.split("-")[1].isdigit() else "hit")) for r in ids})
    import app.home.novelty as novelty
    import app.home.guard as guard
    import app.home.taste_bridge as tb

    monkeypatch.setattr(novelty, "filter_new", lambda u, ids, act, **k: ids)
    monkeypatch.setattr(guard, "load", lambda u, **k: SimpleNamespace(allowed=lambda r, a, **k: True))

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
    tracks = saved["recording_ids"]
    assert n == len(tracks) == 18  # 3 skupiny × 6 interpretů, každý jednou
    artists = [pm._artists_of([r])[r] for r in tracks]
    assert len(set(artists)) == len(artists)
    assert "old" not in tracks and not any(r.endswith("-hit") for r in tracks)
    assert {r.split("-")[0] for r in tracks} == {"k1", "k2", "k3"}
