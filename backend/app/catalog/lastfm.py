"""Last.fm API (https://www.last.fm/api) -- veřejná data pro všechny profily
(oprava překlepů v hledání, žánrové štítky, podobní interpreti, počty
poslechů) a scrobblování jen za profil, který si připojil vlastní účet.

Klíč appky `LASTFM_API_KEY` (+ `LASTFM_API_SECRET` jen pro podepsané volání:
přihlášení a scrobble) je v `.env`. Bez klíče vrací všechno prázdné/None --
zbytek appky jede dál z Deezeru a ListenBrainz.

Limit Last.fm je ~5 req/s na klíč: sdílený limiter přes Redis (víc procesů)
a odpovědi v Redis cache.
"""

from __future__ import annotations

import hashlib
import os
import time
from typing import Any

import httpx

from app.catalog.cache import cached_json
from app.catalog.rate_limit import AsyncRateLimiter, RateLimitBusy

API = "https://ws.audioscrobbler.com/2.0/"
DAY = 24 * 60 * 60

_http = httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "Opentify/1.0"})
_limiter = AsyncRateLimiter(0.25, max_waiters=40, key="lastfm")


def api_key() -> str | None:
    return os.environ.get("LASTFM_API_KEY") or None


def api_secret() -> str | None:
    return os.environ.get("LASTFM_API_SECRET") or None


class LastfmError(RuntimeError):
    pass


class _Transient(Exception):
    """Fronta plná / síť -- výsledek neznámý, ne "nic" (necachovat)."""


# Od 1. 12. 2026 pouští Last.fm čtení jen klíčům s Pro (403, error 33; LFM1,
# Kryštof 12. 12.: Pro nekupovat, náhrada zdarma). Po první takové odpovědi
# se hodinu nevolá vůbec -- jinak by každý dotaz čekal ve frontě limiteru.
_PRO_PAUSE_S = 3600
_pro_blocked_until = 0.0


def read_blocked() -> bool:
    return time.monotonic() < _pro_blocked_until


async def _call(params: dict[str, str], *, raise_transient: bool = False) -> dict[str, Any] | None:
    key = api_key()
    if not key:
        return None
    try:
        await _limiter.wait()
        resp = await _http.get(API, params={**params, "api_key": key, "format": "json"})
        data = resp.json()
    except (httpx.HTTPError, RateLimitBusy) as exc:
        if raise_transient:
            raise _Transient from exc
        return None
    except ValueError:
        return None
    if isinstance(data, dict) and data.get("error") == 33:
        global _pro_blocked_until
        _pro_blocked_until = time.monotonic() + _PRO_PAUSE_S
        if raise_transient:
            raise _Transient
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    return data


def _cache_key(params: dict[str, str]) -> str:
    return "lastfm:" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))


async def get(params: dict[str, str], ttl: int = DAY) -> dict[str, Any] | None:
    """Nepodepsané čtení s cache. Výpadek se necachuje na celé TTL."""
    if not api_key() or read_blocked():
        return None
    key = _cache_key(params)

    async def fetch() -> dict[str, Any]:
        return (await _call(params, raise_transient=True)) or {}

    try:
        data = await cached_json(key, ttl, fetch, is_empty=lambda v: not v)
    except _Transient:
        # 13. 10.: plná fronta (náladový čip = desítky dotazů) se dřív uložila
        # jako "nic" na 10 minut a várky mezitím neměly nové skladby.
        return None
    return data or None


def _sign(params: dict[str, str]) -> str:
    secret = api_secret() or ""
    raw = "".join(f"{k}{v}" for k, v in sorted(params.items()) if k not in ("format", "callback")) + secret
    return hashlib.md5(raw.encode("utf-8")).hexdigest()  # noqa: S324 -- tak to Last.fm chce


async def signed(params: dict[str, str], *, post: bool = False) -> dict[str, Any]:
    """Podepsané volání (přihlášení, scrobble). Vyhodí LastfmError."""
    key, secret = api_key(), api_secret()
    if not key or not secret:
        raise LastfmError("Last.fm není nastavené (LASTFM_API_KEY / LASTFM_API_SECRET)")
    body = {**params, "api_key": key}
    body["api_sig"] = _sign(body)
    body["format"] = "json"
    try:
        await _limiter.wait()
        resp = await (_http.post(API, data=body) if post else _http.get(API, params=body))
        data = resp.json()
    except (httpx.HTTPError, ValueError, RateLimitBusy) as exc:
        raise LastfmError(f"Last.fm nedostupné: {exc}") from exc
    if not isinstance(data, dict) or data.get("error"):
        raise LastfmError(str((data or {}).get("message") or "chyba Last.fm"))
    return data


