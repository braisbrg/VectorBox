import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import AsyncSessionLocal, FEED_CACHE_VERSION
from models.database import Movie, MovieAvailability, User, UserRating
from services.recommendation_engine import available_on
from models.schemas import FeedResponse, FeedSection
from services.cache_service import get_shared_redis
from services.clustering_service import ClusteringService
from services.embedding_service import EmbeddingService
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.recommendation_engine import RecommendationEngine
from services.recommendation_service import RecommendationService, compute_adaptive_min_vbs
from services.tmdb_client import TMDBClient
from services.user_library import (
    get_excluded_id_sets,
    get_excluded_tmdb_ids,
    get_watchlist_tmdb_ids,
)
from utils.decorators import safe_execution

logger = logging.getLogger(__name__)
_DEFAULT_GET_EXCLUDED_TMDB_IDS = get_excluded_tmdb_ids


@dataclass
class FeedUserContext:
    """Lazily populated per-request user context shared across feed sections."""

    include_shorts: bool = False
    min_vbs: int = 62
    excluded_tmdb_ids: Set[int] = field(default_factory=set)
    excluded_movie_ids: Set[int] = field(default_factory=set)
    anti_vector: Optional[list] = None
    user_center_vector: Any = None
    genre_preferences: Optional[List[Tuple[str, float]]] = None

SECTION_CACHE_TTLS: dict[str, int] = {
    "popular_letterboxd": 86400,
    "available_now": 3600,
    "because_you_watched": 7200,
    "niche_picks": 7200,
    "hidden_gems": 7200,
    "picked_for_you": 7200,
    "remember": 86400,
    "wildcard": 3600,
    "cult_actor": 7200,
    "auteur": 7200,
    "upcoming": 86400,
    # Leaving-soon counts down days to expiry (changes at midnight).
    "leaving_soon": 21600,
}
DEFAULT_SECTION_TTL = 3600

MIN_FILTERED_SECTION_ITEMS = 3
FILTERED_ROW_CAPS = {"picked_for_you": 10, "because_you_watched": 15, "hidden_gems": 10}
DISPLAY_ORDER = (
    "popular_letterboxd",
    "picked_for_you",
    "because_you_watched",
    "leaving_soon",
    "hidden_gems",
    "niche_picks",
    "upcoming",
    "auteur",
    "cult_actor",
    "remember",
    "wildcard",
    "available_now",
)
# Dedup priority puts personalised rows ahead of popular charts so trending titles
# never steal slots from `picked_for_you` or skew `get_cached_rank`.
DEDUP_ORDER = (
    "picked_for_you",
    "because_you_watched",
    "remember",
    "hidden_gems",
    "leaving_soon",
    "auteur",
    "cult_actor",
    "niche_picks",
    "wildcard",
    "upcoming",
    "available_now",
    "popular_letterboxd",
)


def _section_key(user_id: int, section_id: str, country_code: str, prov_str: str) -> str:
    return f"section:{FEED_CACHE_VERSION}:{user_id}:{section_id}:{(country_code or 'ES').upper()}:{prov_str}"


async def _get_cached_section(
    r, user_id: int, section_id: str, country_code: str, prov_str: str
) -> FeedSection | None:
    if not r or SECTION_CACHE_TTLS.get(section_id, DEFAULT_SECTION_TTL) == 0:
        return None
    key = _section_key(user_id, section_id, country_code, prov_str)
    try:
        cached = await r.get(key)
        return FeedSection.model_validate_json(cached) if cached else None
    except Exception:
        return None


_DEFAULT_GET_CACHED_SECTION = _get_cached_section


async def _prefetch_cached_sections(
    r, user_id: int, country_code: str, prov_str: str
) -> dict[str, FeedSection]:
    """Batch-read all cacheable feed sections in a single Redis MGET round-trip."""
    if not r:
        return {}
    cacheable = [sid for sid in DISPLAY_ORDER if SECTION_CACHE_TTLS.get(sid, DEFAULT_SECTION_TTL) > 0]
    keys = [_section_key(user_id, sid, country_code, prov_str) for sid in cacheable]
    try:
        raw_values = await r.mget(keys)
    except Exception:
        return {}
    out: dict[str, FeedSection] = {}
    for sid, raw in zip(cacheable, raw_values):
        if raw:
            try:
                out[sid] = FeedSection.model_validate_json(raw)
            except Exception:
                pass
    return out


