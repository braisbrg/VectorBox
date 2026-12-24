"""The Trident hybrid recommendation service (Vibe, Auteur, Crowd) and person sections."""
import asyncio
from datetime import datetime, timezone
import functools
import hashlib
import json
import logging
import random
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid
import numpy as np
import redis.asyncio as redis
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import AsyncSessionLocal
from models.database import Movie, User, UserRating
from models.schemas import FeedItem, FeedSection
from services.cache_service import acquire_lock, release_lock
from services.clustering_service import ClusteringService, guarded_rewatch_bonus
from services.movie_factory import upcoming_release
from services.movie_service import MovieService
from services.provider_service import ProviderService, provider_names
from services.qdrant_service import QdrantService, cache_ttl
from services.tmdb_client import TMDBClient
from services.user_library import get_excluded_movie_ids, id_not_in, library_rows
from telemetry import get_tracer
from utils.anti_vector import UNSET, most_anti_similar
from utils.decorators import safe_execution
from utils.genre_utils import GENERIC_GENRES
from utils.scoring import batch_cosine_similarities

logger = logging.getLogger(__name__)
_tracer = get_tracer("recommendation_service")

MIN_QUALITY_SCORE = 55
MIN_SIGNAL_C_SCORE = 62
MIN_EMBED_QUALITY_SCORE = 0.35

SIGNAL_C_REQUIRE_GENRE_OVERLAP = True
SIGNAL_C_MAX_SEEDS = 8
SIGNAL_C_PER_SEED_TAKE = 5
SIGNAL_C_RRF_WEIGHT = 0.7
SIGNAL_C_UNRATED_LIKE_RATING = 4.5
SIGNAL_C_LIKED_BOOST = 0.25
SIGNAL_C_RECENCY_HALF_LIFE_DAYS = 1095.0
SIGNAL_C_RECENCY_FLOOR = 0.55
SIGNAL_C_UNKNOWN_DATE_DAYS = 730
AUTEUR_MIN_SCORE = 2.5
AUTEUR_RECENCY_HALF_LIFE_DAYS = 1095.0
AUTEUR_RECENCY_FLOOR = 0.55
AUTEUR_LIKE_BOOST = 0.25
AUTEUR_UNRATED_LIKE_RATING = 4.5
AUTEUR_VIBE_MIN_SIM = 0.65
AUTEUR_VBS_BLEND = 0.65

TRIDENT_QUALITY_FLOOR = 0.65  # Softens quality sigmoid (~1.21x across 62..90)
TRIDENT_MIN_QUALITY_SCORE = 62
ADAPTIVE_MIN_VBS_FLOOR = 45
ADAPTIVE_MIN_VBS_MIN_LOVED = 5
TRIDENT_RRF_K = 20


def compute_adaptive_min_vbs(
    loved_vbs: List[float],
    user_min_vbs: Optional[int] = None,
) -> int:
    """Resolve effective min VBS: explicit user override, or median-derived adaptive floor [45..62]."""
    if user_min_vbs is not None:
        return max(0, min(85, int(user_min_vbs)))
    clean = [float(v) for v in loved_vbs if v is not None]
    if len(clean) < ADAPTIVE_MIN_VBS_MIN_LOVED:
        return TRIDENT_MIN_QUALITY_SCORE
    return min(TRIDENT_MIN_QUALITY_SCORE, max(ADAPTIVE_MIN_VBS_FLOOR, round(float(np.median(clean)))))
SIGNAL_A_AUDIENCE_GATE = {"tmdb": 200, "imdb": 2000, "letterboxd": 1500}
PICKED_FOR_YOU_MAX_PER_DIRECTOR = 1
PICKED_FOR_YOU_MAX_PURE_AUTEUR = 3
PICKED_FOR_YOU_ANCHOR_SLOTS = 3
PICKED_FOR_YOU_ROTATION_POOL = 16

ANTI_VECTOR_DEMOTE_FACTOR = 0.5
ANTI_VECTOR_BATCH_LIMIT = 30


async def resolve_user_min_vbs(db: AsyncSession, user_id: int, user_obj: Optional[User] = None) -> int:
    """Resolve effective min VBS using User.min_vbs override or loved-films median."""
    if user_obj is not None and isinstance(user_obj.min_vbs, int) and not isinstance(user_obj.min_vbs, bool):
        return max(0, min(85, int(user_obj.min_vbs)))
    if user_obj is None:
        raw_rows = (await db.execute(select(User.min_vbs).where(User.id == user_id))).scalars().all()
        raw_min = raw_rows[0] if raw_rows else None
        if isinstance(raw_min, int) and not isinstance(raw_min, bool):
            return max(0, min(85, int(raw_min)))
    vbs_rows = (
        await db.execute(
            select(Movie.vectorbox_score)
            .join(UserRating, Movie.id == UserRating.movie_id)
            .where(
                UserRating.user_id == user_id,
                or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)),
                Movie.vectorbox_score.is_not(None),
            )
        )
    ).scalars().all()
    return compute_adaptive_min_vbs(list(vbs_rows), None)


def _unit_rows(vectors: List[np.ndarray]) -> Tuple[Optional[np.ndarray], List[bool]]:
    mat = np.vstack(vectors)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    valid = norms.squeeze(-1) > 0
    if not np.any(valid):
        return None, [False] * len(vectors)
    return mat[valid] / norms[valid], valid.tolist()


async def _ingest_movie_rs_background(tmdb_id: int) -> None:
    from services.recommendation_engine import _ingest_movie_background
    await _ingest_movie_background(tmdb_id)


