"""Rozbor stylu a nálady i pro skladby, které nemáme stažené (MOOD1,
Kryštof 13. 12. „jo prosím“).

Nálada se musí znát už při výběru skladeb do mixů, Objevů a rádia, ne až po
stažení. Proto:

1. Každý kandidát, kterého stavitelé najdou (`generators._ingest_tracks`),
   a známé skladby bez rozboru jdou do fronty `style:queue` (Redis).
2. Worker po malých dávkách najde skladbu na YouTube (stejný interpret,
   název a délka do 15 s), stáhne zvuk v nízké kvalitě (1-2 MB), vyřízne
   30 s ze středu do WAV v `CLIP_DIR` a stažený zvuk hned smaže.
3. Služba `analyzer` WAV rozebere stejnými modely jako stažené soubory,
   uloží jen čísla do `TrackStyle` se `source = "yt"` a WAV smaže. Když se
   skladba později stáhne celá, rozbor ze souboru ho přepíše.
4. Ze stejného staženého zvuku worker hned spočítá energii a tempo
   (`TrackFeatures`, `source = "yt"`, PREV1 14. 12.) -- místo ukázek Deezeru.

Měřeno 13. 12. na 10 stažených skladbách: nálady se od rozboru celého
souboru liší o 0,003-0,03 (stupnice 0-1), styl kosinus 0,94. Ukázky
Deezeru ne -- jejich podmínky (III(4), III(8)) to zakazují. Jen pro
vlastní server, ne do prodejní verze (bez stahování).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from sqlmodel import Session, select

from app.db import engine

logger = logging.getLogger(__name__)

QUEUE = "style:queue"
QUEUE_MAX = 50_000
CLIP_DIR = Path(os.environ.get("STYLE_CLIP_DIR", "/data/db/style-clips"))
CLIP_S = 30
SR = 16000
MAX_WAITING = 40  # tolik WAV smí čekat na analyzer, pak worker počká
PER_TICK = 6
DURATION_TOLERANCE_S = 15
RETRY_TTL_S = 6 * 3600
MISS_TTL_S = 30 * 86400
BACKFILL_WHEN_BELOW = 100
BACKFILL_BATCH = 300


_sync_client = None


def _redis():
    """Synchronní klient -- fronta se plní z `_ingest_tracks` ve vlákně, kde
    `redis_bus.get_redis()` (vázaný na běžící smyčku) nefunguje."""
    global _sync_client
    if _sync_client is None:
        import redis

        _sync_client = redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"), socket_timeout=2, socket_connect_timeout=2)
    return _sync_client


def enqueue(recording_ids: list[str], front: bool = False) -> None:
    """Přidat do fronty (bez duplicit, starší mají přednost; `front` = hned
    na začátek, např. nové v Pusť teď). Nikdy nevyhodí -- fronta je doplněk,
    stavbu mixu nesmí zastavit."""
    ids = [r for r in dict.fromkeys(recording_ids) if r]
    if not ids:
        return
    try:
        r = _redis()
        now = time.time()
        if front:
            r.zadd(QUEUE, {rid: 0 for rid in ids})
        else:
            r.zadd(QUEUE, {rid: now for rid in ids}, nx=True)
        if r.zcard(QUEUE) > QUEUE_MAX:
            r.zremrangebyrank(QUEUE, QUEUE_MAX, -1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("fronta rozboru nedostupná: %s", exc)


def _miss_key(recording_id: str) -> str:
    return f"style:miss:{recording_id}"


def _needs(recording_ids: list[str]) -> dict[str, tuple[str, str, int | None, bool, bool]]:
    """Ze skladeb ty, kterým chybí rozbor nálad/stylu nebo energie a nečekají
    na rozbor souboru: id -> (interpret, název, délka ms, chybí styl, chybí energie)."""
    from app import preview_features
    from app.models import Artist, MediaAsset, MediaAssetStatus, Recording, TrackStyle

    with Session(engine) as session:
        done = set(session.exec(select(TrackStyle.recording_id).where(TrackStyle.recording_id.in_(recording_ids))).all())  # type: ignore[attr-defined]
        have_file = set(
            session.exec(
                select(MediaAsset.recording_id).where(
                    MediaAsset.recording_id.in_(recording_ids),  # type: ignore[attr-defined]
                    MediaAsset.status == MediaAssetStatus.AVAILABLE,
                )
            ).all()
        )
    candidates = [r for r in recording_ids if r not in have_file]
    no_energy = set(preview_features.missing(candidates)) if candidates else set()
    want = [r for r in candidates if r not in done or r in no_energy]
    if not want:
        return {}
    with Session(engine) as session:
        rows = session.exec(
            select(Recording.id, Artist.name, Recording.title, Recording.duration_ms)
            .join(Artist, Artist.id == Recording.artist_id)
            .where(Recording.id.in_(want))  # type: ignore[attr-defined]
        ).all()
    return {
        rid: (name, title, dur, rid not in done, rid in no_energy) for rid, name, title, dur in rows if name and title
    }


def _words(text: str) -> str:
    from app.catalog.service import normalize_title

    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", normalize_title(text or "").lower())).strip()


def pick_video(entries: list[dict], artist: str, title: str, duration_ms: int | None) -> dict | None:
    """Video stejné skladby: název obsahuje název skladby, interpret v názvu
    videa nebo kanálu, délka do 15 s (13. 12. dvě z 12 hledání trefila jiné
    video, jedno dvouhodinové). Bez známé délky (7 z 12 nenalezených) jen
    video 1-10 min."""
    # " - Remastered 2009", " - Radio Edit", " - Live At ..." na YouTube
    # v názvu nebývá (13. 12.: 5 z 12 nenalezených).
    want_title, want_artist = _words(title.split(" - ")[0]), _words(artist)
    if not want_title or not want_artist:
        return None
    for e in entries:
        if not e or not e.get("duration"):
            continue
        dur = float(e["duration"])
        if duration_ms and abs(dur - duration_ms / 1000) > DURATION_TOLERANCE_S:
            continue
        if not duration_ms and not (60 <= dur <= 600):
            continue  # délku neznáme: aspoň ne mix, záznam koncertu ani útržek
        name = _words(e.get("title") or "")
        channel = _words(e.get("channel") or e.get("uploader") or "")
        if want_title not in name:
            continue
        if want_artist not in name and want_artist not in channel:
            continue
        return e
    return None


def _fetch_clip(
    recording_id: str, artist: str, title: str, duration_ms: int | None, style: bool = True, energy: bool = True
) -> bool | None:
    """Synchronní (yt-dlp, ffmpeg) -- volat přes `asyncio.to_thread`.
    `style`: WAV pro analyzer (nálady, styl); `energy`: energie a tempo hned tady.
    True = hotovo, False = na YouTube není (nezkoušet měsíc), None = chvilková
    chyba (zkusit za `RETRY_TTL_S`)."""
    import yt_dlp

    from app.providers import _ytdlp_proxy_opts

    base = {"quiet": True, "no_warnings": True, "socket_timeout": 20, **_ytdlp_proxy_opts()}
    try:
        with yt_dlp.YoutubeDL({**base, "extract_flat": "in_playlist"}) as ydl:
            info = ydl.extract_info(f"ytsearch5:{artist} - {title}", download=False)
    except Exception as exc:  # noqa: BLE001
        logger.info("úryvek %s: hledání selhalo: %s", recording_id[:8], str(exc)[:120])
        return None  # chvilková chyba (proxy, síť)
    video = pick_video(list((info or {}).get("entries") or []), artist, title, duration_ms)
    if video is None:
        return False
    url = video.get("url") or f"https://www.youtube.com/watch?v={video.get('id')}"
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="style-") as tmp:
        try:
            with yt_dlp.YoutubeDL({**base, "format": "249/250/251/bestaudio", "outtmpl": f"{tmp}/a.%(ext)s"}) as ydl:
                ydl.download([url])
        except Exception as exc:  # noqa: BLE001
            logger.info("úryvek %s: stažení selhalo: %s", recording_id[:8], str(exc)[:120])
            # Věkové omezení se nespraví; chyby spojení přes proxy (SSL, 403)
            # bývají chvilkové -- zkusit znovu za pár hodin, ne za 30 dní.
            return False if "age" in str(exc).lower() or "sign in" in str(exc).lower() else None
        files = list(Path(tmp).glob("a.*"))
        if not files:
            return False
        start = max(0.0, float(video["duration"]) / 2 - CLIP_S / 2)
        ok_energy = False
        if energy:
            from app import preview_features

            ok_energy = preview_features.analyze_file(recording_id, str(files[0]), start, CLIP_S)
        if not style:
            return ok_energy
        part = CLIP_DIR / f"{recording_id}.wav.part"
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.1f}", "-i", str(files[0]), "-t", str(CLIP_S),
             "-ac", "1", "-ar", str(SR), "-f", "wav", str(part)],
            capture_output=True, timeout=60,
        )
        if proc.returncode != 0 or not part.exists() or part.stat().st_size < SR * 2 * 5:
            part.unlink(missing_ok=True)
            return False
        part.rename(CLIP_DIR / f"{recording_id}.wav")  # analyzer bere jen hotové .wav
    return True


def _waiting() -> int:
    try:
        return sum(1 for _ in CLIP_DIR.glob("*.wav"))
    except OSError:
        return 0


def _backfill() -> list[str]:
    """Známé skladby (poslechy) a skladby ve vygenerovaných playlistech bez
    rozboru a bez souboru -- nejposlouchanější první."""
    from sqlalchemy import text

    with Session(engine) as session:
        rows = session.exec(  # type: ignore[call-overload]
            text(
                "SELECT rid FROM ("
                " SELECT l.recording_id AS rid, COUNT(*) AS n FROM listen l GROUP BY l.recording_id"
                " UNION ALL"
                " SELECT pi.recording_id, 0 FROM playlistitem pi JOIN playlist p ON p.id = pi.playlist_id"
                " WHERE p.source LIKE 'personal:%' OR p.source LIKE 'home:%'"
                ") x LEFT JOIN trackstyle t ON t.recording_id = x.rid"
                " LEFT JOIN trackfeatures f ON f.recording_id = x.rid"
                " LEFT JOIN mediaasset m ON m.recording_id = x.rid AND m.status = 'AVAILABLE'"
                " WHERE m.recording_id IS NULL AND (t.recording_id IS NULL OR f.recording_id IS NULL"
                " OR (f.version = 0 AND f.source IS NULL))"
                " GROUP BY rid ORDER BY MAX(n) DESC LIMIT :lim"
            ).bindparams(lim=BACKFILL_BATCH * 3)
        ).all()
    ids = [row[0] for row in rows]
    try:
        missed = _redis().mget([_miss_key(r) for r in ids]) if ids else []
    except Exception:  # noqa: BLE001
        missed = [None] * len(ids)
    return [r for r, m in zip(ids, missed) if not m][:BACKFILL_BATCH]


async def tick(r, consumer: str) -> int:
    """Jedna dávka ve workeru (zámek napříč replikami). Vrací počet
    připravených úryvků."""
    import asyncio

    if not await r.set("maintenance:style-clips", consumer, nx=True, ex=120):
        return 0
    try:
        if await asyncio.to_thread(_waiting) >= MAX_WAITING:
            return 0
        if await r.zcard(QUEUE) < BACKFILL_WHEN_BELOW:
            await asyncio.to_thread(enqueue, await asyncio.to_thread(_backfill))
        popped = await r.zpopmin(QUEUE, PER_TICK * 3)
        ids = [(m.decode() if isinstance(m, bytes) else m) for m, _ in popped]
        if not ids:
            return 0
        todo = await asyncio.to_thread(_needs, ids)
        made = 0
        for rid, (artist, title, dur, style, energy) in list(todo.items())[:PER_TICK]:
            if await r.get(_miss_key(rid)):
                continue
            ok = await asyncio.to_thread(_fetch_clip, rid, artist, title, dur, style, energy)
            if ok:
                made += 1
            else:
                await r.set(_miss_key(rid), 1, ex=MISS_TTL_S if ok is False else RETRY_TTL_S)
        rest = list(todo)[PER_TICK:]
        if rest:  # nestihnuté zpátky na začátek fronty
            await r.zadd(QUEUE, {rid: 0 for rid in rest})
        if made:
            logger.info("rozbor stylu: %d úryvků připraveno (fronta %d)", made, await r.zcard(QUEUE))
        return made
    finally:
        await r.delete("maintenance:style-clips")
