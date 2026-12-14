"""Rozbor zvuku (energie, tempo) pro skladby, které ještě nejsou stažené --
nové v Pusť teď, objevy, mixy. Bez něj by řazení podle plynulosti a nálady
zvuku nové skladby nevidělo (dostaly by průměr).

Od 14. 12. (PREV1, Kryštof: „už to má být přepnuté na YT klipy“) z úryvku
YouTube ve stejné frontě jako rozbor nálad (`app/style_clips.py`): úryvek se
stáhne v nízké kvalitě, spočítají se čísla, zvuk se smaže. Dřív z 30s ukázek
Deezeru -- jejich podmínky (III(4), III(8)) rozbor i ukládání zakazují;
staré řádky (version 0 bez `source`) fronta postupně přepočítá z YouTube.

- Výsledek jde do `TrackFeatures` s `version = 0`, `source = "yt"`: až se
  stáhne celý soubor, rozbor z něj ho přepíše (`loudness._pending_ids`).
- Úryvek je kus ze středu skladby, takže začátek/konec = energie úryvku a
  hlasitost okrajů se nevyplňuje (nevíme).
- Nikdy se na něj nečeká: co ještě nemá rozbor, jde dopředu fronty.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess

from sqlmodel import Session, select

from app.db import engine

logger = logging.getLogger(__name__)

PREVIEW_VERSION = 0
_TIMEOUT_S = 30


def decode_file(path: str, start_s: float, length_s: float) -> bytes | None:
    """Kus souboru jako PCM s16le mono pro `audio_features.compute`."""
    from app.audio_features import SR

    try:
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-ss", f"{start_s:.1f}", "-i", path,
             "-t", str(length_s), "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "pipe:1"],
            capture_output=True, timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 and proc.stdout else None


def analyze_file(recording_id: str, path: str, start_s: float, length_s: float) -> bool:
    """Synchronní: rozbor kusu staženého úryvku a uložení (source "yt")."""
    from app import audio_features

    try:
        pcm = decode_file(path, start_s, length_s)
        features = audio_features.compute(pcm) if pcm else None
    except Exception as exc:  # noqa: BLE001 -- doplněk, nesmí nic shodit
        logger.info("úryvek %s: rozbor energie selhal: %s", recording_id[:8], exc)
        return False
    if not features:
        return False
    _store(recording_id, features, source="yt")
    return True


def _store(recording_id: str, features: dict, source: str | None = "yt") -> None:
    from app.models import TrackFeatures
    from app.utils import utcnow

    with Session(engine) as session:
        row = session.get(TrackFeatures, recording_id)
        if row is not None and row.version > PREVIEW_VERSION:
            return  # mezitím rozbor z celého souboru -- ten má přednost
        row = row or TrackFeatures(recording_id=recording_id)
        row.energy = features.get("energy")
        row.intro_energy = row.outro_energy = features.get("energy")
        row.intro_level_db = row.outro_level_db = None
        row.bpm = features.get("bpm")
        row.bpm_confidence = features.get("bpm_confidence")
        row.flatness = features.get("flatness")
        row.high_ratio = features.get("high_ratio")
        row.centroid_hz = features.get("centroid_hz")
        row.version = PREVIEW_VERSION
        row.source = source
        row.updated_at = utcnow()
        session.add(row)
        session.commit()


def missing(recording_ids: list[str]) -> list[str]:
    """Skladby bez rozboru energie (nebo jen se starým z ukázky Deezeru)."""
    from app.models import TrackFeatures

    ids = list(dict.fromkeys(recording_ids))
    with Session(engine) as session:
        good = set(
            session.exec(
                select(TrackFeatures.recording_id).where(
                    TrackFeatures.recording_id.in_(ids),  # type: ignore[attr-defined]
                    (TrackFeatures.version > PREVIEW_VERSION) | (TrackFeatures.source.is_not(None)),  # type: ignore[union-attr]
                )
            ).all()
        )
    return [r for r in ids if r not in good]


async def ensure(recording_ids: list[str], timeout_s: float = 4.0) -> int:
    """Skladby bez rozboru dopředu fronty úryvků z YouTube. Nečeká (úryvek
    trvá ~3 s a dělá ho worker); řazení použije, co už je, a příští várka
    bude mít čísla. `timeout_s` zůstává kvůli volajícím. Vrací 0."""
    from app import style_clips

    todo = await asyncio.to_thread(missing, recording_ids)
    if todo:
        await asyncio.to_thread(style_clips.enqueue, todo, True)
    return 0