def _build_feed_item(
    movie: Movie,
    providers: List[str],
    contributors: List[dict],
    country: str,
) -> FeedItem:
    release = upcoming_release(movie, country)
    return FeedItem(
        id=movie.tmdb_id,
        title=movie.title,
        poster_url=movie.poster_path,
        match_score=None,
        streaming_providers=providers,
        year=movie.year,
        runtime=movie.runtime,
        letterboxd_uri=movie.letterboxd_uri,
        rating=movie.vote_average,
        overview=movie.overview,
        contributors=contributors + [release] if release else contributors,
        vectorbox_score=movie.vectorbox_score,
        imdb_rating=movie.imdb_rating,
        metacritic_rating=movie.metacritic_rating,
        title_es=movie.title_es,
        overview_es=movie.overview_es,
        letterboxd_rating=movie.letterboxd_rating,
        genres=movie.genres or [],
        directors=movie.directors or [],
        backdrop_url=movie.backdrop_path,
    )


class RecommendationService:
    """The Trident Hybrid Recommender System (Signal A Vibe + Signal B Auteur + Signal C Crowd)."""

    def __init__(
        self,
        db: AsyncSession,
        tmdb: TMDBClient = None,
        qdrant: QdrantService = None,
        redis_client: redis.Redis = None,
    ):
        self.db = db
        self.tmdb = tmdb
        self.qdrant = qdrant
        self.redis = redis_client
        self.clustering = ClusteringService(qdrant=qdrant)
        self.movie_service = MovieService(db, tmdb=tmdb)

    async def _resolve_user_min_vbs(self, user_id: int, user_obj: Optional[User] = None) -> int:
        return await resolve_user_min_vbs(self.db, user_id, user_obj)

    @safe_execution(fallback_return=FeedSection(id="picked_for_you", title="Picked For You (Signal Lost)", items=[]))
    async def get_hybrid_picks_section(
        self, user_id: int, country: str, seen_ids: Set[int], provider_service: ProviderService = None,
        background_tasks=None, filters: Dict = None, pool_limit: int = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None,
    ) -> FeedSection:
        """Main entry point for The Trident row."""
        effective_min_vbs = min_vbs if min_vbs is not None else await self._resolve_user_min_vbs(user_id)

        async def measure_signal(name: str, method_name: str, *args, **kwargs):
            t0 = time.time()
            async with AsyncSessionLocal() as session:
                res = await getattr(RecommendationService(db=session, tmdb=self.tmdb, qdrant=self.qdrant, redis_client=self.redis), method_name)(*args, **kwargs)
            logger.info(f"[TRIDENT] Signal {name} took {(time.time() - t0) * 1000:.0f}ms")
            return res

        results = await asyncio.gather(
            measure_signal("A (Vibe)", "get_signal_a_vibe", user_id, exclude_ids=seen_ids, background_tasks=background_tasks, filters=filters, precomputed_anti_vector=precomputed_anti_vector, min_vbs=effective_min_vbs),
            measure_signal("Auteur", "get_signal_b_auteur", user_id, exclude_ids=seen_ids, excluded_movie_ids=excluded_movie_ids, precomputed_anti_vector=precomputed_anti_vector, min_vbs=effective_min_vbs, include_shorts=include_shorts),
            measure_signal("C (Crowd)", "get_signal_c_crowd", user_id, exclude_ids=seen_ids, background_tasks=background_tasks, excluded_movie_ids=excluded_movie_ids, min_vbs=effective_min_vbs),
            return_exceptions=True,
        )
        candidates_lists = [[] if isinstance(r, Exception) else r for r in results]
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                logger.error(f"Signal {['A', 'Auteur', 'C'][i]} failed: {r}")
        signal_a, signal_b, signal_c = candidates_lists
        signal_a_ids = {m.id: 1 / (TRIDENT_RRF_K + i) for i, m in enumerate(signal_a)}
        signal_b_ids = {m.id: 1 / (TRIDENT_RRF_K + i) for i, m in enumerate(signal_b)}
        signal_c_ids = {m.id: SIGNAL_C_RRF_WEIGHT / (TRIDENT_RRF_K + i) for i, m in enumerate(signal_c)}
        rrf_scores = self.reciprocal_rank_fusion([signal_a, signal_b, signal_c], k=TRIDENT_RRF_K, weights=[1.0, 1.0, SIGNAL_C_RRF_WEIGHT])
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rotation_seed = int(hashlib.sha256(f"{user_id}:{day_key}".encode()).hexdigest()[:8], 16)
        candidates_by_id = {m.id: m for lst in candidates_lists for m in lst if getattr(m, "id", None) is not None}
        final_items = await self.hybrid_reranking(
            rrf_scores, country, provider_service,
            signal_a_ids=signal_a_ids, signal_b_ids=signal_b_ids, signal_c_ids=signal_c_ids,
            pool_limit=pool_limit, include_shorts=include_shorts, rotation_seed=rotation_seed,
            min_vbs=effective_min_vbs, movies_by_id=candidates_by_id,
        )
        for item in final_items:
            seen_ids.add(item.id)
        return FeedSection(id="picked_for_you", title="Picked For You", items=final_items)

    async def _load_cached_signal_movies(self, cached_raw: str) -> List[Movie]:
        data = json.loads(cached_raw)
        movie_ids = [item["movie_id"] for item in data]
        if not movie_ids:
            return []
        movies = (await self.db.execute(select(Movie).where(Movie.id.in_(movie_ids)))).scalars().all()
        by_id = {m.id: m for m in movies}
        return [by_id[mid] for mid in movie_ids if mid in by_id]

    async def _get_signal_with_cache_and_lock(
        self, user: User, signal_type: str, params: Dict[str, Any], compute_method
    ) -> List[Movie]:
        """Fetch a signal using Redis cache with atomic SETNX stampede protection."""
        exclude_set = set(params.get("exclude_ids") or ())
        if not self.redis:
            res = await compute_method(user.id, **params)
            return [m for m in res if m.tmdb_id not in exclude_set] if exclude_set else res

        # Exclude transient user-seen sets and request-scoped objects from the cache
        # key so set ordering or a single new watch does not fragment signal_cache.
        _SKIP_HASH_KEYS = {"background_tasks", "exclude_ids", "excluded_movie_ids", "precomputed_anti_vector"}
        serializable = {k: v for k, v in params.items() if k not in _SKIP_HASH_KEYS}
        params_hash = hashlib.md5(json.dumps(serializable, sort_keys=True).encode()).hexdigest()[:12]
        cache_key = f"signal_cache:{user.id}:{signal_type}:{params_hash}"

        def _apply_exclusions(items: List[Movie]) -> List[Movie]:
            return [m for m in items if m.tmdb_id not in exclude_set] if exclude_set else items

        lock_key = f"lock:{cache_key}"
        lock_token = uuid.uuid4().hex
        try:
            cached = await self.redis.get(cache_key)
            locked = not cached and await acquire_lock(self.redis, lock_key, lock_token, ex=30)
        except redis.RedisError as e:
            logger.warning(f"Signal cache unavailable: {e}")
            return _apply_exclusions(await compute_method(user.id, **params))
        if cached:
            return _apply_exclusions(await self._load_cached_signal_movies(cached))
        if locked:
            try:
                result = await compute_method(user.id, **params)
                payload = [{"movie_id": s.id, "score": 1.0} for s in result]
                await self.redis.setex(cache_key, cache_ttl(86400), json.dumps(payload))
                return _apply_exclusions(result)
            finally:
                await release_lock(self.redis, lock_key, lock_token)

        for _ in range(30):
            await asyncio.sleep(0.1)
            cached = await self.redis.get(cache_key)
            if cached:
                return _apply_exclusions(await self._load_cached_signal_movies(cached))
        return _apply_exclusions(await compute_method(user.id, **params))

    async def get_signal_a_vibe(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None, filters: Dict = None,
        precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None,
    ) -> List[Movie]:
        user_obj = await self.db.get(User, user_id)
        if not user_obj:
            return []
        eff_min_vbs = min_vbs if min_vbs is not None else await self._resolve_user_min_vbs(user_id, user_obj)
        params = {"exclude_ids": list(exclude_ids), "background_tasks": background_tasks, "precomputed_anti_vector": precomputed_anti_vector, "min_vbs": eff_min_vbs}
        if filters:
            params["filters"] = filters
        return await self._get_signal_with_cache_and_lock(user_obj, "vibe", params, self._compute_vibe_signal_raw)

    async def _get_anti_vector(self, user_id: int) -> Optional[List[float]]:
        from utils.anti_vector import compute_anti_vector
        return await compute_anti_vector(user_id, self.db, self.qdrant)

    async def _anti_vector_cosines(
        self, tmdb_ids: List[int], anti_vector: Optional[List[float]]
    ) -> Dict[int, float]:
        """Compute cosine similarity of each tmdb_id against `anti_vector`."""
        if anti_vector is None or len(anti_vector) == 0 or not tmdb_ids:
            return {}
        vectors_map = await self.qdrant.get_vectors_batch(tmdb_ids)
        return batch_cosine_similarities(vectors_map, anti_vector)

    async def _filter_by_anti_vector(
        self, items: List[Tuple[Movie, str]], anti_vector: Optional[List[float]], drop_threshold: float = 0.75
    ) -> Tuple[List[Tuple[Movie, str]], int]:
        cos_by_id = await self._anti_vector_cosines([m.tmdb_id for m, _ in items], anti_vector)
        if not cos_by_id:
            return items, 0
        kept = [(m, lbl) for m, lbl in items if cos_by_id.get(m.tmdb_id, 0.0) <= drop_threshold]
        return kept, len(items) - len(kept)

    async def _get_distinctive_user_genres(self, user_id: int) -> Set[str]:
        from utils.genre_utils import get_distinctive_user_genres
        return await get_distinctive_user_genres(user_id, self.db)

    async def _compute_vibe_signal_raw(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None, filters: Dict = None,
        precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None,
    ) -> List[Movie]:
        eff_min_vbs = min_vbs if min_vbs is not None else TRIDENT_MIN_QUALITY_SCORE
        base_filters = {} if (filters and "min_vote_count" in filters) else {"min_audience_gate": SIGNAL_A_AUDIENCE_GATE}
        if not (filters and "min_vectorbox_score" in filters):
            base_filters["min_vectorbox_score"] = float(eff_min_vbs)
        raw_recs = await self.clustering.get_user_centric_recommendations(
            user_id=user_id, db=self.db, filters={**base_filters, **(filters or {})}, limit=50, background_tasks=background_tasks,
        )
        anti_vector = precomputed_anti_vector if precomputed_anti_vector is not UNSET else await self._get_anti_vector(user_id)
        if anti_vector is not None and len(anti_vector) > 0 and raw_recs:
            head, tail = raw_recs[:ANTI_VECTOR_BATCH_LIMIT], raw_recs[ANTI_VECTOR_BATCH_LIMIT:]
            if cos_by_id := await self._anti_vector_cosines([r["movie_id"] for r in head], anti_vector):
                penalized = most_anti_similar(cos_by_id)
                head = sorted(
                    ({**r, "score": r.get("score", 1.0) * ANTI_VECTOR_DEMOTE_FACTOR} if r["movie_id"] in penalized else r for r in head),
                    key=lambda x: x.get("score", 0.0), reverse=True,
                )
                raw_recs = head + tail
        tmdb_ids = [r["movie_id"] for r in raw_recs if r["movie_id"] not in exclude_ids]
        if not tmdb_ids:
            return []
        movies = (await self.db.execute(select(Movie).where(Movie.tmdb_id.in_(tmdb_ids), Movie.vectorbox_score >= eff_min_vbs))).scalars().all()
        movies_map = {m.tmdb_id: m for m in movies}
        ordered = [movies_map[tid] for tid in tmdb_ids if tid in movies_map]
        if distinctive := await self._get_distinctive_user_genres(user_id):
            ordered = [m for m in ordered if not (mg := set(m.genres or [])) or (mg & distinctive) or not (mg - GENERIC_GENRES)]
        return [m for m in ordered if m.embedding_quality_score is None or m.embedding_quality_score >= MIN_EMBED_QUALITY_SCORE]

    async def get_signal_b_auteur(
        self, user_id: int, exclude_ids: Set[int], excluded_movie_ids: Optional[Set[int]] = None,
        precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None, include_shorts: bool = False,
    ) -> List[Movie]:
        with _tracer.start_as_current_span("trident.signal_b.auteur") as span:
            span.set_attribute("user_id", user_id)
            user_obj = await self.db.get(User, user_id)
            if not user_obj:
                return []
            eff_min_vbs = min_vbs if min_vbs is not None else await self._resolve_user_min_vbs(user_id, user_obj)
            params = {"exclude_ids": list(exclude_ids), "excluded_movie_ids": excluded_movie_ids, "precomputed_anti_vector": precomputed_anti_vector, "min_vbs": eff_min_vbs, "include_shorts": include_shorts}
            return await self._get_signal_with_cache_and_lock(user_obj, "auteur", params, self._compute_auteur_signal_raw)

    async def _compute_person_scores(
        self, user_id: int, *, attr: str, min_rating: float = 3.0, slice_len: Optional[int] = None,
    ) -> Dict[str, float]:
        """Weighted person affinity with floored 1095d decay, like boost, and per-franchise attenuation."""
        from services.recommendation_engine import _director_weight
        rows = (await self.db.execute(
            library_rows(getattr(Movie, attr), Movie.collection_id)
            .where(UserRating.user_id == user_id, or_(UserRating.rating >= min_rating, UserRating.is_liked.is_(True)))
        )).all()
        if not rows:
            return {}
        now = datetime.now(timezone.utc)
        def _row_decay(wd: Optional[datetime]) -> Optional[float]:
            if wd is None:
                return None
            days_ago = max(0, (now - (wd.replace(tzinfo=timezone.utc) if wd.tzinfo is None else wd)).days)
            return max(AUTEUR_RECENCY_FLOOR, 0.5 ** (days_ago / AUTEUR_RECENCY_HALF_LIFE_DAYS))
        dated_decays = [d for ur, _ in rows if (d := _row_decay(ur.watched_date)) is not None]
        neutral_decay = float(np.median(dated_decays)) if dated_decays else 0.75
        scores: Dict[str, float] = {}
        franchise_contribs: Dict[Tuple[str, int], List[float]] = {}
        for ur, movie in rows:
            names = (getattr(movie, attr) or [])[:slice_len] if slice_len else (getattr(movie, attr) or [])
            if not names:
                continue
            base_w = (_director_weight(AUTEUR_UNRATED_LIKE_RATING) if ur.is_liked else 0.0) if ur.rating is None else (_director_weight(ur.rating) + (AUTEUR_LIKE_BOOST if ur.is_liked else 0.0))
            base_w *= 1.0 + guarded_rewatch_bonus(ur.rating, bool(ur.is_liked), getattr(ur, "watch_count", 1), step=0.12, cap=0.25)
            if base_w <= 0:
                continue
            decay = _row_decay(ur.watched_date)
            contrib = base_w * (neutral_decay if decay is None else decay)
            cid = getattr(movie, "collection_id", None)
            for name in names:
                if cid is not None:
                    franchise_contribs.setdefault((name, cid), []).append(contrib)
                else:
                    scores[name] = scores.get(name, 0.0) + contrib
        # Attenuate repeated entries within the same franchise (1.0, 0.5, 0.25...).
        for (name, _), vals in franchise_contribs.items():
            vals.sort(reverse=True)
            scores[name] = scores.get(name, 0.0) + sum(v * (0.5 ** idx) for idx, v in enumerate(vals))
        return scores

    async def _compute_director_scores(self, user_id: int) -> Dict[str, float]:
        return await self._compute_person_scores(user_id, attr="directors", min_rating=3.0)

    async def _compute_auteur_signal_raw(
        self, user_id: int, exclude_ids: Set[int], excluded_movie_ids: Optional[Set[int]] = None,
        precomputed_anti_vector=UNSET, min_vbs: Optional[int] = None, include_shorts: bool = False,
    ) -> List[Movie]:
        from services.recommendation_engine import movie_quality_gate
        eff_min_vbs = min_vbs if min_vbs is not None else TRIDENT_MIN_QUALITY_SCORE
        auteur_vbs_clause = Movie.vectorbox_score > 70 if eff_min_vbs >= TRIDENT_MIN_QUALITY_SCORE else Movie.vectorbox_score >= min(70, eff_min_vbs + 8)
        director_scores = await self._compute_director_scores(user_id)
        top_directors = [n for n, s in sorted(director_scores.items(), key=lambda x: x[1], reverse=True) if s >= AUTEUR_MIN_SCORE][:5]
        if not top_directors:
            return []
        candidates = (await self.db.execute(
            select(Movie).where(*movie_quality_gate(include_shorts=include_shorts), Movie.has_enriched_embedding.is_(True), auteur_vbs_clause, Movie.directors.overlap(top_directors))
            .order_by(Movie.vectorbox_score.desc().nullslast()).limit(100)
        )).scalars().all()
        excluded_internal = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(self.db, user_id)
        filtered = [m for m in candidates if m.tmdb_id not in exclude_ids and m.id not in excluded_internal]
        if not filtered or self.qdrant is None:
            return filtered[:50]
        fav_tids = (await self.db.execute(
            select(Movie.tmdb_id).join(UserRating, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
            .order_by(UserRating.rating.desc().nullslast(), UserRating.is_liked.desc().nullslast()).limit(100)
        )).scalars().all()
        batch_tids = list(dict.fromkeys([m.tmdb_id for m in filtered if m.tmdb_id] + [t for t in fav_tids if t]))
        vecs_map = await self.qdrant.get_vectors_batch(batch_tids) if batch_tids else {}
        fav_vecs = [np.asarray(vecs_map[t], dtype=np.float64) for t in fav_tids if t in vecs_map]
        max_sim_by_tid: Dict[int, float] = {}
        if len(fav_vecs) >= 5:
            fav_unit, _ = _unit_rows(fav_vecs)
            cands_with_vec = [(m.tmdb_id, np.asarray(vecs_map[m.tmdb_id], dtype=np.float64)) for m in filtered if m.tmdb_id in vecs_map]
            if fav_unit is not None and cands_with_vec:
                c_unit, c_valid = _unit_rows([v for _, v in cands_with_vec])
                if c_unit is not None:
                    sims = (c_unit @ fav_unit.T).max(axis=1)
                    valid_tids = [t for (t, _), ok in zip(cands_with_vec, c_valid) if ok]
                    max_sim_by_tid = {t: float(s) for t, s in zip(valid_tids, sims)}
        if max_sim_by_tid and len(on_vibe := [m for m in filtered if max_sim_by_tid.get(m.tmdb_id, 1.0) >= AUTEUR_VIBE_MIN_SIM]) >= 3:
            filtered = on_vibe
        anti_vector = precomputed_anti_vector if precomputed_anti_vector is not UNSET else await self._get_anti_vector(user_id)
        penalized_tids = set(most_anti_similar(batch_cosine_similarities(
            {m.tmdb_id: vecs_map[m.tmdb_id] for m in filtered if m.tmdb_id in vecs_map}, anti_vector
        ))) if (anti_vector is not None and len(anti_vector) > 0 and filtered) else set()
        def _auteur_rank_key(m: Movie) -> float:
            score = ((m.vectorbox_score or 70.0) / 100.0) * AUTEUR_VBS_BLEND + (max_sim_by_tid.get(m.tmdb_id, 0.72) if max_sim_by_tid else 0.72) * (1.0 - AUTEUR_VBS_BLEND)
            return score * ANTI_VECTOR_DEMOTE_FACTOR if m.tmdb_id in penalized_tids else score
        return sorted(filtered, key=_auteur_rank_key, reverse=True)[:50]

    async def get_signal_c_crowd(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None,
        excluded_movie_ids: Optional[Set[int]] = None, min_vbs: Optional[int] = None,
    ) -> List[Movie]:
        user_obj = await self.db.get(User, user_id)
        if not user_obj:
            return []
        eff_min_vbs = min_vbs if min_vbs is not None else await self._resolve_user_min_vbs(user_id, user_obj)
        params = {"exclude_ids": list(exclude_ids), "background_tasks": background_tasks, "excluded_movie_ids": excluded_movie_ids, "min_vbs": eff_min_vbs}
        return await self._get_signal_with_cache_and_lock(user_obj, "crowd", params, self._compute_crowd_signal_raw)

    @staticmethod
    def _select_signal_c_seeds(rows: List[Tuple[Movie, UserRating]], *, now: Optional[datetime] = None, limit: int = SIGNAL_C_MAX_SEEDS) -> List[Movie]:
        """Rank Signal C seeds with theoretical 4.5★ for unrated likes, +0.25 like boost, and recency."""
        ref_now = now or datetime.now(timezone.utc)
        def _sort_key(pair: Tuple[Movie, UserRating]) -> Tuple[float, float, float]:
            _, ur = pair
            base = (SIGNAL_C_UNRATED_LIKE_RATING if ur.is_liked else 0.0) if ur.rating is None else (float(ur.rating) + (SIGNAL_C_LIKED_BOOST if ur.is_liked else 0.0))
            base += guarded_rewatch_bonus(ur.rating, bool(ur.is_liked), getattr(ur, "watch_count", 1), step=0.10, cap=0.20)
            wd = ur.watched_date
            if wd is not None:
                wd = wd.replace(tzinfo=timezone.utc) if wd.tzinfo is None else wd
                days_ago, wd_ts = max(0, (ref_now - wd).days), wd.timestamp()
            else:
                days_ago, wd_ts = SIGNAL_C_UNKNOWN_DATE_DAYS, 0.0
            return (base * max(SIGNAL_C_RECENCY_FLOOR, 0.5 ** (days_ago / SIGNAL_C_RECENCY_HALF_LIFE_DAYS)), wd_ts, base)
        return [m for m, _ in sorted(rows, key=_sort_key, reverse=True)[:limit]]

    async def _compute_crowd_signal_raw(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None,
        excluded_movie_ids: Optional[Set[int]] = None, min_vbs: Optional[int] = None,
    ) -> List[Movie]:
        if not self.tmdb:
            return []
        seed_rows = (await self.db.execute(
            library_rows(Movie.tmdb_id, Movie.genres)
            .where(UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
        )).all()
        seeds = self._select_signal_c_seeds([(m, ur) for ur, m in seed_rows])
        if not seeds:
            return []
        seed_tids = [s.tmdb_id for s in seeds]
        seed_genres_by_tmdb = {s.tmdb_id: set(s.genres or []) for s in seeds}
        in_tx = getattr(self.db, "in_transaction", None)
        if callable(in_tx) and in_tx() is True:
            await self.db.rollback()
        all_tmdb_ids, candidate_to_seeds = [], {}
        results = await asyncio.gather(*[self.tmdb.get_movie_recommendations(tid) for tid in seed_tids], return_exceptions=True)
        for seed_tid, related in zip(seed_tids, results):
            if isinstance(related, Exception):
                continue
            kept = 0
            for r in related or []:
                tid = r.get("id")
                if not tid or tid in exclude_ids:
                    continue
                all_tmdb_ids.append(tid)
                candidate_to_seeds.setdefault(tid, set()).add(seed_tid)
                kept += 1
                if kept >= SIGNAL_C_PER_SEED_TAKE:
                    break
        if not all_tmdb_ids:
            return []
        existing_all = (await self.db.execute(select(Movie).where(Movie.tmdb_id.in_(all_tmdb_ids)))).scalars().all()
        existing_tmdb_ids = {m.tmdb_id for m in existing_all}
        existing_movies = [m for m in existing_all if m.has_enriched_embedding]
        if background_tasks:
            for tid in [tid for tid in all_tmdb_ids if tid not in existing_tmdb_ids][:5]:
                background_tasks.add_task(_ingest_movie_rs_background, tid)
        cross_val_pass: Optional[Set[int]] = None
        if SIGNAL_C_REQUIRE_GENRE_OVERLAP:
            cross_val_pass = set()
            for m in existing_movies:
                cg = set(m.genres or [])
                if any(
                    stid in seed_genres_by_tmdb and (not seed_genres_by_tmdb[stid] or not cg or (seed_genres_by_tmdb[stid] & cg))
                    for stid in candidate_to_seeds.get(m.tmdb_id, set())
                ):
                    cross_val_pass.add(m.tmdb_id)
        rejected_internal = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(self.db, user_id)
        floor = min_vbs if min_vbs is not None else MIN_SIGNAL_C_SCORE
        seen_local, unique = set(), []
        for m in existing_movies:
            if m.id in seen_local or m.tmdb_id in exclude_ids or m.id in rejected_internal:
                continue
            if (cross_val_pass is not None and m.tmdb_id not in cross_val_pass) or (m.vectorbox_score or 0) < floor:
                continue
            unique.append(m)
            seen_local.add(m.id)
        return unique

    def reciprocal_rank_fusion(
        self, candidate_lists: List[List[Movie]], k=60, weights: List[float] = None
    ) -> Dict[int, float]:
        """Merge ranked Movie lists with RRF (score = sum(weight / (k + rank)))."""
        scores: Dict[int, float] = {}
        for i, lst in enumerate(candidate_lists):
            w = weights[i] if weights else 1.0
            for rank, movie in enumerate(lst):
                scores[movie.id] = scores.get(movie.id, 0.0) + w / (k + rank)
        return scores

    async def hybrid_reranking(
        self, rrf_scores: Dict[int, float], country: str, provider_service: ProviderService,
        signal_a_ids: Dict[int, float] = None, signal_b_ids: Dict[int, float] = None,
        signal_c_ids: Dict[int, float] = None, pool_limit: int = None, include_shorts: bool = False,
        rotation_seed: Optional[int] = None, min_vbs: Optional[int] = None,
        movies_by_id: Optional[Dict[int, Movie]] = None,
    ) -> List[FeedItem]:
        from services.recommendation_engine import movie_quality_gate

        def build_contributors(movie_id: int) -> List[dict]:
            raw = [
                (t, lbl, s) for t, lbl, s in (
                    ("vibe", "Semantic Match", (signal_a_ids or {}).get(movie_id)),
                    ("auteur", "Director/Actor You Follow", (signal_b_ids or {}).get(movie_id)),
                    ("crowd", "Crowd Signal", (signal_c_ids or {}).get(movie_id)),
                ) if s is not None
            ]
            total = sum(s for _, _, s in raw)
            return sorted([{"type": t, "label": lbl, "score": round(s / total, 3)} for t, lbl, s in raw], key=lambda x: x["score"], reverse=True) if raw else []

        if not rrf_scores:
            return []
        preloaded = dict(movies_by_id) if movies_by_id else {}
        if preloaded:
            # Enforce full movie_quality_gate() on preloaded Signal A/C/cache rows (missing_ids query applies it in SQL).
            preloaded = {
                mid: m for mid, m in preloaded.items()
                if not bool(m.is_excluded) and not bool(m.is_adult) and not bool(m.is_upcoming)
                and m.year is not None and (m.vote_count or 0) >= 10 and m.vectorbox_score is not None
            }
        candidates_by_id = preloaded
        if missing_ids := [mid for mid in rrf_scores if mid not in candidates_by_id and mid not in (movies_by_id or {})]:
            for m in (await self.db.execute(select(Movie).where(Movie.id.in_(missing_ids), *movie_quality_gate(include_shorts)))).scalars().all():
                candidates_by_id[m.id] = m
        movies = [candidates_by_id[mid] for mid in rrf_scores if mid in candidates_by_id]
        if include_shorts is False:
            movies = [m for m in movies if m.runtime is None or m.runtime <= 0 or m.runtime > 40]
        eff_floor = min_vbs if min_vbs is not None else TRIDENT_MIN_QUALITY_SCORE
        movies = [m for m in movies if (m.vectorbox_score or 0) >= eff_floor]
        scored_rows = [
            (m, rrf_scores.get(m.id, 0) * (TRIDENT_QUALITY_FLOOR + (1.0 - TRIDENT_QUALITY_FLOOR) * self.clustering.calculate_quality_weight(m.vectorbox_score or 50)))
            for m in movies
        ]
        scale = max((s for _, s in scored_rows), default=0.0) or 1.0
        candidates = sorted(({"movie": m, "movie_id": m.id, "score": raw_score / scale} for m, raw_score in scored_rows), key=lambda x: x["score"], reverse=True)

        # Anti-monopoly (R2): max 1 film/director + max 3 pure-auteur in Picked For You
        director_count: Dict[str, int] = {}
        pure_auteur_count = 0
        filtered_candidates = []
        a_set = signal_a_ids or {}
        b_set = signal_b_ids or {}
        c_set = signal_c_ids or {}
        for c in candidates:
            dirs = c["movie"].directors or []
            if any(director_count.get(d, 0) >= PICKED_FOR_YOU_MAX_PER_DIRECTOR for d in dirs):
                continue
            mid = c["movie_id"]
            is_pure_auteur = b_set and (mid in b_set) and (mid not in a_set) and (mid not in c_set)
            if is_pure_auteur and pure_auteur_count >= PICKED_FOR_YOU_MAX_PURE_AUTEUR:
                continue
            filtered_candidates.append(c)
            if is_pure_auteur:
                pure_auteur_count += 1
            for d in dirs:
                director_count[d] = director_count.get(d, 0) + 1
        candidates = filtered_candidates

        top_candidates = candidates[:20]
        raw_vectors = await self.qdrant.get_vectors_batch([c["movie"].tmdb_id for c in top_candidates])
        tmdb_to_internal = {c["movie"].tmdb_id: c["movie"].id for c in top_candidates}
        vectors_map = {tmdb_to_internal[tid]: np.array(v) for tid, v in raw_vectors.items() if tid in tmdb_to_internal}
        mmr_candidates = [c for c in top_candidates if tmdb_to_internal.get(c["movie"].tmdb_id) in vectors_map]

        target_mmr_limit = PICKED_FOR_YOU_ROTATION_POOL if (rotation_seed is not None and not pool_limit) else 10
        if len(mmr_candidates) < 3:
            final_list = top_candidates[:target_mmr_limit]
        else:
            try:
                mmr_func = functools.partial(
                    self.clustering.mmr_rerank, mmr_candidates, vectors_map, target_mmr_limit, 0.7
                )
                final_list = await asyncio.get_running_loop().run_in_executor(None, mmr_func)
            except Exception as e:
                logger.error(f"[Trident] MMR failed, falling back to collection dedup: {e}")
                seen_cols: set = set()
                final_list = []
                for c in candidates:
                    cid = c["movie"].collection_id
                    if cid and cid in seen_cols:
                        continue
                    if cid:
                        seen_cols.add(cid)
                    final_list.append(c)
                    if len(final_list) >= target_mmr_limit:
                        break

        if rotation_seed is not None and not pool_limit and len(final_list) > 10:
            anchors = final_list[:PICKED_FOR_YOU_ANCHOR_SLOTS]
            tail = final_list[PICKED_FOR_YOU_ANCHOR_SLOTS:PICKED_FOR_YOU_ROTATION_POOL]
            need = min(10 - len(anchors), len(tail))
            rng = random.Random(rotation_seed)
            avail = list(range(len(tail)))
            avail_w = [max(0.25, 1.0 - (idx / max(len(tail), 1)) * 0.65) for idx in range(len(tail))]
            chosen = []
            for _ in range(need):
                pick = rng.choices(range(len(avail)), weights=avail_w, k=1)[0]
                chosen.append(tail[avail.pop(pick)])
                avail_w.pop(pick)
            final_list = list(anchors) + chosen
        else:
            final_list = list(final_list[:10])

        if pool_limit and len(final_list) < pool_limit:
            picked_ids = {c["movie_id"] for c in final_list}
            final_list = list(final_list) + [c for c in candidates if c["movie_id"] not in picked_ids][: pool_limit - len(final_list)]

        providers_map = (
            await provider_service.get_providers_batch([item["movie"].id for item in final_list], country)
            if provider_service and final_list
            else {}
        )
        return [
            _build_feed_item(
                item["movie"],
                provider_names(providers_map.get(item["movie"].id)),
                build_contributors(item["movie"].id),
                country,
            )
            for item in final_list
        ]

    async def _hydrate_person_items(
        self,
        movies_with_names: List[Tuple[Movie, str]],
        provider_service: Optional[ProviderService],
        country: str,
        contrib_type: str,
        contrib_key: str,
        label_prefix: str,
        seen_ids: Set[int],
    ) -> List[FeedItem]:
        providers_map = (
            await provider_service.get_providers_batch([m.id for m, _ in movies_with_names], country)
            if provider_service else {}
        )
        items: List[FeedItem] = []
        for m, name in movies_with_names:
            items.append(_build_feed_item(
                m,
                provider_names(providers_map.get(m.id)),
                [{"type": contrib_type, "label": f"{label_prefix}: {name}", contrib_key: name}],
                country,
            ))
            seen_ids.add(m.tmdb_id)
        return items

    @safe_execution(fallback_return=FeedSection(id="auteur", title="From Your Favorite Directors", items=[]))
    async def get_auteur_section(
        self, user_id: int, country: str, seen_ids: Set[int],
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, precomputed_anti_vector=UNSET,
    ) -> FeedSection:
        from services.recommendation_engine import (
            FILTERED_PERSON_FALLBACK_DEPTH, PERSON_FALLBACK_DEPTH, apply_rail_filters, movie_quality_gate,
        )

        gate = movie_quality_gate(include_shorts)
        director_scores = await self._compute_director_scores(user_id)
        top_directors = [n for n, s in sorted(director_scores.items(), key=lambda x: x[1], reverse=True) if s >= 2.0][:3]
        if not top_directors:
            return FeedSection(id="auteur", title="From Your Favorite Directors", items=[])

        excluded_internal = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(self.db, user_id)
        all_items: List[Tuple[Movie, str]] = []
        seen_local: Set[int] = set()
        directors_used: List[str] = []

        async def _collect_batch(names: List[str], per_cap: int, total_cap: int):
            if not names:
                return
            stmt = apply_rail_filters(
                select(Movie)
                .where(
                    *gate,
                    Movie.directors.overlap(names),
                    id_not_in(Movie.id, excluded_internal | seen_local),
                )
                .where(Movie.vectorbox_score >= 60, Movie.vote_count >= 50, Movie.year.isnot(None))
                .order_by(desc(Movie.vectorbox_score))
                .limit(max(60, len(names) * 25)),
                filters,
            )
            pool = (await self.db.execute(stmt)).scalars().all()
            for name in names:
                if len(all_items) >= total_cap:
                    break
                added = 0
                for movie in pool:
                    if added >= per_cap or len(all_items) >= total_cap:
                        break
                    if name not in (movie.directors or ()):
                        continue
                    if movie.tmdb_id in seen_ids or movie.id in seen_local:
                        continue
                    all_items.append((movie, name))
                    seen_local.add(movie.id)
                    added += 1
                if added and name not in directors_used:
                    directors_used.append(name)

        await _collect_batch(top_directors, per_cap=7, total_cap=21)

        if len(directors_used) < 3 or (filters and len(all_items) < 9):
            depth = FILTERED_PERSON_FALLBACK_DEPTH if filters else PERSON_FALLBACK_DEPTH
            extended = [
                n for n, s in sorted(director_scores.items(), key=lambda x: x[1], reverse=True)
                if s >= 1.5 and n not in top_directors
            ][:depth]
            await _collect_batch(extended, per_cap=7, total_cap=21)

        anti_vec = precomputed_anti_vector if precomputed_anti_vector is not UNSET else await self._get_anti_vector(user_id)
        all_items, _ = await self._filter_by_anti_vector(all_items, anti_vec)
        if not all_items:
            return FeedSection(id="auteur", title="From Your Favorite Directors", items=[])

        if len(directors_used) == 1:
            title = f"Because You Love {directors_used[0]}"
        elif len(directors_used) == 2:
            title = f"Because You Love {directors_used[0]} & {directors_used[1]}"
        elif len(directors_used) >= 3:
            title = f"Because You Love {directors_used[0]}, {directors_used[1]} & More"
        else:
            title = "From Your Favorite Directors"

        items = await self._hydrate_person_items(
            all_items[:21], provider_service, country, "auteur", "director", "Director you follow", seen_ids
        )
        return FeedSection(id="auteur", title=title, items=items)

    @safe_execution(fallback_return=FeedSection(id="cult_actor", title="With Your Favorite Actors", items=[]))
    async def get_cult_actor_section(
        self, user_id: int, country: str, seen_ids: Set[int],
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
        excluded_movie_ids: Optional[Set[int]] = None, precomputed_anti_vector=UNSET,
    ) -> FeedSection:
        from services.recommendation_engine import (
            FILTERED_PERSON_FALLBACK_DEPTH, PERSON_FALLBACK_DEPTH, apply_rail_filters, movie_quality_gate,
        )

        gate = movie_quality_gate(include_shorts)
        actor_scores = await self._compute_person_scores(user_id, attr="cast", min_rating=3.5, slice_len=3)
        if not actor_scores:
            return FeedSection(id="cult_actor", title="With Your Favorite Actors", items=[])

        ranked_actors = sorted(actor_scores.items(), key=lambda x: x[1], reverse=True)
        top_actors = [name for name, _ in ranked_actors[:3]]
        excluded_internal = excluded_movie_ids if excluded_movie_ids is not None else await get_excluded_movie_ids(self.db, user_id)
        all_items: List[Tuple[Movie, str]] = []
        seen_local: Set[int] = set()

        async def _assign_cohort(names: List[str], limit_mult: int, overall_cap: Optional[int] = None):
            if not names:
                return
            priority = {name: idx for idx, name in enumerate(names)}
            per_actor: Dict[str, int] = {n: 0 for n in names}
            stmt = apply_rail_filters(
                select(Movie)
                # In a documentary the actor narrates or is the subject: that is not a performance to follow.
                .where(*gate, Movie.cast.overlap(names), ~Movie.genres.any("Documentary"), id_not_in(Movie.id, excluded_internal))
                .where(Movie.vectorbox_score >= 60, Movie.vote_count >= 50, Movie.year.isnot(None))
                .order_by(desc(Movie.vectorbox_score))
                .limit(limit_mult * len(names)),
                filters,
            )
            for movie in (await self.db.execute(stmt)).scalars().all():
                if overall_cap and len(all_items) >= overall_cap:
                    break
                if movie.tmdb_id in seen_ids or movie.id in seen_local:
                    continue
                match = min(
                    (a for a in (movie.cast or [])[:3] if a in priority and per_actor[a] < 3),
                    key=lambda a: priority[a],
                    default=None,
                )
                if match is None:
                    continue
                all_items.append((movie, match))
                seen_local.add(movie.id)
                per_actor[match] += 1

        await _assign_cohort(top_actors, limit_mult=8)
        if len(all_items) < 9:
            depth = FILTERED_PERSON_FALLBACK_DEPTH if filters else PERSON_FALLBACK_DEPTH
            extended = [n for n, s in ranked_actors if s >= 1.5 and n not in set(top_actors)][:depth]
            await _assign_cohort(extended, limit_mult=5, overall_cap=9)

        anti_vec = precomputed_anti_vector if precomputed_anti_vector is not UNSET else await self._get_anti_vector(user_id)
        all_items, _ = await self._filter_by_anti_vector(all_items, anti_vec)
        if not all_items:
            return FeedSection(id="cult_actor", title="With Your Favorite Actors", items=[])

        items = await self._hydrate_person_items(
            all_items[:9], provider_service, country, "cult_actor", "actor", "Actor you follow", seen_ids
        )
        return FeedSection(id="cult_actor", title="With Your Favorite Actors", items=items)

    async def close(self):
        """Cleanup owned MovieService resources without closing injected TMDB singleton."""
        if self.movie_service:
            await self.movie_service.close()
