"""Výběr videa pro úryvek k rozboru nálady (MOOD1)."""
from __future__ import annotations

from app import style_clips as sc


def _e(title, dur, channel="Někdo"):
    return {"title": title, "duration": dur, "channel": channel, "id": title}


def test_bere_stejnou_skladbu_se_stejnou_delkou():
    entries = [_e("Ben Howard - Only Love (Live at Glastonbury)", 400), _e("Ben Howard - Only Love (Official Audio)", 232)]
    assert sc.pick_video(entries, "Ben Howard", "Only Love", 232_000)["duration"] == 232


def test_kanal_topic_staci_misto_interpreta_v_nazvu():
    assert sc.pick_video([_e("Only Love", 230, "Ben Howard - Topic")], "Ben Howard", "Only Love", 232_000)


def test_jina_delka_nebo_jiny_interpret_ne():
    assert sc.pick_video([_e("Alison Krauss - Broadway", 7000)], "Alison Krauss", "Broadway", 237_000) is None
    assert sc.pick_video([_e("Only Love", 232, "Cover Band")], "Ben Howard", "Only Love", 232_000) is None


def test_bez_delky_jen_rozumne_dlouhe_video():
    assert sc.pick_video([_e("Ben Howard - Only Love", 232)], "Ben Howard", "Only Love", None)
    assert sc.pick_video([_e("Ben Howard - Only Love (full concert)", 5400)], "Ben Howard", "Only Love", None) is None


def test_dovetek_za_pomlckou_se_ignoruje():
    e = [_e("The Beatles - Rocky Raccoon", 213)]
    assert sc.pick_video(e, "The Beatles", "Rocky Raccoon - Remastered 2009", 213_000)


def test_fronta_bez_redisu_nevyhodi(monkeypatch):
    def boom():
        raise ConnectionError("redis neběží")

    monkeypatch.setattr(sc, "_redis", boom)
    sc.enqueue(["a", "b"])
