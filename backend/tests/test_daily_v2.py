from collections import Counter
from datetime import timedelta

from app.home import daily_v2
from app.home.personal_mixes import Taste
from app.utils import utcnow


def test_artist_weights_like_first_version_and_respect_less():
    now = utcnow()
    t = Taste()
    t.liked = ["r1"]
    t.library = {"r3"}
    t.listen_counts = Counter({"r1": 2, "r2": 5})
    t.last_played = {"r2": now - timedelta(days=0)}
    t.artist_of = {"r1": "a", "r2": "b", "r3": "c", "r4": "d"}
    t.artist_weight = Counter({"a": 1.0, "b": 1.0, "c": 0.0})  # c = „míň“
    w = daily_v2.artist_weights(t)
    assert round(w["a"], 3) == 5.0  # srdíčko 3 + 2 poslechy
    assert round(w["b"], 3) == 7.0  # 5 poslechů + čerstvost 2
    assert "c" not in w  # vynulovaný „míň“
    assert "d" not in w  # nic o něm nevíme


def test_style_gate_vyradi_jen_jasne_mimo():
    from app.home.daily_v2 import style_gate

    styles = {
        "core1": {"folk": 100, "indie folk": 80},
        "core2": {"folk": 100, "singer-songwriter": 60},
        "sia": {"pop": 100, "electropop": 70},
        "jeden": {"punk rock": 100},
        "blizko": {"folk": 100, "indie rock": 50},
    }
    artist_of = {"r1": "sia", "r2": "jeden", "r3": "blizko", "r4": "neznamy"}
    off = style_gate(["r1", "r2", "r3", "r4"], artist_of, styles, ["core1", "core2"])
    assert off == {"r1"}
    assert style_gate(["r1"], artist_of, {}, ["core1"]) == set()


def test_day_order_meni_poradi_ale_silni_vpredu():
    import random

    w = Counter({f"a{i}": 1000.0 / (i + 1) for i in range(90)})
    d1 = daily_v2.day_order(w, random.Random("den1"))
    d2 = daily_v2.day_order(w, random.Random("den2"))
    assert d1 != d2
    assert set(d1) == set(w)
    # nejsilnější jsou v obou dnech vpředu
    assert d1[:8] == d2[:8] == [f"a{i}" for i in range(8)]
    # ze středu se do prvních 60 dostanou různí
    assert set(d1[:60]) != set(d2[:60])


def test_day_order_pamet_odsune_nedavne():
    import random

    from app.home.personal_mixes import MixMemory

    w = Counter({"a": 100.0, "b": 100.0})
    mem = MixMemory(artist_exp=Counter({"a": 5.0}))
    firsts = Counter(daily_v2.day_order(w, random.Random(i), mem, fixed=0)[0] for i in range(200))
    assert firsts["b"] > firsts["a"] * 2


def test_temata_se_stridaji_po_dnech():
    days = ["2026-12-14", "2026-12-15", "2026-12-16"]
    combos = [tuple(daily_v2.themes_for(d)) for d in days]
    assert len(set(combos)) == 3
    for c in combos:
        assert len(set(c)) == 2 and set(c) <= set(daily_v2.THEMES)
    moods = {daily_v2.mood_for(f"2026-12-{d:02d}", "u") for d in range(1, 7)}
    assert moods == set(daily_v2.MOODS)


def test_pametovy_klic_nepleti_stare_mixy():
    # mix_log.recent(user) hledá "mixlog:{user}:%" -- klíč v2 do toho nesmí spadnout
    k = daily_v2.memory_key("demo-user")
    assert not f"mixlog:{k}:2026-12-14".startswith("mixlog:demo-user:")


def test_nalada_z_rozboru_doklad_a_veto():
    from app.home.mood_tracks import style_verdict

    assert style_verdict("sad", {"sad": 0.95, "happy": 0.05}) == 1
    assert style_verdict("sad", {"sad": 0.1, "happy": 0.9}) == -1
    assert style_verdict("sad", {"sad": 0.6, "happy": 0.3}) == 0
    assert style_verdict("party", {"danceable": 0.99}) == 1
    assert style_verdict("sleep", {"relaxed": 0.99, "aggressive": 0.5}) == -1
    assert style_verdict("romance", {"sad": 0.99}) == 0  # bez pravidla
    assert style_verdict("sad", None) == 0
