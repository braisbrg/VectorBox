"""Explanation (/why) and taste-map projection (/space) computations."""
import asyncio
import json
from typing import Dict, Optional
from fastapi import HTTPException
import numpy as np
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from models.database import Movie, UserCluster, UserRating
from services.cache_service import get_shared_redis
from services.feed_service import get_cached_rank
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService
from services.recommendation_service import compute_adaptive_min_vbs
from services.user_library import library_rows
from utils.scoring import FILM_NOISE_TOP, GEM_IMDB_VOTES, GEM_TMDB_VOTES

ANTI_VECTOR_WARNING_THRESHOLD = 0.72


def why_library_query(user_id: int, tmdb_id: int):
    """Rated and liked films used to explain why a film was recommended, capped at 400."""
    return (
        library_rows(Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.poster_path, Movie.vectorbox_score, Movie.directors)
        .where(UserRating.user_id == user_id, or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True)), Movie.tmdb_id != tmdb_id)
        .order_by(desc(func.coalesce(UserRating.rating, 4.5)), desc(UserRating.watched_date).nullslast(), UserRating.id)
        .limit(400)
    )


_SPACE_COLS = (Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.poster_path, Movie.vectorbox_score)


def space_queries(user_id: int):
    """Capped queries for the taste map: rated/liked library (450) and watchlist (150)."""
    rated_q = (
        library_rows(*_SPACE_COLS)
        .where(UserRating.user_id == user_id, or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True)), UserRating.is_rejected.is_(False))
        .order_by(desc(UserRating.watched_date).nullslast(), desc(func.coalesce(UserRating.rating, 4.5)), UserRating.id)
        .limit(450)
    )
    watch_q = (
        library_rows(*_SPACE_COLS)
        .where(UserRating.user_id == user_id, UserRating.rating.is_(None), UserRating.is_liked.is_(False), UserRating.is_watchlist.is_(True), UserRating.is_rejected.is_(False))
        .order_by(UserRating.watchlist_rank.asc().nulls_last(), UserRating.id)
        .limit(150)
    )
    return rated_q, watch_q


def _cosine(a: np.ndarray, a_norm: float, vec) -> float:
    v = np.asarray(vec, dtype=np.float32)
    v_norm = float(np.linalg.norm(v))
    if a_norm <= 0 or v_norm <= 0:
        return 0.0
    return float(np.dot(a, v) / (a_norm * v_norm))


async def _read_cached_trident_signals(user_id: int, movie_id: int) -> dict[str, bool]:
    """Best-effort lookup in Redis signal_cache for real Trident v4 signal presence."""
    present = {"vibe": False, "auteur": False, "crowd": False}
    try:
        r = get_shared_redis()
        if not r:
            return present
        target_key = str(movie_id)
        for signal_name in ("vibe", "auteur", "crowd"):
            pattern = f"signal_cache:{user_id}:{signal_name}:*"
            keys = [k async for k in r.scan_iter(match=pattern, count=1000)]
            if not keys:
                continue
            values = await r.mget(keys) if hasattr(r, "mget") else [await r.get(k) for k in keys]
            for raw in values:
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except Exception:
                    continue
                if isinstance(data, dict) and (target_key in data or movie_id in data):
                    present[signal_name] = True
                    break
                if isinstance(data, list) and (
                    movie_id in data
                    or target_key in data
                    or any(
                        isinstance(e, dict) and e.get("movie_id") in (movie_id, target_key)
                        for e in data
                    )
                ):
                    present[signal_name] = True
                    break
    except Exception:
        return present
    return present


