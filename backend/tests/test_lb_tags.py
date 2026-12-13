"""Žánr z ListenBrainz místo mrtvého Last.fm (LFM1, 13. 12.)."""
from __future__ import annotations

import asyncio

from app.catalog import lb_tags


def test_interpreti_podle_poctu_skladeb(monkeypatch):
    async def fake(tag, limit=50):
        return [
            {"title": "a", "artist": "Bright Eyes"},
            {"title": "b", "artist": "Belle and Sebastian"},
            {"title": "c", "artist": "Bright Eyes"},
            {"title": "d", "artist": "EELS"},
        ]

    monkeypatch.setattr(lb_tags, "tag_tracks", fake)
    assert asyncio.run(lb_tags.tag_artists("indie folk", 2)) == ["Bright Eyes", "Belle and Sebastian"]


def test_lastfm_bez_pro_pouzije_listenbrainz(monkeypatch):
    from app.catalog import lastfm

    async def empty(params, ttl=0):
        return None

    async def lb(tag, limit=50):
        return [{"title": "Ladder Song", "artist": "Bright Eyes"}]

    monkeypatch.setattr(lastfm, "get", empty)
    monkeypatch.setattr(lb_tags, "tag_tracks", lb)
    assert asyncio.run(lastfm.tag_top_tracks("indie folk")) == [{"title": "Ladder Song", "artist": "Bright Eyes"}]


def test_podobne_bez_mbid_nic(monkeypatch):
    from app.catalog import lb_similar

    monkeypatch.setattr(lb_similar, "_db_mbid", lambda a, t: None)

    async def none(a, t):
        return None

    monkeypatch.setattr(lb_similar, "_mb_mbid", none)
    assert asyncio.run(lb_similar.similar_tracks("x", "y")) == []


def test_alba_zanru(monkeypatch):
    async def fake(tag, limit=50):
        return [
            {"title": "a", "artist": "Bon Iver", "album": "For Emma"},
            {"title": "b", "artist": "Fleet Foxes", "album": "Helplessness Blues"},
            {"title": "c", "artist": "Bon Iver", "album": "For Emma"},
            {"title": "d", "artist": "X", "album": ""},
        ]

    monkeypatch.setattr(lb_tags, "tag_tracks", fake)
    assert asyncio.run(lb_tags.tag_albums("indie folk", 5)) == [
        {"title": "For Emma", "artist": "Bon Iver"},
        {"title": "Helplessness Blues", "artist": "Fleet Foxes"},
    ]
