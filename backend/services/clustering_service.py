"""
K-Means Clustering Service for User Taste Profiles
Implements dynamic clustering: n_clusters = min(5, max(2, total_movies // 20))
"""
from sklearn.cluster import KMeans
from collections import Counter
import numpy as np
import math
from typing import List, Dict, Tuple, Optional, Set
import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, desc, func
import asyncio
import time
import functools

from models.database import UserRating, Movie, UserCluster
from services.qdrant_service import QdrantService

logger = logging.getLogger(__name__)

from config import AsyncSessionLocal

async def _enrich_movie_background(tmdb_id: int):
    """Background-safe enrichment: creates its own DB session. Never re-raises."""
    from services.movie_service import MovieService
    from models.database import Movie
    from sqlalchemy import select
    async with AsyncSessionLocal() as session:
        try:
            result = await session.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))
            movie = result.scalar_one_or_none()
            if movie:
                movie_service = MovieService(session)
                await movie_service.enrich_movie(movie)
                await session.commit()
        except Exception as e:
            logger.error(f"Background enrichment failed for tmdb_id={tmdb_id}: {e}")

# Signal A anchor freshness: how many of the 7 anchor slots are reserved for the
# newest anchor-eligible watches, and how far back "newest" reaches. Nothing watched
# in the window → both fall back to the all-time ranking (no regression).
RECENT_ANCHORS = 2
RECENT_ANCHOR_DAYS = 90

# The two jobs are split: the reserved slots above carry freshness, so the remaining
# five carry the taste core and want a LONG half-life. Measured by time-travelling
# the real profiles of users 210/212 (anchor set at D vs D+30, 12 windows), the
# 30-day turnover of those five slots and their mean age:
#   180d → 32% / 30d   365d → 24% / 70d   540d → 20% / 70d   1095d → 14% / 220d
# At 540d the core is already 4/5 films from the last two months — In the Mood for
# Love and Past Lives fall out of a profile they define. 1095d keeps them and still
# follows a taste that shifts over years.
ANCHOR_HALF_LIFE_DAYS = 1095.0


def select_anchors(scored, recent, n_anchors: int):
    """Anchor set for Signal A: best-of-all-time, minus RECENT_ANCHORS slots given
    to the newest anchor-eligible watches.

    Without the reserved slots the anchor set is FROZEN: `base` tops out at 1.5
    (5★ + liked) while a fresh 4.5★ scores 0.8, and the decay term reads
    `created_at` — the IMPORT date for bulk-synced history, identical for hundreds
    of rows. Measured on user 212 (939 ratings): five new watches moved nothing.
    The ≥4.0-or-liked filter upstream is the quality gate; here recency orders.
    ponytail: newest-first, not best-of-window — responsiveness is the point.

    `scored` is [(score, Movie)] sorted desc, `recent` is [(watched_date, Movie)]
    within the window. Empty `recent` → pure all-time ranking, as before.
    """
    fresh = [m for _, m in sorted(recent, key=lambda x: -x[0].timestamp())[:RECENT_ANCHORS]]
    fresh_ids = {m.tmdb_id for m in fresh}
    top = [m for _, m in scored if m.tmdb_id not in fresh_ids][: n_anchors - len(fresh)]
    return top + fresh


def _recency_decay(ref_date: Optional[datetime], now: datetime, half_life_days: float) -> Optional[float]:
    if ref_date is None:
        return None
    if ref_date.tzinfo is None:
        ref_date = ref_date.replace(tzinfo=timezone.utc)
    days = max(0.0, (now - ref_date).total_seconds() / 86400.0)
    return 0.5 ** (days / half_life_days)