async def build_why_explanation(
    user_id: int,
    tmdb_id: int,
    db: AsyncSession,
    qdrant: QdrantService,
    *,
    user_min_vbs: Optional[int] = None,
) -> dict:
    """Compute real Trident v4 + VBS v3-B legibility breakdown for one film vs `user_id`."""
    movie = (await db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()
    if not movie:
        raise HTTPException(status_code=404, detail="Movie not in catalogue")

    target_vec = await qdrant.get_vector(tmdb_id)
    rated_rows = (await db.execute(why_library_query(user_id, tmdb_id))).all()

    loved_vbs = [
        m.vectorbox_score
        for r, m in rated_rows
        if ((r.rating is not None and r.rating >= 4.0) or bool(getattr(r, "is_liked", False)))
        and m.vectorbox_score is not None
    ]
    effective_min_vbs = compute_adaptive_min_vbs(loved_vbs, user_min_vbs)

    neighbors: list[dict] = []
    anchors: list[dict] = []
    max_sim = 0.0
    vec_map: dict = {}
    anti_vector_warning: Optional[dict] = None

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
            {
                "tmdb_id": m.tmdb_id,
                "title": m.title,
                "title_es": m.title_es,
                "year": m.year,
                "dist": round(max(0.0, 1.0 - sim), 2),
                "poster_url": m.poster_path,
            }
            for sim, _, m in scored[:5]
        ]
        anchor_pool = [
            (sim, r, m)
            for sim, r, m in scored
            if (r.rating is not None and r.rating >= 3.5) or bool(getattr(r, "is_liked", False))
        ][:3]
        weight_total = sum(max(s, 0.0) for s, _, _ in anchor_pool) or 1.0
        anchors = []
        for sim, r, m in anchor_pool:
            if (r.watch_count or 0) > 1:
                reason = f"rewatched {r.watch_count}x"
            elif r.rating is not None:
                date_suffix = f" · {r.watched_date.strftime('%b %Y').lower()}" if r.watched_date else ""
                reason = f"rated {r.rating:g}★{date_suffix}"
            else:
                reason = "liked"
            anchors.append(
                {
                    "tmdb_id": m.tmdb_id,
                    "title": m.title,
                    "title_es": m.title_es,
                    "year": m.year,
                    "rating": r.rating,
                    "weight": round(max(sim, 0.0) / weight_total, 2),
                    # The closest film of a small library is often no closer than a random one.
                    "alike": sim > FILM_NOISE_TOP,
                    "reason": reason,
                    "watch_count": r.watch_count or 0,
                    "watched_date": r.watched_date.strftime("%Y-%m-%d") if r.watched_date else None,
                    "poster_url": m.poster_path,
                }
            )

        # Anti-vector check against disliked films (<= 2.0★). For libraries >400 rows,
        # rated_rows ordered by rating DESC can truncate disliked films completely.
        disliked = [
            (sim, m)
            for sim, r, m in scored
            if r.rating is not None and r.rating <= 2.0
        ]
        if not disliked and len(rated_rows) >= 400:
            extra_disliked_rows = (
                await db.execute(
                    library_rows(Movie.tmdb_id, Movie.title, Movie.title_es)
                    .where(
                        UserRating.user_id == user_id,
                        UserRating.rating.isnot(None),
                        UserRating.rating <= 2.0,
                        Movie.tmdb_id != tmdb_id,
                    )
                    .order_by(UserRating.rating.asc(), desc(UserRating.watched_date).nullslast())
                    .limit(60)
                )
            ).all()
            extra_tids = [m.tmdb_id for _, m in extra_disliked_rows if m.tmdb_id not in vec_map]
            if extra_tids:
                vec_map.update(await qdrant.get_vectors_batch(extra_tids))
            disliked = [
                (_cosine(t, t_norm, vec_map[m.tmdb_id]), m)
                for _, m in extra_disliked_rows
                if m.tmdb_id in vec_map
            ]
        if disliked:
            d_vecs = [np.asarray(vec_map[m.tmdb_id], dtype=np.float32) for _, m in disliked if m.tmdb_id in vec_map]
            if d_vecs:
                anti_centroid = np.mean(d_vecs, axis=0)
                anti_sim = _cosine(t, t_norm, anti_centroid)
                if anti_sim >= ANTI_VECTOR_WARNING_THRESHOLD:
                    closest_disliked = max(disliked, key=lambda item: item[0])[1]
                    anti_vector_warning = {
                        "cosine": round(anti_sim, 3),
                        "closest_title": closest_disliked.title,
                        "closest_title_es": closest_disliked.title_es,
                        "closest_tmdb_id": closest_disliked.tmdb_id,
                    }

    cluster_out = None
    clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
    if target_vec is not None and clusters:
        medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
        if medoid_ids:
            medoid_movies = (await db.execute(select(Movie).options(load_only(Movie.id, Movie.tmdb_id)).where(Movie.id.in_(medoid_ids)))).scalars().all()
            medoid_tmdb = {m.id: m.tmdb_id for m in medoid_movies}
            medoid_vecs = await qdrant.get_vectors_batch(list(medoid_tmdb.values()))
            # Centred on the library like the map: raw cosines named another cluster on 19% of u210's films.
            mean = np.mean(np.asarray(list(vec_map.values()), dtype=np.float32), axis=0) if vec_map else 0.0
            t = np.asarray(target_vec, dtype=np.float32) - mean
            t_norm = float(np.linalg.norm(t) or 1.0)
            best = max(
                (
                    (_cosine(t, t_norm, np.asarray(medoid_vecs[medoid_tmdb[c.medoid_movie_id]], dtype=np.float32) - mean), c)
                    for c in clusters
                    if medoid_tmdb.get(c.medoid_movie_id) in medoid_vecs
                ),
                key=lambda x: x[0],
                default=None,
            )
            if best:
                c = best[1]
                cluster_out = {
                    "id": c.cluster_id,
                    "name": c.cluster_label,
                    "movie_count": c.movie_count,
                    "avg_rating": c.avg_rating,
                }

    # Evaluate ALL credited directors on the film, crediting both >=4★ and unrated likes.
    movie_directors = list(movie.directors or [])
    best_director = None
    best_matches = 0
    # Its own query: rated_rows stops at 400 films, and the interface states this count as a fact.
    loved_directors = (await db.execute(
        select(Movie.directors).join(UserRating, UserRating.movie_id == Movie.id).where(
            UserRating.user_id == user_id, or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)),
            Movie.tmdb_id != tmdb_id, Movie.directors.overlap(movie_directors),
        )
    )).scalars().all() if movie_directors else []
    for dname in movie_directors:
        matches = sum(1 for names in loved_directors if dname in (names or []))
        if matches > best_matches:
            best_matches = matches
            best_director = dname
    director = best_director or (movie_directors[0] if movie_directors else None)
    auteur_out = (
        {
            "name": director,
            "films_rated": best_matches,
            "note": f"{best_matches} film{'s' if best_matches != 1 else ''} of theirs rated 4★+ or liked",
        }
        if best_matches
        else None
    )

    fame = movie.imdb_vote_count or (movie.vote_count or 0) * (GEM_IMDB_VOTES // GEM_TMDB_VOTES)
    quality = (movie.vectorbox_score or 0) / 100.0
    obscurity = 1.0 if fame < 5000 else 0.6 if fame < 20000 else 0.3 if fame < 100000 else 0.1
    gem_out = (
        {
            "vote_count": movie.imdb_vote_count or movie.vote_count or 0,
            "note": f"under-watched · Q{round(movie.vectorbox_score or 0):d}",
        }
        if movie.vectorbox_score is not None and obscurity >= 0.6 and quality >= 0.7
        else None
    )

    signals_present = await _read_cached_trident_signals(user_id, movie.id)
    vibe_present = signals_present["vibe"] or max_sim >= 0.65
    auteur_present = signals_present["auteur"] or best_matches > 0
    crowd_present = signals_present["crowd"]

    vibe_raw = max_sim if vibe_present else 0.0
    auteur_raw = min(1.0, 0.45 * best_matches) if auteur_present else 0.0
    if auteur_raw == 0.0 and signals_present["auteur"]:
        auteur_raw = 0.45
    crowd_raw = 0.7 if crowd_present else 0.0

    # Normalise only across real active Trident v4 signals (vibe, auteur, crowd).
    total = vibe_raw + auteur_raw + crowd_raw
    if total > 0:
        trident = {
            "vibe": round(vibe_raw / total, 2),
            "auteur": round(auteur_raw / total, 2),
            "crowd": round(crowd_raw / total, 2),
        }
    else:
        trident = {"vibe": 0.0, "auteur": 0.0, "crowd": 0.0}

    # The score's own shares: what it leaves out (missing, or with too few votes) weighs nothing here either.
    shares = OMDbClient.score_row(movie).weights
    share = lambda name: round(shares.get(name, 0.0), 2)
    sources = {
        "letterboxd": {"rating": movie.letterboxd_rating, "votes": movie.letterboxd_vote_count, "weight": share("letterboxd")},
        "imdb": {"rating": movie.imdb_rating, "votes": movie.imdb_vote_count, "weight": share("imdb")},
        "metacritic": {"rating": movie.metacritic_rating, "weight": share("meta")},
        "tmdb": {"rating": movie.vote_average, "votes": movie.vote_count, "weight": share("tmdb")},
    }

    quality_breakdown = {
        "vbs": movie.vectorbox_score,
        "min_vbs": effective_min_vbs,
        "passes_min_vbs": (movie.vectorbox_score >= effective_min_vbs) if movie.vectorbox_score is not None else False,
        "sources": sources,
    }

    rank_info = await get_cached_rank(user_id, tmdb_id)
    return {
        "tmdb_id": movie.tmdb_id, "title": movie.title, "title_es": movie.title_es, "year": movie.year, "runtime": movie.runtime,
        "director": director, "q": movie.vectorbox_score, "poster_url": movie.poster_path,
        "trident": trident, "signals_present": {"vibe": vibe_present, "auteur": auteur_present, "crowd": crowd_present}, "quality_breakdown": quality_breakdown,
        "anti_vector_warning": anti_vector_warning, "anchors": anchors, "neighbors": neighbors,
        "cluster": cluster_out, "auteur": auteur_out, "gem": gem_out,
        "rank": rank_info[0] if rank_info else None, "rank_pool": rank_info[1] if rank_info else None,
    }


async def build_vector_space(user_id: int, db: AsyncSession, qdrant: QdrantService) -> dict:
    """2-D PCA projection of the user's rated/liked + watchlist taste map."""
    rated_q, watch_q = space_queries(user_id)
    rows = list((await db.execute(rated_q)).all()) + list((await db.execute(watch_q)).all())
    if len(rows) < 3:
        return {"points": [], "centroid": None, "clusters": [], "total": 0, "library_total": len(rows)}

    library_total = None
    try:
        cnt = await db.scalar(
            select(func.count(UserRating.id)).where(
                UserRating.user_id == user_id,
                UserRating.is_rejected.is_(False),
                or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True), UserRating.is_watchlist.is_(True)),
            )
        )
        if isinstance(cnt, int):
            library_total = cnt
    except Exception:
        library_total = None

    vec_map = await qdrant.get_vectors_batch([m.tmdb_id for _, m in rows])
    placed = [(r, m, vec_map[m.tmdb_id]) for r, m in rows if m.tmdb_id in vec_map]
    if len(placed) < 3:
        return {"points": [], "centroid": None, "clusters": [], "total": 0, "library_total": library_total or len(rows)}

    clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
    medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
    medoid_tmdb: Dict[int, int] = {}
    if medoid_ids:
        medoid_movies = (await db.execute(select(Movie).options(load_only(Movie.id, Movie.tmdb_id)).where(Movie.id.in_(medoid_ids)))).scalars().all()
        medoid_tmdb = {m.id: m.tmdb_id for m in medoid_movies}
    medoid_vecs = await qdrant.get_vectors_batch(list(medoid_tmdb.values())) if medoid_tmdb else {}

    def _project():
        X = np.asarray([v for _, _, v in placed], dtype=np.float32)
        seen_mask = np.asarray([(r.rating is not None or bool(getattr(r, "is_liked", False))) for r, _, _ in placed])
        centroid_vec = (X[seen_mask] if seen_mask.any() else X).mean(axis=0)

        mean = X.mean(axis=0)
        Xc = X - mean
        # Same two directions an SVD of Xc gives, from its 768x768 Gram matrix.
        gram = Xc.astype(np.float64)
        basis = np.linalg.eigh(gram.T @ gram)[1][:, :-3:-1].T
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
            # Assign against centred vectors (aligned with G8_adaptive_015).
            Mc = M - mean
            Xcn = Xc / np.maximum(np.linalg.norm(Xc, axis=1, keepdims=True), 1e-9)
            Mcn = Mc / np.maximum(np.linalg.norm(Mc, axis=1, keepdims=True), 1e-9)
            nearest = (Xcn @ Mcn.T).argmax(axis=1)
            cluster_ids = [order[j].cluster_id for j in nearest]

        return coords_n, c_n, dc, cluster_ids

    coords_n, c_n, dc, cluster_ids = await asyncio.get_running_loop().run_in_executor(None, _project)

    points = [
        {
            "tmdb_id": m.tmdb_id,
            "title": m.title,
            "title_es": m.title_es,
            "year": m.year,
            "poster_url": m.poster_path,
            "x": round(float(coords_n[i][0]), 4),
            "y": round(float(coords_n[i][1]), 4),
            "cluster_id": cluster_ids[i],
            "seen": r.rating is not None or bool(getattr(r, "is_liked", False)),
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
        "library_total": library_total if library_total is not None else len(points),
    }
