"""Denní mixy v2 (MIX-NOVE, Kryštof 12. 12.: „prvni mixy ktere byly nejlepsi
byly bez nej“, 🅰️ „začni hned od prvních mixů“).

Základ je první verze z 28. 9. (commit 1de19e6), která se Kryštofovi líbila
nejvíc:
- interpreti seskupení podle toho, koho Deezer považuje za podobné (sdílení
  „related“ interpretů),
- v každém mixu ~70 % známých skladeb ze skupiny a ~30 % nových z Deezer rádia
  hlavních interpretů skupiny,
- váha interpreta = srdíčka, poslechy, čerstvost (30 dní), knihovna slabě.

Navíc jen schválená pravidla (rešerše 12. 12., otázky v Poradě):
- nejvýš 2 skladby od interpreta, nikdy dvě po sobě, stejný interpret
  nejdřív po 5 skladbách (otázka 1 🅰️) -- společný řadič `sequencer.py`
  místo mechanického `_spread`/`_interleave`,
- nic neoblíbeného ani opakovaně přeskakovaného (guard), jako nové nic, co
  profil už slyšel, i z importované historie (novelty.filter_new),
- jedna skladba = jeden mix.

Zatím zkušebně jen v `TRIAL` profilech vedle starých Denních mixů
(otázka 4 🅰️). Po týdnu porovnat chycené skladby."""

from __future__ import annotations

import asyncio
import logging
import math
import random
from collections import Counter
from datetime import timedelta

from app.home import generators as g
from app.home import personal_mixes as pm
from app.models import PlaylistKind
from app.utils import utcnow

logger = logging.getLogger(__name__)

TRIAL = {"demo-user"}
SOURCE = "personal:mix-v2:daily-mix:"
FAMILIAR_SHARE = 0.7  # jako první mixy (28. 9.)
MIX_SIZE = 40
MIN_MIX_SIZE = 15
MAX_MIXES = 6
_TOP_ARTISTS = 30
_EXTRA_ARTISTS = 200
CORE = 5


def year_listens(user_id: str) -> tuple[Counter, dict]:
    """Poslechy za posledních 365 dní jako v první verzi. Tehdy (28. 9.) ještě
    nebyla importovaná celá historie; s 121 tisíci poslechy za roky spolkla
    první skupina 91 interpretů (Beatles až Fleetwood Mac)."""
    from sqlmodel import Session, select

    from app.db import engine
    from app.models import Listen

    since = utcnow() - timedelta(days=365)
    counts: Counter = Counter()
    last: dict = {}
    with Session(engine) as session:
        for rid, played in session.exec(
            select(Listen.recording_id, Listen.played_at).where(Listen.user_id == user_id, Listen.played_at >= since)
        ).all():
            counts[rid] += 1
            if rid not in last or played > last[rid]:
                last[rid] = played
    return counts, last


def artist_weights(taste: pm.Taste, counts: Counter | None = None, last_played: dict | None = None) -> Counter:
    """Váha interpreta přesně jako v první verzi (srdíčko 3, poslech 1,
    čerstvost 2·e^(-dny/30), knihovna 0,2); poslechy za poslední rok."""
    now = utcnow()
    counts = taste.listen_counts if counts is None else counts
    last_played = taste.last_played if last_played is None else last_played
    liked = set(taste.liked)
    weights: Counter = Counter()
    for recording_id, artist_id in taste.artist_of.items():
        w = 0.0
        if recording_id in liked:
            w += 3.0
        w += float(counts.get(recording_id, 0))
        last = last_played.get(recording_id)
        if last is not None:
            w += 2.0 * math.exp(-max(0, (now - pm._aware(last)).days) / 30)
        if recording_id in taste.library:
            w += 0.2
        if w > 0:
            weights[artist_id] += w
    # „Míň“ u interpreta (zpětná vazba) ho v dnešní váze vynuluje -- platí i tady.
    return Counter({a: w for a, w in weights.items() if taste.artist_weight.get(a, 1.0) > 0})