def _score_rated_rows(rows, half_life_days: float = 730.0) -> Tuple[List[Tuple[float, UserRating, Movie]], datetime]:
    """Score (UserRating, Movie) rows using taste weight * recency decay (median neutral when undated)."""
    now = datetime.now(timezone.utc)
    dated_decays = [
        d for ur, _ in rows
        if (d := _recency_decay(ur.watched_date, now, half_life_days)) is not None
    ]
    neutral_decay = float(np.median(dated_decays)) if dated_decays else 0.5
    scored: List[Tuple[float, UserRating, Movie]] = []
    for ur, m in rows:
        base = max(0.0, ((ur.rating or 0) - 2.5) / 2.5) + (0.5 if ur.is_liked else 0.0)
        base += float(np.log1p(max(0, (ur.watch_count or 1) - 1))) * 0.3
        decay = _recency_decay(ur.watched_date, now, half_life_days)
        scored.append((base * (neutral_decay if decay is None else decay), ur, m))
    return scored, now


_RATING_WEIGHT_TIERS = ((4.5, 1.0), (4.0, 0.85), (3.5, 0.65), (3.0, 0.35), (2.0, 0.15))
_GENERIC_GENRES = {"Action", "Drama", "Comedy", "Adventure", "Thriller"}


def _compute_kmeans_weights(ratings_movies, ratings: List[float], use_recency_bias: bool) -> np.ndarray:
    now = datetime.now(timezone.utc)
    weights = []
    for i, r in enumerate(ratings):
        w = next((wt for thresh, wt in _RATING_WEIGHT_TIERS if r >= thresh), 0.05)
        rating_obj = ratings_movies[i][0]
        if use_recency_bias and (decay := _recency_decay(rating_obj.watched_date, now, 730.0)) is not None:
            w *= max(0.6, decay)
        wc = getattr(rating_obj, "watch_count", 1) or 1
        if wc >= 3:
            w = min(w * 1.5, 1.0)
        elif wc == 2:
            w = min(w * 1.2, 1.0)
        weights.append(w)
    return np.array(weights)


def _pick_cluster_medoid(cluster_movies: List[Dict], cluster_vectors: np.ndarray, dominant_genres: List[str]) -> int:
    centroid = np.mean(cluster_vectors, axis=0)
    ranked_idxs = np.argsort(np.linalg.norm(cluster_vectors - centroid, axis=1)).tolist()
    cluster_genres = set(dominant_genres or [])
    filter_genres = (cluster_genres - _GENERIC_GENRES) or cluster_genres

    def _qualifies(m: Dict, require_genre: bool) -> bool:
        if (m.get("vectorbox_score") or 0) < 55:
            return False
        eq = m.get("embedding_quality_score")
        if eq is not None and eq < 0.25:
            return False
        return not (require_genre and filter_genres and not (set(m.get("genres") or []) & filter_genres))

    qualified = [i for i in ranked_idxs if _qualifies(cluster_movies[i], True)]
    if len(qualified) < 3:
        qualified = [i for i in ranked_idxs if _qualifies(cluster_movies[i], False)]
    return cluster_movies[(qualified or ranked_idxs)[0]]["id"]


