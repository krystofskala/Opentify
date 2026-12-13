"""Náhrady artist.getInfo a tag.getInfo bez Last.fm Pro (LFM1)."""
from __future__ import annotations

import asyncio

from app.catalog import lastfm, musicbrainz, wikimedia


async def _none(*a, **k):
    return None


def test_artist_info_bere_styly_z_musicbrainz(monkeypatch):
    monkeypatch.setattr(lastfm, "get", _none)

    async def tags(name):
        return [("folk", 40), ("indie folk", 100)]

    monkeypatch.setattr(musicbrainz, "artist_tags_by_name", tags)
    info = asyncio.run(lastfm.artist_info("Fleet Foxes"))
    assert info["tags"] == ["indie folk", "folk"]
    assert info["name"] == "Fleet Foxes"
    assert info["listeners"] is None


def test_artist_info_bez_stitku_je_none(monkeypatch):
    monkeypatch.setattr(lastfm, "get", _none)

    async def tags(name):
        return []

    monkeypatch.setattr(musicbrainz, "artist_tags_by_name", tags)
    assert asyncio.run(lastfm.artist_info("Nikdo")) is None


class _Wiki:
    def __init__(self, pages):
        self.pages = pages

    async def _get_wikipedia_summary(self, lang, title):
        return self.pages.get((lang, title))


def test_tag_summary_z_wikipedie_jen_hudebni_clanek(monkeypatch):
    monkeypatch.setattr(lastfm, "get", _none)
    pages = {
        ("cs", "Metal"): {"type": "standard", "description": "chemický prvek", "extract": "Kov je ..."},
        ("cs", "Metal_(hudba)"): {"type": "standard", "description": "hudební žánr", "extract": "Metal je hudební žánr."},
    }
    monkeypatch.setattr(wikimedia, "get_wikimedia_client", lambda: _Wiki(pages))
    assert asyncio.run(lastfm.tag_summary("metal")) == "Metal je hudební žánr."


def test_tag_summary_nic_nenajde(monkeypatch):
    monkeypatch.setattr(lastfm, "get", _none)
    monkeypatch.setattr(wikimedia, "get_wikimedia_client", lambda: _Wiki({}))
    assert asyncio.run(lastfm.tag_summary("xyz")) is None
