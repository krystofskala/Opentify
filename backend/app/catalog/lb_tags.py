"""Skladby a interpreti žánru (štítku) z ListenBrainz -- náhrada za
tag.gettoptracks / tag.gettopartists z Last.fm, která od 1. 12. 2026 čtení
dává jen s placeným Pro (LFM1, Kryštof 12. 12.: zdarma místo placeného).

ListenBrainz "LB Radio" vrací nahrávky se štítkem podle štítků MusicBrainz
a popularity poslechů (veřejné, bez klíče); jména dodá metadata endpoint.
Pásmo popularity 80–100 % dává známé skladby žánru (měřeno 13. 12.: indie
folk Bright Eyes, Neutral Milk Hotel, Belle and Sebastian; jazz Nat King
Cole, Sarah Vaughan, Dizzy Gillespie) -- méně hitové než Last.fm, ale ve
správném žánru. Výsledek se drží 7 dní (štítky se mění pomalu)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from typing import Any

import httpx

from app.catalog.cache import cached_json

logger = logging.getLogger(__name__)

LB_API = os.environ.get("LISTENBRAINZ_API_URL", "https://api.listenbrainz.org")
TTL = 7 * 24 * 3600
_UA = "Opentify/1.0 (self-hosted music server)"


_gates: dict[int, asyncio.Semaphore] = {}


def _gate() -> asyncio.Semaphore:
    """Nejvýš 2 dotazy naráz (procházení žánrů jich chce desítky)."""
    loop = id(asyncio.get_running_loop())
    if loop not in _gates:
        _gates[loop] = asyncio.Semaphore(2)
    return _gates[loop]


async def _get(path: str, params: dict[str, Any]) -> Any:
    async with _gate(), httpx.AsyncClient(base_url=LB_API, headers={"User-Agent": _UA}, timeout=30.0) as client:
        resp = await client.get(path, params=params)
        resp.raise_for_status()
        return resp.json()


async def tag_tracks(tag: str, limit: int = 50) -> list[dict[str, str]]:
    """Známé skladby žánru: [{"title", "artist", "album"}], pořadí jak je LB vrátí."""
    tag = tag.strip().lower()
    if not tag:
        return []
    count = max(10, min(100, limit))

    async def fetch() -> list[dict[str, str]]:
        try:
            recs = await _get("/1/lb-radio/tags", {"tag": tag, "operator": "or", "pop_begin": 80, "pop_end": 100, "count": count})
            ids = [r["recording_mbid"] for r in recs or [] if r.get("recording_mbid")]
            if not ids:
                return []
            # Po 25: 100 id v adrese LB odmítl (502, 13. 12.).
            meta: dict[str, Any] = {}
            for i in range(0, len(ids), 25):
                part = await _get("/1/metadata/recording/", {"recording_mbids": ",".join(ids[i : i + 25]), "inc": "artist release"})
                meta.update(part or {})
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("ListenBrainz štítek %r: %s", tag, exc)
            return []
        out = []
        for mbid in ids:
            m = (meta or {}).get(mbid) or {}
            title = (m.get("recording") or {}).get("name")
            artist = (m.get("artist") or {}).get("name")
            if title and artist:
                album = (m.get("release") or {}).get("name") or ""
                out.append({"title": title, "artist": artist, "album": album})
        return out

    tracks = await cached_json(f"lb:tag-tracks:v2:{tag}:{count}", TTL, fetch, is_empty=lambda v: not v)
    return list(tracks or [])[:limit]


async def tag_artists(tag: str, limit: int = 30) -> list[str]:
    """Interpreti žánru podle počtu jejich známých skladeb se štítkem."""
    tracks = await tag_tracks(tag, 100)
    counts = Counter(t["artist"] for t in tracks)
    order = {a: i for i, a in reversed(list(enumerate(t["artist"] for t in tracks)))}
    return sorted(counts, key=lambda a: (-counts[a], order[a]))[:limit]


async def tag_albums(tag: str, limit: int = 30) -> list[dict[str, str]]:
    """Alba žánru [{"title", "artist"}] podle počtu jejich známých skladeb se štítkem."""
    tracks = await tag_tracks(tag, 100)
    keys = [(t.get("album") or "", t["artist"]) for t in tracks if t.get("album")]
    counts = Counter(keys)
    first = {k: i for i, k in reversed(list(enumerate(keys)))}
    ordered = sorted(counts, key=lambda k: (-counts[k], first[k]))
    return [{"title": album, "artist": artist} for album, artist in ordered[:limit]]
