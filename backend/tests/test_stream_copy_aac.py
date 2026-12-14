"""RYCH1 (14. 12.): lehká AAC kopie bezztrátových souborů pro appku v telefonu."""
from __future__ import annotations

import asyncio
import os
import time

from app import stream_copy as sc


def test_kdo_je_appka_v_telefonu():
    assert sc.is_phone_app("Dart/3.13 (dart:io)")
    assert sc.is_phone_app("AppleCoreMedia/1.0.0.22F76 (iPhone; U; CPU OS 18_5 like Mac OS X; cs_cz)")
    assert not sc.is_phone_app("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1.15")
    assert not sc.is_phone_app(None)


def test_vypnuto_posila_original(tmp_path, monkeypatch):
    monkeypatch.delenv("STREAM_APP_AAC", raising=False)
    orig = tmp_path / "a.flac"
    orig.write_bytes(b"x" * 10)
    got = asyncio.run(sc.path_for_stream("r1", orig, 900, "Dart/3.13"))
    assert got == orig


def test_hotova_kopie_jde_telefonu_ne_prohlizeci(tmp_path, monkeypatch):
    monkeypatch.setenv("STREAM_APP_AAC", "1")
    monkeypatch.setattr(sc, "CACHE_DIR", tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    orig = tmp_path / "a.flac"
    orig.write_bytes(b"x" * 10)
    copy = sc.aac_copy_path("r2")
    copy.write_bytes(b"y" * 10)
    os.utime(copy, (time.time() + 5, time.time() + 5))
    assert asyncio.run(sc.path_for_stream("r2", orig, 900, "Dart/3.13")) == copy
    assert asyncio.run(sc.path_for_stream("r2", orig, 900, "Mozilla/5.0 (Windows)")) == orig


def test_bez_kopie_nececka_a_spusti_prevod(tmp_path, monkeypatch):
    monkeypatch.setenv("STREAM_APP_AAC", "1")
    monkeypatch.setattr(sc, "CACHE_DIR", tmp_path / "cache")
    started = []

    async def fake(original, copy):
        started.append(copy)
        return True

    monkeypatch.setattr(sc, "convert_aac", fake)
    orig = tmp_path / "b.flac"
    orig.write_bytes(b"x" * 10)

    async def run():
        got = await sc.path_for_stream("r3", orig, 900, "Dart/3.13")
        await asyncio.sleep(0)
        return got

    assert asyncio.run(run()) == orig
    assert started
