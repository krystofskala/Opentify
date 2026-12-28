"""Objevy týdne v2 (OBJ1, Kryštof 23. 12. 02:15: „koukej opravit tydeni
objevy. je to fakt hruza … daily mixy celkem jsou v poho ted ale nejsou
vsechny ty playlisty takhle dotazene a uchazejici jako daily mixy“).

Stejný základ jako Denní mixy v2, které se mu líbí (`daily_v2.py`):
- skupiny interpretů podle Deezer „related“ (`daily_v2.clusters_v1`),
  s týdně jinak losovanými členy (`daily_v2.day_order`),
- nové skladby z Deezer rádia hlavních interpretů skupiny (zdroj nových
  v Denních mixech), jen opravdu neslyšené (`novelty.filter_new`) a bez
  velkých hitů (Deezer rank ≥ `BIG_HIT_RANK`, „ty zná každý“),
- stylová brána proti středu skupiny (`daily_v2.style_gate`),
- přednost interpretům, které profil ještě nezná (Objevy = objevování),
- společný řadič (`sequencer.sequence`): nejvýš 1 skladba od interpreta,
  žádné hrubé skoky stylu; z každé skupiny jen několik skladeb, takže je
  to šíře vkusu, ne jeden rybník.

Rozdíl proti starým Objevům (`personal_mixes.build_discover_weekly`):
kandidáti nejsou jen „related“ interpreti semínek s jejich top skladbami,
ale skladby z rádia skupiny, která drží styl (jako nové v Denních mixech).

V `LIVE` profilech v2 nahrazuje staré Objevy; když nepostaví aspoň
`MIN_SIZE`, postaví se staré.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import timedelta
from typing import Any

from app.home import daily_v2
from app.home import generators as g
from app.home import personal_mixes as pm
from app.models import PlaylistKind

logger = logging.getLogger(__name__)

LIVE = {"demo-user"}
SIZE = 30
MIN_SIZE = 15
MAX_CLUSTERS = 6
PER_CLUSTER = 6  # strop z jedné skupiny (šíře vkusu)
MAX_PER_ARTIST = 1


def pick_round_robin(per_cluster: list[list[str]], size: int, cap: int) -> list[str]:
    """Po kolech z každé skupiny jedna skladba, z jedné skupiny nejvýš `cap`.
    Dřív Objevy začínaly blokem jedné scény a Kryštof je nedoposlouchal."""
    out: list[str] = []
    seen: set[str] = set()
    for depth in range(cap):
        for tracks in per_cluster:
            if len(out) >= size:
                return out
            if depth < len(tracks) and tracks[depth] not in seen:
                out.append(tracks[depth])
                seen.add(tracks[depth])
    return out


def prefer_unknown(ids: list[str], artist_of: dict[str, str], known_artists: set[str]) -> list[str]:
    """Skladby neznámých interpretů napřed, známí až potom (pořadí jinak drží)."""
    return [r for r in ids if artist_of.get(r) not in known_artists] + [
        r for r in ids if artist_of.get(r) in known_artists
    ]


async def _radio_new(seeds: list[str], exclude: set[str], rng: random.Random) -> list[str]:
    """Nové skladby z Deezer rádia semínek, bez velkých hitů a bez balastu."""
    dz = pm.get_deezer_client()
    raw: list[dict[str, Any]] = []
    for seed in seeds:
        try:
            raw.extend(await dz.artist_radio(seed) or [])
        except Exception:  # noqa: BLE001
            continue
        await asyncio.sleep(0.05)
    raw = [t for t in raw if not pm._is_junk(t) and (t.get("rank") or 0) < pm.BIG_HIT_RANK]
    rng.shuffle(raw)
    return [r for r in await asyncio.to_thread(g._ingest_tracks, raw) if r not in exclude]


async def build(user_id: str, week: str) -> int:
    """Postaví Objevy týdne v2 pro `user_id` (`personal:discover-weekly`).
    Vrací počet skladeb; 0 = nic neuloženo (postaví se staré)."""
    from app.home import guard, novelty, sequencer
    from app.home.taste_bridge import artist_styles

    taste = await asyncio.to_thread(pm.load_taste, user_id)
    if not any(w > 0 for w in taste.artist_weight.values()):
        return 0
    counts, last = await asyncio.to_thread(daily_v2.year_listens, user_id)
    weights = daily_v2.artist_weights(taste, counts, last)
    rng = random.Random(f"{user_id}:{week}:objevy-v2")
    order = daily_v2.day_order(weights, rng)
    clusters = (await daily_v2.clusters_v1(taste, weights, order))[:MAX_CLUSTERS]
    if not clusters:
        return 0
    gd = await asyncio.to_thread(guard.load, user_id, seasonal=True)  # bez koled (VAN2)
    known_artists = {a for a, w in taste.artist_weight.items() if w > 0} | set(taste.artist_of.values())
    exclude = set(taste.known)
    per_cluster: list[list[str]] = []
    artist_of: dict[str, str] = {}
    styles: dict[str, dict[str, float]] = {}
    for index, cluster in enumerate(clusters, start=1):
        seeds = cluster.radio_seeds or [d for d in [await pm._deezer_id(taste, a) for a in cluster.artists[:3]] if d]
        if not seeds:
            continue
        crng = random.Random(f"{user_id}:{week}:objevy-v2:{index}")
        new = await _radio_new(seeds[:4], exclude, crng)
        new = await asyncio.to_thread(novelty.filter_new, user_id, new, taste.activation, seasonal=True)
        cluster_artist = await asyncio.to_thread(pm._artists_of, new)
        new = [r for r in new if gd.allowed(r, cluster_artist.get(r))]
        artist_of.update(cluster_artist)
        got = await artist_styles(list({cluster_artist[r] for r in new if cluster_artist.get(r)} | set(cluster.artists)))
        styles.update(got)
        off = daily_v2.style_gate(new, cluster_artist, got, cluster.artists)
        new = [r for r in new if r not in off]
        new = prefer_unknown(new, cluster_artist, known_artists)
        # Jeden interpret jednou i v rámci skupiny.
        seen_artists: set[str] = set()
        mine: list[str] = []
        for r in new:
            a = cluster_artist.get(r, r)
            if a in seen_artists:
                continue
            seen_artists.add(a)
            mine.append(r)
        logger.info(
            "objevy týdne v2 %s: skupina %d (%s) -- %d nových, stylem mimo %d",
            user_id[:8], index, ", ".join(taste.artist_name.get(a, a) for a in cluster.artists[:3]), len(mine), len(off),
        )
        per_cluster.append(mine)
        exclude |= set(mine)
    rng.shuffle(per_cluster)
    candidates = pick_round_robin(per_cluster, SIZE * 2, PER_CLUSTER * 2)
    tracks = sequencer.sequence(
        [], candidates, artist_of, size=SIZE, new_share=1.0, rng=rng, styles=styles,
        max_per_artist=MAX_PER_ARTIST, max_new_run=SIZE,
    )
    report = sequencer.check(tracks, artist_of, set(tracks), styles, max_per_artist=MAX_PER_ARTIST)
    logger.info(
        "objevy týdne v2 %s: %d skladeb ze %d skupin, kontrola %s",
        user_id[:8], len(tracks), len(per_cluster), "ok" if report.ok else "; ".join(report.problems),
    )
    if len(tracks) < MIN_SIZE:
        return 0
    g._save_playlist(
        seasonal=True,  # bez koled (VAN2)
        owner=user_id,
        source="personal:discover-weekly",
        title="Objevy týdne",
        description="Nová hudba ve stylu tvých interpretů. Každé pondělí nová.",
        kind=PlaylistKind.PERSONAL_MIX,
        section="mixes",
        recording_ids=tracks,
        cover_urls=g._covers_for(tracks),
        ttl=timedelta(days=7),
        origins={r: "new:deezer-radio" for r in tracks},
    )
    await g._preprovision(tracks, personal=True)
    return len(tracks)