async def _cache_section(
    r, user_id: int, section: FeedSection, country_code: str, prov_str: str
) -> None:
    ttl = SECTION_CACHE_TTLS.get(section.id, DEFAULT_SECTION_TTL)
    if not r or ttl == 0:
        return
    key = _section_key(user_id, section.id, country_code, prov_str)
    try:
        await r.setex(key, ttl, section.model_dump_json())
    except Exception:
        pass


async def get_cached_rank(user_id: int, tmdb_id: int) -> Optional[tuple[int, int]]:
    """Rank of `tmdb_id` inside the user's cached `picked_for_you` pool -> (rank, pool)."""
    try:
        r = get_shared_redis()
        pattern = f"section:{FEED_CACHE_VERSION}:{user_id}:picked_for_you:*"
        keys = [
            key
            async for key in r.scan_iter(match=pattern, count=50)
            if "|flt:" not in (key.decode() if isinstance(key, (bytes, bytearray)) else str(key))
        ]
        if not keys:
            return None
        values = await r.mget(keys) if hasattr(r, "mget") else [await r.get(k) for k in keys]
        for cached in values:
            if not cached:
                continue
            try:
                section = FeedSection.model_validate_json(cached)
            except Exception:
                continue
            for idx, item in enumerate(section.items):
                if item.id == tmdb_id:
                    return idx + 1, len(section.items)
        return None
    except Exception:
        return None


async def get_cached_feed_tmdb_ids(user_id: int) -> set:
    """All tmdb_ids currently present in the user's cached feed sections."""
    ids: set = set()
    try:
        r = get_shared_redis()
        pattern = f"section:{FEED_CACHE_VERSION}:{user_id}:*"
        keys = [
            key
            async for key in r.scan_iter(match=pattern, count=50)
            if "|flt:" not in (key.decode() if isinstance(key, (bytes, bytearray)) else str(key))
        ]
        if not keys:
            return ids
        values = await r.mget(keys) if hasattr(r, "mget") else [await r.get(k) for k in keys]
        for cached in values:
            if not cached:
                continue
            try:
                section = FeedSection.model_validate_json(cached)
            except Exception:
                continue
            ids.update(item.id for item in section.items if item.id)
        return ids
    except Exception:
        return ids


async def _provider_allowed_tmdb_ids(provider_ids: List[int], country: str) -> List[int]:
    if not provider_ids:
        return []
    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(Movie.tmdb_id)
                .join(MovieAvailability, Movie.id == MovieAvailability.movie_id)
                .where(
                    MovieAvailability.country_code == (country or "ES").upper(),
                    or_(*[
                        MovieAvailability.providers.contains([{"provider_id": int(p)}])
                        for p in provider_ids
                    ]),
                )
            )
        ).scalars().all()
    return list(rows)


async def _post_filter_sections(sections, filters, provider_filter, country, tmdb, wl_ids=None):
    """Enforce rail constraints on built sections and drop rows below MIN_FILTERED_SECTION_ITEMS."""
    if not filters and not provider_filter and wl_ids is None:
        return sections
    all_tmdb = {it.id for s in sections for it in s.items}
    if not all_tmdb:
        return sections

    f = filters or {}
    ymin, ymax = f.get("year_min"), f.get("year_max")
    maxrt, minvbs = f.get("max_runtime"), f.get("min_vectorbox_score")
    genres = set(f.get("include_genres") or [])
    wanted = set(provider_filter or [])
    grav_min, grav_max = f.get("mood_gravedad_min"), f.get("mood_gravedad_max")
    hum_min, hum_max = f.get("mood_humanidad_min"), f.get("mood_humanidad_max")
    mood_votes, mood_vbs = f.get("mood_min_votes"), f.get("mood_min_vbs")
    mood_votes_max = f.get("mood_max_votes")

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(select(Movie).where(Movie.tmdb_id.in_(all_tmdb)))).scalars().all()
        meta = {m.tmdb_id: m for m in rows}
        prov_of: Dict[int, Set[int]] = {}
        if wanted:
            pmap = await ProviderService(session, tmdb).get_providers_batch([m.id for m in rows], country or "ES")
            prov_of = {m.tmdb_id: {p["provider_id"] for p in pmap.get(m.id, [])} for m in rows}

    def ok(it) -> bool:
        if wl_ids is not None and it.id not in wl_ids:
            return False
        m = meta.get(it.id)
        if m is None:
            return False
        for val, lo, hi in (
            (m.year, ymin, ymax),
            (m.mood_gravedad, grav_min, grav_max),
            (m.mood_humanidad, hum_min, hum_max),
        ):
            if lo is not None and (val is None or val < lo):
                return False
            if hi is not None and (val is None or val > hi):
                return False
        if maxrt and not (m.runtime and 0 < m.runtime <= maxrt):
            return False
        for floor in (minvbs, mood_vbs):
            if floor is not None and (m.vectorbox_score is None or m.vectorbox_score < floor):
                return False
        if genres and not (set(m.genres or []) & genres):
            return False
        if mood_votes is not None and (m.vote_count or 0) < mood_votes:
            return False
        if mood_votes_max is not None and (m.vote_count or 0) >= mood_votes_max:
            return False
        if wanted and not (wanted & prov_of.get(it.id, set())):
            return False
        return True

    out = []
    for s in sections:
        s.items = [it for it in s.items if ok(it)]
        if len(s.items) >= MIN_FILTERED_SECTION_ITEMS:
            out.append(s)
    return out


