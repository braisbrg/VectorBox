"""
K-Means Clustering Service for User Taste Profiles
Implements dynamic clustering: n_clusters = min(5, max(2, total_movies // 20))
"""
from sklearn.cluster import KMeans
from sklearn.preprocessing import normalize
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

# Long half-life preserves the all-time taste core across the 5 non-fresh slots.
ANCHOR_HALF_LIFE_DAYS = 1095.0


def select_anchors(scored, recent, n_anchors: int):
    """Best-of-all-time anchors, reserving up to RECENT_ANCHORS slots for newest watches."""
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


def guarded_rewatch_bonus(
    rating: Optional[float],
    is_liked: bool,
    watch_count: Optional[int],
    *,
    step: float = 0.08,
    cap: float = 0.15,
) -> float:
    """Bounded log2 rewatch bonus only for genuine favorites (>=4.0★ or liked)."""
    count = int(watch_count or 1)
    if count < 2:
        return 0.0
    if not (bool(is_liked) or (rating is not None and float(rating) >= 4.0)):
        return 0.0
    return min(cap, step * math.log2(count))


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
        if ur.rating is None:
            # Unrated likes map to theoretical 4.5★ without stacking an extra heart boost,
            # preserving strict 5.0★ > 4.5★+like > unrated-like ordering.
            base = (4.5 - 2.5) / 2.5 if ur.is_liked else 0.0
        else:
            base = max(0.0, (ur.rating - 2.5) / 2.5) + (0.25 if ur.is_liked else 0.0)
        base += guarded_rewatch_bonus(
            ur.rating, bool(ur.is_liked), getattr(ur, "watch_count", 1), step=0.08, cap=0.15
        )
        decay = _recency_decay(ur.watched_date, now, half_life_days)
        scored.append((base * (neutral_decay if decay is None else decay), ur, m))
    return scored, now


from utils.genre_utils import GENERIC_GENRES as _GENERIC_GENRES

_RATING_WEIGHT_TIERS = ((4.5, 1.0), (4.0, 0.85), (3.5, 0.65), (3.0, 0.35), (2.0, 0.15))


def _compute_kmeans_weights(
    aligned_entries: List[Tuple[UserRating, float]],
    use_recency_bias: bool,
) -> np.ndarray:
    """Compute per-film KMeans sample weights aligned 1:1 with the clustered vector matrix."""
    now = datetime.now(timezone.utc)
    weights = []
    for rating_obj, r in aligned_entries:
        w = next((wt for thresh, wt in _RATING_WEIGHT_TIERS if r >= thresh), 0.05)
        if use_recency_bias and (decay := _recency_decay(rating_obj.watched_date, now, 730.0)) is not None:
            w *= max(0.6, decay)
        wc = getattr(rating_obj, "watch_count", 1) or 1
        if bool(getattr(rating_obj, "is_liked", False)) or r >= 4.0:
            if wc >= 3:
                w = min(w * 1.5, 1.0)
            elif wc == 2:
                w = min(w * 1.2, 1.0)
        weights.append(w)
    return np.array(weights, dtype=np.float32)


