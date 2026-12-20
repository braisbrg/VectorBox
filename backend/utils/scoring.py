"""Similarity normalization scales (query->film vs film->film) and batch cosine helper."""

from typing import Any, Dict

import numpy as np

# Gem obscurity thresholds (shared between /me/profile, /me/stats, and /why).
# 2.6% of catalogue rows have no IMDb count and the TMDB fallback is scaled by 40.
GEM_IMDB_VOTES = 50_000
GEM_TMDB_VOTES = GEM_IMDB_VOTES // 40

QUERY_MIN_SIM = 0.2
QUERY_MAX_SIM = 0.7


def normalize_similarity_score(score: float) -> float:
    """Map query->film cosine to 60..99 scale."""
    if score > QUERY_MAX_SIM:
        return min(99.0, 90.0 + (score - QUERY_MAX_SIM) * 100)
    normalized = max(0.0, min(1.0, (score - QUERY_MIN_SIM) / (QUERY_MAX_SIM - QUERY_MIN_SIM)))
    return 60.0 + normalized * 30.0


FILM_NOISE_P50 = 0.47
FILM_NOISE_TOP = 0.695
FILM_NEIGH_P50 = 0.77
FILM_NEIGH_TOP = 0.85


def normalize_film_similarity_score(score: float) -> float:
    """Map film->film cosine to 60..99 piecewise percentile scale."""
    if score <= FILM_NOISE_P50:
        return 60.0
    if score <= FILM_NOISE_TOP:
        return 60.0 + (score - FILM_NOISE_P50) / (FILM_NOISE_TOP - FILM_NOISE_P50) * 15.0
    if score <= FILM_NEIGH_P50:
        return 75.0 + (score - FILM_NOISE_TOP) / (FILM_NEIGH_P50 - FILM_NOISE_TOP) * 13.0
    if score <= FILM_NEIGH_TOP:
        return 88.0 + (score - FILM_NEIGH_P50) / (FILM_NEIGH_TOP - FILM_NEIGH_P50) * 10.0
    return 99.0


def batch_cosine_similarities(vectors_map: Dict[int, Any], target_unit: Any) -> Dict[int, float]:
    """Compute cosine similarity against a target vector in one BLAS matrix product."""
    if not vectors_map or target_unit is None:
        return {}
    t = np.asarray(target_unit, dtype=np.float32)
    t_norm = float(np.linalg.norm(t))
    if t_norm <= 0:
        return {}
    t = t / t_norm

    ids: list[int] = []
    rows: list[Any] = []
    for k, v in vectors_map.items():
        if v is not None:
            ids.append(k)
            rows.append(v)
    if not rows:
        return {}

    mat = np.asarray(rows, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1)
    valid = norms > 0
    if not np.any(valid):
        return {k: 0.0 for k in ids}
    sims = np.zeros(len(ids), dtype=np.float32)
    sims[valid] = (mat[valid] / norms[valid, None]) @ t
    return {k: float(s) for k, s in zip(ids, sims)}
