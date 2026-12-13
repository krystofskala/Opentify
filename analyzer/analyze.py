"""Rozbor stylu a nálady stažených skladeb (MIX-NOVE v2, Kryštof 12. 12.).

Samostatná služba: vlastní obraz s Essentia + TensorFlow, aby se API a
worker nezvětšily a pád modelu nesáhl na přehrávání. Čte stažené soubory
(MediaAsset AVAILABLE), z každého 30 s ze středu, a zapisuje do tabulky
`trackstyle` (app/models.py TrackStyle). Když není co dělat, spí.

Vlastní soubory a úryvky z YouTube pro nestažené skladby (STYLE_CLIP_DIR,
backend app/style_clips.py) -- Deezer ukázky ne (podmínky API §III(4), (8)).
Modely: Essentia Discogs-EffNet + hlavy (váhy CC BY-NC-SA 4.0, jen
nekomerčně; komerční verze = licence MTG nebo jiný model).
Měřeno na VM 12. 12.: ~2,3 s na skladbu (3 jádra)."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from essentia.standard import MonoLoader, TensorflowPredict2D, TensorflowPredictEffnetDiscogs

VERSION = 1
DB = os.environ.get("ANALYZER_DB", "/data/db/vault.db")
MODELS = os.environ.get("ANALYZER_MODELS", "/models")
IDLE_S = int(os.environ.get("ANALYZER_IDLE_S", "60"))
# Úryvky z YouTube pro nestažené skladby (backend app/style_clips.py,
# MOOD1 13. 12.): worker sem dá 30 s WAV 16 kHz, tady se rozebere a smaže.
CLIP_DIR = Path(os.environ.get("STYLE_CLIP_DIR", "/data/db/style-clips"))
BATCH = 20
SR = 16000
CLIP = 30 * SR

# hlava -> (sloupec, index třídy, která znamená "ano")
HEADS = {
    "mood_happy": ("happy", "happy"),
    "mood_sad": ("sad", "sad"),
    "mood_relaxed": ("relaxed", "relaxed"),
    "mood_aggressive": ("aggressive", "aggressive"),
    "mood_acoustic": ("acoustic", "acoustic"),
    "mood_electronic": ("electronic", "electronic"),
    "voice_instrumental": ("voice", "voice"),
    "danceability": ("danceable", "danceable"),
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s analyzer %(message)s")
log = logging.getLogger("analyzer")


def _head(name: str) -> tuple[TensorflowPredict2D, list[str]]:
    meta = json.load(open(f"{MODELS}/{name}-discogs-effnet-1.json"))
    schema = meta["schema"]
    model = TensorflowPredict2D(
        graphFilename=f"{MODELS}/{name}-discogs-effnet-1.pb",
        input=schema["inputs"][0]["name"],
        output=schema["outputs"][0]["name"] if name != "genre_discogs400" else "PartitionedCall:0",
    )
    return model, meta["classes"]


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


def _todo(con: sqlite3.Connection) -> list[tuple[str, str]]:
    return con.execute(
        """
        SELECT m.recording_id, m.storage_path FROM mediaasset m
        LEFT JOIN trackstyle t ON t.recording_id = m.recording_id
        WHERE m.status = 'AVAILABLE' AND m.storage_path IS NOT NULL
          AND (t.recording_id IS NULL OR t.version < ? OR t.source = 'yt')
        LIMIT ?
        """,
        (VERSION, BATCH),
    ).fetchall()


def _clips() -> list[Path]:
    try:
        return sorted(CLIP_DIR.glob("*.wav"))[:BATCH]
    except OSError:
        return []


def _save(con: sqlite3.Connection, rid: str, row: dict, source: str = "file") -> None:
    cols = ["recording_id", "version", "styles", "happy", "sad", "relaxed", "aggressive", "acoustic", "electronic",
            "voice", "danceable", "error", "source", "updated_at"]
    vals = [rid, VERSION, json.dumps(row.get("styles", [])), *(row.get(c) for c in cols[3:11]), row.get("error"),
            source, datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")]
    for attempt in range(5):
        try:
            con.execute(f"INSERT OR REPLACE INTO trackstyle ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
            con.commit()
            return
        except sqlite3.OperationalError as e:  # database is locked
            if attempt == 4:
                raise
            log.warning("zápis čeká: %s", e)
            time.sleep(5)


def main() -> None:
    emb_model = TensorflowPredictEffnetDiscogs(graphFilename=f"{MODELS}/discogs-effnet-bs64-1.pb", output="PartitionedCall:1")
    genre, _labels = _head("genre_discogs400")
    heads = {name: _head(name) for name in HEADS}
    log.info("modely načtené, verze %d", VERSION)
    def analyze(path: str) -> dict:
        row: dict = {}
        try:
            audio = MonoLoader(filename=path, sampleRate=SR, resampleQuality=4)()
            if len(audio) < 5 * SR:
                raise ValueError("příliš krátké")
            mid = len(audio) // 2
            audio = audio[max(0, mid - CLIP // 2): mid + CLIP // 2]
            emb = emb_model(audio)
            row["styles"] = [round(float(x), 4) for x in genre(emb).mean(axis=0)]
            for name, (col, yes) in HEADS.items():
                model, classes = heads[name]
                row[col] = round(float(model(emb).mean(axis=0)[classes.index(yes)]), 4)
        except Exception as e:  # noqa: BLE001 -- vadný soubor nesmí zastavit dávku
            row = {"error": str(e)[:200]}
        return row

    for stale in CLIP_DIR.glob("*.busy") if CLIP_DIR.exists() else []:
        stale.unlink(missing_ok=True)  # úryvek, na kterém minule spadl proces
    while True:
        con = _connect()
        try:
            todo = _todo(con)
            clips = _clips()
            if not todo and not clips:
                con.close()
                time.sleep(IDLE_S)
                continue
            t0 = time.time()
            for rid, path in todo:
                # Předem zapsat chybu: když knihovna na souboru spadne celým
                # procesem (segfault 139, 12. 12.), po restartu se soubor
                # přeskočí místo nekonečné smyčky. Úspěch řádek přepíše.
                _save(con, rid, {"error": "rozbor shodil proces"})
                _save(con, rid, analyze(path))
            for clip in clips:
                rid = clip.stem
                # Mezitím stažený soubor má přednost -- úryvek nepřepíše.
                if con.execute("SELECT 1 FROM trackstyle WHERE recording_id = ? AND source IS NOT 'yt'", (rid,)).fetchone():
                    clip.unlink(missing_ok=True)
                    continue
                clip.rename(clip.with_suffix(".busy"))  # pád procesu = úryvek se nebere znovu
                busy = clip.with_suffix(".busy")
                _save(con, rid, analyze(str(busy)), source="yt")
                busy.unlink(missing_ok=True)
            if todo or clips:
                log.info("dávka %d souborů + %d úryvků za %.0f s", len(todo), len(clips), time.time() - t0)
        finally:
            con.close()


if __name__ == "__main__":
    main()