def _cluster_k_bounds(n: int) -> Tuple[int, int]:
    """Size-aware [k_min, k_max] bounds so large libraries don't collapse to k=2..3."""
    if n < 40:
        k_hi = min(3, max(2, n // 5))
        return 2, max(2, k_hi)
    k_hi = min(8, max(3, n // 15))
    k_lo = min(k_hi, max(2, round(math.sqrt(n / 18))))
    return k_lo, k_hi


def _adaptive_genre_alpha(n: int, target: float = 0.15) -> float:
    """Pure centered semantics for small libraries (n<40), ramping to `target` at n>=120."""
    if n < 40:
        return 0.0
    return target * min(1.0, (n - 40) / 80.0)


def _idf_genre_matrix(genres_list: List[List[str]]) -> np.ndarray:
    """Build L2-normalized IDF-weighted multi-hot genre matrix (row-aligned)."""
    n = len(genres_list)
    df: Counter = Counter()
    for genres in genres_list:
        for g in set(genres or []):
            df[g] += 1
    vocab = sorted(df.keys())
    g_idx = {g: i for i, g in enumerate(vocab)}
    mat = np.zeros((n, max(1, len(vocab))), dtype=np.float32)
    for row_i, genres in enumerate(genres_list):
        for g in set(genres or []):
            mat[row_i, g_idx[g]] = math.log((n + 1) / (df[g] + 1)) + 1.0
    return normalize(mat)


def _build_cluster_feature_matrix(
    X_raw: np.ndarray,
    genres_list: List[List[str]],
    *,
    alpha_target: float = 0.15,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return (centered_semantic_unit, clustering_features_unit) using G8_adaptive_015."""
    X_unit = normalize(np.asarray(X_raw, dtype=np.float32))
    X_centered = normalize(X_unit - X_unit.mean(axis=0))
    alpha = _adaptive_genre_alpha(len(X_unit), target=alpha_target)
    if alpha <= 0.0:
        return X_centered, X_centered
    G_norm = _idf_genre_matrix(genres_list)
    X_cluster = normalize(np.hstack([X_centered, alpha * G_norm]))
    return X_centered, X_cluster


def _merge_small_clusters(labels: np.ndarray, X_space: np.ndarray, min_size: int) -> np.ndarray:
    """Merge clusters smaller than `min_size` into nearest surviving centroid; relabel 0..k-1."""
    labels = labels.copy()
    X_unit = normalize(np.asarray(X_space, dtype=np.float32))
    while True:
        counts = Counter(labels.tolist())
        small = [cid for cid, cnt in counts.items() if cnt < min_size]
        large = [cid for cid, cnt in counts.items() if cnt >= min_size]
        if not small or not large:
            break
        centroids: Dict[int, np.ndarray] = {}
        for cid in large:
            c = X_unit[labels == cid].mean(axis=0)
            nrm = float(np.linalg.norm(c))
            centroids[cid] = c / (nrm if nrm > 0 else 1.0)
        cid_small = min(small, key=lambda c: counts[c])
        for idx in np.where(labels == cid_small)[0]:
            best_cid = max(large, key=lambda lc: float(X_unit[idx] @ centroids[lc]))
            labels[idx] = best_cid
    uniq = sorted(set(labels.tolist()))
    remap = {old: new for new, old in enumerate(uniq)}
    return np.array([remap[int(l)] for l in labels], dtype=int)


def compute_dynamic_anchor_count(n_eligible: int) -> int:
    """Dynamic Signal A anchor count in [7, 15] scaling gently with library size."""
    return max(7, min(15, round(math.sqrt(max(1, n_eligible)) * 0.85)))


def compute_cluster_importance(size: float, avg_rating: float, liked_ratio: float = 0.0) -> float:
    """Proportional cluster importance preserving dominant-taste weight (size**0.75)."""
    return (
        (max(1.0, float(size)) ** 0.75)
        * ((max(3.0, float(avg_rating)) / 4.0) ** 1.5)
        * (1.0 + 0.15 * float(liked_ratio))
    )


def _append_unique_anchor(
    chosen: List[Movie],
    chosen_ids: Set[int],
    used_cols: Set[int],
    movie: Movie,
    *,
    dedup_collection: bool = True,
) -> bool:
    if movie.tmdb_id in chosen_ids:
        return False
    col_id = getattr(movie, "collection_id", None)
    if dedup_collection and col_id is not None and col_id in used_cols:
        return False
    chosen.append(movie)
    chosen_ids.add(movie.tmdb_id)
    if col_id is not None:
        used_cols.add(col_id)
    return True


def select_cluster_anchors(
    scored_rows: List[Tuple[float, Movie]],
    recent: List[Tuple[datetime, Movie]],
    n_anchors: int,
    cluster_by_tmdb: Dict[int, int],
    cluster_importance: Dict[int, float],
) -> List[Movie]:
    """Select `n_anchors` with recency reservation, saga dedup, and proportional cluster coverage."""
    chosen: List[Movie] = []
    chosen_ids: Set[int] = set()
    used_cols: Set[int] = set()

    for _, m in sorted(recent, key=lambda x: -x[0].timestamp()):
        if len(chosen) >= RECENT_ANCHORS or len(chosen) >= n_anchors:
            break
        _append_unique_anchor(chosen, chosen_ids, used_cols, m, dedup_collection=True)

    rem = n_anchors - len(chosen)
    if rem <= 0:
        return chosen

    by_cluster: Dict[int, List[Movie]] = {}
    for _, m in scored_rows:
        cid = cluster_by_tmdb.get(m.tmdb_id)
        if cid is not None:
            by_cluster.setdefault(cid, []).append(m)

    active_cids = [cid for cid in sorted(cluster_importance.keys(), key=lambda c: -cluster_importance[c]) if by_cluster.get(cid)]
    if active_cids:
        alloc: Dict[int, int] = {cid: 0 for cid in active_cids}
        slots_left = rem
        covered_in_fresh = {cluster_by_tmdb.get(m.tmdb_id) for m in chosen}
        for cid in active_cids:
            if slots_left <= 0:
                break
            if cid not in covered_in_fresh:
                alloc[cid] += 1
                slots_left -= 1

        total_imp = sum(max(0.0, cluster_importance[cid]) for cid in active_cids) or 1.0
        if slots_left > 0:
            raw_shares = {cid: slots_left * (max(0.0, cluster_importance[cid]) / total_imp) for cid in active_cids}
            for cid in active_cids:
                take = int(math.floor(raw_shares[cid]))
                alloc[cid] += take
                slots_left -= take
            for cid in sorted(active_cids, key=lambda c: -(raw_shares[c] - math.floor(raw_shares[c]))):
                if slots_left <= 0:
                    break
                alloc[cid] += 1
                slots_left -= 1

        for cid in active_cids:
            need = alloc[cid]
            picked_c = 0
            for m in by_cluster[cid]:
                if picked_c >= need or len(chosen) >= n_anchors:
                    break
                if _append_unique_anchor(chosen, chosen_ids, used_cols, m, dedup_collection=True):
                    picked_c += 1

    # Fill any remaining anchor slots from overall ranking (first saga-deduped, then un-deduped).
    for dedup_col in (True, False):
        if len(chosen) >= n_anchors:
            break
        for _, m in scored_rows:
            if len(chosen) >= n_anchors:
                break
            _append_unique_anchor(chosen, chosen_ids, used_cols, m, dedup_collection=dedup_col)
    return chosen


def apply_proportional_cluster_cap(
    ordered_ids: List[int],
    cand_cluster_map: Dict[int, int],
    cluster_importance: Dict[int, float],
    pool_size: int = 20,
) -> List[int]:
    """Cap per-cluster dominance in the head `pool_size` proportionally to cluster importance."""
    if len(ordered_ids) <= 1 or len(cluster_importance) < 2 or pool_size <= 0:
        return list(ordered_ids)
    total_imp = sum(max(0.0, v) for v in cluster_importance.values())
    if total_imp <= 0:
        return list(ordered_ids)

    max_head_cap = min(pool_size, round(pool_size * 0.80) + 1)
    caps = {
        cid: max(3, min(max_head_cap, round(pool_size * (max(0.0, imp) / total_imp) * 1.15) + 1))
        for cid, imp in cluster_importance.items()
    }

    taken: List[int] = []
    taken_set: Set[int] = set()
    per_cluster: Dict[int, int] = {}
    for mid in ordered_ids:
        if len(taken) >= pool_size:
            break
        cid = cand_cluster_map.get(mid)
        if cid is None or per_cluster.get(cid, 0) < caps.get(cid, pool_size):
            taken.append(mid)
            taken_set.add(mid)
            if cid is not None:
                per_cluster[cid] = per_cluster.get(cid, 0) + 1

    for mid in ordered_ids:
        if mid not in taken_set:
            taken.append(mid)
    return taken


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
        *,
        k_min: Optional[int] = None,
        k_max: Optional[int] = None,
        metric: str = "cosine",
        allow_small_silhouette: bool = False,
    ) -> int:
        """
        Pick k via silhouette score over k ∈ [k_min, k_max].

        Falls back to `min(5, max(2, n_movies // 20))` when X is absent or when
        `n_movies < 30` unless `allow_small_silhouette=True`.
        """
        if X is None or (n_movies < 30 and not allow_small_silhouette):
            n_clusters = max(2, n_movies // 20)
            return min(5, n_clusters)

        from sklearn.metrics import silhouette_score

        k_hi = k_max if k_max is not None else min(12, max(3, n_movies // 20))
        k_lo = k_min if k_min is not None else 3
        k_hi = max(2, min(k_hi, n_movies - 1))
        k_lo = max(2, min(k_lo, k_hi))
        if k_hi <= k_lo:
            return k_lo

        best_k = k_lo
        best_score = -2.0
        n_init = 10 if (k_hi - k_lo) <= 6 else 5
        for k in range(k_lo, k_hi + 1):
            km = KMeans(n_clusters=k, random_state=42, n_init=n_init, max_iter=200)
            if sample_weights is not None:
                labels = km.fit_predict(X, sample_weight=sample_weights)
            else:
                labels = km.fit_predict(X)
            if len(set(labels.tolist())) < 2:
                continue
            sample_size = min(500, n_movies)
            score = float(silhouette_score(X, labels, metric=metric, sample_size=sample_size, random_state=42))
            if score > best_score:
                best_score = score
                best_k = k
        logger.info(f"Silhouette-optimal k={best_k} (score={best_score:.3f}, n={n_movies}, metric={metric})")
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
            f"Representative films in this taste cluster (medoid + core + favorites):\n  - "
            + "\n  - ".join(titles_with_year)
            + f"\n\nDominant genres: {genres_str}"
            + (f"\nStats: {stats_str}" if stats_str else "")
            + "\n\nName this cluster's shared mood, subgenre, setting, or visual/narrative sensibility in 2-4 evocative English words. "
            "Examples of GOOD labels: "
            "'Hardboiled 40s Noir', 'Revisionist Frontier Westerns', 'Melancholic European Romance', "
            "'Paranoid Psychological Thrillers', 'Hand-Drawn Fantasy Worlds', 'Deadpan Indie Comedy'. "
            "\n\nNEVER use empty praise or popularity filler words: Critically Acclaimed, Acclaimed, Mainstream, "
            "Popular, Modern Classic, Classic, Must-Watch, Epic Narrative, Masterpiece, or Cinema. "
            "A cluster can span decades and still share a coherent emotional register or style. "
            "ONLY if the films truly share no mood/theme/style, return 'Mixed [Dominant Genre]'. "
            "\n\nRespond with ONLY the 2-4 word label. No quotes, no explanation, no trailing punctuation."
        )

        from services.cinematic_enricher import (
            _strip_think, _get_model_chain, _REASONING_EFFORT,
            _parse_retry_after, _is_daily_limit,
        )
        # Cascade ENRICH_CHAIN (separate TPM buckets); wait once on full 429 before genre fallback.
        messages = [
            {
                "role": "system",
                "content": (
                    "You name film taste clusters in 2-4 specific English words capturing mood, subgenre, or aesthetic. "
                    "Never use generic filler like Critically Acclaimed, Mainstream, Popular, Classic, or Masterpiece. "
                    "No quotes or trailing punctuation."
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
        aligned_entries = []
        movies_data = []

        for rating, movie in ratings_movies:
            vector = raw_vectors_map.get(movie.tmdb_id)
            if vector is not None:
                effective_rating = rating.rating
                if effective_rating is None:
                    if rating.is_liked:
                        effective_rating = 4.5
                    elif (rating.watch_count or 1) >= 2:
                        effective_rating = 3.5

                if effective_rating is None:
                    continue

                vectors.append(vector)
                aligned_entries.append((rating, float(effective_rating)))
                movies_data.append({
                    "id": movie.id,
                    "tmdb_id": movie.tmdb_id,
                    "title": movie.title,
                    "year": movie.year,
                    "genres": movie.genres or [],
                    "rating": float(effective_rating),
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

        try:
            loop = asyncio.get_running_loop()
            X_centered, X_cluster = await loop.run_in_executor(
                None,
                functools.partial(
                    _build_cluster_feature_matrix,
                    X,
                    [m["genres"] for m in movies_data],
                    alpha_target=0.15,
                ),
            )
        except Exception as e:
            logger.error(f"Normalization failed: {e}")
            return []

        # sample_weight stays strictly aligned 1:1 with `vectors` / `X_cluster`.
        weights_array = _compute_kmeans_weights(aligned_entries, use_recency_bias)

        def _fit_clusters_sync():
            k_lo, k_hi = _cluster_k_bounds(len(vectors))
            k = self.calculate_optimal_clusters(
                len(vectors),
                X=X_cluster,
                sample_weights=weights_array,
                k_min=k_lo,
                k_max=k_hi,
                metric="cosine",
                allow_small_silhouette=True,
            )
            km = KMeans(
                n_clusters=k,
                random_state=42,
                n_init=10,
                max_iter=300,
            )
            raw_labels = km.fit_predict(X_cluster, sample_weight=weights_array)
            merged_labels = _merge_small_clusters(raw_labels, X_cluster, min_size=5 if len(vectors) >= 20 else 3)
            return merged_labels, len(set(merged_labels.tolist()))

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
        
        for cluster_id in sorted(set(cluster_labels.tolist())):
            cluster_indices = np.where(cluster_labels == cluster_id)[0]
            cluster_movies = [movies_data[i] for i in cluster_indices]

            if not cluster_movies:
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

            sub_centered = X_centered[cluster_indices]
            medoid_movie_id = _pick_cluster_medoid(cluster_movies, sub_centered, dominant_genres)

            c_mean = sub_centered.mean(axis=0)
            c_norm = float(np.linalg.norm(c_mean))
            centroid_unit = c_mean / (c_norm if c_norm > 0 else 1.0)
            centroid_order = np.argsort(-(sub_centered @ centroid_unit)).tolist()

            # Build prototype IDs (medoid + top-4 closest to centroid) and LLM label sample (medoid + core + favorites).
            by_internal_id = {m["id"]: m for m in cluster_movies}
            proto_ids: List[int] = [medoid_movie_id]
            for pos in centroid_order:
                mid = cluster_movies[pos]["id"]
                if mid not in proto_ids:
                    proto_ids.append(mid)
                if len(proto_ids) >= 5:
                    break
            sample_movie_ids = proto_ids[:5]

            cluster_movies_sorted = sorted(cluster_movies, key=lambda x: x["rating"], reverse=True)
            label_films_seq: List[Dict] = []
            seen_label_ids: Set[int] = set()
            for candidate in (
                [by_internal_id[medoid_movie_id]]
                + [cluster_movies[pos] for pos in centroid_order[:6]]
                + cluster_movies_sorted[:5]
            ):
                if candidate["id"] not in seen_label_ids:
                    seen_label_ids.add(candidate["id"])
                    label_films_seq.append(candidate)
                if len(label_films_seq) >= 12:
                    break
            sample_films = [
                {"title": m["title"], "year": m.get("year")}
                for m in label_films_seq
            ]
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
                cluster_id=int(cluster_id),
                cluster_label=label,
                movie_count=len(cluster_movies),
                avg_rating=float(avg_rating),
                dominant_genres=dominant_genres,
                sample_movie_ids=sample_movie_ids,
                medoid_movie_id=medoid_movie_id,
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
        """Multi-anchor RRF (Signal A): consensus films (>=2 anchors) sort first; falls back to global centroid."""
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

        n_anchors = compute_dynamic_anchor_count(len(all_ratings))
        PER_ANCHOR_LIMIT = 20
        K_RRF = 60

        user_clusters = (
            await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))
        ).scalars().all()

        proto_internal_ids: Set[int] = set()
        for uc in user_clusters:
            if uc.medoid_movie_id:
                proto_internal_ids.add(uc.medoid_movie_id)
            for sid in (uc.sample_movie_ids or []):
                proto_internal_ids.add(sid)

        proto_internal_to_tmdb: Dict[int, int] = {}
        if len(user_clusters) >= 2 and proto_internal_ids:
            p_rows = (
                await db.execute(select(Movie.id, Movie.tmdb_id).where(Movie.id.in_(proto_internal_ids)))
            ).all()
            proto_internal_to_tmdb = {pid: tid for pid, tid in p_rows if tid}

        eligible_tmdb_ids = [m.tmdb_id for _, m in scored]
        batch_fetch_ids = list(dict.fromkeys(eligible_tmdb_ids + list(proto_internal_to_tmdb.values())))
        all_vecs_map = await self.qdrant.get_vectors_batch(batch_fetch_ids) if batch_fetch_ids else {}

        mean_vec: Optional[np.ndarray] = None
        proto_vecs: Dict[int, np.ndarray] = {}
        cluster_importance: Dict[int, float] = {}
        cluster_by_tmdb: Dict[int, int] = {}

        if len(user_clusters) >= 2:
            raw_elig_vecs = []
            for tid in eligible_tmdb_ids:
                v = all_vecs_map.get(tid)
                if v is not None:
                    arr = np.asarray(v, dtype=np.float32)
                    nrm = float(np.linalg.norm(arr))
                    if nrm > 0:
                        raw_elig_vecs.append(arr / nrm)
            if len(raw_elig_vecs) >= 2:
                mean_vec = np.vstack(raw_elig_vecs).mean(axis=0)
                for uc in user_clusters:
                    uc_proto_vecs = []
                    for pid in dict.fromkeys([uc.medoid_movie_id, *(uc.sample_movie_ids or [])]):
                        tid = proto_internal_to_tmdb.get(pid) if pid else None
                        v = all_vecs_map.get(tid) if tid else None
                        if v is not None:
                            arr = np.asarray(v, dtype=np.float32)
                            nrm = float(np.linalg.norm(arr))
                            if nrm > 0:
                                uc_proto_vecs.append(arr / nrm)
                    if uc_proto_vecs:
                        pc = np.vstack(uc_proto_vecs).mean(axis=0) - mean_vec
                        pn = float(np.linalg.norm(pc))
                        if pn > 0:
                            proto_vecs[uc.cluster_id] = pc / pn

            if len(proto_vecs) >= 2 and mean_vec is not None:
                c_liked: Dict[int, int] = {}
                c_tot: Dict[int, int] = {}
                for _, ur, m in scored_rows:
                    v = all_vecs_map.get(m.tmdb_id)
                    if v is None:
                        continue
                    arr = np.asarray(v, dtype=np.float32)
                    nrm = float(np.linalg.norm(arr))
                    if nrm <= 0:
                        continue
                    u_c = (arr / nrm) - mean_vec
                    un = float(np.linalg.norm(u_c))
                    if un <= 0:
                        continue
                    u_c = u_c / un
                    cid = max(proto_vecs.keys(), key=lambda c: float(u_c @ proto_vecs[c]))
                    cluster_by_tmdb[m.tmdb_id] = cid
                    c_tot[cid] = c_tot.get(cid, 0) + 1
                    if ur.is_liked:
                        c_liked[cid] = c_liked.get(cid, 0) + 1
                for uc in user_clusters:
                    if uc.cluster_id in proto_vecs:
                        tot = c_tot.get(uc.cluster_id, 0)
                        liked_ratio = (c_liked.get(uc.cluster_id, 0) / tot) if tot else 0.0
                        cluster_importance[uc.cluster_id] = compute_cluster_importance(
                            uc.movie_count or max(1, tot),
                            uc.avg_rating or 4.0,
                            liked_ratio=liked_ratio,
                        )

        if len(cluster_importance) >= 2 and cluster_by_tmdb:
            anchors = select_cluster_anchors(scored, recent, n_anchors, cluster_by_tmdb, cluster_importance)
        else:
            anchors = select_cluster_anchors(scored, recent, n_anchors, {}, {})

        # Per-anchor search + RRF aggregation (parallelized across anchors)
        rrf_scores: Dict[int, float] = {}
        anchor_count: Dict[int, int] = {}
        valid_anchors = [(m, all_vecs_map[m.tmdb_id]) for m in anchors if all_vecs_map.get(m.tmdb_id)]
        anchors_used = len(valid_anchors)
        if valid_anchors:
            search_batches = await asyncio.gather(
                *[
                    self.qdrant.search_similar(
                        query_vector=list(vec),
                        limit=PER_ANCHOR_LIMIT + 5,
                        filters=search_filters,
                    )
                    for _, vec in valid_anchors
                ]
            )
            for (m, _), hits in zip(valid_anchors, search_batches):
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

        # Rank with soft consensus boost (+20% per confirming anchor, capped at +60%),
        # preserving single-anchor niche discoveries instead of a hard consensus cliff.
        ordered_ids = sorted(
            rrf_scores.keys(),
            key=lambda mid: rrf_scores[mid] * (1.0 + 0.20 * min(anchor_count[mid] - 1, 3)),
            reverse=True,
        )

        if len(cluster_importance) >= 2 and mean_vec is not None and ordered_ids:
            head_n = min(len(ordered_ids), max(60, limit * 2))
            cand_vecs = await self.qdrant.get_vectors_batch(ordered_ids[:head_n])
            cand_cluster_map: Dict[int, int] = {}
            for mid in ordered_ids[:head_n]:
                v = cand_vecs.get(mid)
                if v is None:
                    continue
                arr = np.asarray(v, dtype=np.float32)
                nrm = float(np.linalg.norm(arr))
                if nrm <= 0:
                    continue
                u_c = (arr / nrm) - mean_vec
                un = float(np.linalg.norm(u_c))
                if un > 0:
                    cand_cluster_map[mid] = max(proto_vecs.keys(), key=lambda c: float((u_c / un) @ proto_vecs[c]))
            ordered_ids = apply_proportional_cluster_cap(
                ordered_ids,
                cand_cluster_map,
                cluster_importance,
                pool_size=min(20, max(10, limit)),
            )

        # Over-fetch (limit * 5) so caller's quality gate has headroom
        target = max(limit * 5, limit + offset)
        result_ids = ordered_ids[offset : offset + target]

        recommendations = [
            {"movie_id": mid, "score": rrf_scores[mid]}
            for mid in result_ids
        ][:limit * 5]

        consensus_n = sum(1 for n in anchor_count.values() if n >= 2)
        logger.info(
            f"User {user_id} G2 Recs: anchors_used={anchors_used}/{n_anchors}, "
            f"clusters={len(cluster_importance)}, consensus={consensus_n}, "
            f"single={len(anchor_count) - consensus_n}, returned={len(recommendations)}."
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
        """Vectorized Maximal Marginal Relevance (MMR) reranking."""
        if not candidates or limit <= 0:
            return []
        n = len(candidates)
        relevances = np.array([c["score"] for c in candidates], dtype=np.float32)
        available = np.ones(n, dtype=bool)
        max_sim = np.zeros(n, dtype=np.float32)

        vec_indices: list[int] = []
        raw_vecs: list[np.ndarray] = []
        for idx, item in enumerate(candidates):
            vec = vectors_map.get(item["movie_id"])
            if vec is not None:
                arr = np.asarray(vec, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if norm > 0:
                    vec_indices.append(idx)
                    raw_vecs.append(arr / norm)

        unit_by_idx: dict[int, int] = {orig_i: row_i for row_i, orig_i in enumerate(vec_indices)}
        unit_mat = np.vstack(raw_vecs) if raw_vecs else None

        selected: List[Dict] = []
        while len(selected) < limit and np.any(available):
            mmr_scores = np.where(
                available,
                (lambda_param * relevances) - ((1.0 - lambda_param) * max_sim),
                -np.inf,
            )
            best_idx = int(np.argmax(mmr_scores))
            if float(mmr_scores[best_idx]) <= -1.0:
                break
            selected.append(candidates[best_idx])
            available[best_idx] = False
            if unit_mat is not None and best_idx in unit_by_idx:
                sims_to_chosen = unit_mat @ unit_mat[unit_by_idx[best_idx]]
                for orig_i, row_i in unit_by_idx.items():
                    if available[orig_i] and sims_to_chosen[row_i] > max_sim[orig_i]:
                        max_sim[orig_i] = sims_to_chosen[row_i]

        return selected