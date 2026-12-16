"""Open Shazam: rozpoznání skladby z krátké nahrávky mikrofonu.

Soukromí (uživatel chtěl anonymní řešení):
  - nahrávka jde jen na tenhle server a po rozpoznání se zahodí (dočasný
    soubor), nikam se neukládá;
  - ze zvuku se tady spočítá otisk (Shazam signature, knihovna shazamio) a
    Shazamu jde JEN otisk -- ne zvuk, ne účet, ne údaje o telefonu; každý
    dotaz nese nové náhodné identifikátory;
  - dotaz jde přes Mullvad VPN (`SHAZAM_PROXY`, výchozí gluetun). Bez proxy
    se rozpoznávání odmítne, nikdy nejde z domácí IP. Gluetun má kill
    switch -- když VPN spadne, dotaz neprojde vůbec.

Knihovna je neoficiální (zpětně rozluštěný protokol Shazamu) -- jednou se
může rozbít; chyby se hlásí jako 502, ne jako "nic nenalezeno".
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from typing import Any

MAX_UPLOAD_BYTES = 4 * 1024 * 1024
MAX_SECONDS = 20


class RecognizeError(Exception):
    pass


@dataclass
class Match:
    title: str
    artist: str
    album: str | None
    isrc: str | None
    cover_url: str | None
    shazam_key: str | None


def _proxy() -> str | None:
    value = os.environ.get("SHAZAM_PROXY", "http://gluetun:8888").strip()
    return value or None


async def _to_wav(raw: bytes) -> bytes:
    # Do souboru, ne rourou: MP4 z iOS MediaRecorderu nemusí mít hlavičku na
    # začátku a ffmpeg ho z roury nepřečte.
    with tempfile.NamedTemporaryFile(suffix=".bin") as src:
        src.write(raw)
        src.flush()
        proc = await asyncio.create_subprocess_exec(
            # Nahraný soubor smí být jen samotné audio -- žádné odkazy na jiné
            # soubory nebo síť (playlisty typu HLS/concat).
            "ffmpeg", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", src.name, "-t", str(MAX_SECONDS),
            "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            wav, err = await asyncio.wait_for(proc.communicate(), timeout=30)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise RecognizeError("dekódování nahrávky trvalo moc dlouho") from None
    if proc.returncode != 0 or len(wav) < 16000:
        raise RecognizeError(f"nahrávku se nepodařilo dekódovat: {err.decode(errors='replace')[:200]}")
    return wav


def _parse(result: dict[str, Any]) -> Match | None:
    track = result.get("track") or {}
    title = (track.get("title") or "").strip()
    artist = (track.get("subtitle") or "").strip()
    if not title or not artist:
        return None
    album = None
    for section in track.get("sections") or []:
        for meta in section.get("metadata") or []:
            if (meta.get("title") or "").lower() in ("album", "album:") and meta.get("text"):
                album = meta["text"].strip()
    images = track.get("images") or {}
    return Match(
        title=title,
        artist=artist,
        album=album,
        isrc=track.get("isrc"),
        cover_url=images.get("coverarthq") or images.get("coverart"),
        shazam_key=track.get("key"),
    )


_RATE = 16000  # _to_wav: mono, 16 kHz, 16 bit
WINDOW_S = 12  # nejdelší úsek, ze kterého shazamio dělá otisk


def windows(wav: bytes) -> list[bytes]:
    """Výřezy nahrávky, které se zkusí postupně (SHZ1, Kryštof 16. 12.).

    shazamio z delší nahrávky bere jen prostředních ~10 s; oficiální Shazam
    zkouší čím dál delší poslech. Tady: nahrávka do 12 s celá, delší jako
    poslední 12 s (nejnovější zvuk -- appka posílá rostoucí nahrávku),
    pak prvních 12 s a prostředek. Stejné výřezy se nezkoušejí dvakrát.
    """
    pcm = _pcm(wav)
    size = WINDOW_S * _RATE * 2
    if pcm is None or len(pcm) <= size:
        return [wav]
    mid = (len(pcm) - size) // 4 * 2
    out: list[bytes] = []
    for start in (len(pcm) - size, 0, mid):
        piece = _wav(pcm[start:start + size])
        if piece not in out:
            out.append(piece)
    return out


def _pcm(wav: bytes) -> bytes | None:
    """Data z WAV od ffmpeg (do roury píše i blok LIST a velikosti 0xFFFFFFFF,
    proto hledat blok `data` a brát všechno za ním)."""
    if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= len(wav):
        tag, length = wav[pos:pos + 4], int.from_bytes(wav[pos + 4:pos + 8], "little")
        if tag == b"data":
            pcm = wav[pos + 8:]
            return pcm[: len(pcm) // 2 * 2]
        pos += 8 + length + (length & 1)
    return None


def _wav(pcm: bytes) -> bytes:
    fmt = (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + _RATE.to_bytes(4, "little") \
        + (_RATE * 2).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
    return (b"RIFF" + (36 + len(pcm)).to_bytes(4, "little") + b"WAVE" + b"fmt " + (16).to_bytes(4, "little") + fmt
            + b"data" + len(pcm).to_bytes(4, "little") + pcm)


async def recognize(raw: bytes) -> Match | None:
    """`None` = zvuk v pořádku, ale Shazam skladbu nezná / neslyšel."""
    if len(raw) > MAX_UPLOAD_BYTES:
        raise RecognizeError("nahrávka je moc velká")
    proxy = _proxy()
    if proxy is None:
        raise RecognizeError("rozpoznávání je vypnuté: chybí VPN proxy (SHAZAM_PROXY)")
    from shazamio import SearchParams, Shazam

    wav = await _to_wav(raw)
    shazam = Shazam(language="cs-CZ", endpoint_country="CZ")
    params = SearchParams(segment_duration_seconds=WINDOW_S)
    for piece in windows(wav):
        try:
            result = await asyncio.wait_for(shazam.recognize(data=piece, proxy=proxy, options=params), timeout=25)
        except Exception as exc:  # noqa: BLE001 - síť/VPN/změna protokolu
            raise RecognizeError(f"Shazam neodpověděl: {type(exc).__name__}") from exc
        match = _parse(result)
        if match is not None:
            return match
    return None


async def fetch_cover(url: str | None) -> bytes | None:
    """Obal z Shazamu (Apple CDN) stáhne server -- taky přes VPN -- a uloží
    ho k sobě; telefon ho pak načítá jen z vlastního serveru."""
    proxy = _proxy()
    if not url or proxy is None:
        return None
    import httpx

    try:
        async with httpx.AsyncClient(proxy=proxy, timeout=15, follow_redirects=True) as client:
            response = await client.get(url.replace("400x400", "1000x1000"))
            response.raise_for_status()
            return response.content if len(response.content) < 5 * 1024 * 1024 else None
    except Exception:  # noqa: BLE001 - obal je jen bonus
        return None
