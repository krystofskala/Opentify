"""Denní mixy v2 naostro (Kryštof 15. 12. 🅰️): v LIVE profilu v2 nahrazuje
staré mixy, když v2 nic nepostaví nebo spadne, postaví se staré."""

import asyncio

import pytest

from app.home import daily_v2
from app.home import generators as g
from app.home import personal_mixes as pm


class _OldPath(Exception):
    pass


def _setup(monkeypatch, v2_result):
    saved = []
    monkeypatch.setattr(g, "home_user", lambda: "demo-user")
    monkeypatch.setattr(daily_v2, "LIVE", {"demo-user"})
    monkeypatch.setattr(pm, "_already_built", lambda *a: None)
    monkeypatch.setattr(g, "_save_snapshot", lambda key, payload: saved.append((key, payload)))

    async def fake_build(user_id, day):
        if isinstance(v2_result, Exception):
            raise v2_result
        return v2_result

    monkeypatch.setattr(daily_v2, "build", fake_build)

    def old_path(_user):
        raise _OldPath

    monkeypatch.setattr(pm, "load_taste", old_path)
    return saved


def test_live_profil_bere_v2_a_stare_nestavi(monkeypatch):
    saved = _setup(monkeypatch, 5)
    assert asyncio.run(pm.build_daily_mixes()) == 5
    assert saved and saved[0][0] == "personal:daily-mixes" and saved[0][1]["count"] == 5


@pytest.mark.parametrize("result", [0, RuntimeError("v2 spadla")])
def test_bez_v2_se_postavi_stare(monkeypatch, result):
    _setup(monkeypatch, result)
    with pytest.raises(_OldPath):
        asyncio.run(pm.build_daily_mixes())


def test_live_uklada_jako_bezny_denni_mix():
    assert daily_v2.LIVE_SOURCE == "personal:daily-mix:"
    assert not daily_v2.SOURCE.startswith(daily_v2.LIVE_SOURCE)
