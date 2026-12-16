import asyncio
import functools
import hashlib
import json
import logging
import math
import random
from collections import Counter
from datetime import datetime, timezone, date, timedelta
from typing import List, Dict, Set, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, func, or_, and_
import numpy as np

from utils.anti_vector import most_anti_similar
from utils.genre_utils import GENERIC_GENRES
from utils.scoring import batch_cosine_similarities, normalize_film_similarity_score

from models.database import UserRating, Movie, UserCluster, MovieAvailability
from models.schemas import FeedSection, FeedItem
from services.tmdb_client import TMDBClient
from services.qdrant_service import QdrantService
from services.clustering_service import ClusteringService, guarded_rewatch_bonus
from services.provider_service import ProviderService
from services.recommendation_service import RecommendationService
from services.embedding_service import EmbeddingService
from services.movie_service import MovieService
from services.trending_service import TrendingService
from services.cache_service import get_shared_redis
from services.user_library import get_excluded_movie_ids, get_excluded_tmdb_ids, hydrate_feed_items
from config import FEED_CACHE_VERSION, REDIS_URL
import time

from opentelemetry import trace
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
    """«Dura como mucho N minutos»: la cláusula de todo tope de duración.

    El 0 es «no se sabe» (ver `movie_quality_gate`), y una película de duración
    desconocida no cabe en «tenemos 90 minutos». Con `runtime <= N` a secas sí
    cabía: el 2026-11-21 eran 20 películas por encima del gate (502 en todo el
    catálogo) colándose en cualquier tope, mientras la sesión de grupo y el
    filtro del RSS ya las dejaban fuera.
    """
    return and_(Movie.runtime > 0, Movie.runtime <= minutes)


def movie_quality_gate(include_shorts: bool = False) -> list:
    """Cláusulas del gate de calidad para una superficie de descubrimiento.

    `include_shorts` sale de `User.include_shorts` (ajustes). Por defecto los
    cortos quedan fuera: el Q no distingue formato, así que Paperman (7 min,
    93.4) y Piper (6 min, 94.9) compiten de tú a tú con un largo en la misma
    fila. Son 1203 en el catálogo, 800 por encima del gate.

    Duración desconocida NO es un corto: tratarla como tal borraría del feed
    películas que nadie pidió quitar. Y el centinela de «no se sabe» aquí es el
    **0**, no el NULL — medido 2026-08-18: 0 filas con `runtime IS NULL` y 505
    con `runtime = 0`, 21 de ellas por encima del gate de calidad. La primera
    versión de esta función sólo contemplaba NULL y se las comía en silencio; el
    test no lo vio porque leía el SQL generado en vez de contar filas. La rama
    NULL se queda porque la columna es nullable y mañana puede volver a haberlos.
    """
    if include_shorts:
        return list(_MOVIE_QUALITY_GATE)
    return _MOVIE_QUALITY_GATE + [
        or_(
            Movie.runtime.is_(None),
            Movie.runtime <= 0,
            Movie.runtime > SHORT_FILM_MAX_RUNTIME,
        )
    ]

# BYW quality floor (VBS >= 60 trims weak tail without cutting obscure arthouse) and anti-vector penalty.
BYW_MIN_VBS = 60
BYW_ANTI_VECTOR_DEMOTE_FACTOR = 0.6

# Vault ("remember") section: historical favorites older than 365 days, zero recency decay.
REMEMBER_MIN_AGE_DAYS = 365
REMEMBER_MIN_ANCHORS = 3
REMEMBER_ANCHOR_SLOTS = 3
REMEMBER_LIMIT = 10

# Global evocative themes rotating independently of user clusters
GLOBAL_THEMES = [
    {
        "id": "sleep_optional",
        "title": "Sleep Optional",
        "include_genres": ["Horror", "Thriller"],
        "require_any": ["Horror"],
        "exclude_genres": ["Family", "Animation", "Comedy"],
        "min_score": 65,
        "min_votes": 50,
    },
    {
        "id": "comfort_watch",
        "title": "Comfort Watch",
        "include_genres": ["Comedy", "Romance", "Animation"],
        "require_any": ["Comedy"],
        "exclude_genres": ["Horror", "War", "Crime"],
        "min_score": 65,
        "min_votes": 50,
    },
    {
        "id": "your_brain_called",
        "title": "Your Brain Called",
        "include_genres": ["Science Fiction", "Mystery", "Thriller"],
        "exclude_genres": ["Family", "Animation"],
        "min_score": 65,
        "min_votes": 50,
    },
    {
        "id": "parents_havent_seen",
        "title": "Your Parents Haven't Seen Either",
        "include_genres": ["Drama", "Crime", "Western"],
        "exclude_genres": [],
        "min_score": 68,
        "min_votes": 100,
        "max_year": 1990,
        "max_popularity": 30,
    },
    {
        "id": "slow_burn",
        "title": "Slow Burn",
        "include_genres": ["Drama", "Mystery", "Thriller"],
        "exclude_genres": ["Family", "Animation", "Comedy"],
        "min_score": 65,
        "min_votes": 50,
        "min_runtime": 130,
    },
    {
        "id": "beautiful_chaos",
        "title": "Beautiful Chaos",
        "include_genres": ["Action", "Crime", "Adventure"],
        "exclude_genres": ["Family", "Animation"],
        "min_score": 65,
        "min_votes": 50,
    },
    {
        "id": "bring_tissues",
        "title": "Bring Tissues",
        "include_genres": ["Drama", "War", "History"],
        "exclude_genres": ["Comedy", "Animation"],
        "min_score": 65,
        "min_votes": 50,
    },
    {
        "id": "subtitles_required",
        "title": "Subtitles Required",
        "include_genres": ["Drama", "Romance", "Crime"],
        "exclude_genres": [],
        "min_score": 65,
        "min_votes": 50,
        "original_language_not": "en",
    },
    {
        "id": "based_on_true_crime",
        "title": "Based on True Crime",
        "include_genres": ["Crime", "Thriller", "Drama"],
        "exclude_genres": ["Family", "Animation"],
        "min_score": 68,
        "min_votes": 100,
    },
]

