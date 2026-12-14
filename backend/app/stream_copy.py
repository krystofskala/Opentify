"""Menší kopie hi-res souborů pro přehrávání.

FLAC 24 bit / 192 kHz má i 5 Mbit/s (Heart of Gold 114 MB na 3 minuty) a
přes mobil se nestíhal stahovat -- iPhone se zasekával každých pár sekund
(živě 16. 10.). Soubory nad `THRESHOLD_KBPS` se proto pro stream jednou
převedou na FLAC 16 bit / 44,1 kHz (pořád bezztrátově v CD kvalitě, ~1 Mbit/s)
do `MEDIA_ROOT/stream-cache/`. Originál zůstává nedotčený; když se změní
(upgrade souboru), kopie se vyrobí znovu.

Lehká kopie pro telefon (RYCH1, 14. 12.): bezztrátové soubory (FLAC ~26 MB)
se pro appku v telefonu posílají jako AAC 256 kbps (~8 MB). Appka po
klepnutí stahuje celý soubor, než začne hrát -- FLAC byl hlavní důvod
pomalého startu a všech chyb přehrávače v iPhonu (-11800) za listopad
a prosinec. Do sluchátek přes Bluetooth iPhone stejně posílá AAC 256.
Zapíná `STREAM_APP_AAC=1`; kopie se dělají dopředu ve workeru (`pregenerate`)
a stream na kopii nikdy nečeká (není-li hotová, jde originál).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from app.provisioning_service import MEDIA_ROOT

log = logging.getLogger(__name__)

THRESHOLD_KBPS = 2000
CACHE_DIR = MEDIA_ROOT / "stream-cache"
_CONVERT_TIMEOUT_S = 60.0
_LOSSLESS = {".flac", ".wav"}

_locks: dict[str, asyncio.Lock] = {}
_AAC_BITRATE = "256k"
_pending_aac: set[str] = set()
_aac_tasks: set[asyncio.Task] = set()


def app_aac_enabled() -> bool:
    return os.environ.get("STREAM_APP_AAC", "0") == "1"


def is_phone_app(user_agent: str | None) -> bool:
    """Appka v telefonu: celé stažení přes Dart (`Dart/…`), přehrávač iOS
    (`AppleCoreMedia`) a Android ExoPlayer. Prohlížeč na počítači ne."""
    ua = user_agent or ""
    return ua.startswith("Dart/") or "AppleCoreMedia" in ua or "ExoPlayer" in ua


def aac_copy_path(recording_id: str) -> Path:
    return CACHE_DIR / f"{recording_id}.m4a"


async def convert_aac(original: Path, copy: Path) -> bool:
    """Bezztrátový originál -> AAC 256 kbps v MP4 (moov na začátku)."""
    tmp = copy.with_name(copy.name + ".tmp.m4a")
    await asyncio.to_thread(CACHE_DIR.mkdir, parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(original), "-map", "0:a:0", "-map_metadata", "0", "-vn",
        "-c:a", "aac", "-b:a", _AAC_BITRATE, "-movflags", "+faststart", str(tmp),
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), _CONVERT_TIMEOUT_S * 2)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        await asyncio.to_thread(tmp.unlink, missing_ok=True)
        return False
    if proc.returncode != 0:
        log.warning("stream-copy AAC: %s selhal: %s", original.name, (err or b"").decode(errors="replace")[:300])
        await asyncio.to_thread(tmp.unlink, missing_ok=True)
        return False
    await asyncio.to_thread(os.replace, tmp, copy)
    return True


def _spawn_aac(recording_id: str, original: Path) -> None:
    """Kopii udělat na pozadí (stream na ni nečeká)."""
    if recording_id in _pending_aac:
        return
    _pending_aac.add(recording_id)

    async def run() -> None:
        try:
            await convert_aac(original, aac_copy_path(recording_id))
        except Exception:  # noqa: BLE001
            log.exception("stream-copy AAC: %s", original.name)
        finally:
            _pending_aac.discard(recording_id)

    t = asyncio.create_task(run())
    _aac_tasks.add(t)
    t.add_done_callback(_aac_tasks.discard)


def needs_copy(path: Path, bitrate_kbps: int | None) -> bool:
    return path.suffix.lower() in _LOSSLESS and (bitrate_kbps or 0) > THRESHOLD_KBPS


def _fresh(copy: Path, original: Path) -> bool:
    try:
        return copy.stat().st_mtime >= original.stat().st_mtime and copy.stat().st_size > 0
    except OSError:
        return False


async def _convert(original: Path, copy: Path) -> bool:
    tmp = copy.with_name(copy.name + ".tmp.flac")
    await asyncio.to_thread(CACHE_DIR.mkdir, parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(original), "-map", "0:a:0", "-map_metadata", "0",
        "-ar", "44100", "-sample_fmt", "s16", "-c:a", "flac", str(tmp),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), _CONVERT_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("stream-copy: převod %s trval přes %.0f s", original.name, _CONVERT_TIMEOUT_S)
        await asyncio.to_thread(tmp.unlink, missing_ok=True)
        return False
    if proc.returncode != 0:
        log.warning("stream-copy: převod %s selhal: %s", original.name, (err or b"").decode(errors="replace")[:300])
        await asyncio.to_thread(tmp.unlink, missing_ok=True)
        return False
    await asyncio.to_thread(os.replace, tmp, copy)
    log.info("stream-copy: %s převedeno na 44,1 kHz / 16 bit", original.name)
    return True


async def path_for_stream(
    recording_id: str, original: Path, bitrate_kbps: int | None, user_agent: str | None = None
) -> Path:
    """Cesta, kterou poslat klientovi: lehká AAC kopie pro appku v telefonu
    (je-li zapnutá a hotová), menší kopie u hi-res, jinak originál.
    Při chybě převodu vždy originál -- stream nikdy neselže kvůli kopii."""
    if app_aac_enabled() and original.suffix.lower() in _LOSSLESS and is_phone_app(user_agent):
        aac = aac_copy_path(recording_id)
        if await asyncio.to_thread(_fresh, aac, original):
            return aac
        _spawn_aac(recording_id, original)  # příště už lehká; teď nečekat
    if not needs_copy(original, bitrate_kbps):
        return original
    copy = CACHE_DIR / f"{recording_id}.flac"
    if await asyncio.to_thread(_fresh, copy, original):
        return copy
    lock = _locks.setdefault(recording_id, asyncio.Lock())
    async with lock:
        if await asyncio.to_thread(_fresh, copy, original):
            return copy
        try:
            ok = await _convert(original, copy)
        except Exception:  # noqa: BLE001 -- ffmpeg chybí apod.: hrát originál
            log.exception("stream-copy: převod %s spadl", original.name)
            ok = False
    _locks.pop(recording_id, None)
    return copy if ok else original


# --- kopie dopředu (worker) -------------------------------------------------

PREGEN_PER_TICK = 3


def _pregen_candidates(limit: int) -> list[tuple[str, str]]:
    """Bezztrátové soubory, které se nejspíš pustí: hrané za 90 dní (nejvíc
    hrané první) a začátky osobních playlistů; bez hotové AAC kopie."""
    from sqlalchemy import text
    from sqlmodel import Session

    from app.db import engine

    with Session(engine) as session:
        rows = session.exec(  # type: ignore[call-overload]
            text(
                "SELECT m.recording_id, m.storage_path FROM mediaasset m JOIN ("
                " SELECT recording_id AS rid, COUNT(*) AS n FROM listen WHERE played_at > datetime('now','-90 day') GROUP BY recording_id"
                " UNION ALL SELECT pi.recording_id, 1000 FROM playlistitem pi JOIN playlist p ON p.id = pi.playlist_id"
                " WHERE p.source LIKE 'personal:%' AND pi.position < 10"
                ") x ON x.rid = m.recording_id"
                " WHERE m.status = 'AVAILABLE' AND (lower(m.format) IN ('flac','wav'))"
                " GROUP BY m.recording_id ORDER BY MAX(x.n) DESC LIMIT :lim"
            ).bindparams(lim=limit * 20)
        ).all()
    out = []
    for rid, sp in rows:
        if not sp:
            continue
        if not _fresh(aac_copy_path(rid), Path(sp)):
            out.append((rid, sp))
        if len(out) >= limit:
            break
    return out


async def pregenerate() -> int:
    """Jedna dávka kopií (housekeeping workeru). Jen když je lehká kopie zapnutá."""
    if not app_aac_enabled():
        return 0
    todo = await asyncio.to_thread(_pregen_candidates, PREGEN_PER_TICK)
    done = 0
    for rid, sp in todo:
        original = Path(sp)
        if not await asyncio.to_thread(original.exists):
            continue
        if await convert_aac(original, aac_copy_path(rid)):
            done += 1
    if done:
        log.info("stream-copy AAC: %d kopií pro telefon připraveno", done)
    return done