def _as_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def _int(value: Any) -> int | None:
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


# --- Veřejná data ---------------------------------------------------------


async def artist_correction(name: str) -> str | None:
    """Správně napsané jméno interpreta ("bily strngs" -> "Billy Strings",
    "radiohed" -> "Radiohead"). `artist.getCorrection` vrací i neexistující
    varianty, takže hledání: nejposlouchanější výsledek, když má aspoň 50x
    víc posluchačů než ten se jménem přesně podle dotazu ("kontrast" tak
    zůstane Kontrast, ne High Contrast)."""
    import re
    import unicodedata

    def key(text: str) -> str:
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
        return re.sub(r"[^a-z0-9]+", "", text)

    found = await search_artists(name, limit=8)
    if not found:
        return None
    best = max(found, key=lambda a: a.get("listeners") or 0)
    wanted = key(name)
    if key(best["name"]) == wanted:
        return None
    exact = max((a.get("listeners") or 0 for a in found if key(a["name"]) == wanted), default=0)
    if (best.get("listeners") or 0) >= max(50 * exact, 1000):
        return best["name"]
    return None


async def search_artists(query: str, limit: int = 10) -> list[dict[str, Any]]:
    data = await get({"method": "artist.search", "artist": query.strip(), "limit": str(limit)}, ttl=DAY)
    matches = ((data or {}).get("results") or {}).get("artistmatches") or {}
    return [
        {"name": a.get("name"), "mbid": a.get("mbid") or None, "listeners": _int(a.get("listeners"))}
        for a in _as_list(matches.get("artist"))
        if a.get("name")
    ]


async def artist_info(name: str) -> dict[str, Any] | None:
    data = await get({"method": "artist.getinfo", "artist": name, "autocorrect": "1"}, ttl=DAY)
    artist = (data or {}).get("artist")
    if not isinstance(artist, dict):
        return await _artist_info_free(name)
    stats = artist.get("stats") or {}
    return {
        "name": artist.get("name"),
        "listeners": _int(stats.get("listeners")),
        "playcount": _int(stats.get("playcount")),
        "tags": [t.get("name") for t in _as_list((artist.get("tags") or {}).get("tag")) if t.get("name")],
        "bio": _bio_summary((artist.get("bio") or {}).get("summary")),
    }


async def _artist_info_free(name: str) -> dict[str, Any] | None:
    """Náhrada artist.getInfo bez Last.fm Pro (LFM1, 13. 12.): styly ze
    štítků MusicBrainz, nejsilnější první. Posluchače nevrací -- fanoušci
    Deezeru jsou jiné číslo a appka by je ukázala jako posluchače
    (taste_bridge si Deezer bere sám)."""
    from app.catalog.musicbrainz import artist_tags_by_name

    if not name.strip():
        return None
    try:
        tags = await artist_tags_by_name(name)
    except Exception:  # noqa: BLE001 -- výpadek MB = jako dřív bez štítků
        return None
    if not tags:
        return None
    return {
        "name": name,
        "listeners": None,
        "playcount": None,
        "tags": [t for t, _ in sorted(tags, key=lambda x: -x[1])],
        "bio": None,
    }


def _bio_summary(text: str | None) -> str | None:
    """Krátký text o interpretovi z Last.fm (píšou posluchači) bez odkazu
    "Read more on Last.fm"."""
    import re

    text = re.sub(r"<a [^>]*>.*?</a>", "", text or "").strip()
    text = re.sub(r"<[^>]+>", "", text).strip()
    return text if len(text) >= 40 else None


async def artist_top_tags(name: str, limit: int = 12) -> list[tuple[str, int]]:
    """Štítky interpreta i s vahou 0-100 (getinfo dává jen 5 bez vah --
    úzké styly jako "bluegrass" nebo "shoegaze" tak zapadaly pod "indie")."""
    data = await get({"method": "artist.gettoptags", "artist": name, "autocorrect": "1"}, ttl=7 * DAY)
    tags = _as_list(((data or {}).get("toptags") or {}).get("tag"))
    out = [(t["name"], _int(t.get("count")) or 0) for t in tags if t.get("name")][:limit]
    if out:
        return out
    # Last.fm bez Pro nic nevrátí (LFM1) -> štítky z MusicBrainz, stejný tvar
    # (váha 0-100), aby styly dostali všichni volající najednou (rádio, mixy,
    # Objevy, "Pro tebe · styl").
    from app.catalog.musicbrainz import artist_tags_by_name

    try:
        return (await artist_tags_by_name(name))[:limit]
    except Exception:  # noqa: BLE001 -- výpadek MB = bez štítků, jako dřív
        return []