async def clusters_v1(taste: pm.Taste, weights: Counter) -> list[pm.Cluster]:
    """Shlukování z první verze: podpis interpreta = on + jeho Deezer related;
    do skupiny, když se podpisy překrývají aspoň z 12 %."""
    top = [a for a, _ in weights.most_common(_TOP_ARTISTS * 2)]
    related: dict[str, set[str]] = {}
    for artist_id in top:
        if len(related) >= _TOP_ARTISTS:
            break
        dz = await pm._deezer_id(taste, artist_id)
        if dz is None:
            continue
        rel = await pm._related(dz)
        related[artist_id] = {dz} | {str(r["id"]) for r in rel if r.get("id")}
        await asyncio.sleep(0.05)

    def similarity(a: set[str], b: set[str]) -> float:
        return len(a & b) / min(len(a), len(b)) if a and b else 0.0

    clusters: list[pm.Cluster] = []
    core: dict[int, set[str]] = {}
    for artist_id in top:
        signature = related.get(artist_id)
        if signature is None:
            continue
        # Porovnává se s JÁDREM skupiny (prvních 5 interpretů), ne s celým
        # nafouknutým podpisem -- jinak se k velké skupině přidá skoro každý.
        scored = [(similarity(signature, core[id(c)]), c) for c in clusters]
        best_score, best = max(scored, key=lambda x: x[0], default=(0.0, None))
        if best is not None and best_score >= 0.12:
            best.artists.append(artist_id)
            best.signature |= signature
            if len(best.artists) <= CORE:
                core[id(best)] |= signature
        elif len(clusters) < MAX_MIXES:
            clusters.append(pm.Cluster(artists=[artist_id], signature=set(signature)))
            core[id(clusters[-1])] = set(signature)
        elif best is not None and best_score >= 0.04:
            best.artists.append(artist_id)
            best.signature |= signature

    assigned = {a for c in clusters for a in c.artists}
    extra = [a for a, _ in weights.most_common(_TOP_ARTISTS * 2 + _EXTRA_ARTISTS) if a not in assigned]
    for artist_id in extra:
        dz = await pm._deezer_id(taste, artist_id)
        if dz is None:
            continue
        direct = next((c for c in clusters if dz in core[id(c)]), None)
        if direct is not None:
            direct.artists.append(artist_id)
            continue
        rel = {str(r["id"]) for r in await pm._related(dz) if r.get("id")}
        overlap = max(((len(rel & core[id(c)]), c) for c in clusters), key=lambda x: x[0], default=(0, None))
        if overlap[1] is not None and overlap[0] >= 2:
            overlap[1].artists.append(artist_id)
    for cluster in clusters:
        cluster.radio_seeds = [taste.artist_deezer[a] for a in cluster.artists[:3] if a in taste.artist_deezer]
    return clusters


# Stylová brána (Kryštof 12. 12.: skladby musí sedět žánrem). Štítky
# z MusicBrainz jsou řídké, při 0.8 by vypadli i sedící (pop-punk s jediným
# štítkem); měřeno na 6 mixech 13. 12.: 0.95 proti středu celé skupiny
# a aspoň 2 štítky vyřadí ~1 na mix (Alicia Keys z alt-rocku, Sia z folku).
GATE_MAX = 0.95
GATE_MIN_TAGS = 2


def style_gate(
    new: list[str], artist_of: dict[str, str], styles: dict[str, dict[str, float]], ref_artists: list[str]
) -> set[str]:
    """Nové skladby, jejichž interpret stylem do skupiny jasně nepatří."""
    from app.home import energy_flow

    centre = energy_flow.style_centre(ref_artists, styles)
    if not centre:
        return set()
    out = set()
    for r in new:
        tags = styles.get(artist_of.get(r, "")) or {}
        if sum(1 for v in tags.values() if v > 0) < GATE_MIN_TAGS:
            continue
        d = energy_flow.style_distance(tags, centre)
        if d is not None and d >= GATE_MAX:
            out.add(r)
    return out


