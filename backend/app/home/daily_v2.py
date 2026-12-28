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

Rozmanitost mezi dny (Kryštof 13. 12. 23:20: „jediná výhoda stávajících je
větší rozptyl… ať se různé dny generují z různých témat, nálad, vln“):
- skupiny se skládají z denně jinak losovaných interpretů (8 nejsilnějších
  vždy, ostatní podle váhy; kdo byl v mixech nedávno, má menší šanci) --
  `day_order`,
- rádio pro nové z denně losovaných hlavních interpretů skupiny (dřív pořád
  první tři), nové už nabídnuté a nepuštěné ne,
- včerejší skladby menší šance (paměť z `mix_log`),
- 2 místa se střídají po dnech: spící scéna, běžící vlna, nálada (čísla
  z `TrackStyle`) -- `THEMES`.

V `LIVE` profilech v2 nahrazuje staré Denní mixy (Kryštof 15. 12. 🅰️,
Porada 1582177406003707935): ukládá se jako `personal:daily-mix:N`
„Denní mix N“ a staré se nestaví; když v2 nepostaví nic, postaví se staré.
V `TRIAL` profilech jde v2 jako zkouška vedle starých."""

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

TRIAL: set[str] = set()
LIVE = {"demo-user"}
SOURCE = "personal:mix-v2:daily-mix:"
LIVE_SOURCE = "personal:daily-mix:"
FAMILIAR_SHARE = 0.7  # jako první mixy (28. 9.)
MIX_SIZE = 40
MIN_MIX_SIZE = 15
MAX_MIXES = 6
_TOP_ARTISTS = 30
_EXTRA_ARTISTS = 200
CORE = 5
CORE_SLOTS = 4  # mixy ze skupin interpretů; zbytek do MAX_MIXES střídá témata
THEMES = ("scene", "mood", "wave")
_POOL = 90  # z kolika nejvýš vážených interpretů se denně losuje
DAY_FIXED = 8  # tolik nejsilnějších je v pořadí vždy první
# Nálady z rozboru zvuku: pole TrackStyle, česky do popisu.
MOODS = {
    "happy": "veselá", "sad": "smutná", "relaxed": "klidná",
    "aggressive": "nabitá", "danceable": "do tance", "acoustic": "akustická",
}
# Prahy podle rozložení 7133 rozborů (14. 12.; modely jsou posunuté, medián
# sad 0,62, relaxed 0,81): známá skladba patří do nálady zhruba z horní
# čtvrtiny, nová s rozborem pod dolní čtvrtinou do nálady ne.
MOOD_MIN = {"happy": 0.6, "sad": 0.85, "relaxed": 0.95, "aggressive": 0.45, "danceable": 0.9, "acoustic": 0.96}
MOOD_VETO = {"happy": 0.1, "sad": 0.26, "relaxed": 0.47, "aggressive": 0.02, "danceable": 0.03, "acoustic": 0.2}
MOOD_MIN_TRACKS = 20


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


def day_order(
    weights: Counter, rng: random.Random, memory: "pm.MixMemory | None" = None, pool: int = _POOL, fixed: int = DAY_FIXED
) -> list[str]:
    """Interpreti v denně jiném pořadí: `fixed` nejsilnějších vždy vpředu
    (jádro skupin, které se Kryštofovi líbí), zbytek z `pool` nejvýš
    vážených vážené losování bez opakování (klíč u^(1/w), w = váha × paměť²,
    kdo byl v mixech nedávno, má menší šanci). Skupiny se tak den ode dne
    liší členy, ne celým zaměřením (rozptyl starých mixů)."""
    ranked = [(a, w) for a, w in weights.most_common(pool) if w > 0]
    head = [a for a, _w in ranked[:fixed]]
    keyed = []
    for a, w in ranked[fixed:]:
        f = memory.artist_factor(a) ** 2 if memory is not None else 1.0
        keyed.append((rng.random() ** (1.0 / max(w * f, 1e-9)), a))
    keyed.sort(reverse=True)
    return head + [a for _k, a in keyed]


async def clusters_v1(taste: pm.Taste, weights: Counter, order: list[str] | None = None) -> list[pm.Cluster]:
    """Shlukování z první verze: podpis interpreta = on + jeho Deezer related;
    do skupiny, když se podpisy překrývají aspoň z 12 %. `order`: denní
    pořadí interpretů (`day_order`), jinak podle váhy."""
    top = (order or [a for a, _ in weights.most_common(_TOP_ARTISTS * 2)])[: _TOP_ARTISTS * 2]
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
    extra = [a for a, _ in weights.most_common(_POOL + _EXTRA_ARTISTS) if a not in assigned]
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


def memory_key(user_id: str) -> str:
    """Pod jakým klíčem se v `mix_log`/`scenes-shown` drží paměť v2. Zkouška
    zvlášť (`v2-…`), aby nepletla paměť starých mixů."""
    return f"v2-{user_id}"


def themes_for(day: str) -> list[str]:
    """Dvě témata dne, po dnech se střídají (scéna+nálada, nálada+vlna, …)."""
    from datetime import date

    d = date.fromisoformat(day).toordinal()
    return [THEMES[d % len(THEMES)], THEMES[(d + 1) % len(THEMES)]]


def mood_for(day: str, user_id: str) -> str:
    """Nálada dne: cyklus přes všechny, posunutý podle profilu."""
    from datetime import date

    names = list(MOODS)
    return names[(date.fromisoformat(day).toordinal() + sum(map(ord, user_id))) % len(names)]


def _mood_scores(ids: list[str], mood: str) -> dict[str, float]:
    """Skóre nálady z rozboru zvuku (TrackStyle: soubor i úryvek z YouTube)."""
    from sqlmodel import Session, select

    from app.db import engine
    from app.models import TrackStyle

    col = getattr(TrackStyle, mood)
    out: dict[str, float] = {}
    with Session(engine) as session:
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            for rid, v in session.exec(
                select(TrackStyle.recording_id, col).where(TrackStyle.recording_id.in_(chunk), col.is_not(None))  # type: ignore[attr-defined]
            ).all():
                out[rid] = float(v)
    return out


async def _theme_cluster(
    theme: str, user_id: str, day: str, taste: pm.Taste, weights: Counter, taken: set[str],
    pool: list[str], rng: random.Random,
) -> tuple[pm.Cluster, str] | None:
    """Skupina pro téma dne + popisek; None, když téma dnes nemá z čeho být."""
    if theme == "scene":
        from app.home import scenes

        smap = await asyncio.to_thread(scenes.load, user_id)
        shown = await asyncio.to_thread(scenes.shown_days, memory_key(user_id))
        picked = scenes.pick_dormant(smap, 1, rng, today=day, shown=shown, exclude_artists=taken)
        if not picked:
            return None
        sc = picked[0]
        artists = [*sc.artists, *(sc.tail if len(sc.artists) < 8 else [])]
        label = pm.genre_name(sc.label.split(",")[0].strip()).capitalize() if sc.label else "Spící scéna"
        when = f" · naposledy {sc.last_year}" if sc.last_year else ""
        c = pm.Cluster(artists=artists, kind=f"scene:{sc.id}")
        return c, f"{label}{when}"
    if theme == "wave":
        from app.home import kam_dal

        data = await asyncio.to_thread(kam_dal.load, user_id)
        wave = data.get("wave") or {}
        if wave.get("state") not in ("rising", "peak", "fading"):
            return None
        from app.home import scenes

        by_id = (await asyncio.to_thread(scenes.load, user_id)).by_id()
        family = {a for s in wave.get("scenes") or [] if s in by_id for a in by_id[s].artists}
        artists = sorted(family, key=lambda a: -weights.get(a, 0.0))
        if len(artists) < 3 or len(set(artists[:10]) & taken) > 5:
            return None  # vlna už je skoro celá v některém mixu
        return pm.Cluster(artists=artists, kind="wave"), "Co tě teď chytlo"
    if theme == "mood":
        mood = mood_for(day, user_id)
        scores = await asyncio.to_thread(_mood_scores, pool, mood)
        fits = [r for r, v in scores.items() if v >= MOOD_MIN[mood]]
        if len(fits) < MOOD_MIN_TRACKS:
            return None
        per_artist = Counter(taste.artist_of.get(r) for r in fits if taste.artist_of.get(r))
        artists = [a for a, _ in sorted(per_artist.items(), key=lambda x: -(x[1] * (1 + weights.get(x[0], 0.0)) ** 0.5))]
        return pm.Cluster(artists=artists, only=set(fits), kind=f"mood:{mood}"), f"Nálada · {MOODS[mood]}"
    return None


async def build(user_id: str, day: str) -> int:
    """Postaví Denní mixy v2 pro `user_id`: v `LIVE` místo starých
    (`personal:daily-mix:N`), jinak jako zkoušku vedle nich."""
    from app.home import guard, mix_log, novelty, sequencer
    from app.home.taste_bridge import artist_styles

    taste = await asyncio.to_thread(pm.load_taste, user_id)
    counts, last = await asyncio.to_thread(year_listens, user_id)
    weights = artist_weights(taste, counts, last)
    mkey = memory_key(user_id)
    memory = await asyncio.to_thread(pm._mix_memory, mkey, day, taste)
    order = day_order(weights, random.Random(f"{user_id}:{day}:v2-order"), memory)
    clusters = (await clusters_v1(taste, weights, order))[:CORE_SLOTS]
    gd = await asyncio.to_thread(guard.load, user_id, seasonal=True)  # bez koled (VAN2)
    known = taste.known
    liked_or_played = set(taste.liked) | set(counts)
    labels: dict[int, str] = {}
    taken = {a for c in clusters for a in c.artists[:15]}
    theme_rng = random.Random(f"{user_id}:{day}:v2-themes")
    pool = [r for r in liked_or_played | taste.library if gd.allowed(r, taste.artist_of.get(r))]
    for theme in themes_for(day) + [t for t in THEMES if t not in themes_for(day)]:
        if len(clusters) >= MAX_MIXES:
            break
        try:
            got = await _theme_cluster(theme, user_id, day, taste, weights, taken, pool, theme_rng)
        except Exception:  # noqa: BLE001 -- téma nesmí shodit mixy
            logger.exception("home: Denní mix v2 -- téma %s", theme)
            got = None
        if got is None:
            continue
        c, label = got
        labels[id(c)] = label
        clusters.append(c)
        taken |= set(c.artists[:15])
    if len(clusters) < MAX_MIXES:
        # Málo témat: doplnit dalšími skupinami interpretů.
        more = await clusters_v1(taste, weights, order)
        have = {tuple(c.artists[:5]) for c in clusters}
        clusters += [c for c in more if tuple(c.artists[:5]) not in have][: MAX_MIXES - len(clusters)]
    for c in clusters:
        if not c.radio_seeds:
            c.radio_seeds = [d for d in [await pm._deezer_id(taste, a) for a in c.artists[:3]] if d]
    used: set[str] = set()
    built: list[tuple[list[str], str, list[str], dict[str, str]]] = []
    shown_scenes: list[str] = []
    for index, cluster in enumerate(clusters, start=1):
        rng = random.Random(f"{user_id}:{day}:{index}:v2")
        artists = set(cluster.artists)
        preferred = [r for r in liked_or_played if taste.artist_of.get(r) in artists and r not in used]
        fallback = [r for r in taste.library if taste.artist_of.get(r) in artists and r not in liked_or_played and r not in used]
        if cluster.only is not None:
            preferred = [r for r in preferred if r in cluster.only]
            fallback = [r for r in fallback if r in cluster.only]
        preferred = [r for r in preferred if gd.allowed(r, taste.artist_of.get(r))]
        fallback = [r for r in fallback if gd.allowed(r, taste.artist_of.get(r))]
        # Náhodně jako první verze, jen včera a předevčírem nabídnuté menší šance.
        preferred = pm._weighted_order(preferred, memory.track_factor, rng, sharpen=1.0, floor=0.0)
        fallback = pm._weighted_order(fallback, memory.track_factor, rng, sharpen=1.0, floor=0.0)
        familiar = preferred + fallback
        familiar_target = round(MIX_SIZE * FAMILIAR_SHARE)
        n_familiar = min(familiar_target, len({taste.artist_of.get(r) for r in familiar}) * sequencer.MAX_PER_ARTIST)
        new_target = min(MIX_SIZE - n_familiar, max(6, round(n_familiar * (1 - FAMILIAR_SHARE) / FAMILIAR_SHARE)))
        # Rádio z denně losovaných hlavních interpretů (dřív pořád první tři).
        featured = pm._featured_artists(cluster, taste, memory, rng)
        seeds = [d for d in [await pm._deezer_id(taste, a) for a in featured] if d] or cluster.radio_seeds
        new = await pm._new_tracks_from(seeds, known | used | memory.offered_new, rng, new_target * 3)
        new = await asyncio.to_thread(novelty.filter_new, user_id, new, taste.activation, seasonal=True)
        if cluster.kind.startswith("mood:"):
            mood = cluster.kind.split(":", 1)[1]
            scores = await asyncio.to_thread(_mood_scores, new, mood)
            new = [r for r in new if scores.get(r, 1.0) >= MOOD_VETO[mood]]  # bez rozboru projde (jako dnes)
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
            "home: Denní mix v2 (skupina %d, %s) -- %d skladeb (%d nových), kontrola %s",
            index, cluster.kind or "interpreti", len(tracks), sum(1 for r in tracks if r in set(new)),
            "ok" if report.ok else "; ".join(report.problems),
        )
        if len(tracks) < MIN_MIX_SIZE:
            continue
        used.update(tracks)
        names = [taste.artist_name[a] for a in (featured or cluster.artists)[:2] if a in taste.artist_name]
        if id(cluster) in labels:
            description = f"{labels[id(cluster)]} · {', '.join(names)} a další" if names else labels[id(cluster)]
        else:
            genre = pm._genre_label(taste, cluster, [r for r in tracks if r not in set(new)])
            description = f"{', '.join(names)} a další" + (f" · {pm.genre_name(genre)}" if genre else "")
        if cluster.kind.startswith("scene:"):
            shown_scenes.append(cluster.kind.split(":", 1)[1])
        new_set = set(new)
        origins = {r: ("new:deezer" if r in new_set else "known") for r in tracks}
        built.append((tracks, description, list(dict.fromkeys([*featured, *cluster.artists])), origins))
    live = user_id in LIVE
    prefix = LIVE_SOURCE if live else SOURCE
    for n, (tracks, description, cover_artists, origins) in enumerate(built, start=1):
        g._save_playlist(
            seasonal=True,  # bez koled (VAN2)
            owner=user_id,
            source=f"{prefix}{n}",
            title=f"Denní mix {n}" if live else f"Denní mix {n} · v2 (zkouška)",
            description=description,
            kind=PlaylistKind.PERSONAL_MIX,
            section="mixes",
            recording_ids=tracks,
            cover_urls=pm._artist_covers(taste, cover_artists) or g._covers_for(tracks),
            ttl=g.DAILY_TTL,
            origins=origins,
        )
        await g._preprovision(tracks, personal=True)  # klepnutí do mixu bez čekání na stažení
    if not built:
        return 0  # nic nepřepisovat ani nemazat; naostro se postaví staré mixy
    stale = [f"{prefix}{n}" for n in range(len(built) + 1, max(MAX_MIXES, pm.MAX_DAILY_MIXES) + 1)]
    if live:  # zkušební playlisty v2 už nejsou potřeba
        stale += [f"{SOURCE}{n}" for n in range(1, MAX_MIXES + 1)]
    await asyncio.to_thread(pm._clear_playlists, user_id, stale)
    try:  # paměť pro zítřek (co dnes bylo) + pauza pro ukázané scény
        await asyncio.to_thread(
            mix_log.record, mkey, day, {str(n): b[0] for n, b in enumerate(built, start=1)},
            {str(n): b[3] for n, b in enumerate(built, start=1)},
        )
        if shown_scenes:
            from app.home import scenes

            await asyncio.to_thread(scenes.mark_shown, mkey, shown_scenes, day)
    except Exception:  # noqa: BLE001
        logger.exception("home: Denní mixy v2 -- paměť")
    return len(built)
