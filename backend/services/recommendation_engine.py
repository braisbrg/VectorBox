import asyncio
import functools
import hashlib
import json
import logging
import random
from collections import Counter
from datetime import datetime, timezone, date, timedelta
from typing import List, Dict, Set, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, func, or_, and_
import numpy as np

from utils.anti_vector import UNSET, most_anti_similar
from utils.genre_utils import GENERIC_GENRES
from utils.scoring import batch_cosine_similarities, normalize_film_similarity_score

from models.database import UserRating, Movie, UserCluster, MovieAvailability
from models.schemas import FeedSection, FeedItem
from services.tmdb_client import TMDBClient
from services.qdrant_service import QdrantService
from services.clustering_service import ClusteringService, guarded_rewatch_bonus
from services.provider_service import ProviderService, provider_names
from services.embedding_service import EmbeddingService
from services.mood_axes import COMFORTING_MIN_HUMANIDAD, HI, LO, unit
from services.movie_factory import upcoming_release
from services.movie_service import MovieService
from services.trending_service import TrendingService
from services.cache_service import get_shared_redis
from services.user_library import (
    get_excluded_movie_ids, get_excluded_tmdb_ids, get_watchlist_tmdb_ids, hydrate_feed_items, id_not_in, library_rows,
)
from config import FEED_CACHE_VERSION

from telemetry import get_tracer

logger = logging.getLogger(__name__)
_tracer = get_tracer("recommendation_engine")


async def _ingest_movie_background(tmdb_id: int) -> None:
    """Background-safe movie ingestion: owns its own session, never re-raises.

    Reuses the TMDB singleton (a bare MovieService(session) builds its own
    TMDBClient) and closes the service so the lazily-created OMDb/Qdrant
    clients don't leak one connection pool per ingested movie.
    """
    from config import AsyncSessionLocal
    from dependencies import get_tmdb_client
    tmdb = await get_tmdb_client()
    async with AsyncSessionLocal() as session:
        movie_service = MovieService(session, tmdb=tmdb)
        try:
            await movie_service.get_or_create_movie(tmdb_id)
            await session.commit()
        except Exception as e:
            logger.error(f"Background auto-ingest failed for tmdb_id={tmdb_id}: {e}")
        finally:
            await movie_service.close()

def available_on(provider_ids, country: str):
    """EXISTS: the film is on a subscription in `country` on any of `provider_ids` (no staleness TTL)."""
    return (
        select(1)
        .where(MovieAvailability.movie_id == Movie.id)
        .where(MovieAvailability.country_code == country)
        .where(or_(*[MovieAvailability.providers.contains([{"provider_id": int(p)}]) for p in provider_ids]))
        .exists()
    )


def in_watchlist(user_id: int):
    """EXISTS: the film is unwatched on `user_id`'s watchlist."""
    return (
        select(1)
        .where(UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id)
        .where(UserRating.is_watchlist.is_(True))
        .where(UserRating.is_watched.is_(False))
        .exists()
    )


def _common_movie_clauses(filters: Dict) -> list:
    clauses = []
    if filters.get("year_min"):
        clauses.append(Movie.year >= filters["year_min"])
    if filters.get("year_max"):
        clauses.append(Movie.year <= filters["year_max"])
    if filters.get("max_runtime"):
        clauses.append(runtime_at_most(filters["max_runtime"]))
    if filters.get("min_vectorbox_score"):
        clauses.append(Movie.vectorbox_score >= filters["min_vectorbox_score"])
    if filters.get("include_genres"):
        clauses.append(Movie.genres.overlap(filters["include_genres"]))
    return clauses


def apply_rail_filters(q, filters: Optional[Dict]):
    """Push the rail's constraints into a row's own query."""
    if not filters:
        return q
    clauses = _common_movie_clauses(filters)
    if filters.get("provider_ids"):
        clauses.insert(0, available_on(filters["provider_ids"], filters.get("country") or "ES"))
    if filters.get("watchlist_user_id"):
        clauses.append(in_watchlist(filters["watchlist_user_id"]))
    return q.where(*clauses) if clauses else q


FILTERED_PERSON_FALLBACK_DEPTH = 15
PERSON_FALLBACK_DEPTH = 7

# Discovery quality gate (TV Movie deliberately NOT excluded; valid cinema exists there).
_MOVIE_QUALITY_GATE = [
    Movie.vote_count >= 10,
    Movie.year.isnot(None),
    Movie.vectorbox_score.isnot(None),
    Movie.is_excluded.is_(False),
    Movie.is_adult.is_(False),
    Movie.is_upcoming.is_(False),
]
SHORT_FILM_MAX_RUNTIME = 40


def runtime_at_most(minutes: int):
    """Strict runtime cap excluding unknown durations (runtime=0 means unknown)."""
    return and_(Movie.runtime > 0, Movie.runtime <= minutes)


def movie_quality_gate(include_shorts: bool = False) -> list:
    """Quality gate clauses; unknown runtime (NULL or <=0) is never treated as a short."""
    if include_shorts:
        return list(_MOVIE_QUALITY_GATE)
    return _MOVIE_QUALITY_GATE + [
        or_(Movie.runtime.is_(None), Movie.runtime <= 0, Movie.runtime > SHORT_FILM_MAX_RUNTIME)
    ]

# BYW quality floor (VBS >= 60 trims weak tail without cutting obscure arthouse) and anti-vector penalty.
BYW_MIN_VBS = 60
BYW_ANTI_VECTOR_DEMOTE_FACTOR = 0.6

# Vault ("remember") section: historical favorites older than 365 days, zero recency decay.
REMEMBER_MIN_AGE_DAYS = 365
REMEMBER_MIN_ANCHORS = 3
REMEMBER_ANCHOR_SLOTS = 3
REMEMBER_LIMIT = 10

