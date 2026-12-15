"""Blend v2 -- společný playlist dvou lidí, který hraje dohromady (BLEND1).

Návrh `claude/opentify/navrh-blend-2026-12-15.md` (Kryštof 🅰️ 15. 12.,
Porada 1582184426677346305), rešerše `blend-reserse-2026-12-15.md`. Krok 1:
jen Blend, zkouška jen u `TRIAL` profilů vedle starého.

Místo střídání top skladeb obou:
- **společný prostor:** ze strany každého jen skladby, jejichž interpret
  stylem sedí i tomu druhému (vzdálenost ke stylovému středu druhého);
  když jich je málo, doplní se ty nejbližší druhému (most, pravidlo 3);
- **férově:** v každých 10 skladbách aspoň 4 od každého, nejvýš polovina
  celého mixu od jednoho (společné se počítají oběma);
- **plynule:** další skladba je stylem blízko té předchozí (OurTunes),
  začíná a končí se skladbou blízkou oběma;
- **bez opakování:** interpret nejvýš 2× a ne blíž než 5 míst, píseň jen
  jednou (i v cizí verzi: 4× Salt Creek).
"""

from __future__ import annotations

import logging
import random
import re
from collections import Counter

logger = logging.getLogger(__name__)

TRIAL = {"demo-user"}
KIND = "blend-v2"
TITLE = "Blend · v2 (zkouška)"
SIZE = 50
WINDOW = 10
MIN_PER_WINDOW = 4
MAX_SHARE = 0.5
MAX_PER_ARTIST = 2
MIN_GAP = 5
FITS_OTHER = 0.8  # vzdálenost ke středu druhého, pod kterou skladba sedí i jemu
UNKNOWN_DIST = 0.85  # interpret bez štítků (vlastní, neznámý): ani blízko, ani daleko
TOP_K = 3

_PAREN = re.compile(r"\s*[\(\[].*?[\)\]]")


def song_key(title: str | None) -> str:
    """Píseň bez ohledu na verzi a interpreta ("Salt Creek (Live)")."""
    t = _PAREN.sub("", (title or "").lower())
    t = t.split(" - ")[0]
    t = re.sub(r"\bfeat\..*$", "", t)
    return re.sub(r"[^\w]+", " ", t).strip()


def _dist(a: str | None, centre: dict[str, float], styles: dict[str, dict[str, float]]) -> float:
    from app.home.energy_flow import style_distance

    d = style_distance(styles.get(a or ""), centre) if centre else None
    return UNKNOWN_DIST if d is None else d


def pick_side(
    own: list[str],
    score: dict[str, float],
    other_centre: dict[str, float],
    artist_of: dict[str, str | None],
    styles: dict[str, dict[str, float]],
    want: int,
) -> list[str]:
    """Skladby jedné strany, které sedí i druhému; málo -> nejbližší druhému."""
    dist = {r: _dist(artist_of.get(r), other_centre, styles) for r in own}
    fits = [r for r in own if dist[r] < FITS_OTHER]
    fits.sort(key=lambda r: -score.get(r, 0.0) * (1.0 - dist[r]))
    if len(fits) >= want:
        return fits
    rest = sorted((r for r in own if r not in set(fits)), key=lambda r: (dist[r], -score.get(r, 0.0)))
    return fits + rest[: want - len(fits)]


