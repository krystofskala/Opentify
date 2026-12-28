"""Vlastní mixy pro kategorie Procházet ("Tvůj mix · Jazz", "Tvůj mix ·
Spánek") -- jako Spotify: tvoje skladby z dané nálady/žánru + nové od
podobných interpretů.

Žánr interpreta:
  - Deezer: `/artist/{id}/albums` vrací u každého alba `genre_id` -- stejná
    id, na kterých stojí žánrové kategorie (app/browse.py). Podíl alb v
    žánru = příslušnost interpreta. Uloží se do `Artist.external_refs
    ["dzGenres"]`, zjišťuje se jen jednou.
  - Záloha: žánry MusicBrainz u alb tvých skladeb (klíčová slova).

Nálady žánr nemají -- vychází z redakčních playlistů Deezeru dané nálady:
tvoji interpreti, kteří v nich jsou (nebo mají v nich aspoň 3 podobné), a
nové skladby z nich od interpretů podobných tvým.

Na Domů je řada "Tvoje žánry" -- 4 žánry, které posloucháš nejvíc. Sada je
stabilní: jiný žánr vystřídá ten nejméně poslouchaný, až když ho
znatelně (o 15 %) předběhne.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import Counter, defaultdict
from typing import Any

from sqlmodel import Session, select

from app import listen_later
from app.browse import CATEGORIES, Category, _category_playlists, get_category
from app.catalog.deezer import get_deezer_client
from app.catalog.identity import is_own_artist
from app.db import engine
from app.home import generators as g
from app.home import personal_mixes as pm
from app.models import Artist, Playlist, PlaylistKind

logger = logging.getLogger(__name__)

MIX_SIZE = 40
FAMILIAR_SHARE = 0.6
# Stejně jako mixy stylů (uživatel 7. 10.): aspoň 1 tvá skladba a 12
# celkem; s "připraveným" vkusem (zaběhlý profil / dost potvrzených
# interpretů) i bez tvých skladeb -- podle nejbližší hudby (most vkusu).
MIN_FAMILIAR = 1
MIN_MIX_SIZE = 12
MEMBER_SHARE = 0.25  # interpret patří do žánru, když v něm má aspoň čtvrtinu alb
HOME_PICKS = 4
REPLACE_MARGIN = 1.15
PICKS_KEY = "personal:category-picks"
SECTION = "category_mixes"

# Deezer žánry mimo naše kategorie, které k některé přesto patří.
_DZ_EXTRA: dict[int, str] = {}  # (country a blues mají od 2026-10 vlastní kategorie)
_DZ_TO_CAT = {c.genre_id: c.id for c in CATEGORIES if c.genre_id} | _DZ_EXTRA

# MusicBrainz žánry -> kategorie (podřetězec, jeden žánr může do víc kategorií).
_MB_KEYWORDS: dict[str, tuple[str, ...]] = {
    "indie": ("indie", "alternative", "shoegaze", "lo-fi", "dream pop", "post-punk", "slacker"),
    "folk": ("folk", "bluegrass", "americana", "singer-songwriter", "acoustic", "country"),
    "rock": ("rock", "grunge", "punk"),
    "pop": ("pop",),
    "electronic": ("electronic", "house", "techno", "ambient", "synth", "trip hop", "idm", "downtempo"),
    "dance": ("dance", "disco", "edm", "eurodance"),
    "hiphop": ("hip hop", "rap", "trap"),
    "rnb": ("r&b", "rnb", "neo soul"),
    "soul": ("soul", "funk", "motown", "blues"),
    "jazz": ("jazz", "bossa", "swing", "bebop"),
    "classical": ("classical", "baroque", "opera", "orchestral", "chamber"),
    "metal": ("metal",),
    "country": ("country", "americana", "bluegrass"),
    "blues": ("blues",),
    "reggae": ("reggae", "dub", "ska"),
}

# Nálada -> žánry, které k ní sedí. Tvých interpretů v redakčních playlistech
# nálady bývá málo -- tohle je druhý (slabší) zdroj "tvých" skladeb.
_MOOD_GENRES: dict[str, tuple[str, ...]] = {
    "sleep": ("folk", "classical"),
    "focus": ("classical", "electronic", "jazz"),
    "chill": ("indie", "rnb", "soul", "jazz", "folk"),
    "workout": ("hiphop", "dance", "electronic", "rock", "metal"),
    "party": ("dance", "pop", "hiphop"),
    "feelgood": ("pop", "soul", "indie"),
    "romance": ("rnb", "soul", "folk"),
    "sad": ("folk", "indie"),
    "morning": ("folk", "jazz", "soul", "indie"),
    "roadtrip": ("rock", "indie", "folk"),
}

_CLASSIFY_BUDGET_BACKGROUND = 250
# Stránka kategorie nezařazuje (14. 10.: 25 interpretů = ~6 s čekání při každém
# skládání); dozařazuje noční přestavba Domů (_CLASSIFY_BUDGET_BACKGROUND).
_CLASSIFY_BUDGET_PAGE = 0

_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_VERSION = 8  # zvýšit při změně skládání -- dnešní mixy se postaví znovu


def _source(category_id: str) -> str:
    return f"personal:category-mix:{category_id}"


# --------------------------------------------------------------------------
# Žánry interpretů
# --------------------------------------------------------------------------


def _stored_shares(artist_ids: list[str]) -> dict[str, dict[str, float] | None]:
    """artist -> {kategorie: podíl}; `None` = ještě nezjišťováno."""
    out: dict[str, dict[str, float] | None] = dict.fromkeys(artist_ids)
    # Po dávkách jedním dotazem (14. 10.: po jednom 9 877 interpretů = 3,5 s).
    with Session(engine) as session:
        for i in range(0, len(artist_ids), 800):
            for artist in session.exec(select(Artist).where(Artist.id.in_(artist_ids[i : i + 800]))).all():
                info = (artist.external_refs or {}).get("dzGenres")
                if info is not None:
                    out[artist.id] = {k: float(v) for k, v in (info.get("shares") or {}).items()}
    return out


def _store_shares(artist_id: str, dz_id: str | None, shares: dict[str, float]) -> None:
    with Session(engine) as session:
        artist = session.get(Artist, artist_id)
        if artist is None:
            return
        refs = dict(artist.external_refs or {})
        refs["dzGenres"] = {"dz": dz_id, "shares": shares}
        artist.external_refs = refs  # nová instance -- JSON sloupec nesleduje změny uvnitř
        session.add(artist)
        session.commit()


async def _classify(taste: pm.Taste, artist_id: str) -> dict[str, float]:
    dz_id = await pm._deezer_id(taste, artist_id)
    shares: dict[str, float] = {}
    if dz_id:
        albums = await get_deezer_client().artist_albums(dz_id)
        if albums is None:
            return {}  # Deezer nedostupný -- neukládat, zkusí se příště
        counts = Counter(_DZ_TO_CAT.get(a.get("genre_id")) for a in albums if (a.get("genre_id") or -1) > 0)
        total = sum(counts.values())
        if total:
            shares = {cat: round(n / total, 3) for cat, n in counts.items() if cat}
    await asyncio.to_thread(_store_shares, artist_id, dz_id, shares)
    return shares


def _mb_shares(taste: pm.Taste) -> dict[str, dict[str, float]]:
    """Záloha z MusicBrainz žánrů alb tvých skladeb."""
    per_artist: dict[str, Counter] = defaultdict(Counter)
    for recording_id, genres in taste.release_genres.items():
        artist_id = taste.artist_of.get(recording_id)
        if not artist_id:
            continue
        cats = {cat for genre in genres[:4] for cat, words in _MB_KEYWORDS.items() if any(w in genre.lower() for w in words)}
        for cat in cats:
            per_artist[artist_id][cat] += 1
    out = {}
    for artist_id, counts in per_artist.items():
        top = max(counts.values())
        out[artist_id] = {cat: n / top for cat, n in counts.items()}
    return out


async def artist_shares(taste: pm.Taste, budget: int) -> dict[str, dict[str, float]]:
    ranked = [a for a, _ in taste.artist_weight.most_common()]
    stored = await asyncio.to_thread(_stored_shares, ranked)
    classified = 0
    for artist_id in ranked:
        if classified >= budget:
            break
        if stored.get(artist_id) is None:
            stored[artist_id] = await _classify(taste, artist_id)
            classified += 1
            await asyncio.sleep(0.05)
    mb = _mb_shares(taste)
    # Štítky Last.fm (cache týden): Deezer nezná bluegrass ani podžánry,
    # štítky posluchačů ano -- interpret patří do žánru podle silnějšího.
    from app.home import lastfm_taste as lt

    lf: dict[str, dict[str, float]] = {}
    gate = asyncio.Semaphore(8)

    async def one(artist_id: str) -> None:
        if is_own_artist(artist_id):
            # Štítky podle jména by patřily cizí kapele -- jen ručně zadané styly.
            from app.catalog.identity import own_styles

            manual = await asyncio.to_thread(own_styles, artist_id)
            if manual:
                lf[artist_id] = lt.shares_from_tags(manual)
            return
        async with gate:  # souběžně, ale ne 150 dotazů na Last.fm naráz
            lf[artist_id] = await lt.tag_category_shares(taste.artist_name.get(artist_id, ""))

    await asyncio.gather(*(one(a) for a in ranked[: max(budget * 4, 150)]))
    out: dict[str, dict[str, float]] = {}
    for artist_id in ranked:
        shares = lt.merge_shares(stored.get(artist_id) or mb.get(artist_id) or {}, lf.get(artist_id) or {})
        if shares:
            out[artist_id] = shares
    if classified:
        logger.info("category mixes: zařazeno %d interpretů do žánrů", classified)
    return out


def genre_scores(taste: pm.Taste, shares: dict[str, dict[str, float]]) -> Counter:
    scores: Counter = Counter()
    for artist_id, weight in taste.artist_weight.items():
        for cat, share in (shares.get(artist_id) or {}).items():
            scores[cat] += weight * share
    return scores


# --------------------------------------------------------------------------
# Skladby
# --------------------------------------------------------------------------


def _familiar(taste: pm.Taste, artists: dict[str, float], rng: random.Random) -> list[str]:
    """Tvoje skladby od interpretů kategorie -- oblíbené/hrané napřed."""
    liked_or_played = set(taste.liked) | set(taste.listen_counts)
    preferred = [r for r in liked_or_played if taste.artist_of.get(r) in artists]
    fallback = [r for r in taste.library if taste.artist_of.get(r) in artists and r not in liked_or_played]
    from app.home import guard

    gd = guard.load(g.home_user(), seasonal=True)  # společný filtr (OP-ALG1), bez koled (VAN2)
    preferred = [r for r in preferred if gd.allowed(r, taste.artist_of.get(r))]
    fallback = [r for r in fallback if gd.allowed(r, taste.artist_of.get(r))]
    if taste.activation is not None:
        # v2: podle toho, jak moc skladba teď "žije" (jako Denní mixy), a
        # "víc / míň takových" + většinou přeskakované (app/home/guard.py).
        liked = set(taste.liked)

        def weight(r: str) -> float:
            return (taste.track_score(r) + (0.05 if r in liked else 0.0)) * gd.weight(r, taste.artist_of.get(r))

        preferred = pm._weighted_order(preferred, weight, rng)
    else:
        rng.shuffle(preferred)
    rng.shuffle(fallback)
    # Co už je dnes v jiném mixu, až na konec (jedna skladba = jeden mix).
    used = pm.used_today()
    ordered = pm.prefer_unused(preferred, used) + pm.prefer_unused(fallback, used)
    target = round(MIX_SIZE * FAMILIAR_SHARE)
    from app.home import energy_flow

    spread = pm._spread(pm._cap_per_artist(ordered, taste.artist_of, 4)[:target], taste.artist_of)
    return energy_flow.order(spread, taste.artist_of)  # plynulé navazování (P3)


async def _genre_mix(c: Category, taste: pm.Taste, shares: dict[str, dict[str, float]], rng: random.Random) -> tuple[list[str], list[str], list[str]]:
    members = {a: s[c.id] for a, s in shares.items() if s.get(c.id, 0) >= MEMBER_SHARE}
    # Deezer řadí alba do žánrů hrubě (Kevin Morby, Angus Stone v Rap / Hip
    # Hop) -- členství potvrdit štítky Last.fm (výrazný štítek žánru nebo jeho
    # rodiny); bez štítků projde (7i).
    from app import browse
    from app.home import taste_bridge

    styles = list(browse.LASTFM_TAGS.get(c.id) or (c.title.lower(),))
    try:
        wrong = await taste_bridge.not_playing(sorted(members, key=lambda a: -taste.artist_weight[a]), styles)
    except Exception:  # noqa: BLE001
        wrong = set()
    members = {a: v for a, v in members.items() if a not in wrong}
    familiar = _familiar(taste, members, rng)
    # Nové: "rádio" nejposlouchanějších interpretů, kteří jsou v žánru hlavně.
    core = sorted((a for a, s in members.items() if s >= 0.5), key=lambda a: -taste.artist_weight[a])
    seeds = [taste.artist_deezer[a] for a in core[:4] if a in taste.artist_deezer]
    want = min(MIX_SIZE - len(familiar), max(12, round(len(familiar) * (1 - FAMILIAR_SHARE) / FAMILIAR_SHARE)))
    radio = await pm._new_tracks_from(seeds, taste.known, rng, want) if seeds else []
    # Rádio Deezeru přinese i mimo žánr (Frankie Valli v tátově Jazzu) --
    # stejná kontrola štítků jako u členů.
    if radio:
        radio_artist = await asyncio.to_thread(pm._artists_of, radio)
        try:
            off = await taste_bridge.not_playing(list(set(radio_artist.values())), styles)
        except Exception:  # noqa: BLE001
            off = set()
        radio = [r for r in radio if radio_artist.get(r) not in off]
    # + nejbližší hudba žánru podle celého trvalého vkusu (most vkusu) --
    # i žánr, který jsi ještě neobjevil (folkař a jazz rap).
    from app import tags

    lasting = [(taste.artist_name.get(a) or "", w) for a, w in taste.artist_weight.most_common(300)]
    known_names = {taste_bridge._normalize(taste.artist_name.get(a) or "") for a in members}
    try:
        items = await taste_bridge.bridge(styles, lasting, known_names, rng, n_artists=12, strict=True)
        near = [r for r in await tags._resolve_tracks(items, want) if r not in taste.known]
    except Exception:  # noqa: BLE001 -- objevy navíc, mix vznikne i bez nich
        logger.exception("most vkusu pro %s", c.id)
        near = []
    new: list[str] = []
    for i in range(max(len(radio), len(near))):
        new += [x for x in (radio[i : i + 1] + near[i : i + 1]) if x not in new]
    from app.home import novelty

    new = await asyncio.to_thread(novelty.filter_new, g.home_user(), new, taste.activation, seasonal=True)  # společný filtr
    top_artists = sorted(members, key=lambda a: -taste.artist_weight[a])
    return familiar, new[:want], top_artists


async def _related_sets(taste: pm.Taste, limit: int = 60) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for artist_id, _ in taste.artist_weight.most_common(limit * 2):
        if len(out) >= limit:
            break
        dz = await pm._deezer_id(taste, artist_id)
        if dz is None:
            continue
        out[artist_id] = {str(r["id"]) for r in await pm._related(dz) if r.get("id")}
    return out


def _familiar_tracks(taste: pm.Taste, rids: list[str], rng: random.Random, target: int) -> list[str]:
    """Tvoje skladby (už vybrané podle nálady) -- žijící / oblíbené napřed,
    nejvýš 3 od interpreta, plynule seřazené (jako `_familiar`)."""
    liked = set(taste.liked)
    if taste.activation is not None:
        ordered = pm._weighted_order(list(rids), lambda r: taste.track_score(r) + (0.05 if r in liked else 0.0), rng)
    else:
        ordered = list(rids)
        rng.shuffle(ordered)
    ordered = pm.prefer_unused(ordered, pm.used_today())
    from app.home import energy_flow

    spread = pm._spread(pm._cap_per_artist(ordered, taste.artist_of, 3)[:target], taste.artist_of)
    return energy_flow.order(spread, taste.artist_of)


async def _mood_mix(
    c: Category, taste: pm.Taste, shares: dict[str, dict[str, float]], rng: random.Random
) -> tuple[list[str], list[str], list[str]]:
    """Nálada podle SKLADEB (app/home/mood_tracks.py): štítky skladby
    z Last.fm, vlastní rozbor zvuku a redakční playlisty Deezeru. Dřív patřil
    do nálady celý interpret (Angus & Julia Stone s čímkoli v Párty)."""
    from app.catalog import lastfm
    from app.catalog.artwork import _normalize
    from app.home import lastfm_taste as lt
    from app.home import mood_tracks
    from app import tags as tagmod

    dz = get_deezer_client()
    mood_dz: list[dict[str, Any]] = []
    for tracks in await asyncio.gather(
        *(dz.playlist_tracks(p["deezerId"], 100) for p in (await _category_playlists(c))[:4]), return_exceptions=True
    ):
        if isinstance(tracks, list):
            mood_dz.extend(tracks)
    # "Interpret" Deezer apod. (redakční vložky) pryč.
    mood_dz = [t for t in mood_dz if str((t.get("artist") or {}).get("name") or "").strip().lower() not in mood_tracks.JUNK_ARTISTS]
    mood_artists = Counter(str((t.get("artist") or {}).get("id") or "") for t in mood_dz)
    mood_artists.pop("", None)
    dz_track_ids = {str(t["id"]) for t in mood_dz if t.get("id")}
    dz_keys = {mood_tracks.track_key(str((t.get("artist") or {}).get("name") or ""), str(t.get("title") or "")) for t in mood_dz}
    chart = await mood_tracks.chart_keys(c.id)

    # Interpreti nálady postaru -- už jen záloha, když skladeb s doklady je málo.
    related = await _related_sets(taste)
    members: dict[str, float] = {}
    for artist_id, rel in related.items():
        dz_id = taste.artist_deezer.get(artist_id)
        if dz_id in mood_artists or len(rel & set(mood_artists)) >= 3:
            members[artist_id] = 1.0
    genres = _MOOD_GENRES.get(c.id, ())
    by_genre = {a: 0.5 for a, s in shares.items() if a not in members and sum(s.get(x, 0) for x in genres) >= 0.5}

    # Tvoje skladby, které náladu opravdu mají.
    liked_or_played = list(dict.fromkeys([*taste.liked, *(r for r, _c in taste.listen_counts.most_common())]))
    # Množina jednou -- dřív `set(...)` pro každou skladbu knihovny: 11 s
    # synchronního počítání, po které celé API stálo (14. 10.).
    seen = set(liked_or_played)
    pool = (liked_or_played + [r for r in taste.library if r not in seen])[:2500]
    ev = await mood_tracks.evidence(pool, c.id, dz_track_ids, dz_keys, chart)
    target = round(MIX_SIZE * FAMILIAR_SHARE)
    familiar = _familiar_tracks(taste, [r for r in pool if ev.get(r, 0) >= 1], rng, target)
    if len(familiar) < target // 2:
        # Málo doložených (knihovna takovou hudbu skoro nemá -- Párty u
        # folkaře): postaru od interpretů z playlistů nálady, nejvýš do
        # poloviny a bez skladeb, kterým odporuje zvuk; zbytek mixu doplní
        # nové skladby nálady (lepší objevy než tvoje mimo náladu, 8. 10.).
        extra = [r for r in _familiar(taste, members, rng) if r not in familiar and ev.get(r, 0) >= 0]
        if not extra:
            extra = [r for r in _familiar(taste, by_genre, rng) if r not in familiar and ev.get(r, 0) >= 0]
        familiar = pm._spread(familiar + list(dict.fromkeys(extra))[: target // 2 - len(familiar)], taste.artist_of)
    mix_artists = list(dict.fromkeys(taste.artist_of[r] for r in familiar if r in taste.artist_of))

    # Mix má mít plnou délku -- co chybí do tvých, doplní nové.
    want = min(MIX_SIZE - len(familiar), 30)
    # Nové 1: skladby z playlistů nálady na Deezeru od interpretů podobných tvým.
    near = set().union(*related.values()) if related else set()
    near |= {taste.artist_deezer[a] for a in [*mix_artists, *members] if a in taste.artist_deezer}
    close = [t for t in mood_dz if str((t.get("artist") or {}).get("id")) in near and not pm._is_junk(t)]
    rest = [t for t in mood_dz if t not in close and not pm._is_junk(t)]
    rng.shuffle(close)
    rng.shuffle(rest)
    close_ids = [r for r in await asyncio.to_thread(g._ingest_tracks, close[: want * 2]) if r not in taste.known]
    rest_ids = [r for r in await asyncio.to_thread(g._ingest_tracks, rest[: want * 2]) if r not in taste.known]
    # Nové 2: nejposlouchanější skladby štítků nálady (Last.fm) od tvých
    # interpretů a jim podobných.
    ok_names = {_normalize(taste.artist_name.get(a) or "") for a, _w in taste.artist_weight.most_common(300)}
    for similar in await asyncio.gather(
        *(lt.similar_artist_names(taste.artist_name.get(a) or "", 25) for a in mix_artists[:5]), return_exceptions=True
    ):
        if not isinstance(similar, BaseException):  # objevy navíc
            ok_names |= {_normalize(n) for n, _m in similar}
    ok_names.discard("")
    per_artist: Counter = Counter()
    lfm_items: list[dict[str, str]] = []
    tags = mood_tracks.MOOD_TAGS.get(c.id, ())[:3]
    for top in await asyncio.gather(*(lastfm.tag_top_tracks(tag, 200) for tag in tags)):
        for x in top:
            name = _normalize(x["artist"])
            if name in ok_names and per_artist[name] < 2 and x["artist"].strip().lower() not in mood_tracks.JUNK_ARTISTS:
                per_artist[name] += 1
                lfm_items.append(x)
    rng.shuffle(lfm_items)
    try:
        lfm_ids = [r for r in await tagmod._resolve_tracks(lfm_items, want * 2) if r not in taste.known]
    except Exception:  # noqa: BLE001
        logger.exception("nálada %s: skladby z Last.fm", c.id)
        lfm_ids = []
    ids: list[str] = []
    for i in range(max(len(close_ids), len(lfm_ids))):
        ids += [x for x in close_ids[i : i + 1] + lfm_ids[i : i + 1] if x not in ids]
    ids += [x for x in rest_ids if x not in ids]
    # Co už máme rozebrané a zvukem náladě odporuje, pryč.
    ev_new = await mood_tracks.evidence(ids, c.id, dz_track_ids, dz_keys, chart)
    ids = [r for r in ids if ev_new.get(r, 0) >= 0]
    artist_of = await asyncio.to_thread(pm._artists_of, ids)
    from app.home import novelty

    ids = await asyncio.to_thread(novelty.filter_new, g.home_user(), ids, taste.activation, seasonal=True)  # společný filtr
    new = pm._cap_per_artist(ids, artist_of, 2)[:want]
    top_artists = mix_artists or sorted(members, key=lambda a: (-members[a], -taste.artist_weight[a]))
    return familiar, new, top_artists


async def _listen_later_fitting(c: Category, taste: pm.Taste, mix_artists: list[str]) -> list[str]:
    """Skladby z "Poslechnout později", které do kategorie sedí: interpret v
    žánru (u nálady v žánrech nálady) nebo přímo mezi interprety mixu."""
    candidates = await asyncio.to_thread(listen_later.mix_candidates, g.home_user())
    if not candidates:
        return []
    artist_ids = list(dict.fromkeys(a for _, a in candidates))
    stored = await asyncio.to_thread(_stored_shares, artist_ids)
    for artist_id in [a for a in artist_ids if stored.get(a) is None][:10]:
        with Session(engine) as session:
            artist = session.get(Artist, artist_id)
            if artist is None:
                continue
            taste.artist_name.setdefault(artist_id, artist.name)
            if artist.deezer_id:
                taste.artist_deezer.setdefault(artist_id, artist.deezer_id)
        stored[artist_id] = await _classify(taste, artist_id)
    genres = (c.id,) if c.group == "genre" else _MOOD_GENRES.get(c.id, ())
    in_mix = set(mix_artists)

    def fits(artist_id: str) -> bool:
        shares = stored.get(artist_id) or {}
        return artist_id in in_mix or sum(shares.get(x, 0) for x in genres) >= (MEMBER_SHARE if c.group == "genre" else 0.5)

    fitting = [(rid, artist_id) for rid, artist_id in candidates if fits(artist_id)]
    if c.group == "genre" and fitting:
        # Stejná kontrola štítků jako u členů mixu (Angus Stone z "Poslechnout
        # později" v Rap / Hip Hop, 7i).
        from app import browse
        from app.home import taste_bridge

        styles = list(browse.LASTFM_TAGS.get(c.id) or (c.title.lower(),))
        try:
            wrong = await taste_bridge.not_playing(list({a for _r, a in fitting if a not in in_mix}), styles)
        except Exception:  # noqa: BLE001
            wrong = set()
        fitting = [(r, a) for r, a in fitting if a not in wrong]
    return [rid for rid, _a in fitting]


def _section_for(category_id: str) -> str | None:
    """Jen žánry vybrané na Domů mají sekci -- ostatní mixy jsou vidět jen
    na stránce kategorie."""
    with Session(engine) as session:
        snapshot = g.load_snapshot(session, PICKS_KEY)
        picks = (snapshot.payload or {}).get("picks") if snapshot else None
    return SECTION if category_id in (picks or []) else None


TRIAL_USERS = {"demo-user"}  # Kryštof (MIX-NOVE krok 3, 12. 12.: nejdřív zkušebně jen jemu)


async def _build_trial_v2(
    c: Category, taste: pm.Taste, familiar: list[str], new: list[str], top_artists: list[str], rng: random.Random
) -> None:
    """Zkušební mix kategorie s pravidly v2 vedle živého (MIX-NOVE krok 3,
    Kryštof 12. 12. „Pak hned 3“): nové skladby stylem jasně mimo jádro
    kategorie ven (stejná brána jako Denní mixy v2), nejvýš 2 skladby od
    interpreta, rozestupy a bez hrubých skoků stylu (společný sequencer).
    Jen u kategorií na Domů a jen pro zkušební profil. Měřeno 13. 12. na
    živých mixech kategorií: až 6 skladeb od interpreta, 15–26 skoků stylu,
    až 9 skladeb stylem mimo (Soustředění)."""
    if g.home_user() not in TRIAL_USERS:
        return
    section = _section_for(c.id)
    if section is None:
        return
    from app.home import daily_v2, sequencer
    from app.home.taste_bridge import artist_styles

    new_artist = await asyncio.to_thread(pm._artists_of, new)
    artist_of = {**new_artist, **taste.artist_of}
    styles = await artist_styles(list({artist_of[r] for r in familiar + new if artist_of.get(r)} | set(top_artists[: daily_v2.CORE * 2])))
    off = daily_v2.style_gate(new, artist_of, styles, top_artists[: daily_v2.CORE * 2])
    new2 = [r for r in new if r not in off]
    tracks = sequencer.sequence(
        familiar, new2, artist_of, size=MIX_SIZE, new_share=1 - FAMILIAR_SHARE, rng=random.Random(rng.random()), styles=styles
    )
    report = sequencer.check(tracks, artist_of, set(new2), styles)
    logger.info(
        "category mix %s v2 (zkouška): %d skladeb, stylem mimo vyřazeno %d, kontrola %s",
        c.id, len(tracks), len(off), "ok" if report.ok else "; ".join(report.problems),
    )
    if len(tracks) < MIN_MIX_SIZE:
        return
    names = [taste.artist_name[a] for a in top_artists[:2] if a in taste.artist_name]
    g._save_playlist(
        seasonal=True,  # bez koled (VAN2)
        owner=g.home_user(),
        source=f"{_source(c.id)}:v2",
        title=f"Tvůj mix · {c.title} · v2 (zkouška)",
        description=(f"{', '.join(names)} a další" if names else "Podle toho, co posloucháš"),
        kind=PlaylistKind.PERSONAL_MIX,
        section=section,
        recording_ids=tracks,
        cover_urls=pm._artist_covers(taste, top_artists) or g._covers_for(tracks),
        ttl=g.DAILY_TTL,
    )
    await g._preprovision(tracks, personal=True)


async def build_category_mix(c: Category, taste: pm.Taste | None = None, shares: dict[str, dict[str, float]] | None = None) -> str | None:
    """Postaví (nebo vrátí dnešní) mix kategorie; `None` = na mix není dost
    tvých skladeb v téhle kategorii."""
    day = f"{pm._day_key()}:{_VERSION}"
    async with _locks[c.id]:
        with Session(engine) as session:
            snapshot = g.load_snapshot(session, f"{_source(c.id)}:state")
            state = snapshot.payload if snapshot else None
            if state and state.get("stamp") == day:
                return state.get("playlistId")

        taste = taste or await asyncio.to_thread(pm.load_taste, g.home_user())
        rng = random.Random(f"{day}:{c.id}")
        if shares is None:
            shares = await artist_shares(taste, _CLASSIFY_BUDGET_PAGE)
        if c.group == "genre":
            familiar, new, top_artists = await _genre_mix(c, taste, shares, rng)
        else:
            familiar, new, top_artists = await _mood_mix(c, taste, shares, rng)

        tracks = pm._interleave(familiar, new)
        tracks = listen_later.weave(tracks, await _listen_later_fitting(c, taste, top_artists))
        playlist_id = None
        from app.home import activation as av

        ready = c.group == "genre" and taste.activation is not None and (
            await asyncio.to_thread(av.taste_state, g.home_user(), taste.activation)
        ).ready
        if (len(familiar) >= MIN_FAMILIAR or ready) and len(tracks) >= MIN_MIX_SIZE:
            names = [taste.artist_name[a] for a in top_artists[:2] if a in taste.artist_name]
            playlist_id = g._save_playlist(
                seasonal=True,  # bez koled (VAN2)
                owner=g.home_user(),
                source=_source(c.id),
                title=f"Tvůj mix · {c.title}",
                description=(f"{', '.join(names)} a další" if names else "Podle toho, co posloucháš"),
                kind=PlaylistKind.PERSONAL_MIX,
                section=_section_for(c.id) or "category_mix",
                recording_ids=tracks,
                cover_urls=pm._artist_covers(taste, top_artists) or g._covers_for(tracks),
                ttl=g.DAILY_TTL,
            )
            logger.info("category mix %s: %d skladeb (%d známých, %d nových)", c.id, len(tracks), len(familiar), len(new))
            await g._preprovision(tracks, personal=True)
            try:
                await _build_trial_v2(c, taste, familiar, new, top_artists, rng)
            except Exception:  # noqa: BLE001 -- zkouška nesmí ohrozit živý mix
                logger.exception("category mix %s v2 (zkouška)", c.id)
        else:
            await asyncio.to_thread(pm._clear_playlists, g.home_user(), [_source(c.id)])
            logger.info("category mix %s: málo skladeb (%d známých, %d celkem)", c.id, len(familiar), len(tracks))
        g._save_snapshot(f"{_source(c.id)}:state", {"stamp": day, "playlistId": playlist_id})
        return playlist_id


# --------------------------------------------------------------------------
# Domů: "Tvoje žánry"
# --------------------------------------------------------------------------


def update_picks(scores: Counter, previous: list[str]) -> list[str]:
    """Stabilní výběr: nový žánr vystřídá nejméně poslouchaný z vybraných,
    až když ho předběhne o `REPLACE_MARGIN`."""
    genres = [c.id for c in CATEGORIES if c.group == "genre" and scores.get(c.id, 0) > 0]
    picks = [p for p in previous if p in genres]
    for cat in sorted(genres, key=lambda x: -scores[x]):
        if len(picks) >= HOME_PICKS:
            break
        if cat not in picks:
            picks.append(cat)
    while True:
        outside = [x for x in genres if x not in picks]
        if not outside or not picks:
            break
        challenger = max(outside, key=lambda x: scores[x])
        weakest = min(picks, key=lambda x: scores[x])
        if scores[challenger] <= scores[weakest] * REPLACE_MARGIN:
            break
        picks[picks.index(weakest)] = challenger
    return sorted(picks, key=lambda x: -scores[x])


def _set_sections(picks: list[str]) -> None:
    with Session(engine) as session:
        for c in CATEGORIES:
            playlist = session.exec(
                select(Playlist).where(Playlist.owner_user_id == g.home_user(), Playlist.source == _source(c.id))
            ).first()
            if playlist is None:
                continue
            playlist.section = SECTION if c.id in picks else "category_mix"
            session.add(playlist)
        session.commit()


async def build_home_category_mixes() -> int:
    """Generátor Domů (každou hodinu, interně jednou za den)."""
    day = f"{pm._day_key()}:{_VERSION}"
    with Session(engine) as session:
        snapshot = g.load_snapshot(session, PICKS_KEY)
        payload = (snapshot.payload or {}) if snapshot else {}
    if payload.get("stamp") == day:
        return len(payload.get("picks") or [])
    taste = await asyncio.to_thread(pm.load_taste, g.home_user())
    shares = await artist_shares(taste, _CLASSIFY_BUDGET_BACKGROUND)
    scores = genre_scores(taste, shares)
    picks = update_picks(scores, payload.get("picks") or [])
    g._save_snapshot(PICKS_KEY, {"stamp": day, "picks": picks, "scores": {k: round(v, 1) for k, v in scores.most_common()}})
    built = []
    for cat_id in picks:
        c = get_category(cat_id)
        if c is not None and await build_category_mix(c, taste, shares):
            built.append(cat_id)
    await asyncio.to_thread(_set_sections, picks)
    logger.info("category mixes: Tvoje žánry %s (skóre %s)", picks, dict(scores.most_common(6)))
    return len(built)


def picks_order() -> list[str]:
    with Session(engine) as session:
        snapshot = g.load_snapshot(session, PICKS_KEY)
        return list(((snapshot.payload or {}) if snapshot else {}).get("picks") or [])


def playlist_card(playlist_id: str) -> dict[str, Any] | None:
    from app.home.service import _card

    with Session(engine) as session:
        playlist = session.get(Playlist, playlist_id)
        if playlist is None:
            return None
        card = _card(session, playlist)
        if card.item_count == 0:
            return None
        return card.model_dump(mode="json", by_alias=True)
