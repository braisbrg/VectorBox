"""
Get similar movie recommendations based on a specific movie
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, BackgroundTasks
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Optional
import asyncio
import logging
import numpy as np

from config import get_db
from limiter import limiter
from models.database import Movie
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient
from services.embedding_service import EmbeddingService
from services.provider_service import ProviderService
from services.recommendation_engine import movie_quality_gate
from utils.scoring import normalize_film_similarity_score
from dependencies import get_tmdb_client, get_qdrant_service, get_optional_current_user, get_embedding_service

# The catalogue gate (excluded, adult, no year, under 10 votes), on top of this router's
# stricter floors. Shorts stay in: "more like this" starts from a film the user chose,
# and more like a short is a fair answer. The neighbours of an excluded film are mostly
# other excluded films (59 in the top-20 of 20 of them, 2026-11-09).
_SIMILAR_GATE = movie_quality_gate(include_shorts=True)

from models.schemas import TokenResponse

logger = logging.getLogger(__name__)
router = APIRouter()

# Over-fetch 8x before Postgres quality-gating (only ~39% of catalogue clears VBS>=55 + votes>=20 + poster).
QUALITY_GATE_OVERFETCH = 8

RRF_K = 60

# Mean pairwise cosine cut: average coherent seed vectors, RRF-fuse incoherent blends.
SEED_COHERENCE_CUT = 0.58


def blend_queries(vectors: List[np.ndarray]) -> List[list]:
    """The query vectors to search with: one centroid, or one per seed."""
    unit = []
    for v in vectors:
        norm = float(np.linalg.norm(v))
        if norm > 0:
            unit.append(v / norm)
    if not unit:
        return []
    if len(unit) > 1:
        sims = [float(a @ b) for i, a in enumerate(unit) for b in unit[i + 1:]]
        if sum(sims) / len(sims) < SEED_COHERENCE_CUT:
            return [u.tolist() for u in unit]
    centroid = np.mean(unit, axis=0)
    cnorm = float(np.linalg.norm(centroid))
    if cnorm <= 0:
        return [unit[0].tolist()]
    return [(centroid / cnorm).tolist()]

MIN_VOTE_COUNT = 20  # Keeps obscure arthouse neighbours while VBS>=55 + poster filter phantom stubs


async def _fetch_gated_similar_movies(db: AsyncSession, tmdb_ids: List[int]) -> dict[int, Movie]:
    if not tmdb_ids:
        return {}
    stmt = (
        select(Movie)
        .where(Movie.tmdb_id.in_(tmdb_ids), *_SIMILAR_GATE)
        .where(Movie.vectorbox_score >= 55, Movie.vote_count >= MIN_VOTE_COUNT, Movie.poster_path.isnot(None))
    )
    return {m.tmdb_id: m for m in (await db.execute(stmt)).scalars().all()}


def _serialize_similar_movie(movie: Movie, similarity_pct: Optional[int]) -> dict:
    return {
        "movie_id": movie.tmdb_id,
        "title": movie.title,
        "poster_path": movie.poster_path,
        "year": movie.year,
        "similarity_score": min(similarity_pct, 100) if similarity_pct is not None else None,
        "streaming_providers": [],
        "overview": movie.overview,
        "vote_average": movie.vote_average,
        "vectorbox_score": movie.vectorbox_score,
        "imdb_rating": movie.imdb_rating,
        "metacritic_rating": movie.metacritic_rating,
        "title_es": movie.title_es,
        "overview_es": movie.overview_es,
    }


async def _ingest_similar_background(tmdb_ids: List[int], tmdb: TMDBClient) -> None:
    """Background ingest of TMDB recommendations missing from local DB.

    Owns its own AsyncSession. Per-id try/except, never re-raises.
    """
    if not tmdb_ids:
        return
    from config import AsyncSessionLocal
    from services.movie_service import MovieService
    async with AsyncSessionLocal() as db:
        movie_service = MovieService(db, tmdb=tmdb)
        try:
            for tid in tmdb_ids:
                try:
                    await movie_service.get_or_create_movie(tid)
                except Exception as e:
                    logger.error(f"[similar/background] Ingest failed for tmdb_id={tid}: {e}")
        finally:
            # Releases the lazily-created OMDb/Qdrant clients; tmdb is the
            # injected singleton and is not closed by MovieService.close().
            await movie_service.close()


@router.get("/similar/{tmdb_id}")
@limiter.limit("20/minute")
async def get_similar_movies(
    request: Request,
    tmdb_id: int,
    background_tasks: BackgroundTasks,
    limit: int = Query(12, ge=1, le=50),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    current_user: Optional[TokenResponse] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding_service: EmbeddingService = Depends(get_embedding_service)
):
    """
    Get movies similar to the specified movie.
    1. Try to find movie locally.
    2. If not found, fetch from TMDB and auto-populate.
    3. Use vector search for recommendations.
    4. Fallback to TMDB recommendations if local results are scarce.
    """
    try:
        
        # 1. Get movie details (Local or TMDB) to generate a FRESH query vector
        # We want to search by CONTENT (overview, genres), not by Title.
        # So we regenerate the embedding excluding the title.
        
        movie_title = "Unknown"
        overview = ""
        genres = []
        keywords = []
        
        # Try local first
        result = await db.execute(
            select(Movie).where(Movie.tmdb_id == tmdb_id)
        )
        source_movie = result.scalar_one_or_none()
        
        if source_movie:
            movie_title, overview, genres = source_movie.title, source_movie.overview, source_movie.genres
        elif current_user is None:
            raise HTTPException(status_code=404, detail="Movie not in catalogue")
        else:
            from services.movie_service import MovieService
            movie_service = MovieService(db, tmdb=tmdb)
            try:
                source_movie = await movie_service.get_or_create_movie(tmdb_id)
            finally:
                await movie_service.close()
            if not source_movie:
                raise HTTPException(status_code=404, detail="Movie not found in TMDB")
            movie_title, overview, genres = source_movie.title, source_movie.overview, source_movie.genres
            keywords = await tmdb.get_movie_keywords(tmdb_id)

        query_vector = await qdrant.get_vector(tmdb_id)
        if not query_vector:
            text_override = source_movie.cinematic_description or None
            loop = asyncio.get_running_loop()
            query_vector = await loop.run_in_executor(
                None,
                lambda: embedding_service.generate_embedding(
                    {"title": movie_title, "overview": overview, "genres": genres, "keywords": keywords},
                    text_override=text_override,
                ).tolist(),
            )

        excluded_tmdb_ids: set[int] = set()
        if current_user is not None:
            from services.user_library import get_excluded_tmdb_ids
            excluded_tmdb_ids = await get_excluded_tmdb_ids(db, current_user.user_id)

        qdrant_exclude = sorted({tmdb_id} | excluded_tmdb_ids)
        similar_results = await qdrant.search_similar(
            query_vector=query_vector,
            limit=limit * QUALITY_GATE_OVERFETCH,
            score_threshold=0.0,
            filters={"exclude_tmdb_ids": qdrant_exclude} if qdrant_exclude else None,
        )

        ordered_hits: List[tuple[int, float]] = []
        seen_ids = {tmdb_id} | excluded_tmdb_ids
        for r in similar_results:
            r_tmdb_id = int((r.get("metadata") or {}).get("tmdb_id") or r["movie_id"])
            if r_tmdb_id not in seen_ids:
                seen_ids.add(r_tmdb_id)
                ordered_hits.append((r_tmdb_id, r["score"]))

        db_movies_map = await _fetch_gated_similar_movies(db, [tid for tid, _ in ordered_hits])
        recommendations = [
            _serialize_similar_movie(db_movies_map[tid], round(normalize_film_similarity_score(score)))
            for tid, score in ordered_hits
            if tid in db_movies_map
        ]

        if len(recommendations) < limit:
            tmdb_recs = await tmdb.get_movie_recommendations(tmdb_id)
            tmdb_list = (tmdb_recs.get("results") if isinstance(tmdb_recs, dict) else tmdb_recs) or []
            if tmdb_list:
                tmdb_results = tmdb_list[: max(limit, 12)]
                existing_movies_map = {
                    m.tmdb_id: m
                    for m in (
                        await db.execute(
                            select(Movie).where(
                                Movie.tmdb_id.in_([r["id"] for r in tmdb_results]),
                            )
                        )
                    ).scalars().all()
                }
                to_ingest_background: List[int] = []
                for rec in tmdb_results:
                    rec_id = rec["id"]
                    if rec_id in seen_ids:
                        continue
                    seen_ids.add(rec_id)
                    local_movie = existing_movies_map.get(rec_id)
                    if local_movie is not None:
                        passes_gate = (
                            not bool(local_movie.is_excluded)
                            and not bool(local_movie.is_adult)
                            and not bool(local_movie.is_upcoming)
                            and local_movie.year is not None
                            and (local_movie.vectorbox_score or 0) >= 55
                            and (local_movie.vote_count or 0) >= MIN_VOTE_COUNT
                            and local_movie.poster_path is not None
                        )
                        if not passes_gate:
                            continue
                        recommendations.append(_serialize_similar_movie(local_movie, None))
                    elif not rec.get("adult") and (rec.get("vote_count") or 0) >= MIN_VOTE_COUNT:
                        to_ingest_background.append(rec_id)
                        rd = rec.get("release_date") or ""
                        year_val = int(rd[:4]) if len(rd) >= 4 and rd[:4].isdigit() else None
                        recommendations.append({
                            "movie_id": rec_id,
                            "title": rec.get("title"),
                            "poster_path": rec.get("poster_path"),
                            "year": year_val,
                            "similarity_score": None,
                            "streaming_providers": [],
                            "overview": rec.get("overview", ""),
                            "vote_average": rec.get("vote_average"),
                            "vectorbox_score": None,
                            "imdb_rating": None,
                            "metacritic_rating": None,
                            "title_es": None,
                            "overview_es": None,
                        })
                    if len(recommendations) >= limit:
                        break
                if current_user is not None and to_ingest_background:
                    from services.cache_service import consume_ingest_budget
                    if await consume_ingest_budget(current_user.user_id, count=len(to_ingest_background)):
                        background_tasks.add_task(_ingest_similar_background, to_ingest_background, tmdb)

        recommendations = recommendations[:limit]

        # Batch provider lookup via PostgreSQL ProviderService instead of live TMDB fan-out.
        country = (country_code or "ES").upper()
        all_rec_tmdb_ids = [m["movie_id"] for m in recommendations]
        id_rows = (
            await db.execute(select(Movie.id, Movie.tmdb_id).where(Movie.tmdb_id.in_(all_rec_tmdb_ids)))
        ).all() if all_rec_tmdb_ids else []
        tmdb_to_internal = {r.tmdb_id: r.id for r in id_rows}
        provider_service = ProviderService(db, tmdb)
        providers_map = await provider_service.get_providers_batch(list(tmdb_to_internal.values()), country)
        for movie in recommendations:
            internal_id = tmdb_to_internal.get(movie["movie_id"])
            movie["streaming_providers"] = (
                [p["provider_name"] for p in providers_map.get(internal_id, [])][:3]
                if internal_id
                else []
            )
        return {"source_movie": {"tmdb_id": tmdb_id, "title": movie_title}, "recommendations": recommendations}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get similar movies for {tmdb_id}: {e}")
        import traceback
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail="Failed to get similar movies")


# ---------------------------------------------------------------------------
# POST /similar/multi — Centroid-based MLT for up to 5 seed movies (public)
# ---------------------------------------------------------------------------

class MultiSeedRequest(BaseModel):
    tmdb_ids: List[int] = Field(..., min_length=1, max_length=5)
    limit: int = Field(12, ge=1, le=50)
    country_code: str = Field("ES", pattern=r"^[A-Za-z]{2}$")


def compute_multi_seed_scores(
    ordered_ids: List[int],
    queries: list,
    cosines_by_id: dict,
    candidate_vectors: dict,
) -> dict[int, float]:
    """Mean cosine across all query vectors so 1-seed hits never outscore multi-seed consensus."""
    if not ordered_ids:
        return {}
    n_queries = max(len(queries), 1)
    if n_queries == 1:
        return {rid: float(cosines_by_id[rid][0]) for rid in ordered_ids if cosines_by_id.get(rid)}

    q_arr = np.asarray(queries, dtype=np.float32)
    q_norms = np.linalg.norm(q_arr, axis=1, keepdims=True)
    q_norms = np.where(q_norms > 0, q_norms, 1.0)
    q_unit = q_arr / q_norms

    vec_ids = [rid for rid in ordered_ids if candidate_vectors.get(rid) is not None]
    scores: dict[int, float] = {}
    if vec_ids:
        c_arr = np.asarray([candidate_vectors[rid] for rid in vec_ids], dtype=np.float32)
        c_norms = np.linalg.norm(c_arr, axis=1, keepdims=True)
        c_norms = np.where(c_norms > 0, c_norms, 1.0)
        mean_cos = ((c_arr / c_norms) @ q_unit.T).mean(axis=1)
        for rid, val in zip(vec_ids, mean_cos):
            scores[rid] = float(val)

    for rid in ordered_ids:
        if rid not in scores and cosines_by_id.get(rid):
            scores[rid] = float(sum(cosines_by_id[rid]) / n_queries)
    return scores


@router.post("/similar/multi")
@limiter.limit("20/minute")
async def get_similar_multi(
    request: Request,
    body: MultiSeedRequest,
    current_user: Optional[TokenResponse] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
    qdrant: QdrantService = Depends(get_qdrant_service),
    tmdb: TMDBClient = Depends(get_tmdb_client),
):
    """
    Find movies similar to up to 5 seed movies by averaging their stored
    Qdrant vectors and searching with the centroid. Public — works for guests.
    """
    seed_ids = list(dict.fromkeys(body.tmdb_ids))  # preserve order, dedupe

    vectors_map = await qdrant.get_vectors_batch(seed_ids)
    
    # Only signed-in users may trigger synchronous on-demand seed ingestion (bounded to 1).
    missing_ids = [tid for tid in seed_ids if not vectors_map.get(tid)]
    if missing_ids and current_user is not None:
        from services.cache_service import consume_ingest_budget
        to_ingest = missing_ids[:1]
        if await consume_ingest_budget(current_user.user_id, count=len(to_ingest)):
            from services.movie_service import MovieService
            movie_service = MovieService(db, tmdb=tmdb)
            try:
                for tid in to_ingest:
                    try:
                        await movie_service.get_or_create_movie(tid)
                    except Exception as e:
                        logger.error(f"Failed to ingest missing seed movie {tid}: {e}")
            finally:
                await movie_service.close()
            vectors_map.update(await qdrant.get_vectors_batch(to_ingest))

    vectors = [np.array(v) for v in vectors_map.values() if v is not None]
    if not vectors:
        raise HTTPException(status_code=404, detail="No vectors found for provided movies")

    excluded_tmdb_ids: set[int] = set()
    if current_user is not None:
        from services.user_library import get_excluded_tmdb_ids
        excluded_tmdb_ids = await get_excluded_tmdb_ids(db, current_user.user_id)

    seed_set = set(seed_ids) | excluded_tmdb_ids
    per_anchor = body.limit * QUALITY_GATE_OVERFETCH + len(seed_ids)
    queries = blend_queries(vectors)
    if not queries:
        raise HTTPException(status_code=404, detail="No valid vectors found for provided movies")
    blend_mode = "centroid" if len(queries) == 1 else "rrf"

    fused: dict = {}
    cosines: dict = {}
    search_batches = await asyncio.gather(
        *[
            qdrant.search_similar(query_vector=vec, limit=per_anchor, score_threshold=0.0)
            for vec in queries
        ]
    )
    for hits in search_batches:
        for rank, r in enumerate(hits):
            meta = r.get("metadata", {}) or {}
            rid = int(meta.get("tmdb_id") or r["movie_id"])
            if rid in seed_set:
                continue
            fused[rid] = fused.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)
            cosines.setdefault(rid, []).append(r["score"])

    ordered_ids: List[int] = sorted(fused, key=lambda i: -fused[i])
    by_id = await _fetch_gated_similar_movies(db, ordered_ids)
    gated_ids = [rid for rid in ordered_ids if rid in by_id]
    cand_vecs = (
        await qdrant.get_vectors_batch(gated_ids[: body.limit * 3])
        if len(queries) > 1 and gated_ids
        else {}
    )
    score_by_id = compute_multi_seed_scores(gated_ids, queries, cosines, cand_vecs)

    seed_titles = {
        m.tmdb_id: m.title
        for m in (await db.execute(select(Movie).where(Movie.tmdb_id.in_(seed_ids)))).scalars().all()
    }
    selected_ids = gated_ids[: body.limit]
    country = (body.country_code or "ES").upper()
    internal_ids = [by_id[rid].id for rid in selected_ids]
    provider_service = ProviderService(db, tmdb)
    providers_map = await provider_service.get_providers_batch(internal_ids, country) if internal_ids else {}

    recs = []
    for rid in selected_ids:
        raw_score = score_by_id.get(rid)
        norm_score = round(normalize_film_similarity_score(raw_score)) if raw_score is not None else None
        payload = _serialize_similar_movie(by_id[rid], norm_score)
        payload["streaming_providers"] = [p["provider_name"] for p in providers_map.get(by_id[rid].id, [])][:3]
        recs.append(payload)

    return {
        "blend_mode": blend_mode,
        "source_movies": [
            {"tmdb_id": tid, "title": seed_titles.get(tid, "Unknown")}
            for tid in seed_ids
        ],
        "recommendations": recs,
    }
