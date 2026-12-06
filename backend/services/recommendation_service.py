"""The Trident hybrid recommendation service (Vibe, Auteur, Crowd) and person sections."""
import asyncio
from datetime import datetime, timezone
import functools
import hashlib
import json
import logging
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
from services.clustering_service import ClusteringService
from services.movie_service import MovieService
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient
from services.user_library import get_excluded_movie_ids
from telemetry import get_tracer
from utils.anti_vector import most_anti_similar
from utils.decorators import safe_execution

logger = logging.getLogger(__name__)
_tracer = get_tracer("recommendation_service")

MIN_QUALITY_SCORE = 55
MIN_SIGNAL_C_SCORE = 62
MIN_EMBED_QUALITY_SCORE = 0.35

SIGNAL_C_REQUIRE_GENRE_OVERLAP = True
SIGNAL_C_MAX_SEEDS = 8
SIGNAL_C_PER_SEED_TAKE = 5
SIGNAL_C_RRF_WEIGHT = 0.7
AUTEUR_MIN_SCORE = 2.5

GENERIC_GENRES = {"Action", "Drama", "Comedy", "Adventure", "Thriller"}
ANTI_VECTOR_DEMOTE_FACTOR = 0.5
ANTI_VECTOR_BATCH_LIMIT = 30


async def _ingest_movie_rs_background(tmdb_id: int) -> None:
    """Ingest a missing movie in the background using an isolated session."""
    from dependencies import get_tmdb_client

    tmdb = await get_tmdb_client()
    async with AsyncSessionLocal() as session:
        movie_service = MovieService(session, tmdb=tmdb)
        try:
            await movie_service.get_or_create_movie(tmdb_id)
            await session.commit()
        except Exception as e:
            logger.error(f"Background ingest failed for tmdb_id={tmdb_id}: {e}")
        finally:
            await movie_service.close()


