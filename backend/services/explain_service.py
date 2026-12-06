"""Explanation (/why) and taste-map projection (/space) computations."""
import asyncio
from typing import Dict
from fastapi import HTTPException
import numpy as np
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie, UserCluster, UserRating
from routers.users import GEM_IMDB_VOTES, GEM_TMDB_VOTES
from services.feed_service import get_cached_rank
from services.qdrant_service import QdrantService


def why_library_query(user_id: int, tmdb_id: int):
    """Rated films used to explain why a film was recommended, capped at 300."""
    return (
        select(UserRating, Movie)
        .join(Movie, Movie.id == UserRating.movie_id)
        .where(
            UserRating.user_id == user_id,
            UserRating.rating.isnot(None),
            Movie.tmdb_id != tmdb_id,
        )
        .order_by(desc(UserRating.rating), desc(UserRating.watched_date).nullslast(), UserRating.id)
        .limit(300)
    )


def space_queries(user_id: int):
    """Capped queries for the taste map: rated library (450) and watchlist (150)."""
    rated_q = (
        select(UserRating, Movie)
        .join(Movie, Movie.id == UserRating.movie_id)
        .where(
            UserRating.user_id == user_id,
            UserRating.rating.isnot(None),
            UserRating.is_rejected.is_(False),
        )
        .order_by(desc(UserRating.watched_date).nullslast(), desc(UserRating.rating), UserRating.id)
        .limit(450)
    )
    watch_q = (
        select(UserRating, Movie)
        .join(Movie, Movie.id == UserRating.movie_id)
        .where(
            UserRating.user_id == user_id,
            UserRating.rating.is_(None),
            UserRating.is_watchlist.is_(True),
            UserRating.is_rejected.is_(False),
        )
        .order_by(UserRating.watchlist_rank.asc().nulls_last(), UserRating.id)
        .limit(150)
    )
    return rated_q, watch_q


def _cosine(a: np.ndarray, a_norm: float, vec) -> float:
    v = np.asarray(vec, dtype=np.float32)
    return float(np.dot(a, v) / (a_norm * (np.linalg.norm(v) or 1.0)))