# Global evocative themes rotating independently of user clusters. Genres alone do not say what a name promises:
# mood percentiles (services/mood_axes.py) and TMDB keywords do. Pace has no data behind it, so Slow Burn stays an approximation.
GLOBAL_THEMES = [
    {"id": "sleep_optional", "title": "Sleep Optional", "include_genres": ["Horror"], "exclude_genres": ["Family", "Animation", "Comedy"], "min_score": 65, "min_votes": 50, "gravedad_min": HI, "humanidad_max": LO},
    {"id": "comfort_watch", "title": "Comfort Watch", "include_genres": ["Comedy", "Romance", "Animation", "Family"], "exclude_genres": ["Horror", "War", "Crime", "Thriller"], "min_score": 65, "min_votes": 50, "gravedad_max": LO, "humanidad_min": COMFORTING_MIN_HUMANIDAD},
    {"id": "your_brain_called", "title": "Your Brain Called", "include_genres": ["Science Fiction", "Mystery", "Thriller"], "exclude_genres": ["Family", "Animation", "Action"], "min_score": 65, "min_votes": 50, "keywords": [
        "philosophical", "philosophy", "existentialism", "metaphysics", "time loop", "time travel", "nonlinear timeline", "parallel universe",
        "alternate reality", "simulated reality", "artificial intelligence (a.i.)", "surrealism", "subconsciousness", "identity crisis",
        "unreliable narrator", "plot twist", "mindfuck"]},
    {"id": "parents_havent_seen", "title": "Your Parents Haven't Seen Either", "include_genres": ["Drama", "Crime", "Western"], "exclude_genres": [], "min_score": 68, "min_votes": 50, "max_year": 1990, "max_letterboxd_votes": 20_000},
    {"id": "slow_burn", "title": "Slow Burn", "include_genres": ["Drama", "Mystery", "Thriller"], "exclude_genres": ["Family", "Animation", "Comedy", "Action", "Adventure", "Crime", "War", "Music"], "min_score": 65, "min_votes": 50, "min_runtime": 130, "gravedad_min": HI},
    {"id": "beautiful_chaos", "title": "Beautiful Chaos", "include_genres": ["Action"], "exclude_genres": ["Family", "Animation", "Romance"], "min_score": 65, "min_votes": 50, "gravedad_max": LO, "humanidad_max": LO},
    {"id": "bring_tissues", "title": "Bring Tissues", "include_genres": ["Drama", "War", "Romance"], "exclude_genres": ["Comedy"], "min_score": 65, "min_votes": 50, "gravedad_min": HI, "humanidad_min": 80},
    {"id": "subtitles_required", "title": "Subtitles Required", "include_genres": ["Drama", "Romance", "Crime"], "exclude_genres": [], "min_score": 65, "min_votes": 50, "foreign": True},
    {"id": "based_on_true_crime", "title": "Based on True Crime", "include_genres": ["Crime"], "exclude_genres": [], "min_score": 65, "min_votes": 50, "keywords": ["true crime", "based on true story", "based on real person"]},
]
# What the readers of each offered country speak: "Subtitles Required" is not for films in their own language.
LOCAL_LANGUAGE = {"ES": "es", "MX": "es", "AR": "es", "FR": "fr", "DE": "de", "IT": "it", "BR": "pt"}

# Generic genres deduplicated via utils.genre_utils.GENERIC_GENRES.


def _movie_filter_clauses(filters: Dict = None) -> list:
    """Translate the rail filter dict into SQLAlchemy WHERE clauses for DB-driven sections."""
    if not filters:
        return []
    clauses = _common_movie_clauses(filters)
    if "include_tmdb_ids" in filters:
        if not filters["include_tmdb_ids"]:
            clauses.append(Movie.id == -1)
        else:
            clauses.append(Movie.tmdb_id.in_(filters["include_tmdb_ids"]))
    return clauses


_SIGNAL_C_TIERS = (
    (30, {"min_score": 60, "min_votes": 200}),
    (100, {"min_score": 65, "min_votes": 300}),
)
_SIGNAL_C_RICH = {"min_score": 70, "min_votes": 300}


def _get_signal_c_thresholds(user_movie_count: int) -> dict:
    """Return dynamic thresholds for Signal C based on user's rated/liked movie count."""
    return next((cfg for ceil, cfg in _SIGNAL_C_TIERS if user_movie_count < ceil), _SIGNAL_C_RICH)

def _score_anchor_candidate(rating, watched_date, now, watch_count: int = 1,
                            neutral_decay: float = 0.5, *, is_liked: bool = False) -> float:
    """Combine rating quality, 730d recency decay (neutral_decay when undated), and rewatch boost."""
    from datetime import timezone
    effective_rating = rating if rating is not None else (4.5 if is_liked else 3.5)

    if watched_date and watched_date.tzinfo is None:
        watched_date = watched_date.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    decay = 0.5 ** (max(0, (now - watched_date).days) / 730) if watched_date else neutral_decay
    rewatch_boost = 1.0 + guarded_rewatch_bonus(rating, is_liked, watch_count, step=0.05, cap=0.10)
    return (effective_rating / 5.0) * decay * rewatch_boost


BYW_TURNS = 5


def anchors_of_the_day(scored: list, day: int) -> list:
    """Ten anchors, one per saga, the first five taking turns by day: the top one alone kept the row on the same film for weeks."""
    sagas, distinct = set(), []
    for entry in scored:
        saga = entry[2].collection_id
        if saga is None or saga not in sagas:
            sagas.add(saga)
            distinct.append(entry)
    top = distinct[:BYW_TURNS]
    turn = day % len(top) if top else 0
    return top[turn:] + top[:turn] + distinct[BYW_TURNS:10]


SIGNAL_C_MAX_VOTES = 100_000
SIGNAL_C_POOL = 600
RADAR_DAYS, RADAR_SIZE = 180, 15
NICHE_ERA_ALPHA = 4.0


def hidden_gem_clauses(thresholds: dict) -> list:
    """Acclaimed and little seen. The ceiling binds on both sites: their audiences differ (Wings of Desire: 85k IMDb, 211k Letterboxd)."""
    return [
        Movie.has_enriched_embedding.is_(True),
        Movie.vectorbox_score >= thresholds["min_score"],
        Movie.vote_count >= thresholds["min_votes"],
        Movie.imdb_vote_count <= SIGNAL_C_MAX_VOTES,
        func.coalesce(Movie.letterboxd_vote_count, 0) <= SIGNAL_C_MAX_VOTES,
    ]



async def _sample_cached_movie_ids(
    db: AsyncSession,
    base_id_query,
    cache_tag: str,
    sample_size: int,
    *,
    excluded_internal_ids: Set[int] = frozenset(),
    pool_size: int = 400,
    ttl: int = 1800,
) -> List[int]:
    """Sample candidate Movie.id values from a Redis-cached ranked pool instead of ORDER BY random()."""
    pool_ids: Optional[List[int]] = None
    cache_key = f"sample_pool:{FEED_CACHE_VERSION}:{cache_tag}"
    r = None
    try:
        r = get_shared_redis()
        raw = await r.get(cache_key)
        if raw:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                pool_ids = loaded
    except Exception:
        r = None

    if pool_ids is None:
        pool_ids = list(
            (await db.execute(base_id_query.order_by(Movie.vectorbox_score.desc().nullslast()).limit(pool_size)))
            .scalars()
            .all()
        )
        if r is not None and pool_ids:
            try:
                await r.setex(cache_key, ttl, json.dumps(pool_ids))
            except Exception:
                pass

    eligible = [mid for mid in pool_ids if mid not in excluded_internal_ids]
    if not eligible:
        return []
    return random.sample(eligible, min(sample_size, len(eligible)))


_DIRECTOR_WEIGHTS = ((5.0, 2.5), (4.5, 2.0), (4.0, 1.5), (3.5, 1.0), (3.0, 0.5), (2.5, 0.2))


def _director_weight(rating: float) -> float:
    """Weighted point system for director/actor auteur activation."""
    return next((w for thresh, w in _DIRECTOR_WEIGHTS if rating >= thresh), 0.0)