def _track_tags_params(artist: str, title: str) -> dict[str, str]:
    return {"method": "track.gettoptags", "artist": artist, "track": title, "autocorrect": "1"}


async def track_top_tags(artist: str, title: str, *, cached_only: bool = False) -> list[tuple[str, int]] | None:
    """Štítky skladby s vahou 0-100 (nálady: sad, chill, workout…). Měsíc
    v cache. `cached_only` = jen z cache, bez dotazu (skládání mixů nesmí
    čekat na stovky dotazů; plní je `app/home/mood_tracks.warm`); `None` =
    v cache ještě není."""
    params = _track_tags_params(artist, title)
    if cached_only:
        import json

        from app.catalog.cache import CACHE_PREFIX
        from app.redis_bus import get_redis

        raw = await get_redis().get(CACHE_PREFIX + _cache_key(params))
        if raw is None:
            return None
        data = json.loads(raw) or {}  # uložené prázdné = zjišťovalo se, štítky nemá
    else:
        data = await get(params, ttl=30 * DAY)
    tags = _as_list(((data or {}).get("toptags") or {}).get("tag"))
    return [(t["name"], _int(t.get("count")) or 0) for t in tags if t.get("name")][:20]


async def track_album(artist: str, title: str) -> str | None:
    """Album, ze kterého se skladba na Last.fm nejvíc poslouchá."""
    data = await get({"method": "track.getinfo", "artist": artist, "track": title, "autocorrect": "1"}, ttl=7 * DAY)
    album = ((data or {}).get("track") or {}).get("album") or {}
    return album.get("title") or None


async def similar_artists(name: str, limit: int = 20) -> list[dict[str, Any]]:
    data = await get(
        {"method": "artist.getsimilar", "artist": name, "autocorrect": "1", "limit": str(limit)}, ttl=7 * DAY
    )
    out = [
        {"name": a.get("name"), "mbid": a.get("mbid") or None, "match": float(a.get("match") or 0)}
        for a in _as_list(((data or {}).get("similarartists") or {}).get("artist"))
        if a.get("name")
    ]
    if out:
        return out
    # Last.fm bez Pro (od 1. 12. 2026) -> příbuzní interpreti z Deezeru; shoda
    # podle pořadí (první 1.0, pak klesá), ať platí meze volajících.
    artist = await deezer_artist(name)
    if artist is None or not artist.get("id"):
        return []
    from app.catalog.deezer import get_deezer_client

    try:
        related = await get_deezer_client().artist_related(str(artist["id"]), min(limit, 50)) or []
    except Exception:  # noqa: BLE001
        return []
    n = max(1, len(related))
    return [
        {"name": a.get("name"), "mbid": None, "match": round(1.0 - 0.9 * i / n, 3)}
        for i, a in enumerate(related)
        if a.get("name")
    ]


async def similar_tracks(artist: str, title: str, limit: int = 30) -> list[dict[str, Any]]:
    data = await get(
        {"method": "track.getsimilar", "artist": artist, "track": title, "autocorrect": "1", "limit": str(limit)},
        ttl=7 * DAY,
    )
    out = [
        {"title": t.get("name"), "artist": (t.get("artist") or {}).get("name"), "match": float(t.get("match") or 0)}
        for t in _as_list(((data or {}).get("similartracks") or {}).get("track"))
        if t.get("name") and (t.get("artist") or {}).get("name")
    ]
    if out:
        return out
    # Last.fm bez Pro (od 1. 12. 2026) -> ListenBrainz zdarma.
    try:
        from app.catalog import lb_similar

        return await lb_similar.similar_tracks(artist, title, limit)
    except Exception:  # noqa: BLE001
        return []


async def deezer_artist(name: str) -> dict[str, Any] | None:
    """Interpret na Deezeru se stejným jménem (náhrada Last.fm bez Pro)."""
    from app.catalog.deezer import get_deezer_client
    from app.catalog.musicbrainz import _norm

    try:
        found = await get_deezer_client().search_artist(name, 5)
    except Exception:  # noqa: BLE001
        return None
    want = _norm(name)
    return next((a for a in found if _norm(a.get("name") or "") == want), None)


async def artist_top_tracks(name: str, limit: int = 60) -> list[dict[str, Any]]:
    """Nejposlouchanější skladby interpreta na Last.fm (pořadí = popularita);
    bez Pro (od 1. 12. 2026) z Deezeru."""
    data = await get(
        {"method": "artist.gettoptracks", "artist": name, "autocorrect": "1", "limit": str(limit)}, ttl=DAY
    )
    out = [
        {"title": t.get("name"), "artist": (t.get("artist") or {}).get("name") or name, "playcount": _int(t.get("playcount"))}
        for t in _as_list(((data or {}).get("toptracks") or {}).get("track"))
        if t.get("name")
    ]
    if out:
        return out
    artist = await deezer_artist(name)
    if artist is None or not artist.get("id"):
        return []
    from app.catalog.deezer import get_deezer_client

    try:
        top = await get_deezer_client().artist_top(str(artist["id"]), min(limit, 100)) or []
    except Exception:  # noqa: BLE001
        return []
    return [
        {"title": t.get("title"), "artist": (t.get("artist") or {}).get("name") or name, "playcount": None}
        for t in top
        if t.get("title")
    ]


