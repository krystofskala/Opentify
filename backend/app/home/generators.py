"""Generátory sekcí Domů. Každý je izolovaný: selhání jednoho (zdroj
nedostupný, změněné API) nikdy nesmaže poslední dobrý snapshot ani
nezastaví ostatní -- viz `home_refresh_loop`.

Zdroje (vše zdarma, bez klíče, ověřeno živě):
  - Deezer žebříčkové playlisty Top Worldwide / Top USA / Top Czech Republic
    (pevná id -- `/chart/0` je podle IP a "globální" by tak nebyl globální)
  - Deezer žánrové žebříčky `/chart/{genre}/tracks`
  - Deezer redakční výběry `/chart/0/playlists` (nálady, dekády, styly)
  - Apple Music RSS "most played" US + CZ (bez ISRC -> párování přes Deezer)
  - ListenBrainz fresh releases (nová alba z posledních 14 dní)
  - osobní mixy z `RecommendationService` (Discover, Moje top, Trendy, Komunita)
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

import httpx
from sqlmodel import Session, select

from app.library.dislikes import without_disliked
from app.apple_http import apple_http
from app.catalog.deezer import get_deezer_client
from app.catalog.deezer_ingest import ingest_track_with_context
from app.catalog.upsert import upsert_artist, upsert_release
from app.db import engine
from app.models import (
    GLOBAL_PLAYLIST_OWNER,
    Artist,
    HomeSnapshot,
    MediaAsset,
    MediaAssetStatus,
    Playlist,
    PlaylistItem,
    PlaylistKind,
    Recording,
    Release,
)
from app.provisioning_service import enqueue, get_or_create_job
from app.recommendations.anti_ai_filter import AntiAIFilter
from app.redis_bus import get_redis
from app.utils import utcnow

logger = logging.getLogger(__name__)

HOME_USER_ID = os.environ.get("HOME_USER_ID", "demo-user")

# Profil, pro který se právě generují osobní mixy (každý profil má své --
# generátory běží postupně pro všechny, viz `service.run_generators`).
# Výchozí = admin (dosavadní chování).
_home_user: ContextVar[str] = ContextVar("home_user", default=HOME_USER_ID)


def home_user() -> str:
    return _home_user.get()


def set_home_user(user_id: str) -> Token:
    return _home_user.set(user_id)


def reset_home_user(token: Token) -> None:
    _home_user.reset(token)


def _scoped(key: str) -> str:
    """Osobní snapshoty ("už postaveno dnes", výběr kategorií...) zvlášť
    pro každý profil; adminovy klíče beze změny (stará data platí dál)."""
    user = home_user()
    if user == HOME_USER_ID or not key.startswith(("personal:", "gen:personal:")):
        return key
    return f"{key}@{user}"
LISTENBRAINZ_USERNAME = os.environ.get("LISTENBRAINZ_USERNAME", "demo-user")

CHART_TTL = timedelta(hours=6)
DAILY_TTL = timedelta(hours=24)

# Pauza mezi Deezer dotazy generátorů -- sdílí rate limiter s hledáním,
# fronta se tak nikdy nenahromadí a uživatelovo hledání čeká nejvýš 1 slot.
_BACKGROUND_GAP_S = 0.35
_PREPROVISION_PER_PLAYLIST = 2
_PREPROVISION_DAILY_CAP = 30
# Osobní playlisty (mixy, Objevy): prvních N skladeb předem na server --
# klepnutí do mixu pak nečeká na stažení (RYCH1 14. 12.: 40 % z prvních pěti
# skladeb Kryštofových mixů nebylo stažených, start pak 3,6 s, p90 12 s).
# Vlastní denní strop, ať žebříčky a mixy neberou místo jeden druhému.
PERSONAL_HEAD = 8
_PERSONAL_DAILY_CAP = 600

_anti_ai = AntiAIFilter()
_http = httpx.AsyncClient(timeout=20.0)


@dataclass(frozen=True)
class DeezerPlaylistSpec:
    source: str
    title: str
    description: str
    kind: PlaylistKind
    section: str
    fetch: Callable[[], Awaitable[list[dict[str, Any]] | None]]
    preprovision: bool = False


def _chart_specs() -> list[DeezerPlaylistSpec]:
    dz = get_deezer_client()

    def playlist(pid: str) -> Callable[[], Awaitable[list[dict[str, Any]] | None]]:
        return lambda: dz.playlist_tracks(pid, 100)

    return [
        DeezerPlaylistSpec(
            "deezer:playlist:3155776842", "Top Worldwide", "100 nejhranějších skladeb světa", PlaylistKind.CHART, "charts",
            playlist("3155776842"), preprovision=True,
        ),
        DeezerPlaylistSpec(
            "deezer:playlist:1313621735", "Top USA", "100 nejhranějších v USA – nejblíž Billboard Hot 100", PlaylistKind.CHART,
            "charts", playlist("1313621735"), preprovision=True,
        ),
        DeezerPlaylistSpec(
            "deezer:playlist:1266969571", "Top Česko", "Co se teď nejvíc hraje v Česku", PlaylistKind.CHART, "charts",
            playlist("1266969571"), preprovision=True,
        ),
    ]


GENRES: list[tuple[int, str]] = [
    (132, "Pop"),
    (116, "Rap / Hip Hop"),
    (152, "Rock"),
    (85, "Alternativa"),
    (113, "Dance"),
    (106, "Electro"),
    (165, "R&B"),
    (464, "Metal"),
]


# --------------------------------------------------------------------------
# Snapshot helpers
# --------------------------------------------------------------------------


def _save_playlist(
    *,
    owner: str,
    source: str,
    title: str,
    description: str | None,
    kind: PlaylistKind,
    section: str,
    recording_ids: list[str],
    cover_urls: list[str],
    ttl: timedelta,
    origins: dict[str, str] | None = None,
    seasonal: bool = False,
) -> str:
    """`origins`: skladba -> odkud ji skládání vzalo (PlaylistItem.origin).
    `seasonal=True`: ne-vánoční playlist, koledy ven i tady (VAN2, pojistka
    za guard.load(seasonal=True) pro cesty, které společný filtr míjejí)."""
    origins = origins or {}
    with Session(engine) as session:
        found = session.exec(select(Playlist).where(Playlist.owner_user_id == owner, Playlist.source == source)).all()
        # Jeden zdroj = jeden playlist. Souběžná stavba 8. 10. nechala u Blendu
        # staré kopie, které se už nepřestavovaly a visely vedle nových
        # (Kryštof 15. 12.: "moc se duplikujou"); nejnovější zůstane, zbytek pryč.
        found.sort(key=lambda p: (p.generated_at is not None, p.generated_at or p.updated_at), reverse=True)
        playlist = found[0] if found else None
        for extra in found[1:]:
            for item in session.exec(select(PlaylistItem).where(PlaylistItem.playlist_id == extra.id)).all():
                session.delete(item)
            session.delete(extra)
        if playlist is None:
            playlist = Playlist(owner_user_id=owner, title=title, kind=kind, source=source)
            session.add(playlist)
            session.flush()
        for item in session.exec(select(PlaylistItem).where(PlaylistItem.playlist_id == playlist.id)).all():
            session.delete(item)
        # Zlomená srdce do žádného výběru.
        # Nesehnatelné (stažení selhalo) nahradit jinou verzí nebo vynechat.
        from app.home.obtainable import swap_failed

        recording_ids = swap_failed(recording_ids)
        if seasonal:
            from app.home.guard import seasonal_ids

            carols = seasonal_ids(recording_ids, session)
            recording_ids = [r for r in recording_ids if r not in carols]
        if not source.startswith(("personal:year:", "personal:decade:", "personal:on-repeat")):
            recording_ids = _drop_version_twins(session, recording_ids)
        for position, recording_id in enumerate(without_disliked(owner, recording_ids)):
            session.add(
                PlaylistItem(
                    playlist_id=playlist.id, recording_id=recording_id, position=position, origin=origins.get(recording_id)
                )
            )
        now = utcnow()
        playlist.title = title
        playlist.description = description
        playlist.kind = kind
        playlist.section = section
        playlist.cover_urls = cover_urls[:4]
        playlist.generated_at = now
        playlist.expires_at = now + ttl
        playlist.updated_at = now
        session.add(playlist)
        session.commit()
        return playlist.id


def _covers_for(recording_ids: list[str]) -> list[str]:
    """První 4 RŮZNÉ obaly alb -- mozaika 2x2 na kartě playlistu."""
    covers: list[str] = []
    with Session(engine) as session:
        for recording_id in recording_ids:
            recording = session.get(Recording, recording_id)
            release = session.get(Release, recording.release_id) if recording and recording.release_id else None
            cover = release.images[0] if release and release.images else None
            if cover is None and recording is not None and recording.artist_id:
                # Mixy z ListenBrainz nemají album -- aspoň fotka interpreta.
                artist = session.get(Artist, recording.artist_id)
                cover = artist.images[0] if artist and artist.images else None
            if cover and cover not in covers:
                covers.append(cover)
            if len(covers) == 4:
                break
    return covers


def _ingest_tracks(tracks: list[dict[str, Any]]) -> list[str]:
    """Synchronní -- bez `await` uvnitř (viz app/catalog/deezer_ingest.py)."""
    ids: list[str] = []
    with Session(engine) as session:
        for item in tracks:
            if _anti_ai.is_blocked_text((item.get("artist") or {}).get("name"), item.get("title")):
                continue
            recording = ingest_track_with_context(session, item)
            if recording is not None and recording.id not in ids:
                ids.append(recording.id)
        session.commit()
    # Kandidáti do fronty rozboru nálady (MOOD1): při příštím výběru už
    # budou mít čísla, ať se nakonec vyberou, nebo ne.
    from app import style_clips

    style_clips.enqueue(ids)
    return ids


def _drop_version_twins(session: Session, recording_ids: list[str]) -> list[str]:
    """Stejná skladba od stejného interpreta jen jednou (14. 10., kontrola mixů:
    „On the Road Again - Live“ i „(Live at The Hollywood Bowl…)“ v Objevech,
    „Gentle On My Mind“ 2× v Nočním mixu). Zůstává první výskyt. Top roku,
    dekáda a Na opakování ne – tam jsou obě verze skutečně poslouchané."""
    from app.catalog.service import normalize_title

    rows = dict(
        (rid, (artist_id, title))
        for rid, artist_id, title in session.exec(
            select(Recording.id, Recording.artist_id, Recording.title).where(Recording.id.in_(recording_ids))
        ).all()
    )
    seen: set[tuple[str | None, str]] = set()
    out = []
    for rid in recording_ids:
        artist_id, title = rows.get(rid, (None, ""))
        key = (artist_id, normalize_title((title or "").split(" - ")[0]))
        if artist_id and key[1] and key in seen:
            continue
        seen.add(key)
        out.append(rid)
    return out


def _cap_trending(recordings: list[Any], per_artist: int = 2, size: int = 40) -> list[Any]:
    """Žebříček ListenBrainz s nejvýš `per_artist` skladbami od interpreta
    (14. 10.: 23 z 38 skladeb Trendů bylo od BTS – fanoušci hromadně
    přehrávají celé album). Pořadí žebříčku zůstává."""
    from collections import Counter

    from app.catalog.artwork import primary_artist_name

    per: Counter = Counter()
    out = []
    for r in recordings:
        key = primary_artist_name(getattr(r, "artist_name", None) or "").casefold() or r.id
        if per[key] >= per_artist:
            continue
        per[key] += 1
        out.append(r)
        if len(out) >= size:
            break
    return out


async def _preprovision(recording_ids: list[str], personal: bool = False) -> None:
    """První skladby žebříčků předem stáhnout (NE-interaktivní fronta), ať
    se na Domů pouští okamžitě. Denní strop -- žebříčky se mění, ať to
    nezahltí Soulseek/YouTube. `personal`: osobní playlist (prvních
    `PERSONAL_HEAD`, vlastní strop)."""
    redis = get_redis()
    if personal:
        key, head, cap = f"home:preprovision-personal:{date.today().isoformat()}", PERSONAL_HEAD, _PERSONAL_DAILY_CAP
    else:
        key, head, cap = f"home:preprovision:{date.today().isoformat()}", _PREPROVISION_PER_PLAYLIST, _PREPROVISION_DAILY_CAP
    for recording_id in recording_ids[:head]:
        with Session(engine) as session:
            asset = session.get(MediaAsset, recording_id)
            if asset is not None and asset.status == MediaAssetStatus.AVAILABLE:
                continue
            used = int(await redis.get(key) or 0)
            if used >= cap:
                return
            _asset, job, created = get_or_create_job(session, recording_id, HOME_USER_ID, None)
            if job is not None and created:
                await enqueue(job, interactive=False)
                await redis.incr(key)
                await redis.expire(key, 2 * 24 * 60 * 60)


async def build_deezer_playlist(spec: DeezerPlaylistSpec, ttl: timedelta) -> int:
    tracks = await spec.fetch()
    if not tracks:
        raise RuntimeError(f"{spec.source}: zdroj nevrátil žádné skladby")
    recording_ids = _ingest_tracks(tracks)
    if not recording_ids:
        raise RuntimeError(f"{spec.source}: žádnou skladbu nešlo napojit")
    _save_playlist(
        owner=GLOBAL_PLAYLIST_OWNER,
        source=spec.source,
        title=spec.title,
        description=spec.description,
        kind=spec.kind,
        section=spec.section,
        recording_ids=recording_ids,
        cover_urls=_covers_for(recording_ids),
        ttl=ttl,
    )
    if spec.preprovision:
        await _preprovision(recording_ids)
    return len(recording_ids)


async def build_editorial() -> int:
    """Deezer redakční playlisty (nálady/dekády/styly) -- hotové, s ISRC."""
    dz = get_deezer_client()
    playlists = await dz.chart_playlists(12)
    if not playlists:
        raise RuntimeError("deezer editorial: žádné playlisty")
    built = 0
    for meta in playlists:
        pid = str(meta.get("id"))
        tracks = await dz.playlist_tracks(pid, 60)
        await asyncio.sleep(_BACKGROUND_GAP_S)
        if not tracks:
            continue
        recording_ids = _ingest_tracks(tracks)
        if not recording_ids:
            continue
        _save_playlist(
            owner=GLOBAL_PLAYLIST_OWNER,
            source=f"deezer:playlist:{pid}",
            title=meta.get("title") or "Výběr",
            description="Výběr redakce Deezeru",
            kind=PlaylistKind.EDITORIAL,
            section="editorial",
            recording_ids=recording_ids,
            cover_urls=_covers_for(recording_ids),
            ttl=DAILY_TTL,
        )
        built += 1
    return built


async def build_apple_chart(country: str, title: str, description: str) -> int:
    """Apple Music RSS nemá ISRC -- každou položku napáruje Deezer hledání
    "interpret + název" (pomalu, s pauzou, ať nezdržuje uživatelské hledání)."""
    url = f"https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/50/songs.json"
    client = apple_http()
    if client is None:
        raise RuntimeError("apple rss: chybí VPN proxy, Apple se z domácí IP nevolá")
    resp = await client.get(url)
    resp.raise_for_status()
    entries = (resp.json().get("feed") or {}).get("results") or []
    if not entries:
        raise RuntimeError(f"apple rss {country}: prázdný feed")
    dz = get_deezer_client()
    tracks: list[dict[str, Any]] = []
    for entry in entries:
        match = await dz.find_track(entry.get("artistName", ""), entry.get("name", ""))
        if match:
            tracks.append(match)
        await asyncio.sleep(_BACKGROUND_GAP_S)
    recording_ids = _ingest_tracks(tracks)
    if len(recording_ids) < len(entries) // 3:
        raise RuntimeError(f"apple rss {country}: napárováno jen {len(recording_ids)}/{len(entries)}")
    _save_playlist(
        owner=GLOBAL_PLAYLIST_OWNER,
        source=f"apple:rss:{country}",
        title=title,
        description=description,
        kind=PlaylistKind.CHART,
        section="charts",
        recording_ids=recording_ids,
        cover_urls=_covers_for(recording_ids),
        ttl=CHART_TTL,
    )
    return len(recording_ids)


async def build_new_releases() -> int:
    """ListenBrainz fresh releases -> alba s obalem (Cover Art Archive),
    seřazená podle počtu poslechů. Tracklisty se dotáhnou až při otevření
    (běžná MusicBrainz cesta, MBID tu máme)."""
    resp = await _http.get(
        "https://api.listenbrainz.org/1/explore/fresh-releases/",
        params={"days": 30, "sort": "release_date", "future": "false"},
    )
    resp.raise_for_status()
    releases = (resp.json().get("payload") or {}).get("releases") or []
    candidates = [
        r
        for r in releases
        if r.get("caa_id")
        and r.get("release_group_mbid")
        and r.get("artist_mbids")
        and (r.get("release_group_primary_type") or "").lower() in ("album", "ep")
        and not _anti_ai.is_blocked_text(r.get("artist_credit_name"), r.get("release_name"))
    ]
    # LB nová vydání nemají počty poslechů (živě: 0 z 4058) -- relevanci dá
    # to, že interpreta už známe (knihovna, žebříčky, hledání), pak novost.
    with Session(engine) as session:
        # "Relevantní" = interpret z knihovny nebo z některého playlistu
        # (žebříčky, žánry, mixy, vlastní) -- ne každý, kdo se kdy objevil
        # ve výsledcích hledání (živě: Merzbow a noise projekty navrchu).
        relevant_artist_ids = set(
            session.exec(
                select(Recording.artist_id).join(MediaAsset, MediaAsset.recording_id == Recording.id)
                .where(MediaAsset.status == MediaAssetStatus.AVAILABLE)
            ).all()
        ) | set(
            session.exec(select(Recording.artist_id).join(PlaylistItem, PlaylistItem.recording_id == Recording.id)).all()
        )
        known = {
            a.mbid
            for a in session.exec(select(Artist).where(Artist.mbid.is_not(None))).all()  # type: ignore[union-attr]
            if a.id in relevant_artist_ids
        }
    newest_first = sorted(candidates, key=lambda r: r.get("release_date") or "", reverse=True)
    seen_artists: set[str] = set()
    picked: list[dict[str, Any]] = []
    for item in newest_first:
        mbid = item["artist_mbids"][0]
        if mbid in known and mbid not in seen_artists:
            seen_artists.add(mbid)
            picked.append(item)
    candidates = picked
    release_ids: list[str] = []
    with Session(engine) as session:
        for item in candidates[:30]:
            artist = upsert_artist(
                session, mbid=item["artist_mbids"][0], name=item.get("artist_credit_name") or "Unknown", sort_name=None
            )
            release = upsert_release(
                session,
                mbid=item["release_group_mbid"],
                artist_id=artist.id,
                title=item.get("release_name") or "Untitled",
                release_date=item.get("release_date"),
                release_type=(item.get("release_group_primary_type") or "album").lower(),
            )
            if not release.images and item.get("caa_release_mbid"):
                release.images = [f"https://coverartarchive.org/release/{item['caa_release_mbid']}/front-500"]
                session.add(release)
                session.commit()
            if release.id not in release_ids:
                release_ids.append(release.id)
    if len(release_ids) < 4:
        raise RuntimeError(f"fresh releases: jen {len(release_ids)} od známých interpretů")
    _save_snapshot("new_releases", {"releaseIds": release_ids})
    return len(release_ids)


async def build_top_albums() -> int:
    """Apple Music nejhranější alba (US + CZ) -> Deezer album (obal, tracklist)."""
    from app.catalog.deezer_ingest import ingest_album, ingest_artist, norm

    dz = get_deezer_client()
    matched: list[dict[str, Any]] = []
    client = apple_http()
    if client is None:
        raise RuntimeError("apple rss: chybí VPN proxy, Apple se z domácí IP nevolá")
    for country in ("us", "cz"):
        resp = await client.get(f"https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/25/albums.json")
        resp.raise_for_status()
        for entry in (resp.json().get("feed") or {}).get("results") or []:
            artist_name, title = entry.get("artistName", ""), entry.get("name", "")
            if _anti_ai.is_blocked_text(artist_name, title):
                continue
            albums = await dz.search_album(artist_name, title) or []
            await asyncio.sleep(_BACKGROUND_GAP_S)
            hit = next((a for a in albums if norm(a.get("title")) == norm(title)), albums[0] if albums else None)
            if hit is not None:
                matched.append(hit)
    release_ids: list[str] = []
    with Session(engine) as session:
        for album in matched:
            artist = ingest_artist(session, album.get("artist") or {})
            release = ingest_album(session, album, artist) if artist else None
            if release is not None and release.id not in release_ids:
                release_ids.append(release.id)
        session.commit()
    if len(release_ids) < 10:
        raise RuntimeError(f"top albums: napárováno jen {len(release_ids)}")
    _save_snapshot("top_albums", {"releaseIds": release_ids})
    return len(release_ids)


def _listenbrainz_user(user_id: str) -> str | None:
    from app.models import AppUser

    with Session(engine) as session:
        user = session.get(AppUser, user_id)
        if user is not None and user.listenbrainz_user:
            return user.listenbrainz_user
    if user_id == HOME_USER_ID:
        return os.environ.get("LISTENBRAINZ_USERNAME") or None
    return None


MY_TOP_DAYS = 30
MY_TOP_MIN_PLAYS = 2


def my_top_recording_ids(owner: str, limit: int = 40, days: int = MY_TOP_DAYS) -> list[str]:
    """Nejhranější skladby profilu za posledních `days` dní z vlastních
    poslechů (všech zdrojů stejně). Tatáž skladba pod víc id (album vs. singl,
    remaster) se počítá jednou a do playlistu jde její nejhranější verze."""
    from collections import Counter, defaultdict

    from app.home.activation import track_key
    from app.models import Listen

    since = utcnow().replace(tzinfo=None) - timedelta(days=days)
    with Session(engine) as session:
        rows = session.exec(
            select(Listen.recording_id, Recording.title, Artist.name)
            .select_from(Listen)
            .join(Recording, Recording.id == Listen.recording_id)
            .join(Artist, Artist.id == Recording.artist_id, isouter=True)
            .where(Listen.user_id == owner, Listen.played_at >= since)
            .where((Listen.duration_played_ms.is_(None)) | (Listen.duration_played_ms >= 30_000))
        ).all()
    plays: Counter = Counter()
    per_id: dict[str, Counter] = defaultdict(Counter)
    for rid, title, artist in rows:
        key = track_key(artist or "", title or "")
        plays[key] += 1
        per_id[key][rid] += 1
    return [per_id[k].most_common(1)[0][0] for k, n in plays.most_common(limit) if n >= MY_TOP_MIN_PLAYS]


async def build_personal_mixes() -> int:
    """Discover / Moje top / Trendy / Komunita jako playlisty (karty na
    Domů), plus Daily Jams, který už playlist je."""
    from app.recommendations.listenbrainz import get_listenbrainz_client, get_listenbrainz_public_client
    from app.recommendations.service import RecommendationService

    # Každý profil ze SVÉHO ListenBrainz účtu (Profil › ListenBrainz); bez
    # připojeného účtu tyhle mixy nemá -- nikdy ne z cizího (adminova).
    owner = home_user()
    built = 0
    # "Moje nejposlouchanější" z vlastních poslechů za posledních 30 dní --
    # dřív ListenBrainz range=month = minulý kalendářní měsíc, přepočítaný jen
    # občas (Kryštof 3. 11.: 3. listopadu ukazovalo září). Nezávisí na LB.
    top_ids = await asyncio.to_thread(my_top_recording_ids, owner)
    if top_ids:
        _save_playlist(
            owner=owner,
            source="home:mix:my-top",
            title="Moje nejposlouchanější",
            description="Tvoje top skladby za posledních 30 dní",
            kind=PlaylistKind.GENERATED_RECOMMENDATION,
            section="mixes",
            recording_ids=top_ids,
            cover_urls=_covers_for(top_ids),
            ttl=DAILY_TTL,
        )
        built += 1
    lb_user = _listenbrainz_user(owner)
    if not lb_user:
        return built
    with Session(engine) as session:
        service = RecommendationService(session, get_listenbrainz_client(), get_listenbrainz_public_client())
        try:
            await service.daily_jams(owner, lb_user)
            built += 1
        except Exception:  # noqa: BLE001
            logger.exception("home: daily jams selhal")
        mixes: list[tuple[str, str, str, Callable[[], Awaitable[list[Any]]]]] = [
            ("home:mix:discover", "Objevuj", "Nová hudba podle tvého poslechu", lambda: service.discover(lb_user, 40)),
            ("home:mix:trending", "Trendy na ListenBrainz", "Co se tento týden nejvíc poslouchá", lambda: service.trending(100)),
            ("home:mix:community", "Komunitní objevy", "Tipy od komunity ListenBrainz", lambda: service.community_picks(lb_user, 40)),
        ]
        for source, title, description, fetch in mixes:
            try:
                recordings = await fetch()
            except Exception:  # noqa: BLE001
                logger.exception("home: mix %s selhal", source)
                continue
            if source == "home:mix:trending":
                recordings = _cap_trending(recordings)
            ids = [r.id for r in recordings]
            if not ids:
                continue
            _save_playlist(
                owner=owner,
                source=source,
                title=title,
                description=description,
                kind=PlaylistKind.GENERATED_RECOMMENDATION,
                # Trendy jsou žebříček celého ListenBrainz, ne "Vytvořeno pro
                # tebe" -- se Žebříčky se i skrývají (tátovi 17x BTS mezi mixy).
                section="charts" if source == "home:mix:trending" else "mixes",
                recording_ids=ids,
                cover_urls=_covers_for(ids),
                ttl=DAILY_TTL,
            )
            built += 1
    return built


def _save_snapshot(key: str, payload: dict[str, Any]) -> None:
    key = _scoped(key)
    with Session(engine) as session:
        snapshot = session.get(HomeSnapshot, key) or HomeSnapshot(key=key)
        snapshot.payload = payload
        snapshot.generated_at = utcnow()
        session.add(snapshot)
        session.commit()


def load_snapshot(session: Session, key: str) -> HomeSnapshot | None:
    return session.get(HomeSnapshot, _scoped(key))