def common_space(
    top_a: list[str],
    top_b: list[str],
    shared: list[str],
    artist_of: dict[str, str | None],
    styles: dict[str, dict[str, float]],
    want: int = SIZE,
) -> tuple[list[str], list[str], list[str], dict[str, float], dict[str, float]]:
    """Společný prostor dvojice (Rozumbrada 15. 12., nález 2: jeden střed
    z celého profilu padne mezi světy, Kryštof = pop punk + indie folk).
    Krok 1: ze strany A skladby blízké celému B a naopak; krok 2: středy
    jen z toho, co takhle prošlo (Kryštofova folková strana, tátova
    folková strana), a výběr znovu vůči nim -- most se potká uprostřed.
    Společné skladby (slyšeli oba) jen když sedí oběma těmto středům."""
    from app.home.energy_flow import style_centre

    def artists(tracks: list[str], n: int = 30) -> list[str]:
        return [a for a in dict.fromkeys(artist_of.get(r) for r in tracks) if a][:n]

    rank_a = {r: 1.0 / (1 + i) for i, r in enumerate(top_a)}
    rank_b = {r: 1.0 / (1 + i) for i, r in enumerate(top_b)}
    own_a = [r for r in top_a if r not in set(shared)]
    own_b = [r for r in top_b if r not in set(shared)]
    centre_a, centre_b = style_centre(artists(top_a), styles), style_centre(artists(top_b), styles)
    side_a = pick_side(own_a, rank_a, centre_b, artist_of, styles, want)
    side_b = pick_side(own_b, rank_b, centre_a, artist_of, styles, want)
    for _ in range(2):  # středy stran, které se k sobě blíží
        near_a = style_centre(artists(side_a, 20), styles) or centre_a
        near_b = style_centre(artists(side_b, 20), styles) or centre_b
        side_a = pick_side(own_a, rank_a, near_b, artist_of, styles, want)
        side_b = pick_side(own_b, rank_b, near_a, artist_of, styles, want)
    near_a = style_centre(artists(side_a, 20), styles) or centre_a
    near_b = style_centre(artists(side_b, 20), styles) or centre_b
    both_ok = [
        r for r in shared
        if max(_dist(artist_of.get(r), near_a, styles), _dist(artist_of.get(r), near_b, styles)) < FITS_OTHER
    ]
    return side_a, side_b, both_ok, near_a, near_b


def order(
    side_a: list[str],
    side_b: list[str],
    shared: list[str],
    artist_of: dict[str, str | None],
    titles: dict[str, str],
    styles: dict[str, dict[str, float]],
    centre_a: dict[str, float],
    centre_b: dict[str, float],
    rng: random.Random,
    size: int = SIZE,
) -> list[str]:
    from app.home.energy_flow import style_distance

    owner: dict[str, str] = {}
    for r in side_a:
        owner.setdefault(r, "a")
    for r in side_b:
        owner[r] = "both" if owner.get(r) == "a" else owner.get(r, "b")
    for r in shared:
        owner[r] = "both"
    both_dist = {
        r: max(_dist(artist_of.get(r), centre_a, styles), _dist(artist_of.get(r), centre_b, styles)) for r in owner
    }
    pool = sorted(owner, key=lambda r: (owner[r] != "both", both_dist[r]))
    out: list[str] = []
    songs: set[str] = set()
    per_artist: Counter = Counter()
    last_at: dict[str, int] = {}
    counts = {"a": 0, "b": 0}
    cap = int(size * MAX_SHARE)

    def allowed(r: str) -> bool:
        a = artist_of.get(r) or r
        if r in out or song_key(titles.get(r)) in songs or per_artist[a] >= MAX_PER_ARTIST:
            return False
        if a in last_at and len(out) - last_at[a] < MIN_GAP:
            return False
        who = owner[r]
        return who == "both" or counts[who] < cap

    def take(r: str) -> None:
        a = artist_of.get(r) or r
        last_at[a] = len(out)
        out.append(r)
        songs.add(song_key(titles.get(r)))
        per_artist[a] += 1
        if owner[r] in ("a", "both"):
            counts["a"] += 1
        if owner[r] in ("b", "both"):
            counts["b"] += 1

    # Konec: skladba blízká oběma, odložená stranou (Masthoff: začátek a konec).
    ending = next((r for r in pool[1:] if owner[r] == "both"), None) or (pool[1] if len(pool) > 1 else None)
    first = next((r for r in pool if allowed(r) and r != ending), None)
    if first is None:
        return []
    take(first)
    target = size - (1 if ending else 0)
    while len(out) < target:
        window = out[-(WINDOW - 1):]
        in_win = {s: sum(1 for r in window if owner[r] in (s, "both")) for s in ("a", "b")}
        left = WINDOW - len(window)
        # Komu v okně hrozí méně než MIN_PER_WINDOW, ten jde na řadu; jinak kdo má celkem míň.
        need = [s for s in ("a", "b") if MIN_PER_WINDOW - in_win[s] >= left]
        side = need[0] if need else min(("a", "b"), key=lambda s: (counts[s], rng.random()))
        cands = [r for r in pool if r != ending and owner[r] in (side, "both") and allowed(r)]
        if not cands:
            cands = [r for r in pool if r != ending and allowed(r)]
        if not cands:
            break
        prev = artist_of.get(out[-1])

        def near(r: str) -> float:
            d = style_distance(styles.get(prev or ""), styles.get(artist_of.get(r) or ""))
            return UNKNOWN_DIST if d is None else d

        cands.sort(key=near)
        take(rng.choice(cands[:TOP_K]))
    if ending and allowed(ending):
        take(ending)
    return out


