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