# Generic genres deduplicated via utils.genre_utils.GENERIC_GENRES.
EXCLUSION_PAIRS = [
    ({"Family", "Animation"}, {"Family", "Animation"}),
    ({"Documentary"}, {"Documentary"}),
    ({"Horror"}, {"Horror"}),
    ({"Musical", "Music"}, {"Musical", "Music"}),
    ({"Western"}, {"Western"}),
]


def _movie_filter_clauses(filters: Dict = None) -> list:
    """Translate the rail filter dict into SQLAlchemy WHERE clauses for DB-driven sections."""
    if not filters:
        return []
    clauses = _common_movie_clauses(filters)
    if filters.get("include_tmdb_ids"):
        clauses.append(Movie.tmdb_id.in_(filters["include_tmdb_ids"]))
    return clauses


_SIGNAL_C_TIERS = (
    (30, {"min_score": 60, "max_popularity": 40, "min_votes": 200}),
    (100, {"min_score": 65, "max_popularity": 30, "min_votes": 300}),
)
_SIGNAL_C_RICH = {"min_score": 70, "max_popularity": 35, "min_votes": 300}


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


SIGNAL_C_MAX_VOTES = 100_000
SIGNAL_C_POOL = 600
RADAR_HEADLINES = 3
NICHE_ERA_ALPHA = 4.0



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