async def build_trial(blend_id: str, user_a: str, user_b: str, top_a: list[str], top_b: list[str], shared: list[str]) -> int:
    """Postaví zkušební Blend v2 u členů dvojice, kteří jsou v `TRIAL`
    (vedle starého Blendu; volá blends.build_async po uložení starých mixů)."""
    import asyncio

    from sqlmodel import Session, select

    from app import blends
    from app.db import engine
    from app.home import generators as g
    from app.home.taste_bridge import artist_styles
    from app.models import AppUser, PlaylistKind, Recording

    owners = [u for u in (user_a, user_b) if u in TRIAL]
    if not owners:
        return 0
    ids = list(dict.fromkeys([*shared, *top_a, *top_b]))

    def _meta() -> tuple[dict[str, str | None], dict[str, str], dict[str, str]]:
        with Session(engine) as session:
            rows = session.exec(
                select(Recording.id, Recording.artist_id, Recording.title).where(Recording.id.in_(ids))  # type: ignore[attr-defined]
            ).all()
            names = dict(
                session.exec(select(AppUser.id, AppUser.name).where(AppUser.id.in_([user_a, user_b]))).all()  # type: ignore[attr-defined]
            )
        return {r: a for r, a, _t in rows}, {r: t for r, _a, t in rows}, names

    artist_of, titles, names = await asyncio.to_thread(_meta)

    styles = await asyncio.wait_for(artist_styles(list({a for a in artist_of.values() if a})), timeout=90)
    side_a, side_b, both, centre_a, centre_b = common_space(top_a, top_b, shared, artist_of, styles)
    rng = random.Random(f"{blend_id}:{KIND}")
    tracks = order(side_a, side_b, both, artist_of, titles, styles, centre_a, centre_b, rng)
    if not tracks:
        return 0
    # Kontrola (Rozumbrada 15. 12., nález 1b): podíl každého a stylová shoda s oběma.
    sa, sb, both_set = set(side_a), set(side_b), set(both)
    n_a = sum(1 for r in tracks if r in sa or r in both_set)
    n_b = sum(1 for r in tracks if r in sb or r in both_set)
    fit_a = sum(1 for r in tracks if _dist(artist_of.get(r), centre_a, styles) < FITS_OTHER)
    fit_b = sum(1 for r in tracks if _dist(artist_of.get(r), centre_b, styles) < FITS_OTHER)
    songs = len({song_key(titles.get(r)) for r in tracks})
    logger.info(
        "Blend v2 (zkouška) %s: %d skladeb, od A %d, od B %d, sedí A %d, sedí B %d, různých písní %d",
        blend_id[:8], len(tracks), n_a, n_b, fit_a, fit_b, songs,
    )
    for owner in owners:
        partner = user_b if owner == user_a else user_a
        await asyncio.to_thread(
            lambda o=owner, p=partner: g._save_playlist(
                owner=o,
                source=blends.source_for(blend_id, KIND),
                title=f"{TITLE} · ty & {names.get(p, '?')}",
                description="Co sedí vám oběma, plynule a půl na půl",
                kind=PlaylistKind.GENERATED_RECOMMENDATION,
                section="blends",
                recording_ids=tracks,
                cover_urls=g._covers_for(tracks[:40]),
                ttl=blends.TTL,
            )
        )
    return len(tracks)