def _cap_by_contributor(items: list, key: str, max_per: int = 3, total: int = 9) -> list:
    """Trim a person-affinity row so no single director/actor takes more than `max_per` slots."""
    counts: Dict[Optional[str], int] = {}
    trimmed = []
    for item in items:
        person = (item.contributors[0] or {}).get(key) if item.contributors else None
        if counts.get(person, 0) >= max_per:
            continue
        trimmed.append(item)
        counts[person] = counts.get(person, 0) + 1
        if len(trimmed) >= total:
            break
    return trimmed


class FeedService:
    def __init__(self, qdrant: QdrantService = None, embedding_service: EmbeddingService = None):
        self.engine = RecommendationEngine(qdrant=qdrant, embedding_service=embedding_service)

    @safe_execution(fallback_return=FeedSection(id="because_you_watched", title="Recommended for You", items=[]))
    async def get_because_you_watched_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, qdrant: QdrantService,
        seen_ids: Set[int], country: str, provider_service: ProviderService = None,
        background_tasks=None, precomputed_anti_vector=None, filters: Dict = None,
        pool_limit: int = None, include_shorts: bool = False,
    ) -> FeedSection:
        return await self.engine.get_because_you_watched_section(
            user_id, db, tmdb, qdrant, seen_ids, country, provider_service,
            background_tasks=background_tasks, precomputed_anti_vector=precomputed_anti_vector,
            filters=filters, pool_limit=pool_limit, include_shorts=include_shorts,
        )

    @safe_execution(fallback_return=FeedSection(id="niche_picks", title="Niche Picks", items=[]))
    async def get_niche_picks_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, filters: Dict = None,
        include_shorts: bool = False, excluded_movie_ids: Optional[Set[int]] = None,
    ) -> FeedSection:
        return await self.engine.get_niche_picks_section(
            user_id, db, tmdb, seen_ids, country, provider_service,
            filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
        )

    @safe_execution(fallback_return=FeedSection(id="hidden_gems", title="Hidden Gems", items=[]))
    async def get_hidden_gems_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, filters: Dict = None,
        pool_limit: int = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, user_center_vector=None,
    ) -> FeedSection:
        return await self.engine.get_hidden_gems_section(
            user_id, db, tmdb, seen_ids, country, provider_service,
            filters=filters, pool_limit=pool_limit, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids, user_center_vector=user_center_vector,
        )

    @safe_execution(fallback_return=FeedSection(id="available_now", title="Available on Your Services", items=[]))
    async def get_available_now_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, streaming_providers: List[int],
    ) -> FeedSection:
        return await self.engine.get_available_now_section(
            user_id, db, tmdb, seen_ids, country, streaming_providers
        )

    @safe_execution(fallback_return=None)
    async def get_wildcard_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, filters: Dict = None,
        include_shorts: bool = False, excluded_movie_ids: Optional[Set[int]] = None,
        genre_preferences=None,
    ) -> Optional[FeedSection]:
        return await self.engine.get_wildcard_section(
            user_id, db, tmdb, seen_ids, country, provider_service,
            filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids, genre_preferences=genre_preferences,
        )

    @safe_execution(fallback_return=None)
    async def get_random_recommendations_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, filters: Dict = None,
        include_shorts: bool = False, excluded_movie_ids: Optional[Set[int]] = None,
    ) -> Optional[FeedSection]:
        return await self.engine.get_random_recommendations_section(
            user_id, db, tmdb, seen_ids, country, provider_service,
            filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
        )

    async def get_popular_on_letterboxd_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, country: str,
        provider_service: ProviderService = None, include_shorts: bool = False,
        excluded_tmdb_ids: Optional[Set[int]] = None,
    ) -> Optional[FeedSection]:
        return await self.engine.get_popular_on_letterboxd_section(
            user_id, db, tmdb, country, provider_service,
            include_shorts=include_shorts, excluded_tmdb_ids=excluded_tmdb_ids,
        )

    @safe_execution(fallback_return=None)
    async def get_remember_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, qdrant: QdrantService,
        seen_ids: Set[int], country: str, provider_service: ProviderService = None,
        filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, precomputed_anti_vector=None,
        min_vbs: Optional[int] = None,
    ) -> Optional[FeedSection]:
        return await self.engine.get_remember_section(
            user_id, db, tmdb, qdrant, seen_ids, country, provider_service,
            filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
            precomputed_anti_vector=precomputed_anti_vector,
            min_vbs=min_vbs,
        )

    async def get_hybrid_picks_section(
        self, user_id: int, db: AsyncSession, country: str, seen_ids: Set[int],
        provider_service: ProviderService = None, qdrant: QdrantService = None,
        background_tasks=None, redis_client=None, filters: Dict = None,
        pool_limit: int = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, precomputed_anti_vector=None,
        min_vbs: Optional[int] = None,
    ) -> Optional[FeedSection]:
        tmdb = provider_service.tmdb if provider_service else None
        recommender = RecommendationService(db, tmdb=tmdb, qdrant=qdrant, redis_client=redis_client)
        return await recommender.get_hybrid_picks_section(
            user_id, country, seen_ids, provider_service,
            background_tasks=background_tasks, filters=filters,
            pool_limit=pool_limit, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
            precomputed_anti_vector=precomputed_anti_vector,
            min_vbs=min_vbs,
        )

    async def get_main_feed(
        self,
        user_id: int,
        country_code: str,
        streaming_providers: List[int],
        tmdb: TMDBClient,
        qdrant: QdrantService,
        background_tasks=None,
        redis_client=None,
        filters: Optional[Dict] = None,
        provider_filter: Optional[List[int]] = None,
        only_watchlist: bool = False,
        force_refresh: bool = False,
    ) -> FeedResponse:
        """Generate the main feed using parallel per-section tasks and Redis caching."""
        r = redis_client
        if r is None:
            try:
                r = get_shared_redis()
            except Exception as e:
                logger.warning(f"Redis connection failed: {e}")
                r = None

        prov_str = ",".join(map(str, sorted(streaming_providers)))
        is_filtered = bool(filters or provider_filter or only_watchlist)
        if is_filtered:
            sig = hashlib.md5(
                json.dumps(
                    {"f": filters or {}, "p": sorted(provider_filter or []), "w": only_watchlist},
                    sort_keys=True,
                ).encode()
            ).hexdigest()[:10]
            prov_str = f"{prov_str}|flt:{sig}"

        use_mget = (not force_refresh) and (_get_cached_section is _DEFAULT_GET_CACHED_SECTION)
        prefetched = await _prefetch_cached_sections(r, user_id, country_code, prov_str) if use_mget else {}
        missed = {sid for sid in DISPLAY_ORDER if sid not in prefetched}

        ctx = FeedUserContext()
        excluded_movie_ids_fetched = False
        if missed:
            try:
                async with AsyncSessionLocal() as session:
                    ctx.include_shorts = bool(await session.scalar(select(User.include_shorts).where(User.id == user_id)))
                    if get_excluded_tmdb_ids is not _DEFAULT_GET_EXCLUDED_TMDB_IDS:
                        ctx.excluded_tmdb_ids = await get_excluded_tmdb_ids(session, user_id)
                    else:
                        ctx.excluded_movie_ids, ctx.excluded_tmdb_ids = await get_excluded_id_sets(session, user_id)
                        excluded_movie_ids_fetched = True
                    if ({"because_you_watched", "picked_for_you", "auteur", "cult_actor", "remember"} & missed) and hasattr(self.engine, "_get_anti_vector"):
                        ctx.anti_vector = await self.engine._get_anti_vector(user_id, session, qdrant)
                    if {"picked_for_you", "remember"} & missed:
                        user_min_rows = (await session.execute(select(User.min_vbs).where(User.id == user_id))).scalars().all()
                        raw_min = user_min_rows[0] if user_min_rows else None
                        if isinstance(raw_min, int) and not isinstance(raw_min, bool):
                            ctx.min_vbs = max(0, min(85, raw_min))
                        else:
                            loved_vbs = (
                                await session.execute(
                                    select(Movie.vectorbox_score)
                                    .join(UserRating, Movie.id == UserRating.movie_id)
                                    .where(
                                        UserRating.user_id == user_id,
                                        or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)),
                                        Movie.vectorbox_score.is_not(None),
                                    )
                                )
                            ).scalars().all()
                            ctx.min_vbs = compute_adaptive_min_vbs(list(loved_vbs), None)
                    if ({"hidden_gems", "upcoming"} & missed) and hasattr(self.engine, "_user_center_vector") and qdrant is not None:
                        ctx.user_center_vector = await self.engine._user_center_vector(user_id, session)
                    if {"wildcard", "upcoming"} & missed:
                        ctx.genre_preferences = await ClusteringService.get_user_genre_preferences(user_id, session)
            except Exception as e:
                logger.warning(f"Feed pre-fetch failed for user_id={user_id}: {e}")
        include_shorts = ctx.include_shorts
        precomputed_anti_vector = ctx.anti_vector
        watched_tmdb_ids = ctx.excluded_tmdb_ids
        pre_excl_movie_ids = ctx.excluded_movie_ids if excluded_movie_ids_fetched else None

        db_provider_filter = (
            {"provider_ids": provider_filter, "country": country_code} if provider_filter else None
        )
        if only_watchlist:
            db_provider_filter = {**(db_provider_filter or {}), "watchlist_user_id": user_id}
        db_filters = {**(filters or {}), **(db_provider_filter or {})} or None

        conjuntos = []
        wl_ids: Optional[Set[int]] = None
        if missed or is_filtered:
            if provider_filter:
                try:
                    conjuntos.append(set(await _provider_allowed_tmdb_ids(provider_filter, country_code)))
                except Exception as e:
                    logger.warning(f"F8: provider id-set resolve failed ({e}); post-filter only")
            if only_watchlist:
                async with AsyncSessionLocal() as session:
                    wl_ids = set(await get_watchlist_tmdb_ids(session, user_id))
                conjuntos.append(wl_ids)

        search_filters = {"include_tmdb_ids": sorted(set.intersection(*conjuntos))} if conjuntos else None
        mood_at_source = {k: v for k, v in (filters or {}).items() if k.startswith("mood_")}
        if mood_at_source:
            search_filters = {**(search_filters or {}), **mood_at_source}

        deep_pool = 60 if is_filtered else None

        async def _run_section(section_id: str, runner):
            if section_id in prefetched:
                return prefetched[section_id]
            if not force_refresh and not use_mget:
                cached = await _get_cached_section(r, user_id, section_id, country_code, prov_str)
                if cached:
                    return cached
            try:
                async with AsyncSessionLocal() as session:
                    local_provider = ProviderService(session, tmdb)
                    return await runner(session, local_provider)
            except Exception as e:
                logger.error(f"Feed Task Failed [{section_id}]: {e}")
                return None

        servicios = provider_filter or streaming_providers
        leaving_filters = {**(db_filters or {}), "provider_ids": servicios, "country": country_code} if servicios else None

        section_runners = {
            "popular_letterboxd": lambda s, p: self.get_popular_on_letterboxd_section(
                user_id, s, tmdb, country_code, p,
                include_shorts=include_shorts, excluded_tmdb_ids=watched_tmdb_ids,
            ),
            "picked_for_you": lambda s, p: self.get_hybrid_picks_section(
                user_id, s, country_code, watched_tmdb_ids.copy(), p,
                qdrant=qdrant, background_tasks=background_tasks, redis_client=r,
                filters=search_filters, pool_limit=deep_pool, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, precomputed_anti_vector=precomputed_anti_vector,
                min_vbs=ctx.min_vbs,
            ),
            "because_you_watched": lambda s, p: self.get_because_you_watched_section(
                user_id, s, tmdb, qdrant, watched_tmdb_ids.copy(), country_code, p,
                background_tasks=background_tasks, precomputed_anti_vector=precomputed_anti_vector,
                filters=search_filters, pool_limit=deep_pool, include_shorts=include_shorts,
            ),
            "leaving_soon": (
                (lambda s, p: self.engine.get_leaving_soon_section(
                    s, tmdb, watched_tmdb_ids.copy(), country_code, p,
                    filters=leaving_filters, include_shorts=include_shorts,
                ))
                if leaving_filters
                else (lambda s, p: asyncio.sleep(0, result=None))
            ),
            "hidden_gems": lambda s, p: self.get_hidden_gems_section(
                user_id, s, tmdb, watched_tmdb_ids.copy(), country_code, p,
                filters=search_filters, pool_limit=deep_pool, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, user_center_vector=ctx.user_center_vector,
            ),
            "niche_picks": lambda s, p: self.get_niche_picks_section(
                user_id, s, tmdb, watched_tmdb_ids.copy(), country_code, p,
                filters=db_provider_filter, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids,
            ),
            "upcoming": lambda s, p: self.engine.get_upcoming_section(
                user_id, s, tmdb, watched_tmdb_ids.copy(), country_code, p,
                user_center_vector=ctx.user_center_vector, genre_preferences=ctx.genre_preferences,
            ),
            "auteur": lambda s, p: RecommendationService(s, tmdb=tmdb, qdrant=qdrant, redis_client=r).get_auteur_section(
                user_id, country_code, watched_tmdb_ids.copy(), provider_service=p,
                filters=db_filters, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, precomputed_anti_vector=precomputed_anti_vector,
            ),
            "cult_actor": lambda s, p: RecommendationService(s, tmdb=tmdb, qdrant=qdrant, redis_client=r).get_cult_actor_section(
                user_id, country_code, watched_tmdb_ids.copy(), provider_service=p,
                filters=db_filters, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, precomputed_anti_vector=precomputed_anti_vector,
            ),
            "remember": lambda s, p: self.get_remember_section(
                user_id, s, tmdb, qdrant, watched_tmdb_ids.copy(), country_code, p,
                filters=search_filters, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, precomputed_anti_vector=precomputed_anti_vector,
                min_vbs=ctx.min_vbs,
            ),
            "wildcard": lambda s, p: self.get_wildcard_section(
                user_id, s, tmdb, watched_tmdb_ids.copy(), country_code, p,
                filters=db_provider_filter, include_shorts=include_shorts,
                excluded_movie_ids=pre_excl_movie_ids, genre_preferences=ctx.genre_preferences,
            ),
            "available_now": (
                (lambda s, p: self.get_available_now_section(
                    user_id, s, tmdb, watched_tmdb_ids.copy(), country_code, servicios
                ))
                if servicios
                else (lambda s, p: asyncio.sleep(0, result=None))
            ),
        }

        ordered_results = list(
            await asyncio.gather(*[_run_section(sid, section_runners[sid]) for sid in DISPLAY_ORDER])
        )

        if is_filtered:
            ordered_results = await _post_filter_sections(
                [s for s in ordered_results if s], filters, provider_filter, country_code, tmdb, wl_ids
            )

        by_id = {s.id: s for s in ordered_results if s and s.items}
        seen_ids: Set[int] = set()
        deduped_by_id: dict[str, FeedSection] = {}
        person_keys = {"auteur": "director", "cult_actor": "actor"}

        for sid in DEDUP_ORDER:
            section = by_id.get(sid)
            if not section or not section.items:
                continue
            unique_items = [item for item in section.items if not (item.id in seen_ids or seen_ids.add(item.id))]
            if unique_items and sid in person_keys:
                unique_items = _cap_by_contributor(unique_items, person_keys[sid])
            cap = FILTERED_ROW_CAPS.get(sid) if is_filtered else None
            if cap:
                unique_items = unique_items[:cap]
            keep = len(unique_items) >= MIN_FILTERED_SECTION_ITEMS if is_filtered else bool(unique_items)
            if keep:
                deduped_by_id[sid] = section.model_copy(update={"items": unique_items})

        final_sections = [deduped_by_id[sid] for sid in DISPLAY_ORDER if sid in deduped_by_id]

        if r and len(final_sections) >= 3:
            to_cache = [sid for sid in deduped_by_id if sid not in prefetched]
            if to_cache and hasattr(r, "pipeline"):
                try:
                    pipe = r.pipeline(transaction=False)
                    for sid in to_cache:
                        ttl = SECTION_CACHE_TTLS.get(sid, DEFAULT_SECTION_TTL)
                        if ttl != 0:
                            pipe.setex(
                                _section_key(user_id, sid, country_code, prov_str),
                                ttl,
                                by_id[sid].model_dump_json(),
                            )
                    await pipe.execute()
                except Exception:
                    for sid in to_cache:
                        await _cache_section(r, user_id, by_id[sid], country_code, prov_str)
            else:
                for sid in to_cache:
                    await _cache_section(r, user_id, by_id[sid], country_code, prov_str)

        return FeedResponse(feed=final_sections, status="ok")
