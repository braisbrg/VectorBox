"""Weighted L2-normalized anti-vector of negative ratings/rejections (shared by engine & service)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie, UserRating
from services.qdrant_service import QdrantService


HALF_LIFE_DAYS = 365
MIN_NEGATIVE_FILMS = 3       # below this the signal is too noisy — return None
MAX_NEGATIVE_FILMS = 50      # cap query cost; older entries drop off via decay
MIN_EFFECTIVE_WEIGHT = 0.05  # films whose decayed weight falls below this are skipped
UNSET = object()             # distinguishes "not precomputed" from "precomputed as None"


# Relative decile so penalty stays self-calibrated across users (unlike fixed cosine thresholds).
ANTI_SIMILARITY_DEMOTE_FRACTION = 0.10


def most_anti_similar(cos_by_id: dict, fraction: float = ANTI_SIMILARITY_DEMOTE_FRACTION) -> set:
    """Return IDs in the top `fraction` closest to the anti-vector (min 1, ties kept)."""
    if not cos_by_id:
        return set()
    k = max(1, round(fraction * len(cos_by_id)))
    corte = sorted(cos_by_id.values(), reverse=True)[k - 1]
    return {i for i, c in cos_by_id.items() if c >= corte}


def _rating_weight(is_rejected: bool, rating: Optional[float]) -> Optional[float]:
    """Map a negative rating to its raw (pre-decay) anti-vector weight.

    Most users never rate below 3 stars, so the legacy <=2 floor produced
    None for almost everyone. Mild 3-star negatives carry a small weight
    so the vector stays alive for typical users.
    """
    if is_rejected:
        return 2.0
    if rating is None:
        return None
    if rating <= 2.0:
        return 1.5
    if rating <= 2.5:
        return 1.0
    if rating <= 3.0:
        return 0.4
    return None


async def compute_anti_vector(
    user_id: int,
    db: AsyncSession,
    qdrant: QdrantService,
) -> Optional[list[float]]:
    """Return the user's anti-vector, or None when there's too little signal.

    Pulls up to 50 negative entries (`is_rejected=True` OR `rating <= 3.0`),
    weights each by rating bucket × age-decay (365-day half-life), and
    returns the L2-normalized weighted mean of their stored Qdrant vectors.
    """
    rating_result = await db.execute(
        select(UserRating, Movie.tmdb_id)
        .join(Movie, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id)
        .where(or_(UserRating.is_rejected.is_(True), UserRating.rating <= 3.0))
        # Order by watched_date DESC so LIMIT picks recent negatives before decay runs.
        .order_by(UserRating.watched_date.desc().nullslast())
        .limit(MAX_NEGATIVE_FILMS)
    )
    rows = rating_result.all()
    if len(rows) < MIN_NEGATIVE_FILMS:
        return None

    tmdb_ids = [tmdb_id for _, tmdb_id in rows if tmdb_id is not None]
    if len(tmdb_ids) < MIN_NEGATIVE_FILMS:
        return None

    vectors_map = await qdrant.get_vectors_batch(tmdb_ids)
    if len(vectors_map) < MIN_NEGATIVE_FILMS:
        return None

    now = datetime.now(timezone.utc)
    weighted_vectors: list[np.ndarray] = []
    weights: list[float] = []

    for ur, tmdb_id in rows:
        vec = vectors_map.get(tmdb_id)
        if vec is None:
            continue
        raw_w = _rating_weight(bool(ur.is_rejected), ur.rating)
        if raw_w is None:
            continue

        # Never fall back to created_at (import timestamp); undated rows use one half-life.
        ref_date = ur.watched_date
        if ref_date is not None:
            if ref_date.tzinfo is None:
                ref_date = ref_date.replace(tzinfo=timezone.utc)
            days_ago = max(0, (now - ref_date).days)
        else:
            days_ago = HALF_LIFE_DAYS  # undated rows assumed one half-life old
        w = raw_w * (0.5 ** (days_ago / HALF_LIFE_DAYS))

        if w < MIN_EFFECTIVE_WEIGHT:
            continue
        weighted_vectors.append(np.array(vec) * w)
        weights.append(w)

    if len(weighted_vectors) < MIN_NEGATIVE_FILMS:
        return None

    def _compute_mean() -> list[float]:
        total = float(sum(weights))
        mean = np.sum(np.stack(weighted_vectors), axis=0) / total
        norm = float(np.linalg.norm(mean))
        if norm > 0:
            mean = mean / norm
        return mean.tolist()

    return await asyncio.get_running_loop().run_in_executor(None, _compute_mean)