async def build(user_id: str, day: str) -> int:
    """Postaví zkušební Denní mixy v2 pro `user_id` (volá build_daily_mixes
    po starých mixech; chyba tady staré mixy neohrozí)."""
    from app.home import guard, novelty, sequencer
    from app.home.taste_bridge import artist_styles

    taste = await asyncio.to_thread(pm.load_taste, user_id)
    counts, last = await asyncio.to_thread(year_listens, user_id)
    weights = artist_weights(taste, counts, last)
    clusters = await clusters_v1(taste, weights)
    gd = await asyncio.to_thread(guard.load, user_id)
    known = taste.known
    liked_or_played = set(taste.liked) | set(counts)
    used: set[str] = set()
    built: list[tuple[list[str], str, list[str], dict[str, str]]] = []
    for index, cluster in enumerate(clusters, start=1):
        rng = random.Random(f"{user_id}:{day}:{index}:v2")
        artists = set(cluster.artists)
        preferred = [r for r in liked_or_played if taste.artist_of.get(r) in artists and r not in used]
        fallback = [r for r in taste.library if taste.artist_of.get(r) in artists and r not in liked_or_played and r not in used]
        preferred = [r for r in preferred if gd.allowed(r, taste.artist_of.get(r))]
        fallback = [r for r in fallback if gd.allowed(r, taste.artist_of.get(r))]
        rng.shuffle(preferred)
        rng.shuffle(fallback)
        familiar = preferred + fallback
        familiar_target = round(MIX_SIZE * FAMILIAR_SHARE)
        n_familiar = min(familiar_target, len({taste.artist_of.get(r) for r in familiar}) * sequencer.MAX_PER_ARTIST)
        new_target = min(MIX_SIZE - n_familiar, max(6, round(n_familiar * (1 - FAMILIAR_SHARE) / FAMILIAR_SHARE)))
        new = await pm._new_tracks_from(cluster.radio_seeds, known | used, rng, new_target * 3)
        new = await asyncio.to_thread(novelty.filter_new, user_id, new, taste.activation)
        new_artist = await asyncio.to_thread(pm._artists_of, new)
        artist_of = {**new_artist, **taste.artist_of}
        styles = await artist_styles(
            list({artist_of[r] for r in familiar[:150] + new if artist_of.get(r)} | set(cluster.artists))
        )
        off = style_gate(new, artist_of, styles, cluster.artists)
        if off:
            new = [r for r in new if r not in off]
            logger.info("home: Denní mix v2 (skupina %d) -- stylem mimo vyřazeno %d nových", index, len(off))
        size = n_familiar + min(new_target, len(new))
        tracks = sequencer.sequence(
            familiar, new, artist_of, size=size, new_share=1 - FAMILIAR_SHARE, rng=rng, styles=styles
        )
        report = sequencer.check(tracks, artist_of, set(new), styles)
        logger.info(
            "home: Denní mix v2 (skupina %d) -- %d skladeb (%d nových), kontrola %s",
            index, len(tracks), sum(1 for r in tracks if r in set(new)), "ok" if report.ok else "; ".join(report.problems),
        )
        if len(tracks) < MIN_MIX_SIZE:
            continue
        used.update(tracks)
        names = [taste.artist_name[a] for a in cluster.artists[:2] if a in taste.artist_name]
        genre = pm._genre_label(taste, cluster, [r for r in tracks if r not in set(new)])
        description = f"{', '.join(names)} a další" + (f" · {pm.genre_name(genre)}" if genre else "")
        new_set = set(new)
        origins = {r: ("new:deezer" if r in new_set else "known") for r in tracks}
        built.append((tracks, description, cluster.artists, origins))
    for n, (tracks, description, cover_artists, origins) in enumerate(built, start=1):
        g._save_playlist(
            owner=user_id,
            source=f"{SOURCE}{n}",
            title=f"Denní mix {n} · v2 (zkouška)",
            description=description,
            kind=PlaylistKind.PERSONAL_MIX,
            section="mixes",
            recording_ids=tracks,
            cover_urls=pm._artist_covers(taste, cover_artists) or g._covers_for(tracks),
            ttl=g.DAILY_TTL,
            origins=origins,
        )
    await asyncio.to_thread(pm._clear_playlists, user_id, [f"{SOURCE}{n}" for n in range(len(built) + 1, MAX_MIXES + 1)])
    return len(built)

