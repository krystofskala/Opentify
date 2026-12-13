"""Podobné skladby z ListenBrainz -- náhrada za track.getsimilar z Last.fm,
které od 1. 12. 2026 čtení dává jen s placeným Pro (LFM1, Kryštof 12. 12.:
zdarma místo placeného).

ListenBrainz Labs "similar recordings" počítá podobnost z toho, co lidé
poslouchají ve stejných sezeních (veřejné, bez klíče). Potřebuje MBID
nahrávky: z našeho katalogu (Recording.mbid), jinak hledání v MusicBrainz.
Měřeno 13. 12.: "Fake You Out" -> Arctic Monkeys, Imagine Dragons, Green Day
(podle publika, ne zvuku -- rádio pak stejně filtruje styl)."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from app.catalog.cache import cached_json

logger = logging.getLogger(__name__)

LABS = os.environ.get("LISTENBRAINZ_LABS_URL", "https://labs.api.listenbrainz.org")
ALGORITHM = "session_based_days_9000_session_300_contribution_5_threshold_15_limit_50_skip_30"
TTL = 7 * 24 * 3600
_UA = "Opentify/1.0 (self-hosted music server)"


def _db_mbid(artist: str, title: str) -> str | None:
    from sqlalchemy import func
    from sqlmodel import Session, select

    from app.db import engine
    from app.library.matching import is_variant
    from app.models import Artist, Recording

    with Session(engine) as session:
        rows = session.exec(
            select(Recording)
            .join(Artist, Artist.id == Recording.artist_id)
            .where(func.lower(Recording.title) == title.strip().lower())
            .where(func.lower(Artist.name) == artist.strip().lower())
            .where(Recording.mbid.is_not(None))
        ).all()
    rows.sort(key=is_variant)
    return rows[0].mbid if rows else None


async def _mb_mbid(artist: str, title: str) -> str | None:
    from app.catalog.musicbrainz import get_musicbrainz_client

    def esc(s: str) -> str:
        return s.replace('"', " ")

    try:
        data = await get_musicbrainz_client().search("recording", f'recording:"{esc(title)}" AND artist:"{esc(artist)}"', 5, 0)
    except Exception:  # noqa: BLE001
        return None
    for rec in (data or {}).get("recordings") or []:
        dis = (rec.get("disambiguation") or "").lower()
        if rec.get("id") and "live" not in dis and "demo" not in dis:
            return rec["id"]
    return None


async def similar_tracks(artist: str, title: str, limit: int = 30) -> list[dict[str, Any]]:
    """[{"title", "artist", "match"}] -- tvar jako lastfm.similar_tracks."""
    mbid = await asyncio.to_thread(_db_mbid, artist, title) or await _mb_mbid(artist, title)
    if not mbid:
        return []

    async def fetch() -> list[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(base_url=LABS, headers={"User-Agent": _UA}, timeout=40.0) as client:
                resp = await client.get("/similar-recordings/json", params={"recording_mbids": mbid, "algorithm": ALGORITHM})
                resp.raise_for_status()
                rows = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("ListenBrainz podobné k %s: %s", mbid, exc)
            return []
        top = max((r.get("score") or 0 for r in rows or []), default=0) or 1
        return [
            {"title": r["recording_name"], "artist": r["artist_credit_name"], "match": (r.get("score") or 0) / top}
            for r in rows or []
            if r.get("recording_name") and r.get("artist_credit_name")
        ]

    items = await cached_json(f"lb:similar:v1:{mbid}", TTL, fetch, is_empty=lambda v: not v)
    return list(items or [])[:limit]