async def top_albums(name: str, limit: int = 30) -> list[dict[str, Any]]:
    data = await get(
        {"method": "artist.gettopalbums", "artist": name, "autocorrect": "1", "limit": str(limit)}, ttl=DAY
    )
    return [
        {"title": a.get("name"), "playcount": _int(a.get("playcount"))}
        for a in _as_list(((data or {}).get("topalbums") or {}).get("album"))
        if a.get("name")
    ]


async def tag_top_tracks(tag: str, limit: int = 50) -> list[dict[str, Any]]:
    data = await get({"method": "tag.gettoptracks", "tag": tag, "limit": str(limit)}, ttl=DAY)
    out = [
        {"title": t.get("name"), "artist": (t.get("artist") or {}).get("name")}
        for t in _as_list(((data or {}).get("tracks") or {}).get("track"))
        if t.get("name") and (t.get("artist") or {}).get("name")
    ]
    if out:
        return out
    # Last.fm bez Pro nic nevrátí (od 1. 12. 2026) -> ListenBrainz zdarma.
    try:
        from app.catalog import lb_tags

        return await lb_tags.tag_tracks(tag, limit)
    except Exception:  # noqa: BLE001 -- doplněk, výpadek nesmí shodit volajícího
        return []


async def tag_top_artists(tag: str, limit: int = 30) -> list[str]:
    data = await get({"method": "tag.gettopartists", "tag": tag, "limit": str(limit)}, ttl=DAY)
    out = [a["name"] for a in _as_list(((data or {}).get("topartists") or {}).get("artist")) if a.get("name")]
    if out:
        return out
    try:
        from app.catalog import lb_tags

        return await lb_tags.tag_artists(tag, limit)
    except Exception:  # noqa: BLE001
        return []


async def tag_top_albums(tag: str, limit: int = 30) -> list[dict[str, str]]:
    data = await get({"method": "tag.gettopalbums", "tag": tag, "limit": str(limit)}, ttl=DAY)
    out = [
        {"title": a["name"], "artist": (a.get("artist") or {}).get("name") or ""}
        for a in _as_list(((data or {}).get("albums") or {}).get("album"))
        if a.get("name") and (a.get("artist") or {}).get("name")
    ]
    if out:
        return out
    try:
        from app.catalog import lb_tags

        return await lb_tags.tag_albums(tag, limit)
    except Exception:  # noqa: BLE001
        return []


async def tag_summary(tag: str) -> str | None:
    """Krátký popis žánru z Last.fm wiki (bez HTML a odkazu "Read more")."""
    import html
    import re

    data = await get({"method": "tag.getinfo", "tag": tag}, ttl=7 * DAY)
    text = (((data or {}).get("tag") or {}).get("wiki") or {}).get("summary") or ""
    text = re.sub(r"<a [^>]*>Read more on Last\.fm</a>\.?", "", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    return text or await _tag_summary_wikipedia(tag)


_GENRE_HINT = {"cs": ("hudeb", "žánr", "styl"), "en": ("music", "genre", "style")}


async def _tag_summary_wikipedia(tag: str) -> str | None:
    """Popis žánru z Wikipedie, když Last.fm mlčí (LFM1, 13. 12.): česky,
    jinak anglicky; jen článek, jehož popis mluví o hudbě/žánru (jinak by
    „Metal“ vrátil kov)."""
    from app.catalog.wikimedia import get_wikimedia_client

    wiki = get_wikimedia_client()
    base = tag.strip()
    if not base:
        return None
    titles = [base[:1].upper() + base[1:]]
    for lang, hints in _GENRE_HINT.items():
        extra = [f"{titles[0]} (hudba)"] if lang == "cs" else [f"{titles[0]} music", f"{titles[0]} (music)"]
        for title in titles + extra:
            try:
                data = await wiki._get_wikipedia_summary(lang, title.replace(" ", "_"))
            except Exception:  # noqa: BLE001
                continue
            if not data or data.get("type") != "standard":
                continue
            about = f"{data.get('description') or ''} {(data.get('extract') or '')[:300]}".lower()
            if any(h in about for h in hints) and (data.get("extract") or "").strip():
                return data["extract"].strip()
    return None
