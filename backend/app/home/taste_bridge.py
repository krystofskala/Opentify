"""Most vkusu: objevy stylu / žánru podle CELÉHO vkusu profilu.

Společné pro všechny mixy "Tvůj mix · X" (stránky stylů v app/tags.py,
kategorie žánrů v app/home/category_mixes.py, Česká hudba přes styly).
Dřív se nové skladby braly jen od interpretů podobných těm pár, které ze
stylu už posloucháš (folkař s Eminemem dostal Dr. Dre a 50 Cent).

- **Profil stylů** z tvých poslechů (štítky Last.fm tvých interpretů: folk,
  písničkáři, jazz, akustické…) + jazyk/země ("czech" vybere český rap).
  Popisné nálepky ("female vocalists") ne.
- **Kandidáti**: nejposlouchanější interpreti stylu, jeho rodiny podstylů
  (rap -> jazz rap, conscious, český rap…) a tvých hlavních stylů, kteří ten
  styl zároveň výrazně hrají.
- **Shoda** = sdílené štítky vážené tvým profilem a vzácností štítku mezi
  kandidáty (IDF): co má každý rapper (pop, hip-hop), rozhoduje málo.
- **Popularita**: pod 10 tisíc posluchačů ne (šum ve štítcích, sloučená
  jména), nad tím roste váha s řádem.
- **"Hraje styl"** jen se silným štítkem (sloučené jméno "John Smith" folk
  100 / rap 22 ne) a bez slowed / sped up / instrumentálních verzí.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re

from app.catalog import lastfm
from app.catalog.artwork import _normalize

logger = logging.getLogger(__name__)

# Do profilu vkusu jen styly (tags.is_style) a jazyk/země posluchače.
PROFILE_EXTRA = {"czech", "slovak"}
# Styl, který je jen jiným jménem hlavního žánru ("rap" = rodina hiphop).
FAMILY_ALIAS = {"rap": "hiphop", "hip-hop": "hiphop", "hip hop": "hiphop"}
# Podstyly, které na Last.fm znamenají i něco jiného ("lo-fi" = hlavně lo-fi
# indie: s ním se do rapu dostal Bill Callahan a Mountain Goats).
AMBIGUOUS_FAMILY = {"lo-fi"}
MIN_LISTENERS = 10_000


def is_junk_version(title: str | None) -> bool:
    from app.home.guard import is_junk

    return is_junk(title)


def strong(tags: list[tuple[str, int]], t: str) -> bool:
    """Interpret styl opravdu hraje: silný štítek, nebo mezi jeho prvními
    třemi. Sloučená jména na Last.fm ("John Smith" folk 100 / rap 22) ne."""
    for i, (name, count) in enumerate(tags):
        if name.strip().lower() == t and (count >= 30 or (count >= 15 and i < 3)):
            return True
    return False


def family(styles: list[str]) -> list[str]:
    """Podstyly stejné rodiny (rap -> jazz rap, conscious, český rap…)."""
    from app.tags import SUBGENRES, parent_genres

    out: list[str] = []
    for t in styles:
        group = FAMILY_ALIAS.get(t) or (t if t in SUBGENRES else None)
        parents = parent_genres(t)
        # Složený styl patří do rodiny svého hlavního slova: "indie folk" je
        # folk, ne celé indie (13. 12.: přes "indie" se do folku dostaly
        # indie rock, post-punk, art rock -- Radiohead, U2, The Killers).
        head = [g for g in parents if t.endswith(g)]
        parents = head or parents
        subs = SUBGENRES.get(group, ()) if group else tuple(x for g in parents for x in SUBGENRES.get(g, ()))
        out += [x for x in subs if x not in styles and x not in AMBIGUOUS_FAMILY]
    return list(dict.fromkeys(out))


def style_set(styles: list[str]) -> set[str]:
    """Styl + jeho jiná jména (rap = hip-hop = hip hop)."""
    out = set(styles)
    for t in styles:
        if t in FAMILY_ALIAS:
            out |= set(FAMILY_ALIAS)
    return out


def plays_style(tags: list[tuple[str, int]], styles: set[str], fam: list[str] = ()) -> bool:  # type: ignore[assignment]
    return any(strong(tags, s) for s in styles) or any(strong(tags, f) for f in fam)


def strong_genre(tags: list[tuple[str, int]], t: str) -> bool:
    """Přísnější "hraje celý žánr" (kontrola zařazení podle Deezeru): štítek
    mezi prvními třemi, nebo váha aspoň 60. Frankie Valli má "jazz" 50 až
    na 4. místě (za 60s, classic rock, oldies) -- do Jazzu nepatří; Etta
    James "jazz" 57 na 3. místě ano."""
    for i, (name, count) in enumerate(tags):
        if name.strip().lower() == t and (count >= 60 or (count >= 25 and i < 3)):
            return True
    return False


def _profile_tag(tag: str) -> bool:
    from app.tags import is_style

    return is_style(tag) or tag.strip().lower() in PROFILE_EXTRA


async def _tags_of(name: str, sem: asyncio.Semaphore) -> list[tuple[str, int]]:
    async with sem:
        try:
            return await lastfm.artist_top_tags(name)
        except Exception:  # noqa: BLE001
            return []


async def _listeners(name: str, sem: asyncio.Semaphore) -> int:
    async with sem:
        try:
            listeners = int(((await lastfm.artist_info(name)) or {}).get("listeners") or 0)
            if listeners:
                return listeners
            # Last.fm bez Pro (od 1. 12. 2026) -> fanoušci na Deezeru (stejný
            # řád: menší kapela desítky tisíc, Bon Iver miliony).
            return int(((await lastfm.deezer_artist(name)) or {}).get("nb_fan") or 0)
        except Exception:  # noqa: BLE001
            return 0


async def profile(weighted: list[tuple[str, float]], exclude: set[str], top: int = 100) -> dict[str, float]:
    """Styl -> podíl ve vkusu (součet 1) z `top` nejvážnějších interpretů."""
    sem = asyncio.Semaphore(6)
    head = [(n, w) for n, w in weighted if n][:top]
    out: dict[str, float] = {}
    for (_name, w), tags in zip(head, await asyncio.gather(*(_tags_of(n, sem) for n, _w in head))):
        for tag, count in tags:
            k = tag.strip().lower()
            if k not in exclude and count and _profile_tag(k):
                out[k] = out.get(k, 0.0) + w * count / 100
    total = sum(out.values()) or 1.0
    return {k: v / total for k, v in out.items()}


BRIDGE_BUDGET_S = 60.0


async def bridge(*args, **kwargs) -> list[dict[str, str]]:
    """`_bridge` s časovým limitem: štítky z MusicBrainz jdou 1 dotaz/s a se
    studenou cache (po výpadku MetaBrainz 13. 12.) trval most přes 15 minut.
    Po limitu mix vznikne bez mostu; co se stihlo, zůstává v cache (30 dní)
    a příště je most rychlý."""
    try:
        return await asyncio.wait_for(_bridge(*args, **kwargs), BRIDGE_BUDGET_S)
    except asyncio.TimeoutError:
        logger.warning("most vkusu nestihl %.0f s (studená cache štítků), mix bez něj", BRIDGE_BUDGET_S)
        return []


async def _bridge(
    styles: list[str],
    weighted: list[tuple[str, float]],
    skip_names: set[str],
    rng: random.Random,
    n_artists: int = 12,
    per_artist: int = 2,
    strict: bool = False,
) -> list[dict[str, str]]:
    """(interpret, název) nejznámějších skladeb interpretů stylu, kteří
    nejvíc sedí k celému vkusu. `styles` = štítky Last.fm stylu / žánru,
    `weighted` = (jméno interpreta, váha) z vkusu profilu, nejvážnější první,
    `skip_names` = normalizovaná jména, která už v mixu jsou."""
    from app.tags import is_style

    styles = [s.strip().lower() for s in styles if s]
    names = style_set(styles)
    fam = family(styles)
    prof = await profile(weighted, names | set(fam))
    if not prof:
        return []
    sem = asyncio.Semaphore(6)
    mine = [k for k in sorted(prof, key=lambda k: -prof[k]) if is_style(k)][:3]
    lists = await asyncio.gather(
        *(lastfm.tag_top_artists(s, 200) for s in styles),
        *(lastfm.tag_top_artists(k, 100) for k in mine),
        *(lastfm.tag_top_artists(f, 50) for f in fam),
        return_exceptions=True,
    )
    candidates = [
        n for n in dict.fromkeys(n for lst in lists if isinstance(lst, list) for n in lst)
        if _normalize(n) not in skip_names
    ]
    def plays(tags: list[tuple[str, int]]) -> bool:
        # `strict` = celý žánr (mixy kategorií): přísnější štítek (Frankie
        # Valli má "jazz" 50 až na 4. místě).
        if strict:
            return any(strong_genre(tags, s) for s in names | set(fam))
        return plays_style(tags, names, fam)

    cand_tags = [
        (n, tags) for n, tags in zip(candidates, await asyncio.gather(*(_tags_of(n, sem) for n in candidates)))
        if plays(tags)
    ]
    if not cand_tags:
        return []
    df: dict[str, int] = {}
    for _n, tags in cand_tags:
        for tag, _c in tags:
            df[tag.strip().lower()] = df.get(tag.strip().lower(), 0) + 1
    idf = {k: math.log((1 + len(cand_tags)) / (1 + v)) for k, v in df.items()}
    ignore = names | set(fam)
    scored: list[tuple[float, str]] = []
    for n, tags in cand_tags:
        fit = sum(
            prof.get(k, 0.0) * idf.get(k, 0.0) * count / 100
            for tag, count in tags
            if (k := tag.strip().lower()) not in ignore and _profile_tag(k)
        )
        if fit > 0:
            scored.append((fit * (0.8 + 0.4 * rng.random()), n))
    scored.sort(reverse=True)
    head = scored[: n_artists * 3]
    counts = await asyncio.gather(*(_listeners(n, sem) for _f, n in head))
    rescored = sorted(
        ((f * min(1.0, max(0.25, (math.log10(c) - 3.5) / 2.5)), n) for (f, n), c in zip(head, counts) if c >= MIN_LISTENERS),
        reverse=True,
    )
    picked = [n for _f, n in rescored[:n_artists]]
    tracks = await asyncio.gather(*(lastfm.artist_top_tracks(n, 10) for n in picked), return_exceptions=True)
    out: list[dict[str, str]] = []
    for lst in tracks:
        if isinstance(lst, list):
            clean = [x for x in lst if not is_junk_version(x.get("title"))]
            out += rng.sample(clean, min(per_artist, len(clean)))
    return out


async def artist_styles(artist_ids: list[str]) -> dict[str, dict[str, float]]:
    """Interpret -> stylové štítky Last.fm s vahou 0-1 (pro vzdálenost stylů
    v plynulém řazení, app/home/energy_flow.py). Vlastní interpreti (Kontrast)
    ne -- Last.fm zná jen stejnojmennou cizí kapelu."""
    from sqlmodel import Session, select

    from app.catalog.identity import is_own_artist
    from app.db import engine
    from app.models import Artist
    from app.tags import is_style

    ids = [a for a in dict.fromkeys(artist_ids) if a and not is_own_artist(a)]
    if not ids:
        return {}
    with Session(engine) as session:
        names = dict(session.exec(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())  # type: ignore[attr-defined]
    sem = asyncio.Semaphore(6)
    pairs = [(a, n) for a, n in names.items() if n]
    tags = await asyncio.gather(*(_tags_of(n, sem) for _a, n in pairs))
    out: dict[str, dict[str, float]] = {}
    for (aid, _n), tlist in zip(pairs, tags):
        vec = {t.strip().lower(): c / 100 for t, c in tlist if c and is_style(t)}
        if vec:
            out[aid] = vec
    return out


async def items_playing(items: list[dict[str, str]], styles: list[str]) -> list[dict[str, str]]:
    """Objevy (interpret, název) jen od interpretů, kteří styl opravdu hrají
    (silný štítek stylu nebo jeho jiného jména). Do „Singer-songwriter“ se
    dřív dostali My Chemical Romance a Fall Out Boy, do Electronic Emma Ruth
    Rundle -- tagové žebříčky Last.fm a podobní interpreti jsou hrubí (8. 10.).
    Bez štítků projde (nic nevyřazovat jen kvůli chybějícím datům)."""
    wanted = style_set([s.strip().lower() for s in styles if s])
    sem = asyncio.Semaphore(6)
    artists = list(dict.fromkeys(x.get("artist") or "" for x in items if x.get("artist")))
    tag_lists = await asyncio.gather(*(_tags_of(n, sem) for n in artists))
    ok = {n for n, tags in zip(artists, tag_lists) if not tags or any(strong(tags, s) for s in wanted)}
    return [x for x in items if (x.get("artist") or "") in ok]


async def not_playing(artist_ids: list[str], styles: list[str], limit: int = 120) -> set[str]:
    """Interpreti, kteří podle štítků Last.fm styl / žánr NEHRAJÍ -- pro
    kontrolu zařazení podle Deezeru (Kevin Morby v Rap / Hip Hop, Frankie
    Valli v Jazzu; 7i). Kdo štítky nemá (nebo je vlastní interpret), projde --
    nic nevyřazovat jen kvůli chybějícím datům."""
    from sqlmodel import Session, select

    from app.catalog.identity import is_own_artist
    from app.db import engine
    from app.models import Artist

    styles = [s.strip().lower() for s in styles if s]
    names_set = style_set(styles)
    fam = family(styles)
    ids = [a for a in dict.fromkeys(artist_ids) if a and not is_own_artist(a)][:limit]
    if not ids:
        return set()
    with Session(engine) as session:
        names = dict(session.exec(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())  # type: ignore[attr-defined]
    sem = asyncio.Semaphore(6)
    # Kompilace ("Various Artists") štítky nemají a žánr podle nich nepoznáme.
    various = {a for a, n in names.items() if n and "various artists" in n.lower()}
    pairs = [(a, n) for a, n in names.items() if n and a not in various]
    tag_lists = await asyncio.gather(*(_tags_of(n, sem) for _a, n in pairs))
    return various | {
        a for (a, _n), tags in zip(pairs, tag_lists)
        if tags and not any(strong_genre(tags, s) for s in names_set | set(fam))
    }