class RecommendationEngine:
    """
    Core engine for generating recommendation strategies.
    Decoupled from the FeedService orchestration layer.
    """

    def __init__(self, qdrant: QdrantService = None, embedding_service: EmbeddingService = None):
        self.qdrant = qdrant
        self.clustering = ClusteringService(qdrant=qdrant)
        self.embedding_service = embedding_service
        if self.embedding_service is None:
            logger.warning("EmbeddingService not injected into RecommendationEngine.")

    async def _get_anti_vector(self, user_id: int, db: AsyncSession, qdrant: QdrantService) -> Optional[list]:
        from utils.anti_vector import compute_anti_vector
        return await compute_anti_vector(user_id, db, qdrant)

    async def _get_genre_fallback_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, include_shorts: bool = False,
    ) -> FeedSection:
        """Cold-start fallback: high-scoring unseen films from rating-weighted dominant genres."""
        prefs = await ClusteringService.get_user_genre_preferences(user_id, db)
        fallback_genres = [g for g, _ in prefs[:3]] or ["Drama", "Thriller"]
        excluded_ids = await get_excluded_movie_ids(db, user_id)
        candidates = (
            await db.execute(
                select(Movie)
                .where(*movie_quality_gate(include_shorts), Movie.vectorbox_score > 70, Movie.genres.overlap(fallback_genres))
                .order_by(desc(Movie.vectorbox_score))
                .limit(200)
            )
        ).scalars().all()
        filtered = [m for m in candidates if m.tmdb_id not in seen_ids and m.id not in excluded_ids][:10]
        if not filtered:
            return FeedSection(id="genre_fallback", title="Recommended for You", items=[])
        items = await hydrate_feed_items(
            self, filtered, country, tmdb, provider_service=provider_service, seen_ids=seen_ids,
            contributors_fn=lambda m: [{"type": "genre"}] if prefs else None,
        )
        return FeedSection(id="genre_fallback", title="Recommended for You", items=items)

    async def create_feed_item(
        self, movie: Movie, score: Optional[float], country: str, tmdb: TMDBClient,
        contributors: List[dict] = None, provider_service: ProviderService = None,
        streaming_providers: List[str] = None,
    ) -> FeedItem:
        """Build a FeedItem; `score` must be an unaltered film-to-film cosine or None."""
        if streaming_providers is None:
            streaming_providers = []
            if provider_service:
                streaming_providers = provider_names(await provider_service.get_providers(movie.id, country))
            elif providers_data := await tmdb.get_watch_providers(movie.tmdb_id, country):
                streaming_providers = provider_names([p for k in ("flatrate", "free") for p in providers_data.get(k) or ()])

        final_score = None if score is None else normalize_film_similarity_score(score)
        contributors = list(contributors) if contributors else []
        if not any(c.get("type") == "upcoming" for c in contributors) and (release := upcoming_release(movie, country)):
            contributors.append(release)

        return FeedItem(
            id=movie.tmdb_id, title=movie.title, poster_url=movie.poster_path,
            match_score=None if final_score is None else round(final_score, 0),
            streaming_providers=streaming_providers,
            year=movie.year, runtime=movie.runtime, letterboxd_uri=movie.letterboxd_uri,
            rating=movie.vote_average, overview=movie.overview, contributors=contributors,
            vectorbox_score=movie.vectorbox_score, imdb_rating=movie.imdb_rating,
            metacritic_rating=movie.metacritic_rating, title_es=movie.title_es,
            overview_es=movie.overview_es, release_dates=movie.release_dates,
            backdrop_url=movie.backdrop_path, letterboxd_rating=movie.letterboxd_rating,
            genres=movie.genres or [], directors=movie.directors or [],
        )

    async def _rerank_with_mmr(
        self,
        mmr_candidates: list[dict],
        limit: int,
        lambda_param: float,
        *,
        vectors_by_tmdb: Optional[Dict[int, list]] = None,
        pool_limit: Optional[int] = None,
    ) -> list[dict]:
        """Run CPU-bound MMR reranking in executor and optionally append deep-pool tail."""
        if not mmr_candidates:
            return []
        try:
            if vectors_by_tmdb is None:
                vectors_by_tmdb = await self.qdrant.get_vectors_batch([c["tmdb_id"] for c in mmr_candidates])
            vectors_map = {
                c["movie_id"]: np.array(vectors_by_tmdb[c["tmdb_id"]])
                for c in mmr_candidates
                if c["tmdb_id"] in vectors_by_tmdb
            }
            mmr_func = functools.partial(self.clustering.mmr_rerank, mmr_candidates, vectors_map, limit, lambda_param=lambda_param)
            results = await asyncio.get_running_loop().run_in_executor(None, mmr_func)
        except Exception as e:
            logger.error(f"MMR failed, falling back to top-{limit}: {e}")
            results = mmr_candidates[:limit]

        if pool_limit and len(results) < pool_limit:
            picked_ids = {c["movie_id"] for c in results}
            tail = sorted(
                (c for c in mmr_candidates if c["movie_id"] not in picked_ids),
                key=lambda c: c["score"],
                reverse=True,
            )
            results = list(results) + tail[: pool_limit - len(results)]
        return results

    async def _select_byw_anchors(self, user_id: int, db: AsyncSession) -> list[tuple[float, UserRating, Movie]]:
        """Score and rank rated/liked anchor candidates using median neutral recency decay."""
        rows = (
            await db.execute(
                library_rows(
                    Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.genres,
                    Movie.overview, Movie.keywords, Movie.cinematic_description, Movie.collection_id,
                )
                .where(
                    UserRating.user_id == user_id,
                    or_(UserRating.rating >= 3.5, UserRating.is_liked.is_(True)),
                    or_(Movie.embedding_quality_score >= 0.25, Movie.embedding_quality_score.is_(None)),
                )
                .order_by(UserRating.rating.desc().nullslast(), UserRating.watched_date.desc().nullslast(), UserRating.movie_id)
                .limit(500)
            )
        ).all()
        if not rows:
            return []

        now = datetime.now(timezone.utc)
        decays = [
            0.5 ** (max(0, (now - (ur.watched_date.replace(tzinfo=timezone.utc) if ur.watched_date.tzinfo is None else ur.watched_date)).days) / 730)
            for ur, _ in rows
            if ur.watched_date is not None
        ]
        neutral_decay = float(np.median(decays)) if decays else 0.5
        scored = [
            (
                _score_anchor_candidate(
                    neutral_decay=neutral_decay,
                    rating=ur.rating,
                    watched_date=ur.watched_date,
                    now=now,
                    watch_count=getattr(ur, "watch_count", 1) or 1,
                    is_liked=bool(getattr(ur, "is_liked", False)),
                ),
                ur,
                movie,
            )
            for ur, movie in rows
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored

    async def _get_anchor_vector(self, anchor_movie: Movie, anchor_vectors_map: dict, qdrant: QdrantService, tmdb: TMDBClient):
        vec = anchor_vectors_map.get(anchor_movie.tmdb_id) or await qdrant.get_vector(anchor_movie.tmdb_id)
        if vec or not self.embedding_service:
            return vec
        keywords = (await tmdb.get_movie_keywords(anchor_movie.tmdb_id) or []) if anchor_movie.keywords is None else anchor_movie.keywords
        return await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: self.embedding_service.generate_embedding(
                {
                    "title": anchor_movie.title,
                    "overview": anchor_movie.overview or "",
                    "genres": anchor_movie.genres or [],
                    "keywords": keywords,
                },
                text_override=anchor_movie.cinematic_description or None,
            ).tolist(),
        )

    async def get_because_you_watched_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, qdrant: QdrantService,
        seen_ids: Set[int], country: str, provider_service: ProviderService = None,
        background_tasks=None, precomputed_anti_vector=UNSET, filters: Dict = None,
        pool_limit: int = None, include_shorts: bool = False,
    ) -> FeedSection:
        """Signal A: Because you watched [Movie X] — Item-Item Collaborative Filtering."""
        from utils.genre_utils import get_distinctive_user_genres
        with _tracer.start_as_current_span("trident.signal_a.because_you_watched") as span:
            span.set_attribute("user_id", user_id)
            span.set_attribute("country", country)
            scored_candidates = anchors_of_the_day(await self._select_byw_anchors(user_id, db), datetime.now(timezone.utc).toordinal())
            if not scored_candidates:
                span.set_attribute("result_count", 0)
                return await self._get_genre_fallback_section(user_id, db, tmdb, seen_ids, country, provider_service, include_shorts=include_shorts)

            anti_vector = precomputed_anti_vector if precomputed_anti_vector is not UNSET else await self._get_anti_vector(user_id, db, qdrant)
            anti_vector_np = np.array(anti_vector) if (anti_vector is not None and len(anti_vector) > 0) else None
            anchor_vectors_map = await qdrant.get_vectors_batch([m.tmdb_id for _, _, m in scored_candidates])
            distinctive_genres = await get_distinctive_user_genres(user_id, db)

            for _, user_rating, anchor_movie in scored_candidates:
                anchor_vector = await self._get_anchor_vector(anchor_movie, anchor_vectors_map, qdrant, tmdb)
                if not anchor_vector:
                    continue

                similar_results = await qdrant.search_similar(query_vector=anchor_vector, limit=500, filters=filters, with_payload=False)
                found_tmdb_ids = [res["movie_id"] for res in similar_results]
                existing_tmdb_ids = set((await db.execute(select(Movie.tmdb_id).where(Movie.tmdb_id.in_(found_tmdb_ids)))).scalars().all())

                for mid in [m for m in found_tmdb_ids if m not in existing_tmdb_ids][:5]:
                    if background_tasks:
                        background_tasks.add_task(_ingest_movie_background, mid)
                    else:
                        try:
                            await _ingest_movie_background(mid)
                        except Exception as e:
                            logger.error(f"Failed to auto-ingest movie {mid}: {e}")

                target_ids = [r["movie_id"] for r in similar_results if r["movie_id"] not in seen_ids and r["movie_id"] != anchor_movie.tmdb_id][:100]
                if not target_ids:
                    continue

                fetched_movies = (
                    await db.execute(
                        select(Movie)
                        .where(Movie.tmdb_id.in_(target_ids), *movie_quality_gate(include_shorts), Movie.vectorbox_score >= BYW_MIN_VBS)
                    )
                ).scalars().all()
                movie_map = {m.tmdb_id: m for m in fetched_movies}

                scores_map = {res["movie_id"]: res["score"] for res in similar_results}
                anti_vec_map = await self._demote_by_anti_vector(
                    user_id, db, qdrant, [tid for tid in target_ids if tid in movie_map], anti_vector=anti_vector_np
                )
                cand_vecs, demoted_tids = anti_vec_map
                for tid in demoted_tids:
                    scores_map[tid] = scores_map.get(tid, 0) * BYW_ANTI_VECTOR_DEMOTE_FACTOR

                mmr_candidates = []
                for res in similar_results:
                    mid = res["movie_id"]
                    if mid in seen_ids or mid == anchor_movie.tmdb_id or mid not in movie_map:
                        continue
                    movie = movie_map[mid]
                    mmr_candidates.append({"movie_id": movie.id, "tmdb_id": movie.tmdb_id, "score": scores_map.get(mid, res["score"]), "movie": movie})
                    if len(mmr_candidates) >= 50:
                        break
                if not mmr_candidates:
                    continue
                if distinctive_genres and len(mmr_candidates) >= 5:
                    coherent = [
                        c for c in mmr_candidates
                        if not (mg := set(c["movie"].genres or [])) or not (mg - GENERIC_GENRES) or (mg & distinctive_genres)
                    ]
                    if len(coherent) >= 5:
                        mmr_candidates = coherent
                mmr_vecs = cand_vecs if cand_vecs is not None and all(c["tmdb_id"] in cand_vecs for c in mmr_candidates) else None
                mmr_results = await self._rerank_with_mmr(mmr_candidates, 15, 0.8, vectors_by_tmdb=mmr_vecs, pool_limit=pool_limit)
                score_by_id = {c["movie_id"]: c["score"] for c in mmr_results}
                items = await hydrate_feed_items(
                    self, [c["movie"] for c in mmr_results], country, tmdb, provider_service=provider_service,
                    contributors_fn=lambda m: [{"type": "anchor", "seed_title": anchor_movie.title, "seed_title_es": anchor_movie.title_es, "seed_year": anchor_movie.year, "seed_rating": float(user_rating.rating or 0), "similarity": round(score_by_id[m.id], 3)}],
                    seen_ids=seen_ids,
                )
                if items:
                    span.set_attribute("result_count", len(items))
                    span.set_attribute("anchor_movie", anchor_movie.title)
                    return FeedSection(id="because_you_watched", title=f"Because you watched {anchor_movie.title}", items=items)

            span.set_attribute("result_count", 0)
            return await self._get_genre_fallback_section(user_id, db, tmdb, seen_ids, country, provider_service, include_shorts=include_shorts)

    async def _demote_by_anti_vector(
        self, user_id: int, db: AsyncSession, qdrant: QdrantService, tmdb_ids: List[int], *, anti_vector=UNSET
    ) -> tuple[Optional[Dict[int, list]], Set[int]]:
        """Fetch candidate vectors and return (vectors_map_or_None, demoted_tmdb_ids) against anti-vector."""
        av = anti_vector if anti_vector is not UNSET else await self._get_anti_vector(user_id, db, qdrant)
        if av is None or not tmdb_ids:
            return None, set()
        anti_np = np.asarray(av)
        if float(np.linalg.norm(anti_np)) <= 0:
            return None, set()
        cand_vecs = await qdrant.get_vectors_batch(tmdb_ids)
        return cand_vecs, set(most_anti_similar(batch_cosine_similarities(cand_vecs, anti_np)))

    async def get_remember_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, qdrant: QdrantService,
        seen_ids: Set[int], country: str, provider_service: ProviderService = None,
        filters: Dict = None, include_shorts: bool = False, excluded_movie_ids: Optional[Set[int]] = None,
        precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None,
    ) -> Optional[FeedSection]:
        """Unseen films like the favorites watched >365d ago, without recency decay."""
        if qdrant is None:
            return None
        now_utc = datetime.now(timezone.utc)
        # UserRating.watched_date is TIMESTAMP WITHOUT TIME ZONE -> asyncpg requires naive UTC.
        cutoff = (now_utc - timedelta(days=REMEMBER_MIN_AGE_DAYS)).replace(tzinfo=None)
        rows = (await db.execute(
            library_rows(Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.collection_id).where(
                UserRating.user_id == user_id, UserRating.watched_date.is_not(None), UserRating.watched_date < cutoff,
                or_(UserRating.rating >= 4.5, UserRating.is_liked.is_(True)),
                or_(Movie.embedding_quality_score >= 0.25, Movie.embedding_quality_score.is_(None)),
            )
        )).all()
        if not rows:
            return None

        def _priority(pair: tuple[UserRating, Movie]) -> tuple[float, float]:
            ur, _ = pair
            score = float(ur.rating if ur.rating is not None else 4.5) + (0.25 if ur.is_liked else 0.0)
            return (score, -ur.watched_date.timestamp())

        ordered_rows = sorted(rows, key=_priority, reverse=True)
        deduped: list[tuple[UserRating, Movie]] = []
        seen_cols: Set[int] = set()
        for ur, movie in ordered_rows:
            cid = getattr(movie, "collection_id", None)
            if cid is not None and cid in seen_cols:
                continue
            if cid is not None:
                seen_cols.add(cid)
            deduped.append((ur, movie))

        if len(deduped) < REMEMBER_MIN_ANCHORS:
            return None

        iso_year, iso_week, _ = now_utc.isocalendar()
        week_seed = int(hashlib.sha256(f"{user_id}:{iso_year}-W{iso_week:02d}".encode()).hexdigest()[:8], 16)
        pool = deduped[: min(len(deduped), 30)]
        chosen_anchors = random.Random(week_seed).sample(pool, min(REMEMBER_ANCHOR_SLOTS, len(pool)))

        anchor_vecs = await qdrant.get_vectors_batch([m.tmdb_id for _, m in chosen_anchors])
        valid_anchors = [(ur, m, anchor_vecs[m.tmdb_id]) for ur, m in chosen_anchors if anchor_vecs.get(m.tmdb_id)]
        if not valid_anchors:
            return None

        from services.recommendation_service import SIGNAL_A_AUDIENCE_GATE
        eff_min_vbs = min_vbs if min_vbs is not None else 62
        # Without an audience floor the nearest neighbours were films with a dozen votes, whose score means nothing.
        qdrant_filters = {"min_audience_gate": SIGNAL_A_AUDIENCE_GATE, **(filters or {}), "exclude_adult": True}
        qdrant_filters.setdefault("min_vectorbox_score", float(eff_min_vbs))

        anchor_tmdb_ids = {m.tmdb_id for _, m, _ in valid_anchors}
        best_by_tmdb: Dict[int, tuple[float, Movie, UserRating]] = {}
        search_batches = await asyncio.gather(
            *[qdrant.search_similar(query_vector=list(vec), limit=40, filters=qdrant_filters, with_payload=False) for _, _, vec in valid_anchors]
        )
        for (anchor_ur, anchor_m, _), hits in zip(valid_anchors, search_batches):
            for hit in hits:
                tid = int(hit["movie_id"])
                if tid in seen_ids or tid in anchor_tmdb_ids:
                    continue
                sim = float(hit.get("score", 0.0))
                prev = best_by_tmdb.get(tid)
                if prev is None or sim > prev[0]:
                    best_by_tmdb[tid] = (sim, anchor_m, anchor_ur)

        if not best_by_tmdb:
            return None

        excluded_internal = (
            excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)
        )
        conds = [
            Movie.tmdb_id.in_(list(best_by_tmdb.keys())),
            *movie_quality_gate(include_shorts),
            Movie.has_enriched_embedding.is_(True),
            Movie.vectorbox_score >= eff_min_vbs,
        ]
        if excluded_internal:
            conds.append(id_not_in(Movie.id, excluded_internal))
        cand_rows = (await db.execute(select(Movie).where(*conds))).scalars().all()
        if not cand_rows:
            return None

        _, demoted_tids = await self._demote_by_anti_vector(
            user_id, db, qdrant, [m.tmdb_id for m in cand_rows], anti_vector=precomputed_anti_vector
        )
        scored_movies = sorted(
            (
                (best_by_tmdb[m.tmdb_id][0] * (BYW_ANTI_VECTOR_DEMOTE_FACTOR if m.tmdb_id in demoted_tids else 1.0),
                 best_by_tmdb[m.tmdb_id][0], m, best_by_tmdb[m.tmdb_id][1], best_by_tmdb[m.tmdb_id][2])
                for m in cand_rows
            ),
            key=lambda row: row[0], reverse=True,
        )
        selected, contrib_meta, seen_directors, seen_cand_cols = [], {}, set(), set()
        for _, sim, movie, anchor_m, anchor_ur in scored_movies:
            dirs, cid = movie.directors or [], getattr(movie, "collection_id", None)
            if any(d in seen_directors for d in dirs) or (cid is not None and cid in seen_cand_cols):
                continue
            seen_directors.update(dirs)
            if cid is not None:
                seen_cand_cols.add(cid)
            selected.append(movie)
            contrib_meta[movie.tmdb_id] = (sim, anchor_m, anchor_ur)
            if len(selected) >= REMEMBER_LIMIT:
                break
        if not selected:
            return None
        items = await hydrate_feed_items(
            self, selected, country, tmdb, provider_service=provider_service, seen_ids=seen_ids,
            contributors_fn=lambda m: [{"type": "anchor", "seed_title": contrib_meta[m.tmdb_id][1].title, "seed_title_es": contrib_meta[m.tmdb_id][1].title_es, "seed_year": contrib_meta[m.tmdb_id][1].year, "seed_rating": float(contrib_meta[m.tmdb_id][2].rating or 0), "similarity": round(contrib_meta[m.tmdb_id][0], 3)}],
        )
        return FeedSection(id="remember", title="Like Your Old Favorites", items=items) if items else None

    async def get_niche_picks_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str,
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
    ) -> FeedSection:
        """Global evocative theme recommendations rotating through GLOBAL_THEMES."""
        theme_index = random.randint(0, len(GLOBAL_THEMES) - 1)
        try:
            r = get_shared_redis()
            rotation_key = f"niche_theme_rotation:{FEED_CACHE_VERSION}:{user_id}"
            if (raw := await r.get(rotation_key)) is not None:
                theme_index = (int(raw) + 1) % len(GLOBAL_THEMES)
            await r.setex(rotation_key, 60 * 60 * 24 * 7, str(theme_index))
        except Exception as e:
            logger.warning(f"Redis niche theme rotation failed: {e}")

        theme = GLOBAL_THEMES[theme_index]
        excluded_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)
        from sqlalchemy.dialects.postgresql import ARRAY
        from sqlalchemy import cast, String

        clause_builders = {
            "max_year": lambda v: Movie.year <= v,
            "min_runtime": lambda v: Movie.runtime >= v,
            "max_letterboxd_votes": lambda v: Movie.letterboxd_vote_count <= v,
            "keywords": lambda v: Movie.keywords.overlap(cast(v, ARRAY(String))),
            "gravedad_min": lambda v: Movie.mood_gravedad >= v,
            "gravedad_max": lambda v: Movie.mood_gravedad <= v,
            "humanidad_min": lambda v: Movie.mood_humanidad >= v,
            "humanidad_max": lambda v: Movie.mood_humanidad <= v,
            "foreign": lambda _: Movie.original_language.not_in({"en", LOCAL_LANGUAGE.get((country or "ES").upper(), "en")}),
            "exclude_genres": lambda v: ~Movie.genres.overlap(cast(v, ARRAY(String))),
        }
        TARGET_MIN, SCORE_FLOOR, VOTES_FLOOR, SCORE_STEP = 5, 50, 20, 5
        q = apply_rail_filters(
            select(Movie).where(
                *movie_quality_gate(include_shorts),
                Movie.genres.overlap(cast(theme["include_genres"], ARRAY(String))),
                Movie.vectorbox_score >= SCORE_FLOOR, Movie.vote_count >= VOTES_FLOOR, Movie.vote_average >= 5.0,
            ),
            filters,
        )
        if excluded_ids:
            q = q.where(id_not_in(Movie.id, excluded_ids))
        for key, builder in clause_builders.items():
            if theme.get(key):
                q = q.where(builder(theme[key]))
        rows = (await db.execute(q.order_by(Movie.vectorbox_score.desc().nulls_last()).limit(200))).scalars().all()
        pool = [m for m in rows if m.tmdb_id not in seen_ids]
        cur_score, cur_votes = theme["min_score"], theme["min_votes"]
        while True:
            filtered = [m for m in pool if (m.vectorbox_score or 0) >= cur_score and (m.vote_count or 0) >= cur_votes]
            if len(filtered) >= TARGET_MIN or (cur_score <= SCORE_FLOOR and cur_votes <= VOTES_FLOOR):
                break
            if cur_score > SCORE_FLOOR:
                cur_score = max(SCORE_FLOOR, cur_score - SCORE_STEP)
            else:
                cur_votes = max(VOTES_FLOOR, cur_votes // 2)
        if cur_score != theme["min_score"] or cur_votes != theme["min_votes"]:
            logger.info(f"[niche_picks] theme={theme['id']!r} relaxed gate: score {theme['min_score']}->{cur_score}, votes {theme['min_votes']}->{cur_votes} (got {len(filtered)})")
        if not filtered:
            return FeedSection(id="niche_picks", title=theme["title"], items=[])

        años = (await db.execute(
            select(Movie.year).join(UserRating, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)), Movie.year.isnot(None))
        )).scalars().all()
        cuota = {d: c / len(años) for d, c in Counter((y // 10) * 10 for y in años).items()} if años else {}
        decade_w = lambda m: ((cuota.get((m.year // 10) * 10, 0.0) + NICHE_ERA_ALPHA) / (1 + NICHE_ERA_ALPHA)) if (m.year and cuota) else 1.0
        scored = sorted(((m, (m.vectorbox_score or 0) * decade_w(m) * random.uniform(0.7, 1.3)) for m in filtered), key=lambda x: x[1], reverse=True)
        selected = [m for m, _ in scored[:20] if m.tmdb_id not in seen_ids]
        items = await hydrate_feed_items(
            self, selected, country, tmdb, provider_service=provider_service, seen_ids=seen_ids,
            contributors_fn=lambda _: [{"type": "cluster", "cluster_name": theme["title"], "label": "Curated thematic pick"}],
        )
        return FeedSection(id="niche_picks", title=theme["title"], items=items)


    async def get_hidden_gems_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int],
        country: str, provider_service: ProviderService = None, filters: Dict = None,
        pool_limit: int = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, user_center_vector=UNSET,
    ) -> FeedSection:
        """Signal C: Hidden Gems — Score-to-Hype Filtering."""
        with _tracer.start_as_current_span("trident.signal_c.hidden_gems") as span:
            span.set_attribute("user_id", user_id)
            span.set_attribute("country", country)
            user_movie_count = (await db.execute(
                select(func.count(UserRating.id)).where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
            )).scalar() or 0
            thresholds = _get_signal_c_thresholds(user_movie_count)
            excluded_internal_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)
            global_center = user_center_vector if user_center_vector is not UNSET else await self._user_center_vector(user_id, db)

            # Order the candidate pool by affinity to user's taste center so quality doesn't surface an identical canon.
            affinity_ids: List[int] = []
            affinity_scores: Dict[int, float] = {}
            if global_center is not None:
                try:
                    hits = await self.qdrant.search_similar(
                        query_vector=(global_center.tolist() if hasattr(global_center, "tolist") else list(global_center)),
                        limit=SIGNAL_C_POOL,
                        with_payload=False,
                        filters={
                            "min_vectorbox_score": thresholds["min_score"],
                            "min_vote_count": thresholds["min_votes"],
                            **({"exclude_tmdb_ids": list(seen_ids)} if seen_ids else {}),
                            **({k: v for k, v in (filters or {}).items() if k == "include_tmdb_ids" or k.startswith("mood_")}),
                        },
                    )
                    for h in hits:
                        tid = int(h["movie_id"])
                        affinity_ids.append(tid)
                        affinity_scores[tid] = float(h.get("score", 0.5))
                except Exception as e:
                    logger.warning(f"[Signal C] affinity pool failed, falling back to score order: {e}")

            base_gems_q = (
                select(Movie)
                .where(*movie_quality_gate(include_shorts), *hidden_gem_clauses(thresholds))
                .where(id_not_in(Movie.id, excluded_internal_ids))
                .where(*_movie_filter_clauses(filters))
                .order_by(desc(Movie.vectorbox_score).nullslast())
            )

            candidates = (
                await db.execute(
                    base_gems_q
                    .where(Movie.tmdb_id.in_(affinity_ids) if affinity_ids else True)
                    .limit(SIGNAL_C_POOL if affinity_ids else 200)
                )
            ).scalars().all()
            if affinity_ids:
                # Preserve affinity ordering rather than re-sorting by VBS.
                rank_of = {tid: i for i, tid in enumerate(affinity_ids)}
                candidates = sorted(candidates, key=lambda m: rank_of.get(m.tmdb_id, 10**6))[:200]
                logger.info(f"[Signal C] affinity pool {len(affinity_ids)} -> {len(candidates)} survived filters")
                if len(candidates) < 20:
                    logger.warning("[Signal C] affinity pool starved; widening to score order")
                    affinity_scores.clear()
                    candidates = (await db.execute(base_gems_q.limit(200))).scalars().all()

            if not candidates:
                span.set_attribute("result_count", 0)
                return FeedSection(id="hidden_gems", title="Hidden Gems", items=[])

            sims_by_tmdb: Dict[int, float] = {}
            if affinity_scores:
                sims_by_tmdb = affinity_scores
            elif global_center is not None:
                candidate_vectors_map = await self.qdrant.get_vectors_batch([m.tmdb_id for m in candidates])
                sims_by_tmdb = batch_cosine_similarities(candidate_vectors_map, global_center)
            else:
                candidate_vectors_map = {}

            mmr_candidates = []
            for movie in candidates:
                quality_score = movie.vectorbox_score / 100.0
                similarity_score = sims_by_tmdb.get(movie.tmdb_id, 0.5)
                mmr_candidates.append({
                    "movie_id": movie.id,
                    "tmdb_id": movie.tmdb_id,
                    "score": (quality_score * 0.7) + (similarity_score * 0.3),
                    "movie": movie,
                })

            mmr_candidates.sort(key=lambda x: x["score"], reverse=True)
            mmr_candidates = mmr_candidates[:50] # Limit for MMR pool
            if affinity_scores and mmr_candidates:
                candidate_vectors_map = await self.qdrant.get_vectors_batch([c["tmdb_id"] for c in mmr_candidates])

            mmr_results = await self._rerank_with_mmr(mmr_candidates, 10, 0.8, vectors_by_tmdb=candidate_vectors_map, pool_limit=pool_limit)
            items = await hydrate_feed_items(
                self, [cand["movie"] for cand in mmr_results], country, tmdb, provider_service=provider_service, seen_ids=seen_ids,
                contributors_fn=lambda _: [{"type": "crowd", "label": "Critically acclaimed, under the radar"}],
            )
            span.set_attribute("result_count", len(items))
            return FeedSection(id="hidden_gems", title="Hidden Gems", items=items)

    async def get_available_now_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str, streaming_providers: List[int]
    ) -> FeedSection:
        """The watchlist films streaming on the user's services, best first."""
        if not streaming_providers:
            return FeedSection(id="available_now", title="In Your Watchlist, on Your Services", items=[])
        # The whole watchlist by id, best first; only the films that make the row are loaded.
        candidates = (await db.execute(
            select(Movie.id, Movie.tmdb_id).join(UserRating, Movie.id == UserRating.movie_id)
            .where(
                UserRating.user_id == user_id, UserRating.is_watchlist.is_(True), UserRating.is_watched.is_(False),
                or_(Movie.vectorbox_score > 0, Movie.vote_average > 0),
            )
            .order_by(Movie.vectorbox_score.desc().nullslast(), Movie.id)
        )).all()
        ids = [mid for mid, tmdb_id in candidates if tmdb_id not in seen_ids]
        providers_map = await ProviderService(db, tmdb).get_providers_batch(ids, country)
        names = {
            mid: available for mid in ids
            if (available := provider_names([p for p in providers_map.get(mid, []) if p["provider_id"] in streaming_providers]))
        }
        chosen = list(names)[:20]
        movies = {m.id: m for m in (await db.execute(select(Movie).where(Movie.id.in_(chosen)))).scalars().all()} if chosen else {}
        items = []
        for mid in chosen:
            if movie := movies.get(mid):
                items.append(await self.create_feed_item(
                    movie, None, country, tmdb, streaming_providers=names[mid],
                    contributors=[{"type": "watchlist", "label": "In your watchlist"}],
                ))
                seen_ids.add(movie.tmdb_id)
        return FeedSection(id="available_now", title="In Your Watchlist, on Your Services", items=items)

    async def _random_discovery_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str, *,
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, section_id: str, title: str, clauses: list,
        fetch_limit: int, contrib_type: str, contrib_label: str, cache_scope: str = "", pool_size: int = 400,
    ) -> Optional[FeedSection]:
        """Shared Redis-sampled discovery section builder (avoids ORDER BY random())."""
        excluded_internal_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)
        base_id_q = apply_rail_filters(
            select(Movie.id).where(*movie_quality_gate(include_shorts)).where(*clauses),
            filters,
        )
        sig = hashlib.md5(
            json.dumps({"s": section_id, "c": cache_scope, "f": filters or {}, "sh": include_shorts, "p": pool_size}, sort_keys=True, default=str).encode()
        ).hexdigest()[:12]
        sampled_ids = await _sample_cached_movie_ids(
            db, base_id_q, f"{section_id}:{sig}", fetch_limit,
            excluded_internal_ids=excluded_internal_ids, pool_size=pool_size,
        )
        if not sampled_ids:
            return None
        candidates = (await db.execute(select(Movie).where(Movie.id.in_(sampled_ids)))).scalars().all()
        by_id = {m.id: m for m in candidates}
        ordered = [by_id[mid] for mid in sampled_ids if mid in by_id]
        sample = [m for m in ordered if m.tmdb_id not in seen_ids][:10]
        if not sample:
            return None
        items = await hydrate_feed_items(
            self, sample, country, tmdb,
            provider_service=provider_service,
            contributors_fn=lambda _: [{"type": contrib_type, "label": contrib_label}],
            seen_ids=seen_ids,
        )
        return FeedSection(id=section_id, title=title, items=items)

    async def get_wildcard_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str,
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, genre_preferences=None,
    ) -> Optional[FeedSection]:
        """Outside Your Comfort Zone (excludes top-3 rating-weighted genres)."""
        prefs = genre_preferences if genre_preferences is not None else await ClusteringService.get_user_genre_preferences(user_id, db)
        excluded_genres = [g for g, _ in prefs[:3]]
        if not excluded_genres:
            return None
        return await self._random_discovery_section(
            user_id, db, tmdb, seen_ids, country,
            provider_service=provider_service, filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids, section_id="wildcard", title="Outside Your Comfort Zone",
            clauses=[Movie.vectorbox_score >= 60, Movie.vote_average > 7.0, Movie.vote_count > 100, ~Movie.genres.overlap(excluded_genres)],
            fetch_limit=50, contrib_type="vibe", contrib_label="Outside your comfort zone",
            cache_scope=",".join(sorted(excluded_genres)), pool_size=1500,
        )

    async def get_random_recommendations_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str,
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
    ) -> Optional[FeedSection]:
        """Random Picks."""
        return await self._random_discovery_section(
            user_id, db, tmdb, seen_ids, country,
            provider_service=provider_service, filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids, section_id="random_picks", title="Random Picks",
            clauses=[Movie.vectorbox_score.between(1, 99)],
            fetch_limit=30, contrib_type="crowd", contrib_label="High quality discovery",
        )

    async def get_popular_on_letterboxd_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, country: str,
        provider_service: ProviderService = None, include_shorts: bool = False,
        excluded_tmdb_ids: Optional[Set[int]] = None,
    ) -> Optional[FeedSection]:
        """Popular on Letterboxd (keeps entries without rating; drops explicit < 2.5)."""
        trending_service = TrendingService(db)
        try:
            popular_items = await trending_service.get_popular_movie_items()
        finally:
            await trending_service.close()
        if not popular_items:
            return None
        filtered_items = [it for it in popular_items if it.get("letterboxd_rating") is None or it["letterboxd_rating"] >= 2.5]
        popular_ids = [it["tmdb_id"] for it in filtered_items]
        rating_by_tmdb = {it["tmdb_id"]: it.get("letterboxd_rating") for it in filtered_items}
        if not popular_ids:
            return None
        fetched_movies = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(popular_ids), *movie_quality_gate(include_shorts)))).scalars().all()
        movies_map = {m.tmdb_id: m for m in fetched_movies}
        excl_ids = excluded_tmdb_ids if excluded_tmdb_ids is not None else await get_excluded_tmdb_ids(db, user_id)
        items = await hydrate_feed_items(self, [movies_map[tid] for tid in popular_ids if tid not in excl_ids and tid in movies_map], country, tmdb, provider_service=provider_service)
        for item in items:
            if scraped_lb := rating_by_tmdb.get(item.id):
                item.letterboxd_rating = scraped_lb
        return FeedSection(id="popular_letterboxd", title="Popular on Letterboxd This Week", items=items) if items else None

    async def _user_center_vector(self, user_id: int, db: AsyncSession):
        """Mean of the user's cluster medoids (avoids catalogue-mean hub drag)."""
        clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
        medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
        if not medoid_ids:
            return None
        medoid_tmdb_ids = (await db.execute(select(Movie.tmdb_id).where(Movie.id.in_(medoid_ids)))).scalars().all()
        vectors_map = await self.qdrant.get_vectors_batch(medoid_tmdb_ids)
        return np.mean([np.asarray(v) for v in vectors_map.values() if v is not None], axis=0) if vectors_map else None

    async def _likeness_to_favorites(self, user_id: int, db: AsyncSession, tmdb_ids: List[int]) -> Dict[int, float]:
        """Mean cosine of each film with its three closest favourites.

        The taste centre averages tastes away: whoever loves Dune and quiet dramas was only offered dramas.
        """
        fav_ids = (await db.execute(
            select(Movie.tmdb_id).join(UserRating, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
            .order_by(UserRating.rating.desc().nullslast(), UserRating.is_liked.desc().nullslast(), Movie.id).limit(100)
        )).scalars().all()
        vecs = await self.qdrant.get_vectors_batch(list({*fav_ids, *tmdb_ids})) if fav_ids else {}
        favs, films = [vecs[t] for t in fav_ids if t in vecs], [t for t in tmdb_ids if t in vecs]
        if not favs or not films:
            return {}
        cosines = unit(np.asarray([vecs[t] for t in films])) @ unit(np.asarray(favs)).T
        return dict(zip(films, np.sort(cosines, axis=1)[:, -3:].mean(axis=1).tolist()))

    async def get_leaving_soon_section(
        self, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str,
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
    ) -> Optional[FeedSection]:
        """Expiring titles from user's chosen services (confirmed in TMDB availability)."""
        from models.database import StreamingChange
        from services.streaming_availability_client import nombre_servicio, SERVICE_TO_TMDB_PROVIDER
        from services.recommendation_service import MIN_QUALITY_SCORE

        pedidos = set((filters or {}).get("provider_ids") or [])
        if not pedidos:
            return None
        ahora = datetime.now(timezone.utc)
        proximas = (
            select(Movie, StreamingChange.service, StreamingChange.effective_at, MovieAvailability.providers)
            .join(StreamingChange, StreamingChange.tmdb_id == Movie.tmdb_id)
            .outerjoin(MovieAvailability, (MovieAvailability.movie_id == Movie.id) & (MovieAvailability.country_code == (country or "ES").upper()))
            .where(
                StreamingChange.change_type == "expiring", StreamingChange.country_code == (country or "ES").lower(),
                StreamingChange.effective_at > ahora, *movie_quality_gate(include_shorts),
                Movie.vectorbox_score >= MIN_QUALITY_SCORE, id_not_in(Movie.tmdb_id, seen_ids),
                StreamingChange.service.in_([s for s, pid in SERVICE_TO_TMDB_PROVIDER.items() if pid in pedidos]),
            )
            .order_by(StreamingChange.effective_at.asc())
        )
        # Skip provider_ids in apply_rail_filters: MovieAvailability is already outer-joined above.
        otros_filtros = {k: v for k, v in (filters or {}).items() if k != "provider_ids"}
        filas = (await db.execute(apply_rail_filters(proximas, otros_filtros or None))).all()
        vistas, unicas = set(), []
        for movie, service, effective_at, provs in filas:
            if movie.tmdb_id in vistas:
                continue
            que_deja, en_tmdb = SERVICE_TO_TMDB_PROVIDER.get(service), {p.get("provider_id") for p in (provs or [])}
            if que_deja not in en_tmdb or (en_tmdb & pedidos) - {que_deja}:
                continue
            vistas.add(movie.tmdb_id)
            unicas.append((movie, service, effective_at))
        urgentes = [c for c in unicas if c[2].date() <= ahora.date() + timedelta(days=7)]
        resto = sorted((c for c in unicas if c[2].date() > ahora.date() + timedelta(days=7)), key=lambda c: c[0].vectorbox_score or 0, reverse=True)
        candidatas = (urgentes + resto)[:12]
        if not candidatas:
            return None
        meta_by_id = {m.id: (svc, eff) for m, svc, eff in candidatas}

        def _leaving_contrib(movie):
            service, effective_at = meta_by_id[movie.id]
            dias = (effective_at.date() - ahora.date()).days
            return [{"type": "leaving_soon", "service": nombre_servicio(service), "days_left": max(dias, 0), "release_date": effective_at.date().isoformat()}]

        items = await hydrate_feed_items(self, [m for m, _, _ in candidatas], country, tmdb, provider_service=provider_service, contributors_fn=_leaving_contrib)
        return FeedSection(id="leaving_soon", title="Leaving Your Services", items=items)

    async def get_upcoming_section(
        self, user_id: int, db: AsyncSession, tmdb: TMDBClient, seen_ids: Set[int], country: str,
        provider_service: ProviderService = None, genre_preferences=None,
    ) -> FeedSection:
        """What opens in the reader's country within RADAR_DAYS, by date: their watchlist, then expected films and films like their favourites.

        The country's own date decides. `is_upcoming` alone missed the films that came in with a user's import
        (Shrek 5, Zelda, Starfighter): only the seed script sets it. A US date only fills a short row.
        """
        from sqlalchemy.dialects.postgresql import ARRAY
        from sqlalchemy import cast, String
        from services.recommendation_service import MIN_QUALITY_SCORE, TRIDENT_RRF_K
        today, cc = date.today(), (country or "ES").upper()
        prefs = genre_preferences if genre_preferences is not None else await ClusteringService.get_user_genre_preferences(user_id, db)
        user_genres = [g for g, _ in prefs[:5]]
        local = {"ES": Movie.release_date_es, "US": Movie.release_date_us}.get(cc)
        opens_here = local > today if local is not None else Movie.release_dates[cc].astext > today.isoformat()
        query = select(Movie).where(
            or_(Movie.is_upcoming.is_(True), opens_here), Movie.is_adult.is_(False),
            Movie.is_excluded.is_(False), id_not_in(Movie.tmdb_id, seen_ids), Movie.year.isnot(None),
            # Already reviewed abroad: the usual floor applies. With no votes there is nothing to judge.
            or_(func.coalesce(Movie.vote_count, 0) < 10, Movie.vectorbox_score >= MIN_QUALITY_SCORE),
        )
        if user_genres:
            query = query.where(Movie.genres.overlap(cast(user_genres, ARRAY(String))))
        candidates = (await db.execute(query.order_by(desc(Movie.popularity).nullslast()).limit(200))).scalars().all()

        horizon = (today + timedelta(days=RADAR_DAYS)).isoformat()
        opening = {
            m.tmdb_id: r for m in candidates
            if (r := upcoming_release(m, cc, today)) and r["release_date"] and r["region"] in (cc, "US") and r["release_date"] <= horizon
        }
        candidates = [m for m in candidates if m.tmdb_id in opening]
        if not candidates:
            return FeedSection(id="upcoming", title="Upcoming Releases for You", items=[])
        saved = set(await get_watchlist_tmdb_ids(db, user_id))
        expected = {m.tmdb_id: i for i, m in enumerate(candidates)}  # the query's order: popularity
        likeness = await self._likeness_to_favorites(user_id, db, list(expected))
        alike = {t: i for i, t in enumerate(sorted(likeness, key=likeness.get, reverse=True))}
        fused = {t: sum(1 / (TRIDENT_RRF_K + r[t]) for r in (expected, alike) if t in r) for t in expected}
        candidates.sort(key=lambda m: (m.tmdb_id not in saved, opening[m.tmdb_id]["region"] != cc, -fused[m.tmdb_id]))
        chosen = sorted(candidates[:RADAR_SIZE], key=lambda m: opening[m.tmdb_id]["release_date"])

        items = await hydrate_feed_items(
            self, chosen, country, tmdb, provider_service=provider_service, seen_ids=seen_ids,
            contributors_fn=lambda m: [opening[m.tmdb_id], *([{"type": "genre"}] if user_genres else [])],
        )
        return FeedSection(id="upcoming", title="Upcoming Releases for You", items=items)
