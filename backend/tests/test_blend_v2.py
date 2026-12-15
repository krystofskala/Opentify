"""Blend v2 (BLEND1): společný prostor, 50/50 v okně, bez opakování písní."""

import random

from app import blend_v2 as bv


def _world(prefix, n, style):
    tracks = [f"{prefix}{i}" for i in range(n)]
    artist_of = {t: f"{prefix}-art{i // 2}" for i, t in enumerate(tracks)}
    styles = {a: dict(style) for a in set(artist_of.values())}
    return tracks, artist_of, styles


def test_song_key_slouci_verze():
    assert bv.song_key("Salt Creek (Live)") == bv.song_key("Salt Creek") == bv.song_key("Salt Creek - Remastered 2009")
    assert bv.song_key("Salt Creek") != bv.song_key("Beaumont Rag")


def test_pick_side_bere_co_sedi_druhemu_a_dopln_nejblizsi():
    own = ["punk1", "folk1", "punk2", "folk2"]
    artist_of = {r: r for r in own}
    styles = {"punk1": {"pop punk": 1}, "punk2": {"pop punk": 1}, "folk1": {"folk": 1, "indie folk": 0.5}, "folk2": {"folk": 1}}
    other = {"folk": 1.0, "bluegrass": 1.0}
    got = bv.pick_side(own, {r: 1.0 for r in own}, other, artist_of, styles, want=2)
    assert set(got) == {"folk1", "folk2"}
    got3 = bv.pick_side(own, {r: 1.0 for r in own}, other, artist_of, styles, want=3)
    assert got3[:2] and set(got3[:2]) == {"folk1", "folk2"} and len(got3) == 3


def test_order_ferove_plynule_bez_opakovani():
    a, art_a, st_a = _world("a", 60, {"indie folk": 1, "folk": 0.5})
    b, art_b, st_b = _world("b", 60, {"bluegrass": 1, "folk": 0.6})
    artist_of = {**art_a, **art_b}
    styles = {**st_a, **st_b}
    titles = {t: f"song {t}" for t in a + b}
    titles["b3"] = "Salt Creek (Live)"
    titles["a5"] = "Salt Creek"
    out = bv.order(a, b, [], artist_of, titles, styles, {"indie folk": 1}, {"bluegrass": 1}, random.Random(1))
    assert len(out) == bv.SIZE
    assert len({bv.song_key(titles[r]) for r in out}) == len(out)
    for i in range(len(out) - bv.WINDOW + 1):
        win = out[i : i + bv.WINDOW]
        assert sum(r.startswith("a") for r in win) >= bv.MIN_PER_WINDOW
        assert sum(r.startswith("b") for r in win) >= bv.MIN_PER_WINDOW
    from collections import Counter

    assert max(Counter(artist_of[r] for r in out).values()) <= bv.MAX_PER_ARTIST


def test_order_zacina_a_konci_spolecnou():
    a, art_a, st_a = _world("a", 40, {"indie folk": 1})
    b, art_b, st_b = _world("b", 40, {"bluegrass": 1})
    shared = ["s1", "s2"]
    artist_of = {**art_a, **art_b, "s1": "s-art1", "s2": "s-art2"}
    styles = {**st_a, **st_b, "s-art1": {"folk": 1}, "s-art2": {"folk": 1}}
    titles = {t: t for t in artist_of}
    out = bv.order(a, b, shared, artist_of, titles, styles, {"indie folk": 1, "folk": 1}, {"bluegrass": 1, "folk": 1}, random.Random(2))
    assert out[0] in shared and out[-1] in shared