def _build_feed_item(
    movie: Movie,
    providers: List[str],
    contributors: List[dict],
    *,
    full_metadata: bool = False,
) -> FeedItem:
    return FeedItem(
        id=movie.tmdb_id,
        title=movie.title,
        poster_url=movie.poster_path,
        match_score=None,
        streaming_providers=list(set(providers)) if full_metadata else providers,
        year=movie.year,
        runtime=movie.runtime,
        letterboxd_uri=movie.letterboxd_uri if full_metadata else None,
        rating=movie.vote_average if full_metadata else None,
        overview=movie.overview,
        contributors=contributors,
        vectorbox_score=movie.vectorbox_score,
        imdb_rating=movie.imdb_rating if full_metadata else None,
        metacritic_rating=movie.metacritic_rating if full_metadata else None,
        title_es=movie.title_es if full_metadata else None,
        overview_es=movie.overview_es if full_metadata else None,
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

    @safe_execution(fallback_return=FeedSection(id="picked_for_you", title="Picked For You (Signal Lost)", items=[]))
    async def get_hybrid_picks_section(
        self,
        user_id: int,
        country: str,
        seen_ids: Set[int],
        provider_service: ProviderService = None,
        background_tasks=None,
        filters: Dict = None,
        pool_limit: int = None,
        include_shorts: bool = False,
    ) -> FeedSection:
        """Main entry point for The Trident row."""
        async def measure_signal(name: str, method_name: str, *args, **kwargs):
            t0 = time.time()
            async with AsyncSessionLocal() as session:
                isolated = RecommendationService(db=session, tmdb=self.tmdb, qdrant=self.qdrant, redis_client=self.redis)
                res = await getattr(isolated, method_name)(*args, **kwargs)
            logger.info(f"[TRIDENT] Signal {name} took {(time.time() - t0) * 1000:.0f}ms")
            return res

        results = await asyncio.gather(
            measure_signal("A (Vibe)", "get_signal_a_vibe", user_id, exclude_ids=seen_ids, background_tasks=background_tasks, filters=filters),
            measure_signal("Auteur", "get_signal_b_auteur", user_id, exclude_ids=seen_ids),
            measure_signal("C (Crowd)", "get_signal_c_crowd", user_id, exclude_ids=seen_ids, background_tasks=background_tasks),
            return_exceptions=True,
        )

        candidates_lists = []
        for i, res in enumerate(results):
            if isinstance(res, Exception):
                logger.error(f"Signal {['A', 'Auteur', 'C'][i]} failed: {res}")
                candidates_lists.append([])
            else:
                candidates_lists.append(res)
        signal_a, signal_b, signal_c = candidates_lists

        signal_a_ids = {m.id: 1 / (60 + i) for i, m in enumerate(signal_a)}
        signal_b_ids = {m.id: 1 / (60 + i) for i, m in enumerate(signal_b)}
        signal_c_ids = {m.id: SIGNAL_C_RRF_WEIGHT / (60 + i) for i, m in enumerate(signal_c)}

        rrf_scores = self.reciprocal_rank_fusion([signal_a, signal_b, signal_c], weights=[1.0, 1.0, SIGNAL_C_RRF_WEIGHT])
        final_items = await self.hybrid_reranking(
            rrf_scores,
            country,
            provider_service,
            signal_a_ids=signal_a_ids,
            signal_b_ids=signal_b_ids,
            signal_c_ids=signal_c_ids,
            pool_limit=pool_limit,
            include_shorts=include_shorts,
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
        if not self.redis:
            return await compute_method(user.id, **params)

        serializable = {k: v for k, v in params.items() if k != "background_tasks"}
        params_hash = hashlib.md5(json.dumps(serializable, sort_keys=True).encode()).hexdigest()[:12]
        cache_key = f"signal_cache:{user.id}:{signal_type}:{params_hash}"

        cached = await self.redis.get(cache_key)
        if cached:
            return await self._load_cached_signal_movies(cached)

        lock_key = f"lock:{cache_key}"
        lock_token = uuid.uuid4().hex
        if await self.redis.set(lock_key, lock_token, nx=True, ex=30):
            try:
                result = await compute_method(user.id, **params)
                payload = [{"movie_id": s.id, "score": 1.0} for s in result]
                await self.redis.setex(cache_key, 86400, json.dumps(payload))
                return result
            finally:
                await self.redis.eval(
                    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
                    1, lock_key, lock_token,
                )

        for _ in range(30):
            await asyncio.sleep(0.1)
            cached = await self.redis.get(cache_key)
            if cached:
                return await self._load_cached_signal_movies(cached)
        return await compute_method(user.id, **params)

    async def get_signal_a_vibe(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None, filters: Dict = None
    ) -> List[Movie]:
        user_obj = await self.db.get(User, user_id)
        if not user_obj:
            return []
        params = {"exclude_ids": list(exclude_ids), "background_tasks": background_tasks}
        if filters:
            params["filters"] = filters
        return await self._get_signal_with_cache_and_lock(user_obj, "vibe", params, self._compute_vibe_signal_raw)

    async def _get_anti_vector(self, user_id: int) -> Optional[List[float]]:
        from utils.anti_vector import compute_anti_vector
        return await compute_anti_vector(user_id, self.db, self.qdrant)

    async def _filter_by_anti_vector(
        self, items: List[Tuple[Movie, str]], anti_vector: Optional[List[float]], drop_threshold: float = 0.75
    ) -> Tuple[List[Tuple[Movie, str]], int]:
        if not anti_vector or not items:
            return items, 0
        vectors_map = await self.qdrant.get_vectors_batch([m.tmdb_id for m, _ in items])
        if not vectors_map:
            return items, 0
        anti_np = np.array(anti_vector)
        anti_norm = float(np.linalg.norm(anti_np))
        if anti_norm == 0:
            return items, 0

        kept: List[Tuple[Movie, str]] = []
        dropped = 0
        for movie, label in items:
            vec = vectors_map.get(movie.tmdb_id)
            if vec is None:
                kept.append((movie, label))
                continue
            cand = np.array(vec)
            denom = float(np.linalg.norm(cand)) * anti_norm
            if denom > 0 and float(np.dot(cand, anti_np) / denom) > drop_threshold:
                dropped += 1
                continue
            kept.append((movie, label))
        return kept, dropped

    async def _get_distinctive_user_genres(self, user_id: int) -> Set[str]:
        from utils.genre_utils import get_distinctive_user_genres
        return await get_distinctive_user_genres(user_id, self.db)

    async def _compute_vibe_signal_raw(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None, filters: Dict = None
    ) -> List[Movie]:
        raw_recs = await self.clustering.get_user_centric_recommendations(
            user_id=user_id,
            db=self.db,
            filters={"min_vote_count": 500, **(filters or {})},
            limit=50,
            background_tasks=background_tasks,
        )

        anti_vector = await self._get_anti_vector(user_id)
        if anti_vector and raw_recs:
            anti_np = np.array(anti_vector)
            anti_norm = float(np.linalg.norm(anti_np))
            if anti_norm > 0:
                head = raw_recs[:ANTI_VECTOR_BATCH_LIMIT]
                tail = raw_recs[ANTI_VECTOR_BATCH_LIMIT:]
                cand_vec_map = await self.qdrant.get_vectors_batch([r["movie_id"] for r in head])
                cos_by_id = {}
                for r in head:
                    vec = cand_vec_map.get(r["movie_id"])
                    if vec is None:
                        continue
                    cand_np = np.array(vec)
                    cand_norm = float(np.linalg.norm(cand_np))
                    if cand_norm > 0:
                        cos_by_id[r["movie_id"]] = float(np.dot(cand_np, anti_np) / (cand_norm * anti_norm))
                penalized = most_anti_similar(cos_by_id)
                adjusted_head = sorted(
                    (
                        {**r, "score": r.get("score", 1.0) * ANTI_VECTOR_DEMOTE_FACTOR}
                        if r["movie_id"] in penalized
                        else r
                        for r in head
                    ),
                    key=lambda x: x.get("score", 0.0),
                    reverse=True,
                )
                raw_recs = adjusted_head + tail

        tmdb_ids = [r["movie_id"] for r in raw_recs if r["movie_id"] not in exclude_ids]
        if not tmdb_ids:
            return []

        movies = (
            await self.db.execute(
                select(Movie).where(Movie.tmdb_id.in_(tmdb_ids), Movie.vectorbox_score >= MIN_QUALITY_SCORE)
            )
        ).scalars().all()
        movies_map = {m.tmdb_id: m for m in movies}
        ordered = [movies_map[tid] for tid in tmdb_ids if tid in movies_map]

        distinctive = await self._get_distinctive_user_genres(user_id)
        if distinctive:
            ordered = [
                m for m in ordered
                if not (mg := set(m.genres or [])) or (mg & distinctive) or not (mg - GENERIC_GENRES)
            ]

        return [
            m for m in ordered
            if m.embedding_quality_score is None or m.embedding_quality_score >= MIN_EMBED_QUALITY_SCORE
        ]

    async def get_signal_b_auteur(self, user_id: int, exclude_ids: Set[int]) -> List[Movie]:
        with _tracer.start_as_current_span("trident.signal_b.auteur") as span:
            span.set_attribute("user_id", user_id)
            user_obj = await self.db.get(User, user_id)
            if not user_obj:
                return []
            return await self._get_signal_with_cache_and_lock(
                user_obj, "auteur", {"exclude_ids": list(exclude_ids)}, self._compute_auteur_signal_raw
            )

    async def _compute_person_scores(
        self,
        user_id: int,
        *,
        attr: str,
        min_rating: float = 3.0,
        slice_len: Optional[int] = None,
    ) -> Dict[str, float]:
        """Weighted person (director/actor) affinity with 730-day decay and saga penalty."""
        from services.recommendation_engine import _director_weight

        rows = (
            await self.db.execute(
                select(UserRating, Movie)
                .join(Movie, UserRating.movie_id == Movie.id)
                .where(
                    UserRating.user_id == user_id,
                    or_(UserRating.rating >= min_rating, UserRating.is_liked.is_(True)),
                )
            )
        ).all()
        if not rows:
            return {}

        appearances: Dict[str, int] = {}
        for _, movie in rows:
            names = (getattr(movie, attr) or [])[:slice_len] if slice_len else (getattr(movie, attr) or [])
            for name in names:
                appearances[name] = appearances.get(name, 0) + 1

        now = datetime.now(timezone.utc)
        scores: Dict[str, float] = {}
        for ur, movie in rows:
            names = (getattr(movie, attr) or [])[:slice_len] if slice_len else (getattr(movie, attr) or [])
            if not names:
                continue
            base_weight = _director_weight(ur.rating or 4.5)
            if base_weight == 0:
                continue
            wd = ur.watched_date
            if wd is not None:
                if wd.tzinfo is None:
                    wd = wd.replace(tzinfo=timezone.utc)
                days_ago = max(0, (now - wd).days)
            else:
                days_ago = 730
            decay = 0.5 ** (days_ago / 730)
            for name in names:
                saga_penalty = 1.0 / (1.0 + max(0, appearances.get(name, 1) - 3) * 0.3)
                scores[name] = scores.get(name, 0.0) + base_weight * decay * saga_penalty
        return scores

    async def _compute_director_scores(self, user_id: int) -> Dict[str, float]:
        return await self._compute_person_scores(user_id, attr="directors", min_rating=3.0)

    async def _compute_auteur_signal_raw(self, user_id: int, exclude_ids: Set[int]) -> List[Movie]:
        from services.recommendation_engine import movie_quality_gate

        director_scores = await self._compute_director_scores(user_id)
        top_directors = [
            name for name, score in sorted(director_scores.items(), key=lambda x: x[1], reverse=True)
            if score >= AUTEUR_MIN_SCORE
        ][:5]
        if not top_directors:
            return []

        candidates = (
            await self.db.execute(
                select(Movie)
                .where(
                    *movie_quality_gate(),
                    Movie.has_enriched_embedding.is_(True),
                    Movie.vectorbox_score > 70,
                    Movie.directors.overlap(top_directors),
                )
                .order_by(Movie.vectorbox_score.desc().nullslast())
                .limit(100)
            )
        ).scalars().all()

        excluded_internal = await get_excluded_movie_ids(self.db, user_id)
        return [m for m in candidates if m.tmdb_id not in exclude_ids and m.id not in excluded_internal][:50]

    async def get_signal_c_crowd(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None
    ) -> List[Movie]:
        user_obj = await self.db.get(User, user_id)
        if not user_obj:
            return []
        return await self._get_signal_with_cache_and_lock(
            user_obj,
            "crowd",
            {"exclude_ids": list(exclude_ids), "background_tasks": background_tasks},
            self._compute_crowd_signal_raw,
        )

    async def _compute_crowd_signal_raw(
        self, user_id: int, exclude_ids: Set[int], background_tasks=None
    ) -> List[Movie]:
        if not self.tmdb:
            return []

        seeds = (
            await self.db.execute(
                select(Movie)
                .join(UserRating, Movie.id == UserRating.movie_id)
                .where(UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
                .order_by(desc(UserRating.rating), desc(UserRating.watched_date).nullslast())
                .limit(SIGNAL_C_MAX_SEEDS)
            )
        ).scalars().all()
        if not seeds:
            return []

        all_tmdb_ids: List[int] = []
        candidate_to_seeds: Dict[int, Set[int]] = {}
        results = await asyncio.gather(
            *[self.tmdb.get_movie_recommendations(seed.tmdb_id) for seed in seeds],
            return_exceptions=True,
        )
        for seed, related in zip(seeds, results):
            if isinstance(related, Exception):
                continue
            kept_for_seed = 0
            for r in related or []:
                tid = r.get("id")
                if not tid or tid in exclude_ids:
                    continue
                all_tmdb_ids.append(tid)
                candidate_to_seeds.setdefault(tid, set()).add(seed.tmdb_id)
                kept_for_seed += 1
                if kept_for_seed >= SIGNAL_C_PER_SEED_TAKE:
                    break

        if not all_tmdb_ids:
            return []

        existing_all = (await self.db.execute(select(Movie).where(Movie.tmdb_id.in_(all_tmdb_ids)))).scalars().all()
        existing_tmdb_ids = {m.tmdb_id for m in existing_all}
        existing_movies = [m for m in existing_all if m.has_enriched_embedding]

        if background_tasks:
            for tid in [tid for tid in all_tmdb_ids if tid not in existing_tmdb_ids][:5]:
                background_tasks.add_task(_ingest_movie_rs_background, tid)

        seed_by_tmdb = {s.tmdb_id: s for s in seeds}
        cross_val_pass: Optional[Set[int]] = None
        if SIGNAL_C_REQUIRE_GENRE_OVERLAP:
            cross_val_pass = set()
            for m in existing_movies:
                cand_genres = set(m.genres or [])
                for seed_tid in candidate_to_seeds.get(m.tmdb_id, set()):
                    seed_obj = seed_by_tmdb.get(seed_tid)
                    seed_genres = set(seed_obj.genres or []) if seed_obj else set()
                    if seed_obj and (not seed_genres or not cand_genres or (seed_genres & cand_genres)):
                        cross_val_pass.add(m.tmdb_id)
                        break

        rejected_internal = await get_excluded_movie_ids(self.db, user_id)
        seen_local: Set[int] = set()
        unique: List[Movie] = []
        for m in existing_movies:
            if m.id in seen_local or m.tmdb_id in exclude_ids or m.id in rejected_internal:
                continue
            if cross_val_pass is not None and m.tmdb_id not in cross_val_pass:
                continue
            if (m.vectorbox_score or 0) < MIN_SIGNAL_C_SCORE:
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
        self,
        rrf_scores: Dict[int, float],
        country: str,
        provider_service: ProviderService,
        signal_a_ids: Dict[int, float] = None,
        signal_b_ids: Dict[int, float] = None,
        signal_c_ids: Dict[int, float] = None,
        pool_limit: int = None,
        include_shorts: bool = False,
    ) -> List[FeedItem]:
        from services.recommendation_engine import movie_quality_gate

        def build_contributors(movie_id: int) -> List[dict]:
            signals = (
                ("vibe", "Semantic Match", (signal_a_ids or {}).get(movie_id)),
                ("auteur", "Director/Actor You Follow", (signal_b_ids or {}).get(movie_id)),
                ("crowd", "Hidden Gem Signal", (signal_c_ids or {}).get(movie_id)),
            )
            raw = [(t, lbl, s) for t, lbl, s in signals if s is not None]
            if not raw:
                return []
            total = sum(s for _, _, s in raw)
            return sorted(
                [{"type": t, "label": lbl, "score": round(s / total, 3)} for t, lbl, s in raw],
                key=lambda x: x["score"],
                reverse=True,
            )

        if not rrf_scores:
            return []

        movies = (
            await self.db.execute(
                select(Movie).where(Movie.id.in_(list(rrf_scores.keys())), *movie_quality_gate(include_shorts))
            )
        ).scalars().all()
        movies = [m for m in movies if (m.vectorbox_score or 50) >= MIN_QUALITY_SCORE]

        candidates = sorted(
            (
                {
                    "movie": m,
                    "movie_id": m.id,
                    "score": rrf_scores.get(m.id, 0) * self.clustering.calculate_quality_weight(m.vectorbox_score or 50),
                }
                for m in movies
            ),
            key=lambda x: x["score"],
            reverse=True,
        )

        # Max 2 films per director in Picked For You
        director_count: Dict[str, int] = {}
        director_capped = []
        for c in candidates:
            dirs = c["movie"].directors or []
            if any(director_count.get(d, 0) >= 2 for d in dirs):
                continue
            director_capped.append(c)
            for d in dirs:
                director_count[d] = director_count.get(d, 0) + 1
        candidates = director_capped

        top_candidates = candidates[:20]
        raw_vectors = await self.qdrant.get_vectors_batch([c["movie"].tmdb_id for c in top_candidates])
        tmdb_to_internal = {c["movie"].tmdb_id: c["movie"].id for c in top_candidates}
        vectors_map = {tmdb_to_internal[tid]: np.array(v) for tid, v in raw_vectors.items() if tid in tmdb_to_internal}
        mmr_candidates = [c for c in top_candidates if tmdb_to_internal.get(c["movie"].tmdb_id) in vectors_map]

        if len(mmr_candidates) < 3:
            final_list = top_candidates[:10]
        else:
            try:
                mmr_func = functools.partial(self.clustering.mmr_rerank, mmr_candidates, vectors_map, 10, 0.7)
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
                    if len(final_list) >= 10:
                        break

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
                [p["provider_name"] for p in providers_map.get(item["movie"].id, [])],
                build_contributors(item["movie"].id),
                full_metadata=True,
            )
            for item in final_list
        ]

    @safe_execution(fallback_return=FeedSection(id="auteur", title="From Your Favorite Directors", items=[]))
    async def get_auteur_section(
        self, user_id: int, country: str, seen_ids: Set[int],
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
    ) -> FeedSection:
        from services.recommendation_engine import (
            FILTERED_PERSON_FALLBACK_DEPTH, PERSON_FALLBACK_DEPTH, apply_rail_filters, movie_quality_gate,
        )

        gate = movie_quality_gate(include_shorts)
        director_scores = await self._compute_director_scores(user_id)
        top_directors = [n for n, s in sorted(director_scores.items(), key=lambda x: x[1], reverse=True) if s >= 2.0][:3]
        if not top_directors:
            return FeedSection(id="auteur", title="From Your Favorite Directors", items=[])

        excluded_internal = await get_excluded_movie_ids(self.db, user_id)
        all_items: List[Tuple[Movie, str]] = []
        seen_local: Set[int] = set()
        directors_used: List[str] = []

        async def _collect_for_director(name: str, per_cap: int, limit: int):
            stmt = apply_rail_filters(
                select(Movie)
                .where(*gate, Movie.directors.any(name), Movie.id.notin_(excluded_internal), Movie.id.notin_(seen_local))
                .where(Movie.vectorbox_score >= 60, Movie.vote_count >= 50, Movie.year.isnot(None))
                .order_by(desc(Movie.vectorbox_score))
                .limit(limit),
                filters,
            )
            added = 0
            for movie in (await self.db.execute(stmt)).scalars().all():
                if added >= per_cap or len(all_items) >= 21:
                    break
                if movie.tmdb_id in seen_ids or movie.id in seen_local:
                    continue
                all_items.append((movie, name))
                seen_local.add(movie.id)
                added += 1
            if added and name not in directors_used:
                directors_used.append(name)

        for d in top_directors:
            await _collect_for_director(d, per_cap=7, limit=12)

        if len(directors_used) < 3 or (filters and len(all_items) < 9):
            depth = FILTERED_PERSON_FALLBACK_DEPTH if filters else PERSON_FALLBACK_DEPTH
            extended = [
                n for n, s in sorted(director_scores.items(), key=lambda x: x[1], reverse=True)
                if s >= 1.5 and n not in top_directors
            ][:depth]
            for d in extended:
                if len(all_items) >= 21:
                    break
                await _collect_for_director(d, per_cap=7, limit=7)

        all_items, _ = await self._filter_by_anti_vector(all_items, await self._get_anti_vector(user_id))
        if not all_items:
            return FeedSection(id="auteur", title="From Your Favorite Directors", items=[])

        unique_movies = all_items[:21]
        if len(directors_used) == 1:
            title = f"Because You Love {directors_used[0]}"
        elif len(directors_used) == 2:
            title = f"Because You Love {directors_used[0]} & {directors_used[1]}"
        elif len(directors_used) >= 3:
            title = f"Because You Love {directors_used[0]}, {directors_used[1]} & More"
        else:
            title = "From Your Favorite Directors"

        providers_map = (
            await provider_service.get_providers_batch([m.id for m, _ in unique_movies], country)
            if provider_service
            else {}
        )
        items = []
        for m, director_name in unique_movies:
            items.append(_build_feed_item(
                m,
                [p["provider_name"] for p in providers_map.get(m.id, [])],
                [{"type": "auteur", "label": f"Director you follow: {director_name}", "director": director_name}],
            ))
            seen_ids.add(m.tmdb_id)
        return FeedSection(id="auteur", title=title, items=items)

    @safe_execution(fallback_return=FeedSection(id="cult_actor", title="Cast Picks", items=[]))
    async def get_cult_actor_section(
        self, user_id: int, country: str, seen_ids: Set[int],
        provider_service: ProviderService = None, filters: Dict = None, include_shorts: bool = False,
    ) -> FeedSection:
        from services.recommendation_engine import (
            FILTERED_PERSON_FALLBACK_DEPTH, PERSON_FALLBACK_DEPTH, apply_rail_filters, movie_quality_gate,
        )

        gate = movie_quality_gate(include_shorts)
        actor_scores = await self._compute_person_scores(user_id, attr="cast", min_rating=3.5, slice_len=3)
        if not actor_scores:
            return FeedSection(id="cult_actor", title="Cast Picks", items=[])

        ranked_actors = sorted(actor_scores.items(), key=lambda x: x[1], reverse=True)
        top_actors = [name for name, _ in ranked_actors[:3]]
        excluded_internal = await get_excluded_movie_ids(self.db, user_id)

        all_items: List[Tuple[Movie, str]] = []
        seen_local: Set[int] = set()

        async def _assign_cohort(names: List[str], limit_mult: int, overall_cap: Optional[int] = None):
            if not names:
                return
            priority = {name: idx for idx, name in enumerate(names)}
            per_actor: Dict[str, int] = {n: 0 for n in names}
            stmt = apply_rail_filters(
                select(Movie)
                .where(*gate, Movie.cast.overlap(names), Movie.id.notin_(excluded_internal))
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

        all_items, _ = await self._filter_by_anti_vector(all_items, await self._get_anti_vector(user_id))
        if not all_items:
            return FeedSection(id="cult_actor", title="Cast Picks", items=[])

        unique_movies = all_items[:9]
        providers_map = (
            await provider_service.get_providers_batch([m.id for m, _ in unique_movies], country)
            if provider_service
            else {}
        )
        items = []
        for m, matched_actor in unique_movies:
            items.append(_build_feed_item(
                m,
                [p["provider_name"] for p in providers_map.get(m.id, [])],
                [{"type": "cult_actor", "label": f"Actor you follow: {matched_actor}", "actor": matched_actor}],
            ))
            seen_ids.add(m.tmdb_id)
        return FeedSection(id="cult_actor", title="Cast Picks", items=items)

    async def close(self):
        """Cleanup owned MovieService resources without closing injected TMDB singleton."""
        if self.movie_service:
            await self.movie_service.close()
