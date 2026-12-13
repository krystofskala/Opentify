"""Zkušební mixy kategorií v2 jen pro zkušební profil (MIX-NOVE krok 3)."""
from __future__ import annotations

import asyncio
import random

from app.home import category_mixes as cm
from app.home import generators as g


def test_jiny_profil_nic_nestavi(monkeypatch):
    called = []
    monkeypatch.setattr(cm, "_section_for", lambda cid: called.append(cid) or cm.SECTION)
    token = g.set_home_user("nekdo-jiny")
    try:
        c = next(x for x in cm.CATEGORIES if x.group == "genre")
        asyncio.run(cm._build_trial_v2(c, None, [], [], [], random.Random(1)))  # type: ignore[arg-type]
    finally:
        g._home_user.reset(token)
    assert called == []