def _apply_exoticism_boost(score: float, original_language: str) -> float:
    """Boost non-English films by 15% in Hidden Gems section."""
    if original_language and original_language != "en":
        return min(score * 1.15, 1.0)
    return score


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
        """Delegates to `utils.anti_vector.compute_anti_vector`.

        Kept as a thin instance method so existing call sites
        (`self._get_anti_vector(...)`) and the test suite don't have to
        change. The full policy and rationale live in the utility.
        """
        from utils.anti_vector import compute_anti_vector
        return await compute_anti_vector(user_id, db, qdrant)

    async def _get_genre_fallback_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        include_shorts: bool = False,
    ) -> FeedSection:
        """
        Cold start fallback: recommend high-scoring films from user's dominant genres.
        Used when Signal A or B produce empty results.
        """
        # Top-3 most-loved genres from user's actual ratings (rating-weighted).
        # Going direct to ratings instead of cluster.dominant_genres avoids the
        # "biggest cluster ≠ most loved" problem — see
        # scripts/experiment_feed_sections.py for the user 210 case where
        # Drama dominates by weight but Action led the biggest cluster.
        from services.clustering_service import ClusteringService, guarded_rewatch_bonus
        prefs = await ClusteringService.get_user_genre_preferences(user_id, db)
        fallback_genres = [g for g, _ in prefs[:3]] or ["Drama", "Thriller"]

        excluded_ids = await get_excluded_movie_ids(db, user_id)

        # Query DB for high-score unseen films matching genres (array overlap)
        candidates_result = await db.execute(
            select(Movie)
            .where(*movie_quality_gate(include_shorts))
            .where(
                Movie.vectorbox_score > 70,
                Movie.genres.overlap(fallback_genres)
            )
            .order_by(desc(Movie.vectorbox_score))
            .limit(200)
        )
        candidates = candidates_result.scalars().all()

        # Filter excluded and seen
        filtered = [m for m in candidates if m.tmdb_id not in seen_ids and m.id not in excluded_ids][:10]

        if not filtered:
            return FeedSection(id="genre_fallback", title="Recommended for You", items=[])

        items = await hydrate_feed_items(
            self, filtered, country, tmdb,
            provider_service=provider_service, seen_ids=seen_ids,
        )

        return FeedSection(id="genre_fallback", title="Recommended for You", items=items)

    async def create_feed_item(self, movie: Movie, score: Optional[float], country: str, tmdb: TMDBClient, contributors: List[dict] = None, provider_service: ProviderService = None, streaming_providers: List[str] = None) -> FeedItem:
        """Helper to create a FeedItem from a Movie (DB Object).

        `score` es un coseno película→película SIN alterar, o **None**. Hoy los 13
        productores pasan None: los que pasaban constantes no medían nada, y los dos
        que pasaban un coseno lo entregaban ya penalizado o mezclado con calidad
        (ver models/schemas.py para la medición completa).

        La normalización se queda porque es el contrato: quien algún día pase un
        coseno de verdad obtiene la escala correcta sin tener que descubrir cuál es.
        """
        if streaming_providers is None:
            streaming_providers = []
            if provider_service:
                providers_data = await provider_service.get_providers(movie.id, country)
                streaming_providers = [p["provider_name"] for p in providers_data]
            else:
                providers_data = await tmdb.get_watch_providers(movie.tmdb_id, country)
                if providers_data:
                    for provider_type in ["flatrate", "free"]:
                        if provider_type in providers_data:
                            streaming_providers.extend([p["provider_name"] for p in providers_data[provider_type]])
        
        # Escala película→película: los dos productores que llegan aquí con un
        # coseno real (BYW, hidden gems) consultan con el vector GUARDADO de una
        # película o con un centroide de medoides, y ambos viven en la misma
        # población — 0.776–0.858 medido. Con la escala de consultas el feed del
        # usuario 210 saturaba 48 de 50. Ver utils/scoring.py.
        final_score = None if score is None else normalize_film_similarity_score(score)

        # Country-aware "coming soon" badge, feed-wide: films trending worldwide
        # (popular row, BYW, …) can be unreleased in the user's country. Only
        # asserts on a positive future TMDB date for that country — no date, no
        # badge (the dedicated upcoming section keeps its richer ES/WW ladder
        # and is skipped here via its pre-set upcoming contributor).
        contributors = list(contributors) if contributors else []
        if not any(c.get("type") == "upcoming" for c in contributors):
            raw_local = (movie.release_dates or {}).get(country.upper()) if country else None
            try:
                local_date = date.fromisoformat(raw_local) if raw_local else None
            except (ValueError, TypeError):
                local_date = None
            if local_date and local_date > date.today():
                contributors.append({
                    "type": "upcoming",
                    "label": "Coming soon",
                    "release_badge": f"{country.upper()} · {local_date.strftime('%d %b').upper()}",
                    "release_note": None,
                })

        return FeedItem(
            id=movie.tmdb_id,
            title=movie.title,
            poster_url=movie.poster_path,
            match_score=None if final_score is None else round(final_score, 0),
            streaming_providers=list(set(streaming_providers)),
            year=movie.year,
            runtime=movie.runtime,
            letterboxd_uri=movie.letterboxd_uri,
            rating=movie.vote_average,
            overview=movie.overview,
            contributors=contributors,
            vectorbox_score=movie.vectorbox_score,
            imdb_rating=movie.imdb_rating,
            metacritic_rating=movie.metacritic_rating,

            title_es=movie.title_es,
            overview_es=movie.overview_es,
            release_dates=movie.release_dates,
            backdrop_url=movie.backdrop_path,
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
                select(UserRating, Movie)
                .join(Movie, UserRating.movie_id == Movie.id)
                .where(
                    UserRating.user_id == user_id,
                    or_(UserRating.rating >= 3.5, UserRating.is_liked.is_(True)),
                    or_(Movie.embedding_quality_score >= 0.25, Movie.embedding_quality_score.is_(None)),
                )
                .order_by(UserRating.rating.desc().nullslast(), UserRating.watched_date.desc().nullslast())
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
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        qdrant: QdrantService,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        background_tasks=None,
        precomputed_anti_vector=None,
        filters: Dict = None,
        pool_limit: int = None,
        include_shorts: bool = False,
    ) -> FeedSection:
        """Signal A: Because you watched [Movie X] — Item-Item Collaborative Filtering."""
        from utils.genre_utils import GENERIC_GENRES, get_distinctive_user_genres

        with _tracer.start_as_current_span("trident.signal_a.because_you_watched") as span:
            span.set_attribute("user_id", user_id)
            span.set_attribute("country", country)

            scored_candidates = await self._select_byw_anchors(user_id, db)
            if not scored_candidates:
                span.set_attribute("result_count", 0)
                return await self._get_genre_fallback_section(user_id, db, tmdb, seen_ids, country, provider_service)

            anti_vector = precomputed_anti_vector if precomputed_anti_vector is not None else await self._get_anti_vector(user_id, db, qdrant)
            anti_vector_np = np.array(anti_vector) if anti_vector else None
            anchor_vectors_map = await qdrant.get_vectors_batch([m.tmdb_id for _, _, m in scored_candidates[:10]])
            distinctive_genres = await get_distinctive_user_genres(user_id, db)

            for _, user_rating, anchor_movie in scored_candidates:
                anchor_vector = await self._get_anchor_vector(anchor_movie, anchor_vectors_map, qdrant, tmdb)
                if not anchor_vector:
                    continue

                similar_results = await qdrant.search_similar(query_vector=anchor_vector, limit=500, filters=filters)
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
                cand_vecs: Optional[Dict[int, list]] = None
                if anti_vector_np is not None:
                    cand_ids = [tid for tid in target_ids if tid in movie_map]
                    if cand_ids and float(np.linalg.norm(anti_vector_np)) > 0:
                        cand_vecs = await qdrant.get_vectors_batch(cand_ids)
                        cos_by_id = batch_cosine_similarities(cand_vecs, anti_vector_np)
                        for tid in most_anti_similar(cos_by_id):
                            scores_map[tid] = scores_map.get(tid, 0) * BYW_ANTI_VECTOR_DEMOTE_FACTOR

                mmr_candidates = []
                for res in similar_results:
                    mid = res["movie_id"]
                    if mid in seen_ids or mid == anchor_movie.tmdb_id or mid not in movie_map:
                        continue
                    movie = movie_map[mid]
                    mmr_candidates.append({
                        "movie_id": movie.id,
                        "tmdb_id": movie.tmdb_id,
                        "score": scores_map.get(mid, res["score"]),
                        "movie": movie,
                    })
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

                mmr_vecs = (
                    cand_vecs
                    if cand_vecs is not None and all(c["tmdb_id"] in cand_vecs for c in mmr_candidates)
                    else None
                )
                mmr_results = await self._rerank_with_mmr(
                    mmr_candidates, 15, 0.8, vectors_by_tmdb=mmr_vecs, pool_limit=pool_limit
                )
                score_by_id = {c["movie_id"]: c["score"] for c in mmr_results}
                items = await hydrate_feed_items(
                    self,
                    [c["movie"] for c in mmr_results],
                    country,
                    tmdb,
                    provider_service=provider_service,
                    contributors_fn=lambda m: [{
                        "type": "anchor",
                        "seed_title": anchor_movie.title,
                        "seed_year": anchor_movie.year,
                        "seed_rating": float(user_rating.rating or 0),
                        "similarity": round(score_by_id[m.id], 3),
                    }],
                    seen_ids=seen_ids,
                )
                if items:
                    span.set_attribute("result_count", len(items))
                    span.set_attribute("anchor_movie", anchor_movie.title)
                    return FeedSection(id="because_you_watched", title=f"Because you watched {anchor_movie.title}", items=items)

            span.set_attribute("result_count", 0)
            return await self._get_genre_fallback_section(user_id, db, tmdb, seen_ids, country, provider_service)

    async def get_remember_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        qdrant: QdrantService,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
        precomputed_anti_vector=None,
        min_vbs: Optional[int] = None,
    ) -> Optional[FeedSection]:
        """Historical vault row: films matching favorites watched >365d ago without recency decay."""
        if qdrant is None:
            return None

        now_utc = datetime.now(timezone.utc)
        # UserRating.watched_date is TIMESTAMP WITHOUT TIME ZONE -> asyncpg requires naive UTC.
        cutoff = (now_utc - timedelta(days=REMEMBER_MIN_AGE_DAYS)).replace(tzinfo=None)
        rows = (
            await db.execute(
                select(UserRating, Movie)
                .join(Movie, UserRating.movie_id == Movie.id)
                .where(
                    UserRating.user_id == user_id,
                    UserRating.watched_date.is_not(None),
                    UserRating.watched_date < cutoff,
                    or_(UserRating.rating >= 4.5, UserRating.is_liked.is_(True)),
                    or_(Movie.embedding_quality_score >= 0.25, Movie.embedding_quality_score.is_(None)),
                )
            )
        ).all()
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

        eff_min_vbs = min_vbs if min_vbs is not None else 62
        qdrant_filters = {**(filters or {}), "exclude_adult": True}
        qdrant_filters.setdefault("min_vectorbox_score", float(eff_min_vbs))

        anchor_tmdb_ids = {m.tmdb_id for _, m, _ in valid_anchors}
        best_by_tmdb: Dict[int, tuple[float, Movie, UserRating]] = {}
        for anchor_ur, anchor_m, vec in valid_anchors:
            hits = await qdrant.search_similar(query_vector=list(vec), limit=40, filters=qdrant_filters)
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
            conds.append(Movie.id.notin_(excluded_internal))
        cand_rows = (await db.execute(select(Movie).where(*conds))).scalars().all()
        if not cand_rows:
            return None

        anti_vec = (
            precomputed_anti_vector
            if precomputed_anti_vector is not None
            else await self._get_anti_vector(user_id, db, qdrant)
        )
        demoted_tids: Set[int] = set()
        if anti_vec:
            anti_np = np.array(anti_vec)
            if float(np.linalg.norm(anti_np)) > 0:
                cand_vecs = await qdrant.get_vectors_batch([m.tmdb_id for m in cand_rows])
                cos_by_id = batch_cosine_similarities(cand_vecs, anti_np)
                demoted_tids = set(most_anti_similar(cos_by_id))

        scored_movies = []
        for movie in cand_rows:
            sim, anchor_m, anchor_ur = best_by_tmdb[movie.tmdb_id]
            adj_score = sim * (BYW_ANTI_VECTOR_DEMOTE_FACTOR if movie.tmdb_id in demoted_tids else 1.0)
            scored_movies.append((adj_score, sim, movie, anchor_m, anchor_ur))
        scored_movies.sort(key=lambda row: row[0], reverse=True)

        selected: list[Movie] = []
        contrib_meta: Dict[int, tuple[float, Movie, UserRating]] = {}
        seen_directors: Set[str] = set()
        seen_cand_cols: Set[int] = set()
        for _, sim, movie, anchor_m, anchor_ur in scored_movies:
            dirs = movie.directors or []
            if any(d in seen_directors for d in dirs):
                continue
            cid = getattr(movie, "collection_id", None)
            if cid is not None and cid in seen_cand_cols:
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
            self,
            selected,
            country,
            tmdb,
            provider_service=provider_service,
            contributors_fn=lambda m: [{
                "type": "anchor",
                "seed_title": contrib_meta[m.tmdb_id][1].title,
                "seed_year": contrib_meta[m.tmdb_id][1].year,
                "seed_rating": float(contrib_meta[m.tmdb_id][2].rating or 0),
                "similarity": round(contrib_meta[m.tmdb_id][0], 3),
            }],
            seen_ids=seen_ids,
        )
        if not items:
            return None
        return FeedSection(id="remember", title="From Your Vault", items=items)

    async def get_niche_picks_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
    ) -> FeedSection:
        """
        Global evocative theme recommendations. Rotates through GLOBAL_THEMES.
        DB-first, genre-strict, quality-gated, with score randomization for variety.
        """
        theme_index = random.randint(0, len(GLOBAL_THEMES) - 1)
        try:
            r = get_shared_redis()
            rotation_key = f"niche_theme_rotation:{FEED_CACHE_VERSION}:{user_id}"
            raw = await r.get(rotation_key)
            if raw is not None:
                theme_index = (int(raw) + 1) % len(GLOBAL_THEMES)
            await r.setex(rotation_key, 60 * 60 * 24 * 7, str(theme_index))
        except Exception as e:
            logger.warning(f"Redis niche theme rotation failed: {e}")

        theme = GLOBAL_THEMES[theme_index]
        excluded_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)

        from sqlalchemy.dialects.postgresql import ARRAY
        from sqlalchemy import cast, String

        include_array = cast(theme["include_genres"], ARRAY(String))
        THEME_CLAUSE_BUILDERS = {
            "max_year": lambda v: Movie.year <= v,
            "min_runtime": lambda v: Movie.runtime >= v,
            "original_language_not": lambda v: Movie.original_language != v,
            "max_popularity": lambda v: Movie.popularity <= v,
        }

        def _build_theme_query(min_score: int, min_votes: int):
            q = apply_rail_filters(
                select(Movie)
                .where(*movie_quality_gate(include_shorts))
                .where(Movie.genres.overlap(include_array))
                .where(Movie.vectorbox_score >= min_score)
                .where(Movie.vote_count >= min_votes)
                .where(Movie.vote_average >= 5.0),
                filters,
            )
            if excluded_ids:
                q = q.where(Movie.id.notin_(excluded_ids))
            for key, builder in THEME_CLAUSE_BUILDERS.items():
                if key in theme:
                    q = q.where(builder(theme[key]))
            return q

        def _apply_post_filters(rows) -> list:
            exclude_genres = set(theme.get("exclude_genres", []))
            require_any = set(theme.get("require_any", []))
            keep = []
            for movie in rows:
                if movie.tmdb_id in seen_ids:
                    continue
                if exclude_genres and set(movie.genres or []) & exclude_genres:
                    continue
                if require_any and not (set(movie.genres or []) & require_any):
                    continue
                keep.append(movie)
            return keep

        # F-21 dynamic threshold fallback. Fetch the candidate pool ONCE at
        # the floor thresholds (ordered by VBS desc — top films we'd ever
        # consider), then raise the gates in Python until we have ≥ 5
        # survivors or hit the floors. Floors are conservative; below
        # VBS 50 / vote_count 20 we'd be surfacing low-confidence films,
        # which beats showing an empty row but should be rare.
        TARGET_MIN = 5
        SCORE_FLOOR = 50
        VOTES_FLOOR = 20
        SCORE_STEP = 5

        pool_result = await db.execute(
            _build_theme_query(SCORE_FLOOR, VOTES_FLOOR)
            # `_build_theme_query` ya excluye los NULL, pero el invariante se deja
            # visible aqui en vez de a dos saltos de distancia.
            .order_by(Movie.vectorbox_score.desc().nulls_last())
            .limit(200)
        )
        pool = _apply_post_filters(pool_result.scalars().all())

        current_score = theme["min_score"]
        current_votes = theme["min_votes"]
        filtered: list = []
        while True:
            filtered = [
                m for m in pool
                if (m.vectorbox_score or 0) >= current_score
                and (m.vote_count or 0) >= current_votes
            ]
            if len(filtered) >= TARGET_MIN:
                break
            if current_score <= SCORE_FLOOR and current_votes <= VOTES_FLOOR:
                break
            if current_score > SCORE_FLOOR:
                current_score = max(SCORE_FLOOR, current_score - SCORE_STEP)
            else:
                current_votes = max(VOTES_FLOOR, current_votes // 2)
        if current_score != theme["min_score"] or current_votes != theme["min_votes"]:
            logger.info(
                f"[niche_picks] theme={theme['id']!r} relaxed quality gate: "
                f"min_score {theme['min_score']}->{current_score}, "
                f"min_votes {theme['min_votes']}->{current_votes} "
                f"(needed ≥{TARGET_MIN}, got {len(filtered)})"
            )

        if not filtered:
            return FeedSection(id="niche_picks", title=theme["title"], items=[])

        # Decade prior: survival bias inflates pre-1975 VBS averages; smooth with user's liked-decade share.
        decadas = await db.execute(
            select(Movie.year)
            .join(UserRating, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
            .where(Movie.year.isnot(None))
        )
        años = decadas.scalars().all()
        cuota: dict[int, float] = {}
        if años:
            cont = Counter((y // 10) * 10 for y in años)
            cuota = {d: c / len(años) for d, c in cont.items()}

        def _peso_decada(movie) -> float:
            if not movie.year or not cuota:
                return 1.0
            return (cuota.get((movie.year // 10) * 10, 0.0) + NICHE_ERA_ALPHA) / (1 + NICHE_ERA_ALPHA)

        scored = [
            (movie, (movie.vectorbox_score or 0) * _peso_decada(movie) * random.uniform(0.7, 1.3))
            for movie in filtered
        ]
        scored.sort(key=lambda x: x[1], reverse=True)
        selected = [movie for movie, _ in scored[:20] if movie.tmdb_id not in seen_ids]
        items = await hydrate_feed_items(
            self, selected, country, tmdb,
            provider_service=provider_service,
            contributors_fn=lambda _: [{"type": "cluster", "cluster_name": theme["title"], "label": "Curated thematic pick"}],
            seen_ids=seen_ids,
        )

        return FeedSection(
            id="niche_picks",
            title=theme["title"],
            items=items
        )


    async def get_hidden_gems_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        pool_limit: int = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
        user_center_vector=None,
    ) -> FeedSection:
        """Signal C: Hidden Gems — Score-to-Hype Filtering"""
        with _tracer.start_as_current_span("trident.signal_c.hidden_gems") as span:
            span.set_attribute("user_id", user_id)
            span.set_attribute("country", country)
            # Step 1: Get dynamic thresholds based on user's movie count
            user_count_result = await db.execute(
                select(func.count(UserRating.id))
                .where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
            )
            user_movie_count = user_count_result.scalar() or 0
            thresholds = _get_signal_c_thresholds(user_movie_count)
            logger.info(f"[Signal C] User {user_id} has {user_movie_count} movies, using thresholds: {thresholds}")

            excluded_internal_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)

            # Step 2a: the user's taste center, needed BEFORE the candidate query.
            global_center = user_center_vector if user_center_vector is not None else await self._user_center_vector(user_id, db)

            # Order the candidate pool by affinity to user's taste center so quality doesn't surface an identical canon.
            affinity_ids: List[int] = []
            if global_center is not None:
                try:
                    hits = await self.qdrant.search_similar(
                        query_vector=(global_center.tolist() if hasattr(global_center, "tolist") else list(global_center)),
                        limit=SIGNAL_C_POOL,
                        filters={
                            "min_vectorbox_score": thresholds["min_score"],
                            "min_vote_count": thresholds["min_votes"],
                            **({"exclude_tmdb_ids": list(seen_ids)} if seen_ids else {}),
                        },
                    )
                    affinity_ids = [int((h.get("metadata") or {}).get("tmdb_id") or h["movie_id"]) for h in hits]
                except Exception as e:
                    logger.warning(f"[Signal C] affinity pool failed, falling back to score order: {e}")

            base_gems_q = (
                select(Movie)
                .where(*movie_quality_gate(include_shorts))
                .where(Movie.has_enriched_embedding.is_(True))
                .where(Movie.vectorbox_score >= thresholds["min_score"])
                .where(Movie.imdb_vote_count <= SIGNAL_C_MAX_VOTES)
                .where(Movie.vote_count >= thresholds["min_votes"])
                .where(Movie.id.notin_(excluded_internal_ids) if excluded_internal_ids else True)
                .where(*_movie_filter_clauses(filters))
                .order_by(desc(Movie.vectorbox_score))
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
                    candidates = (await db.execute(base_gems_q.limit(200))).scalars().all()

            if not candidates:
                span.set_attribute("result_count", 0)
                return FeedSection(id="hidden_gems", title="Hidden Gems", items=[])

            candidate_vectors_map = await self.qdrant.get_vectors_batch([m.tmdb_id for m in candidates])
            sims_by_tmdb = batch_cosine_similarities(candidate_vectors_map, global_center) if global_center is not None else {}

            mmr_candidates = []
            for movie in candidates:
                quality_score = movie.vectorbox_score / 100.0
                similarity_score = sims_by_tmdb.get(movie.tmdb_id, 0.5)
                combined_score = (quality_score * 0.7) + (similarity_score * 0.3)
                mmr_candidates.append({
                    "movie_id": movie.id,
                    "tmdb_id": movie.tmdb_id,
                    "score": _apply_exoticism_boost(combined_score, movie.original_language),
                    "movie": movie,
                })
            
            # Re-sort by boosted score
            mmr_candidates.sort(key=lambda x: x["score"], reverse=True)
            mmr_candidates = mmr_candidates[:50] # Limit for MMR pool

            mmr_results = await self._rerank_with_mmr(
                mmr_candidates, 10, 0.8,
                vectors_by_tmdb=candidate_vectors_map,
                pool_limit=pool_limit,
            )

            items = await hydrate_feed_items(
                self,
                [cand["movie"] for cand in mmr_results],
                country,
                tmdb,
                provider_service=provider_service,
                contributors_fn=lambda _: [{"type": "crowd", "label": "Critically acclaimed, under the radar"}],
                seen_ids=seen_ids,
            )
            
            span.set_attribute("result_count", len(items))
            return FeedSection(
                id="hidden_gems",
                title="Hidden Gems",
                items=items
            )

    async def get_available_now_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        streaming_providers: List[int]
    ) -> FeedSection:
        """Available on Your Services"""
        items = []
        orden: List[float] = []   # calidad por item, en paralelo a `items`
        watchlist_result = await db.execute(
            select(Movie)
            .join(UserRating, Movie.id == UserRating.movie_id)
            .where(
                UserRating.user_id == user_id,
                UserRating.is_watchlist.is_(True),
                UserRating.is_watched.is_(False)
            )
            # This row ranks by quality, so the cap keeps the BEST 200 (playbook B12).
            # Unordered, Postgres chose which 200 of u212's 606 pending films to look at.
            .order_by(Movie.vectorbox_score.desc().nullslast())
            .limit(200)
        )
        watchlist_movies = watchlist_result.scalars().all()
        
        if streaming_providers:
            provider_service = ProviderService(db, tmdb)
            movie_ids = [m.id for m in watchlist_movies if m.tmdb_id not in seen_ids]
            providers_map = await provider_service.get_providers_batch(movie_ids, country)
            
            for movie in watchlist_movies:
                if movie.tmdb_id in seen_ids:
                    continue
                available_providers = []
                movie_providers = providers_map.get(movie.id, [])
                for p in movie_providers:
                    if p["provider_id"] in streaming_providers:
                        available_providers.append(p["provider_name"])
                
                if available_providers:
                    vb = movie.vectorbox_score
                    va = movie.vote_average
                    if not vb and not va:
                        continue
                    calidad = min(99, vb) if vb and vb > 0 else 0.0
                    orden.append(calidad)
                    items.append(await self.create_feed_item(
                        movie, None, country, tmdb,
                        streaming_providers=available_providers,
                        contributors=[{"type": "watchlist", "label": "In your watchlist"}],
                    ))
                    seen_ids.add(movie.tmdb_id)

        items = [it for _, it in sorted(zip(orden, items), key=lambda p: -p[0])][:20]

        return FeedSection(
            id="available_now",
            title="Available on Your Services",
            items=items
        )

    async def _random_discovery_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        *,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
        section_id: str,
        title: str,
        clauses: list,
        fetch_limit: int,
        contrib_type: str,
        contrib_label: str,
        cache_scope: str = "",
    ) -> Optional[FeedSection]:
        """Shared Redis-sampled discovery section builder (avoids ORDER BY random())."""
        excluded_internal_ids = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(db, user_id)
        base_id_q = apply_rail_filters(
            select(Movie.id).where(*movie_quality_gate(include_shorts)).where(*clauses),
            filters,
        )
        sig = hashlib.md5(
            json.dumps({"s": section_id, "c": cache_scope, "f": filters or {}, "sh": include_shorts}, sort_keys=True, default=str).encode()
        ).hexdigest()[:12]
        sampled_ids = await _sample_cached_movie_ids(
            db, base_id_q, f"{section_id}:{sig}", fetch_limit, excluded_internal_ids=excluded_internal_ids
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
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
        genre_preferences=None,
    ) -> Optional[FeedSection]:
        """Wildcard Section: Outside Your Comfort Zone (excludes top-3 rating-weighted genres)."""
        from services.clustering_service import ClusteringService, guarded_rewatch_bonus
        prefs = genre_preferences if genre_preferences is not None else await ClusteringService.get_user_genre_preferences(user_id, db)
        excluded_genres = [g for g, _ in prefs[:3]]
        if not excluded_genres:
            return None
        return await self._random_discovery_section(
            user_id, db, tmdb, seen_ids, country,
            provider_service=provider_service, filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
            section_id="wildcard", title="Outside Your Comfort Zone",
            clauses=[
                Movie.vectorbox_score >= 45,
                Movie.vote_average > 7.0,
                Movie.vote_count > 100,
                ~Movie.genres.overlap(excluded_genres),
            ],
            fetch_limit=50, contrib_type="vibe", contrib_label="Outside your comfort zone",
            cache_scope=",".join(sorted(excluded_genres)),
        )

    async def get_random_recommendations_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None,
    ) -> Optional[FeedSection]:
        """Random Picks."""
        return await self._random_discovery_section(
            user_id, db, tmdb, seen_ids, country,
            provider_service=provider_service, filters=filters, include_shorts=include_shorts,
            excluded_movie_ids=excluded_movie_ids,
            section_id="random_picks", title="Random Picks",
            clauses=[Movie.vectorbox_score.between(1, 99)],
            fetch_limit=30, contrib_type="crowd", contrib_label="High quality discovery",
        )

    async def get_popular_on_letterboxd_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        country: str,
        provider_service: ProviderService = None,
        include_shorts: bool = False,
    ) -> Optional[FeedSection]:
        """Popular on Letterboxd"""
        trending_service = TrendingService(db)
        try:
            popular_items = await trending_service.get_popular_movie_items()
        finally:
            await trending_service.close()

        if not popular_items:
            return None

        # Soft curation: drop films with an explicitly-low Letterboxd rating
        # (< 2.5). When `letterboxd_rating` is None (legacy cache shape — the
        # Trakt fallback that also produced None was deleted 2026-08-18) we keep
        # the film: absent is not low.
        LB_RATING_FLOOR = 2.5
        filtered_items = [
            it for it in popular_items
            if it.get("letterboxd_rating") is None or it["letterboxd_rating"] >= LB_RATING_FLOOR
        ]
        popular_ids = [it["tmdb_id"] for it in filtered_items]
        # The scraped Popular-Chart rating lives on the cache item, NOT the
        # Movie.letterboxd_rating column (nothing writes that column). Surface
        # it from here; None (Trakt fallback) → card shows the year instead.
        rating_by_tmdb = {it["tmdb_id"]: it.get("letterboxd_rating") for it in filtered_items}

        if not popular_ids:
            return None

        result = await db.execute(
            select(Movie)
            .where(Movie.tmdb_id.in_(popular_ids))
            .where(*movie_quality_gate(include_shorts))
        )
        fetched_movies = result.scalars().all()
        movies_map = {m.tmdb_id: m for m in fetched_movies}

        excluded_tmdb_ids = await get_excluded_tmdb_ids(db, user_id)

        items = await hydrate_feed_items(
            self,
            [movies_map[tid] for tid in popular_ids if tid not in excluded_tmdb_ids and tid in movies_map],
            country,
            tmdb,
            provider_service=provider_service,
        )
        for item in items:
            scraped_lb = rating_by_tmdb.get(item.id)
            if scraped_lb:
                item.letterboxd_rating = scraped_lb
                
        if not items:
            return None
            
        return FeedSection(
            id="popular_letterboxd",
            title="Popular on Letterboxd This Week",
            items=items
        )

    async def _user_center_vector(self, user_id: int, db: AsyncSession):
        """Mean of the user's cluster medoids — their taste centre.

        Medoids are real films, so this centre sits far from the catalogue mean
        and does not drag the neighbourhood into hub territory the way a mean of
        a whole library does. Returns None for a user with no clusters yet.
        """
        clusters = (await db.execute(
            select(UserCluster).where(UserCluster.user_id == user_id)
        )).scalars().all()
        medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
        if not medoid_ids:
            return None
        medoid_tmdb_ids = (await db.execute(
            select(Movie.tmdb_id).where(Movie.id.in_(medoid_ids))
        )).scalars().all()
        vectors_map = await self.qdrant.get_vectors_batch(medoid_tmdb_ids)
        if not vectors_map:
            return None
        return np.mean([np.asarray(v) for v in vectors_map.values() if v is not None], axis=0)

    async def get_leaving_soon_section(
        self,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        filters: Dict = None,
        include_shorts: bool = False,
    ) -> Optional[FeedSection]:
        """Expiring titles from user's chosen services (requires selected provider_ids so 'leaving' means truly losing access)."""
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
            .outerjoin(
                MovieAvailability,
                (MovieAvailability.movie_id == Movie.id)
                & (MovieAvailability.country_code == (country or "ES").upper()),
            )
            .where(StreamingChange.change_type == "expiring")
            .where(StreamingChange.country_code == (country or "ES").lower())
            .where(StreamingChange.effective_at > ahora)
            .where(*movie_quality_gate(include_shorts))
            .where(Movie.vectorbox_score >= MIN_QUALITY_SCORE)
            .where(Movie.tmdb_id.notin_(seen_ids) if seen_ids else True)
            .where(StreamingChange.service.in_([s for s, pid in SERVICE_TO_TMDB_PROVIDER.items() if pid in pedidos]))
            .order_by(StreamingChange.effective_at.asc())
        )
        # Skip provider_ids in apply_rail_filters: MovieAvailability is already outer-joined above and EXISTS would auto-correlate.
        otros_filtros = {k: v for k, v in (filters or {}).items() if k != "provider_ids"}
        filas = (await db.execute(apply_rail_filters(proximas, otros_filtros or None))).all()

        vistas: Set[int] = set()
        unicas = []
        for movie, service, effective_at, provs in filas:
            if movie.tmdb_id in vistas:
                continue
            que_deja = SERVICE_TO_TMDB_PROVIDER.get(service)
            en_tmdb = {p.get("provider_id") for p in (provs or [])}
            # Require TMDB confirmation of the leaving provider (filters out Prime Channels false positives) and ensure not on another user service.
            if que_deja not in en_tmdb or (en_tmdb & pedidos) - {que_deja}:
                continue
            vistas.add(movie.tmdb_id)
            unicas.append((movie, service, effective_at))

        # Keep at least one entry per service before dropping to score-ordered tail.
        urgentes = [c for c in unicas if c[2].date() <= ahora.date() + timedelta(days=7)]
        resto = sorted((c for c in unicas if c[2].date() > ahora.date() + timedelta(days=7)),
                       key=lambda c: c[0].vectorbox_score or 0, reverse=True)
        candidatas = (urgentes + resto)[:12]
        if not candidatas:
            return None

        meta_by_id = {m.id: (service, effective_at) for m, service, effective_at in candidatas}

        def _leaving_contrib(movie):
            service, effective_at = meta_by_id[movie.id]
            dias = (effective_at.date() - ahora.date()).days
            cuando = "Leaves today" if dias <= 0 else ("Leaves tomorrow" if dias == 1 else f"{dias} days left")
            svc_label = nombre_servicio(service)
            return [{
                "type": "leaving_soon",
                "label": f"Leaving {svc_label}",
                "release_badge": f"{svc_label.upper()} · " + ("TODAY" if dias <= 0 else f"{dias}D"),
                "release_note": f"{cuando} · {effective_at.strftime('%d %b')}",
            }]

        items = await hydrate_feed_items(
            self, [m for m, _, _ in candidatas], country, tmdb,
            provider_service=provider_service,
            contributors_fn=_leaving_contrib,
        )
        return FeedSection(id="leaving_soon", title="Leaving Your Services", items=items)

    async def get_upcoming_section(
        self,
        user_id: int,
        db: AsyncSession,
        tmdb: TMDBClient,
        seen_ids: Set[int],
        country: str,
        provider_service: ProviderService = None,
        user_center_vector=None,
        genre_preferences=None,
    ) -> FeedSection:
        """
        Upcoming movies personalized to user taste.
        Shows is_upcoming=True movies filtered by user's dominant genres from clusters.
        """
        from datetime import date
        from sqlalchemy.dialects.postgresql import ARRAY
        from sqlalchemy import cast, String
        today = date.today()

        from services.clustering_service import ClusteringService, guarded_rewatch_bonus
        prefs = genre_preferences if genre_preferences is not None else await ClusteringService.get_user_genre_preferences(user_id, db)
        user_genres = [g for g, _ in prefs[:5]]

        query = (
            select(Movie)
            .where(Movie.is_upcoming.is_(True))
            .where(Movie.tmdb_id.notin_(seen_ids))
            .where(Movie.year.isnot(None))
            # `popularity > 5.0` used to be here. It cut the pool from ~150 to
            # ~40 of the 186 upcoming films and changed nothing on its own —
            # ordering by popularity kept the same top 20 either way (measured).
            # Dropping it is what gives the affinity tail something to pick from.
        )

        if user_genres:
            genre_array = cast(user_genres, ARRAY(String))
            query = query.where(Movie.genres.overlap(genre_array))

        candidates = (await db.execute(query.order_by(desc(Movie.popularity)))).scalars().all()

        # Drop the ones that already came out. `is_upcoming` is cleared by
        # phase 1 of the orchestrator (mark_released_upcoming); when that has not
        # run in a while the flag rots — measured 2026-08-04: 13 of 186 flagged
        # films were already released, the newest metadata refresh was 9 days old
        # and the oldest 5 weeks.
        def _release(m):
            return m.release_date_es or m.release_date_ww
        candidates = [m for m in candidates if not (_release(m) and _release(m) < today)]

        # A radar is two things at once: what is COMING (news, even if it isn't
        # for you) and what is coming FOR YOU. The head used to be the 3 highest
        # TMDB popularity, which is neither: that metric decays daily and ours
        # was 5 weeks stale, one outlier sat 8x above the rest (762.7 vs 95.1),
        # and the three winners had NO announced release date while Spider-Man,
        # out in days, ranked fourth. Sort the head by how SOON it lands — the
        # only thing that puts a film on a radar — and rank the rest by affinity.
        # Undated films (126 of 186) can't be imminent, so they wait in the tail.
        # ...y "más próxima" tiene que significar más próxima AQUÍ. Medido 2026-08-11:
        # ordenando por `_release` (que cae a la fecha mundial) los dos usuarios reales
        # veían la MISMA cabecera — OK! Madam: Bon Voyage, Batwara 1947, Vishwanath &
        # Sons: estrenos regionales indios. El filtro de géneros no los para porque van
        # etiquetados con géneros amplios que solapan con el gusto de cualquiera.
        # De 199 upcoming, 37 tienen fecha española: de sobra para 3 huecos.
        dated = sorted([m for m in candidates if _release(m)], key=_release)
        con_fecha_local = sorted([m for m in candidates if m.release_date_es], key=lambda m: m.release_date_es)
        headlines = con_fecha_local[:RADAR_HEADLINES]
        if len(headlines) < RADAR_HEADLINES:
            # Sin suficientes estrenos locales, se rellena con el orden mundial de antes
            # en vez de dejar huecos: una cabecera corta es peor que una imperfecta.
            ya = {m.tmdb_id for m in headlines}
            headlines += [m for m in dated if m.tmdb_id not in ya][: RADAR_HEADLINES - len(headlines)]
        headline_ids = {m.tmdb_id for m in headlines}
        tail = [m for m in candidates if m.tmdb_id not in headline_ids]
        if tail:
            center = user_center_vector if user_center_vector is not None else await self._user_center_vector(user_id, db)
            if center is not None:
                vecs = await self.qdrant.get_vectors_batch([m.tmdb_id for m in tail])
                if vecs:
                    sims_by_tmdb = batch_cosine_similarities(vecs, center)
                    tail = sorted(
                        tail,
                        key=lambda m: sims_by_tmdb.get(m.tmdb_id, -1.0),
                        reverse=True,
                    )
        candidates = [m for m in (headlines + tail)[:20] if m.tmdb_id not in seen_ids]

        def _upcoming_contrib(movie):
            es_date, us_date = movie.release_date_es, movie.release_date_us
            release_note = None
            if es_date and es_date > today:
                release_badge = f"ES · {es_date.strftime('%d %b').upper()}"
                if us_date and us_date <= today:
                    release_note = "Available now in original version"
            elif us_date and us_date > today:
                release_badge = f"WW · {us_date.strftime('%d %b').upper()}"
            elif us_date and us_date <= today and not es_date:
                release_badge = "OUT · NO ES DATE"
                release_note = "Available in original · Not confirmed for ES"
            else:
                release_badge = "COMING SOON"
            return [{
                "type": "upcoming",
                "label": "Coming soon",
                "release_badge": release_badge,
                "release_note": release_note,
            }]

        items = await hydrate_feed_items(
            self, candidates, country, tmdb,
            provider_service=provider_service,
            contributors_fn=_upcoming_contrib,
            seen_ids=seen_ids,
        )
        if not items:
            return FeedSection(id="upcoming", title="Coming Soon", items=[])
        return FeedSection(id="upcoming", title="On Your Radar", items=items)