async def build_why_explanation(
    user_id: int, tmdb_id: int, db: AsyncSession, qdrant: QdrantService
) -> dict:
    """Compute recommendation legibility breakdown for one film vs `user_id`."""
    movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not movie:
        raise HTTPException(status_code=404, detail="Movie not in catalogue")

    target_vec = await qdrant.get_vector(tmdb_id)
    rated_rows = (await db.execute(why_library_query(user_id, tmdb_id))).all()

    neighbors: list[dict] = []
    anchors: list[dict] = []
    max_sim = 0.0

    if target_vec is not None and rated_rows:
        vec_map = await qdrant.get_vectors_batch([m.tmdb_id for _, m in rated_rows])
        t = np.asarray(target_vec, dtype=np.float32)
        t_norm = float(np.linalg.norm(t) or 1.0)
        scored = [
            (_cosine(t, t_norm, vec_map[m.tmdb_id]), r, m)
            for r, m in rated_rows
            if m.tmdb_id in vec_map
        ]
        scored.sort(key=lambda s: s[0], reverse=True)
        if scored:
            max_sim = max(0.0, scored[0][0])

        neighbors = [
            {"tmdb_id": m.tmdb_id, "title": m.title, "year": m.year, "dist": round(max(0.0, 1.0 - sim), 2), "poster_url": m.poster_path}
            for sim, _, m in scored[:5]
        ]
        anchor_pool = [(sim, r, m) for sim, r, m in scored if (r.rating or 0) >= 3.5][:3]
        weight_total = sum(max(s, 0.0) for s, _, _ in anchor_pool) or 1.0
        anchors = [
            {
                "tmdb_id": m.tmdb_id,
                "title": m.title,
                "year": m.year,
                "rating": r.rating,
                "weight": round(max(sim, 0.0) / weight_total, 2),
                "reason": (
                    f"rewatched {r.watch_count}x"
                    if (r.watch_count or 0) > 1
                    else f"rated {r.rating:g}★" + (f" · {r.watched_date.strftime('%b %Y').lower()}" if r.watched_date else "")
                ),
                "poster_url": m.poster_path,
            }
            for sim, r, m in anchor_pool
        ]

    cluster_out = None
    clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
    if target_vec is not None and clusters:
        medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
        if medoid_ids:
            medoid_movies = (await db.execute(select(Movie).where(Movie.id.in_(medoid_ids)))).scalars().all()
            medoid_tmdb = {m.id: m.tmdb_id for m in medoid_movies}
            medoid_vecs = await qdrant.get_vectors_batch(list(medoid_tmdb.values()))
            t = np.asarray(target_vec, dtype=np.float32)
            t_norm = float(np.linalg.norm(t) or 1.0)
            best = max(
                ((_cosine(t, t_norm, medoid_vecs[medoid_tmdb[c.medoid_movie_id]]), c)
                 for c in clusters if medoid_tmdb.get(c.medoid_movie_id) in medoid_vecs),
                key=lambda x: x[0],
                default=None,
            )
            if best:
                c = best[1]
                cluster_out = {"id": c.cluster_id, "name": c.cluster_label, "movie_count": c.movie_count, "avg_rating": c.avg_rating}

    director = (movie.directors or [None])[0]
    auteur_matches = (
        sum(1 for r, m in rated_rows if (r.rating or 0) >= 4.0 and director in (m.directors or []))
        if director and rated_rows
        else 0
    )
    auteur_out = (
        {"name": director, "films_rated": auteur_matches, "note": f"{auteur_matches} film{'s' if auteur_matches != 1 else ''} of theirs rated 4★+"}
        if auteur_matches
        else None
    )

    fame = movie.imdb_vote_count or (movie.vote_count or 0) * (GEM_IMDB_VOTES // GEM_TMDB_VOTES)
    quality = (movie.vectorbox_score or 0) / 100.0
    obscurity = 1.0 if fame < 5000 else 0.6 if fame < 20000 else 0.3 if fame < 100000 else 0.1
    gem_out = (
        {"vote_count": movie.imdb_vote_count or movie.vote_count or 0, "note": f"under-watched · Q{round(movie.vectorbox_score or 0):d}"}
        if obscurity >= 0.6 and quality >= 0.7
        else None
    )

    vibe_raw = max(max_sim, 0.05)
    auteur_raw = min(1.0, 0.45 * auteur_matches)
    gems_raw = quality * obscurity
    total = vibe_raw + auteur_raw + gems_raw
    trident = {
        "vibe": round(vibe_raw / total, 2),
        "auteur": round(auteur_raw / total, 2),
        "gems": round(gems_raw / total, 2),
    }

    rank_info = await get_cached_rank(user_id, tmdb_id)
    return {
        "tmdb_id": movie.tmdb_id,
        "title": movie.title,
        "year": movie.year,
        "runtime": movie.runtime,
        "director": director,
        "q": movie.vectorbox_score,
        "poster_url": movie.poster_path,
        "trident": trident,
        "anchors": anchors,
        "neighbors": neighbors,
        "cluster": cluster_out,
        "auteur": auteur_out,
        "gem": gem_out,
        "rank": rank_info[0] if rank_info else None,
        "rank_pool": rank_info[1] if rank_info else None,
    }


async def build_vector_space(user_id: int, db: AsyncSession, qdrant: QdrantService) -> dict:
    """2-D SVD projection of the user's rated + watchlist taste map."""
    rated_q, watch_q = space_queries(user_id)
    rows = list((await db.execute(rated_q)).all()) + list((await db.execute(watch_q)).all())
    if len(rows) < 3:
        return {"points": [], "centroid": None, "clusters": [], "total": 0}

    vec_map = await qdrant.get_vectors_batch([m.tmdb_id for _, m in rows])
    placed = [(r, m, vec_map[m.tmdb_id]) for r, m in rows if m.tmdb_id in vec_map]
    if len(placed) < 3:
        return {"points": [], "centroid": None, "clusters": [], "total": 0}

    clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
    medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
    medoid_tmdb: Dict[int, int] = {}
    if medoid_ids:
        medoid_movies = (await db.execute(select(Movie).where(Movie.id.in_(medoid_ids)))).scalars().all()
        medoid_tmdb = {m.id: m.tmdb_id for m in medoid_movies}
    medoid_vecs = await qdrant.get_vectors_batch(list(medoid_tmdb.values())) if medoid_tmdb else {}

    def _project():
        X = np.asarray([v for _, _, v in placed], dtype=np.float32)
        rated_mask = np.asarray([(r.rating is not None) for r, _, _ in placed])
        centroid_vec = (X[rated_mask] if rated_mask.any() else X).mean(axis=0)

        mean = X.mean(axis=0)
        Xc = X - mean
        _, _, Vt = np.linalg.svd(Xc, full_matrices=False)
        basis = Vt[:2]
        for i in range(2):
            if basis[i][np.argmax(np.abs(basis[i]))] < 0:
                basis[i] = -basis[i]
        coords = Xc @ basis.T
        c_xy = (centroid_vec - mean) @ basis.T

        all_xy = np.vstack([coords, c_xy])
        lo, hi = all_xy.min(axis=0), all_xy.max(axis=0)
        span = np.where((hi - lo) > 1e-6, hi - lo, 1.0)
        coords_n = (coords - lo) / span * 0.9 + 0.05
        c_n = (c_xy - lo) / span * 0.9 + 0.05

        cn = centroid_vec / (np.linalg.norm(centroid_vec) or 1.0)
        Xn = X / np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-9)
        dc = 1.0 - Xn @ cn

        cluster_ids = [None] * len(placed)
        if medoid_vecs:
            order = [c for c in clusters if medoid_tmdb.get(c.medoid_movie_id) in medoid_vecs]
            M = np.asarray([medoid_vecs[medoid_tmdb[c.medoid_movie_id]] for c in order], dtype=np.float32)
            Mn = M / np.maximum(np.linalg.norm(M, axis=1, keepdims=True), 1e-9)
            nearest = (Xn @ Mn.T).argmax(axis=1)
            cluster_ids = [order[j].cluster_id for j in nearest]

        return coords_n, c_n, dc, cluster_ids

    coords_n, c_n, dc, cluster_ids = await asyncio.get_running_loop().run_in_executor(None, _project)

    points = [
        {
            "tmdb_id": m.tmdb_id,
            "title": m.title,
            "year": m.year,
            "poster_url": m.poster_path,
            "x": round(float(coords_n[i][0]), 4),
            "y": round(float(coords_n[i][1]), 4),
            "cluster_id": cluster_ids[i],
            "seen": r.rating is not None,
            "q": m.vectorbox_score,
            "dc": round(float(dc[i]), 3),
        }
        for i, (r, m, _) in enumerate(placed)
    ]
    return {
        "points": points,
        "centroid": {"x": round(float(c_n[0]), 4), "y": round(float(c_n[1]), 4)},
        "clusters": [{"id": c.cluster_id, "name": c.cluster_label} for c in clusters],
        "total": len(points),
    }