class ClusteringService:
    """Create and manage user taste clusters"""
    
    def __init__(self, qdrant: QdrantService = None):
        self.qdrant = qdrant or QdrantService()
    
    @staticmethod
    def calculate_optimal_clusters(
        n_movies: int,
        X: Optional[np.ndarray] = None,
        sample_weights: Optional[np.ndarray] = None,
    ) -> int:
        """
        Pick k via silhouette score over k ∈ [3, min(12, n//20)].

        Falls back to the old fixed formula `min(5, max(2, n // 20))` when:
          - X is not provided (callers that only know n_movies)
          - n_movies < 30 (silhouette is unreliable on very small samples)

        Silhouette is sub-sampled (max 500 points, seeded random) so cost stays
        ≤2-3s even for 1700-film users.
        """
        if X is None or n_movies < 30:
            n_clusters = max(2, n_movies // 20)
            return min(5, n_clusters)

        from sklearn.metrics import silhouette_score

        k_max = min(12, max(3, n_movies // 20))
        if k_max < 4:
            return k_max  # not enough headroom to compare

        best_k = 3
        best_score = -1.0
        for k in range(3, k_max + 1):
            km = KMeans(n_clusters=k, random_state=42, n_init=5, max_iter=200)
            if sample_weights is not None:
                labels = km.fit_predict(X, sample_weight=sample_weights)
            else:
                labels = km.fit_predict(X)
            # silhouette is O(n²) — subsample for speed; same seed for fair comparison
            sample_size = min(500, n_movies)
            score = float(silhouette_score(X, labels, sample_size=sample_size, random_state=42))
            if score > best_score:
                best_score = score
                best_k = k
        logger.info(f"Silhouette-optimal k={best_k} (score={best_score:.3f}, n={n_movies})")
        return best_k

    @staticmethod
    async def get_user_genre_preferences(
        user_id: int,
        db: AsyncSession,
        *,
        min_rating: float = 3.5,
    ) -> List[Tuple[str, float]]:
        """Return [(genre, weight)] sorted descending by rating+recency weight."""
        rows = (await db.execute(
            select(UserRating, Movie)
            .join(Movie, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(or_(UserRating.rating >= min_rating, UserRating.is_liked.is_(True)))
        )).all()
        scored, _ = _score_rated_rows(rows, half_life_days=730.0)
        weights: Dict[str, float] = {}
        for w, _, m in scored:
            if w <= 0 or not m.genres:
                continue
            for g in m.genres:
                weights[g] = weights.get(g, 0.0) + w
        return sorted(weights.items(), key=lambda x: -x[1])

    @staticmethod
    async def generate_cluster_label(
        sample_films: list[dict],
        dominant_genres: list[str],
        groq_client,
        cluster_size: Optional[int] = None,
        avg_rating: Optional[float] = None,
    ) -> str:
        """
        Generate a cinematic cluster label using Groq.

        `sample_films` is a list of dicts with `title`, `year` keys.
        Falls back to genre-based label on failure.

        The richer context (year span, cluster size, avg rating) helps the LLM
        decide whether the cluster has a coherent theme worth naming, or whether
        it's a generic bucket that should get a plain '[Adjective] [Genre]' label
        — preventing the confabulation we saw with 5-title prompts.
        """
        fallback = ", ".join(dominant_genres[:2]) if dominant_genres else "Cinema"

        if groq_client is None or not sample_films:
            return fallback

        # Build a richer prompt: up to 12 films with year, year-range, genres, stats.
        titles_with_year = [
            f"{f['title']} ({f.get('year') or '?'})" for f in sample_films[:12]
        ]
        years = [f["year"] for f in sample_films if f.get("year")]
        year_range = ""
        if years:
            y_min, y_max = min(years), max(years)
            year_range = f"{y_min}-{y_max}" if y_min != y_max else str(y_min)

        genres_str = ", ".join(dominant_genres[:5]) if dominant_genres else "Various"
        stats_line = []
        if cluster_size:
            stats_line.append(f"{cluster_size} films total")
        if year_range:
            stats_line.append(f"year span {year_range}")
        if avg_rating is not None:
            stats_line.append(f"avg★ {avg_rating:.2f}")
        stats_str = " | ".join(stats_line) if stats_line else ""

        prompt = (
            f"Films in this cluster (top by rating):\n  - "
            + "\n  - ".join(titles_with_year)
            + f"\n\nDominant genres: {genres_str}"
            + (f"\nStats: {stats_str}" if stats_str else "")
            + "\n\nName this cluster in 2-4 words (English). "
            "Examples of GOOD labels for coherent themes: "
            "'Slow Burn Noir', 'European Art House', '80s Synth Sci-Fi', "
            "'Studio Ghibli Wonder', 'Korean Revenge Cinema'. "
            "\n\nIMPORTANT: A cluster can span MANY decades and still have a "
            "coherent MOOD/STYLE (e.g. 'Quiet Character Drama', 'Visual Auteur Cinema', "
            "'Studio Ghibli Wonder'). Don't reject thematic labels just because of a "
            "wide year range — focus on whether the films share a common emotional "
            "register, visual style, or directorial sensibility. "
            "\n\nONLY if the films genuinely lack any common mood/theme/style "
            "(e.g. random blockbusters thrown together, or unrelated dramas that "
            "happen to be highly rated), return a HONEST GENERIC label like "
            "'Mixed Drama', 'Genre Crowd-Pleasers', '[Dominant Genre] Mix'. "
            "Do NOT confabulate a fake theme, but DO surface a real one when present. "
            "\n\nRespond with ONLY the label. No quotes, no explanation, no trailing punctuation."
        )

        from services.cinematic_enricher import (
            _strip_think, _get_model_chain, _REASONING_EFFORT,
            _parse_retry_after, _is_daily_limit,
        )
        # Cascade across ENRICH_CHAIN (qwen3.6-27b → gpt-oss-120b → gpt-oss-20b) —
        # each model has a SEPARATE TPM bucket, so a 429 on one tries the next
        # instead of degrading. Labels are tiny (~500 tok) but the buckets are
        # small (qwen3.6-27b ~8K TPM), so re-clustering many users back-to-back
        # used to 429 and drop straight to a genre label. If the WHOLE chain is
        # per-minute rate-limited, wait the suggested time ONCE and retry rather
        # than degrade — genres is the true last resort (chain fully exhausted /
        # daily limit). _strip_think guards <think> leaks.
        messages = [
            {
                "role": "system",
                "content": (
                    "You name film clusters honestly. Respond with ONLY a 2-4 word English label. "
                    "No punctuation at the end. If films don't share a coherent theme, use a generic label."
                ),
            },
            {"role": "user", "content": prompt},
        ]

        async def _try_chain():
            """One cascade pass over the model chain.

            Returns (label, shortest_minute_429_wait). label is None if every
            model failed; the wait is set only when the failures were recoverable
            per-minute 429s (not daily limits / hard errors).
            """
            min_wait = None
            for model_name in _get_model_chain():
                effort = _REASONING_EFFORT.get(model_name)
                extra_body = {"reasoning_effort": effort} if effort else None
                try:
                    response = await groq_client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        temperature=0.3,
                        max_tokens=120,  # reasoning headroom even at effort='none'
                        extra_body=extra_body,
                    )
                    label = _strip_think(response.choices[0].message.content or "").strip().rstrip(".!,;:")
                    if label and 1 < len(label) < 60:
                        logger.info(f"LLM cluster label '{label}' (model={model_name})")
                        return label, None
                except Exception as e:
                    err = str(e)
                    if "429" in err and not _is_daily_limit(err):
                        w = _parse_retry_after(err)
                        if w and (min_wait is None or w < min_wait):
                            min_wait = w
            return None, min_wait

        label, wait = await _try_chain()
        if label:
            return label
        # Whole chain per-minute rate-limited → wait once (capped — this runs in a
        # background task, but don't stall a label for minutes) and retry.
        if wait and wait < 30:
            logger.info(f"Cluster naming: whole chain minute-limited, waiting {wait:.0f}s then retrying")
            await asyncio.sleep(wait + 1)
            label, _ = await _try_chain()
            if label:
                return label
        logger.warning("LLM cluster label fell back to genres (model chain exhausted)")
        return fallback
    
    async def create_user_clusters(
        self,
        user_id: int,
        db: AsyncSession,
        use_recency_bias: bool = False,
        background_tasks = None,
        groq_client = None
    ) -> List[UserCluster]:
        """
        Generate K-Means clusters for a user's taste profile
        Returns list of UserCluster objects
        """
        # Pre-clustering filter: only films that signal real "taste" drive geometry.
        # Drops ★<3.5 unrated noise (casual viewings) but keeps:
        #   - rating ≥ 3.5 (positive taste signal)
        #   - is_liked = True (explicit affinity)
        #   - watch_count ≥ 2 (rewatches → strong implicit signal even without high rating)
        # This addresses user 210's "rate-everything" pattern that dragged centroids
        # toward generic averages. See scripts/experiment_signal_a.py findings.
        result = await db.execute(
            select(UserRating, Movie)
            .join(Movie, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(
                or_(
                    UserRating.rating >= 3.5,
                    UserRating.is_liked.is_(True),
                    UserRating.watch_count >= 2,
                )
            )
        )
        ratings_movies = result.all()

        ratings_movies.sort(key=lambda x: x[1].id)

        if len(ratings_movies) < 10:
            if len(ratings_movies) < 5:
                logger.warning(f"User {user_id} has too few rated/liked movies ({len(ratings_movies)}) for clustering")
                return []
        
        # FIX: Never block the feed path with inline enrichment.
        # Vectors already exist in Qdrant at ingest time — keywords are optional metadata.
        # Only schedule as background task if context is available.
        for _, movie in ratings_movies:
            if movie.keywords is None and background_tasks:
                background_tasks.add_task(_enrich_movie_background, movie.tmdb_id)
            # If no background_tasks: skip silently. Vector exists, enrichment is cosmetic here.

        # Retrieve vectors from Qdrant (batch, no N+1)
        movie_tmdb_ids = [movie.tmdb_id for _, movie in ratings_movies]
        raw_vectors_map = await self.qdrant.get_vectors_batch(movie_tmdb_ids)

        vectors = []
        ratings = []
        movies_data = []

        for rating, movie in ratings_movies:
            vector = raw_vectors_map.get(movie.tmdb_id)
            if vector is not None:
                effective_rating = rating.rating
                if effective_rating is None and rating.is_liked:
                    effective_rating = 4.5
                
                if effective_rating is None:
                    continue

                vectors.append(vector)
                ratings.append(effective_rating)
                movies_data.append({
                    "id": movie.id,
                    "tmdb_id": movie.tmdb_id,
                    "title": movie.title,
                    "year": movie.year,
                    "genres": movie.genres or [],
                    "rating": effective_rating,
                    "vectorbox_score": movie.vectorbox_score or 0,
                    "embedding_quality_score": movie.embedding_quality_score,
                })
        
        if len(vectors) < 5:
            logger.warning("Insufficient movie vectors for clustering (Minimum 5 required)")
            return []
        
        X = np.array(vectors)
        
        if X.shape[1] != QdrantService.VECTOR_SIZE:
            logger.error(f"Vector Dimension Mismatch! Expected {QdrantService.VECTOR_SIZE}, got {X.shape[1]}. Aborting clustering.")
            return []
        
        from sklearn.preprocessing import normalize
        try:
            loop = asyncio.get_running_loop()
            X_normalized = await loop.run_in_executor(None, normalize, X)
        except Exception as e:
            logger.error(f"Normalization failed: {e}")
            return []
        
        # sample_weight re-weights centroid means without shrinking vector magnitudes.
        weights_array = _compute_kmeans_weights(ratings_movies, ratings, use_recency_bias)

        def _fit_clusters_sync():
            k = self.calculate_optimal_clusters(
                len(vectors), X=X_normalized, sample_weights=weights_array
            )
            km = KMeans(
                n_clusters=k,
                random_state=42,
                n_init=10,
                max_iter=300,
            )
            return km.fit_predict(X_normalized, sample_weight=weights_array), k

        loop = asyncio.get_running_loop()
        start_time = time.perf_counter()

        cluster_labels, n_clusters = await loop.run_in_executor(None, _fit_clusters_sync)
        
        duration = time.perf_counter() - start_time
        logger.info(f"K-Means clustering for user {user_id} took {duration:.4f}s")
        
        cluster_objects = []
        
        from sqlalchemy import delete
        await db.execute(delete(UserCluster).where(UserCluster.user_id == user_id))
        
        # Part A: Compute globally dominant genres (appear in >50% of all movies)
        total_movies = len(movies_data)
        global_genre_movie_count: dict[str, int] = {}
        for m in movies_data:
            for g in set(m["genres"]):  # set() to count once per movie
                global_genre_movie_count[g] = global_genre_movie_count.get(g, 0) + 1
        
        globally_dominant = {
            g for g, count in global_genre_movie_count.items()
            if count / total_movies > 0.50
        }
        if globally_dominant:
            logger.info(f"User {user_id}: globally dominant genres (>50%): {globally_dominant}")
        
        for cluster_id in range(n_clusters):
            cluster_indices = np.where(cluster_labels == cluster_id)[0]
            cluster_movies = [movies_data[i] for i in cluster_indices]
            
            if not cluster_movies:
                continue
            
            if len(cluster_movies) < 5:
                continue
                
            avg_rating = np.mean([m["rating"] for m in cluster_movies])
            
            all_genres = []
            for m in cluster_movies:
                all_genres.extend(m["genres"])
            
            genre_counts = Counter(all_genres)
            # Filter out globally dominant genres from per-cluster labels
            filtered_genres = [g for g, c in genre_counts.most_common(6) if g not in globally_dominant]
            # Fall back to unfiltered if filtering removes everything
            dominant_genres = filtered_genres[:3] if filtered_genres else [g for g, c in genre_counts.most_common(3)]
            
            years = [m["year"] for m in cluster_movies if m["year"]]
            if years:
                avg_year = int(np.mean(years))
                decade = f"{(avg_year // 10) * 10}s"
            else:
                decade = "Various"
            
            medoid_movie_id = _pick_cluster_medoid(cluster_movies, X_normalized[cluster_indices], dominant_genres)

            # Generate cluster label via LLM or fall back to genre-based.
            # Pass top 12 films (title + year) plus stats so the LLM can decide
            # whether to label a coherent theme or honestly return 'Mixed X'.
            cluster_movies_sorted = sorted(cluster_movies, key=lambda x: x["rating"], reverse=True)
            sample_films = [
                {"title": m["title"], "year": m.get("year")}
                for m in cluster_movies_sorted[:12]
            ]
            sample_movie_ids = [m["id"] for m in cluster_movies_sorted[:5]]
            cluster_avg_rating = (
                float(np.mean([m["rating"] for m in cluster_movies]))
                if cluster_movies else None
            )

            label = await self.generate_cluster_label(
                sample_films=sample_films,
                dominant_genres=dominant_genres,
                groq_client=groq_client,
                cluster_size=len(cluster_movies),
                avg_rating=cluster_avg_rating,
            )
            
            user_cluster = UserCluster(
                user_id=user_id,
                cluster_id=cluster_id,
                cluster_label=label,
                movie_count=len(cluster_movies),
                avg_rating=float(avg_rating),
                dominant_genres=dominant_genres,
                sample_movie_ids=sample_movie_ids,
                medoid_movie_id=medoid_movie_id
            )
            
            db.add(user_cluster)
            cluster_objects.append(user_cluster)
        
        try:
            await db.commit()
        except Exception as e:
            await db.rollback()
            logger.error(f"DB commit failed during user cluster creation: {e}")
            raise
        
        return cluster_objects
    
    async def get_user_centric_recommendations(
        self,
        user_id: int,
        db: AsyncSession,
        filters: Dict = None,
        limit: int = 20,
        page: int = 1,
        background_tasks = None
    ) -> List[Dict]:
        """Multi-anchor consensus (G2 strategy) — Signal A backbone.

        Picks top-N anchor films from the user's loved films, runs per-anchor
        Qdrant similarity search, and merges results with Reciprocal Rank Fusion.
        Films that are a neighbour of ≥2 anchors are RANKED FIRST — `CONSENSUS_MIN`
        sorts, it does not filter: single-anchor films follow, none are dropped.
        Measured 2026-08-06 at PER_ANCHOR_LIMIT=20: 19 of the 21 anchor pairs share
        no film at all, so that consensus head is only 3-5 films and the list is in
        practice a round-robin of the 7 neighbourhoods. Turning this into a real
        filter would leave 3-5 candidates.

        Rationale: for users with diverse tastes, a single geometric mean of
        all rated vectors lands in a "nowhereland" of vector space. Multi-anchor
        consensus surfaces films that sit at the intersection of multiple tastes
        — empirically +9-10 VBS vs global-centroid baseline on both coherent
        (user 212) and diverse (user 210) profiles. See scripts/experiment_signal_a.py.

        Falls back to single-anchor RRF order (by neighbour proximity) if too few
        consensus picks; falls back to global centroid if no anchors have vectors.
        """
        offset = (page - 1) * limit
        search_filters = filters or {}

        # Anchor candidates: rating ≥ 4.0 OR liked. Lower threshold (vs ★≥4.5)
        # gives more anchors so consensus signal is achievable for users
        # with few 5★ ratings.
        result = await db.execute(
            select(UserRating, Movie)
            .join(Movie, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)))
        )
        all_ratings = result.all()

        # FIX: Never block path with inline enrichment — background only.
        for _, movie in all_ratings:
            if movie.keywords is None and background_tasks:
                background_tasks.add_task(_enrich_movie_background, movie.tmdb_id)

        if not all_ratings:
            return []

        from services.user_library import get_watched_tmdb_ids
        watched_tmdb_ids = await get_watched_tmdb_ids(db, user_id)

        scored_rows, now = _score_rated_rows(all_ratings, half_life_days=ANCHOR_HALF_LIFE_DAYS)
        cutoff = now - timedelta(days=RECENT_ANCHOR_DAYS)
        scored: List[Tuple[float, Movie]] = []
        recent: List[Tuple[datetime, Movie]] = []
        for s, ur, m in scored_rows:
            scored.append((s, m))
            if ur.watched_date is not None:
                wd = ur.watched_date if ur.watched_date.tzinfo else ur.watched_date.replace(tzinfo=timezone.utc)
                if wd >= cutoff:
                    recent.append((wd, m))
        scored.sort(key=lambda x: -x[0])

        N_ANCHORS = 7
        PER_ANCHOR_LIMIT = 20
        K_RRF = 60
        CONSENSUS_MIN = 2

        anchors = select_anchors(scored, recent, N_ANCHORS)
        anchor_tmdb_ids = [m.tmdb_id for m in anchors]
        anchor_vecs_map = await self.qdrant.get_vectors_batch(anchor_tmdb_ids)

        # Per-anchor search + RRF aggregation
        rrf_scores: Dict[int, float] = {}
        anchor_count: Dict[int, int] = {}
        anchors_used = 0
        for m in anchors:
            vec = anchor_vecs_map.get(m.tmdb_id)
            if not vec:
                continue
            anchors_used += 1
            hits = await self.qdrant.search_similar(
                query_vector=list(vec),
                limit=PER_ANCHOR_LIMIT + 5,
                filters=search_filters,
            )
            # Drop the anchor itself and already-watched films
            ranked = [
                h for h in hits
                if h["movie_id"] != m.tmdb_id and h["movie_id"] not in watched_tmdb_ids
            ][:PER_ANCHOR_LIMIT]
            for rank, h in enumerate(ranked):
                mid = h["movie_id"]
                rrf_scores[mid] = rrf_scores.get(mid, 0.0) + 1.0 / (K_RRF + rank)
                anchor_count[mid] = anchor_count.get(mid, 0) + 1

        # Fallback if no anchor had a vector or all hits filtered out
        if not rrf_scores:
            logger.warning(
                f"User {user_id} G2 Recs: no anchor-based results "
                f"(anchors_used={anchors_used}); falling back to global centroid."
            )
            return await self._global_centroid_fallback(
                user_id, db, watched_tmdb_ids, search_filters, limit, offset
            )

        # Split consensus (≥2 anchors) vs single-anchor; consensus ranks first
        consensus_sorted = sorted(
            [mid for mid, n in anchor_count.items() if n >= CONSENSUS_MIN],
            key=lambda mid: -rrf_scores[mid],
        )
        single_sorted = sorted(
            [mid for mid, n in anchor_count.items() if n < CONSENSUS_MIN],
            key=lambda mid: -rrf_scores[mid],
        )
        # Over-fetch (limit * 5) so caller's quality gate has headroom
        target = max(limit * 5, limit + offset)
        result_ids = (consensus_sorted + single_sorted)[offset : offset + target]

        recommendations = [
            {"movie_id": mid, "score": rrf_scores[mid]}
            for mid in result_ids
        ][:limit * 5]

        consensus_n = len(consensus_sorted)
        logger.info(
            f"User {user_id} G2 Recs: anchors_used={anchors_used}/{N_ANCHORS}, "
            f"consensus={consensus_n}, single={len(single_sorted)}, "
            f"returned={len(recommendations)} (watched filtered upstream)."
        )
        return recommendations

    async def _global_centroid_fallback(
        self,
        user_id: int,
        db: AsyncSession,
        watched_tmdb_ids: set,
        search_filters: Dict,
        limit: int,
        offset: int,
    ) -> List[Dict]:
        """Old A-strategy: global mean of all rated/liked vectors. Used only
        when G2 cannot produce anchor-based results (rare).
        """
        result = await db.execute(
            select(Movie.tmdb_id)
            .join(UserRating, UserRating.movie_id == Movie.id)
            .where(UserRating.user_id == user_id)
            .where(or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True)))
        )
        tmdb_ids = result.scalars().all()
        if not tmdb_ids:
            return []
        raw_vectors_map = await self.qdrant.get_vectors_batch(tmdb_ids)
        vectors = [v for v in raw_vectors_map.values() if v]
        if not vectors:
            return []
        global_center = np.mean(vectors, axis=0).tolist()
        results = await self.qdrant.search_similar(
            query_vector=global_center,
            limit=limit * 5,
            offset=offset,
            filters=search_filters,
        )
        return [r for r in results if r["movie_id"] not in watched_tmdb_ids][:limit * 5]

    def calculate_quality_weight(self, score: float) -> float:
        """Trident sigmoid weight (k=0.15, x0=65) giving ~5.4x range across VBS 55..90."""
        if score is None:
            return 0.5
        return 1 / (1 + math.exp(-0.15 * (score - 65)))

    def mmr_rerank(self, candidates: List[Dict], vectors_map: Dict[int, np.ndarray], limit: int, lambda_param: float = 0.7) -> List[Dict]:
        """
        Maximal Marginal Relevance (MMR) Reranking
        """
        selected = []
        pool = candidates.copy()
        
        while len(selected) < limit and pool:
            best_item = None
            best_mmr_score = -1.0
            
            for item in pool:
                relevance = item["score"]
                max_sim_to_selected = 0.0
                item_vec = vectors_map.get(item["movie_id"])
                
                if item_vec is not None and selected:
                    for selected_item in selected:
                        sel_vec = vectors_map.get(selected_item["movie_id"])
                        if sel_vec is not None:
                            sim = np.dot(item_vec, sel_vec) / (np.linalg.norm(item_vec) * np.linalg.norm(sel_vec))
                            if sim > max_sim_to_selected:
                                max_sim_to_selected = sim
                
                mmr_score = (lambda_param * relevance) - ((1 - lambda_param) * max_sim_to_selected)
                
                if mmr_score > best_mmr_score:
                    best_mmr_score = mmr_score
                    best_item = item
            
            if best_item:
                selected.append(best_item)
                pool.remove(best_item)
            else:
                break
                
        return selected