"""
Upload router for CSV file processing
Security: File validation, rate limiting, background tasks
v1.1: Uses Redis-based TaskStore for progress tracking
"""
import asyncio
from fastapi import APIRouter, UploadFile, File, Depends, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
import logging

from config import get_db
from limiter import limiter
from dependencies import (
    get_current_user,
    get_embedding_service,
    get_qdrant_service,
    get_tmdb_client,
)
from services.embedding_service import EmbeddingService
from services.clustering_service import ClusteringService
from services.provider_service import ProviderService

from services.data_processor import DataProcessor
from services.csv_parser import CSVParser
from services.scraper_service import ScraperService
from services.task_store import get_task_store
from services.import_reconcile import stale_movie_ids, untouched_rows
from utils.embedding_reference import build_embedding_reference_text
from models.database import User, Movie, UserRating, ZipUpload
from models.external_schemas import qdrant_payload
from models.schemas import CSVUploadResponse, TokenResponse
import hashlib
from datetime import date as _date

logger = logging.getLogger(__name__)
router = APIRouter()
# SEC-3: use the shared, proxy-aware limiter (keys on CF-Connecting-IP /
# X-Forwarded-For) instead of a local Limiter(get_remote_address), which
# bucketed every user behind the tunnel under the proxy's egress IP.

# The event loop keeps only WEAK references to tasks, so a fire-and-forget task that
# nobody holds can be garbage-collected while it waits on I/O, and the post-upload
# enrichment silently never finishes. This set holds each one until it is done.
_BACKGROUND_TASKS: set = set()


def zip_rating_upsert(user_id: int, movie_id: int, movie_data: dict):
    """The statement that writes one film of a Letterboxd export onto the user's row.

    The export is the complete snapshot of Letterboxd, so EVERYTHING it says replaces what
    is stored, and what it leaves empty is cleared: a film with no rating there has none
    here. That is the design (decided 2026-11-10), not an oversight: un-rating a film on
    Letterboxd has to reach us. The RSS upsert is the opposite, because one diary entry
    without stars says nothing about the film's rating. Module-level so a test can run it.
    """
    incoming = insert(UserRating).excluded
    return insert(UserRating).values(
        user_id=user_id,
        movie_id=movie_id,
        rating=movie_data.get("rating"),
        is_watchlist=movie_data.get("is_watchlist", False),
        is_liked=movie_data.get("is_liked", False),
        is_watched=movie_data.get("is_watched", False),
        watched_date=movie_data.get("watched_date"),
        review=movie_data.get("review"),
        watch_count=movie_data.get("watch_count", 1),
        watchlist_rank=movie_data.get("watchlist_rank"),
    ).on_conflict_do_update(
        index_elements=["user_id", "movie_id"],
        set_={
            "rating": incoming.rating,
            "is_watchlist": incoming.is_watchlist,
            "is_liked": incoming.is_liked,
            "is_watched": incoming.is_watched,
            "watched_date": incoming.watched_date,
            "review": incoming.review,
            "watch_count": incoming.watch_count,
            "watchlist_rank": incoming.watchlist_rank,
        },
    )


def spawn_background(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task

async def _enrich_user_movies_background(user_id: int) -> None:
    """
    Post-upload enrichment: enrich movies imported by this user that lack LLM-enriched embeddings.
    Runs silently after upload completes. On finish, invalidates cache and re-clusters.
    """
    import os
    from openai import AsyncOpenAI
    from config import AsyncSessionLocal
    from services.cinematic_enricher import generate_cinematic_description
    from services.cache_service import invalidate_user_cache

    async with AsyncSessionLocal() as db:
        try:
            stmt = (
                select(Movie)
                .join(UserRating, Movie.id == UserRating.movie_id)
                .where(UserRating.user_id == user_id)
                .where(Movie.has_enriched_embedding.is_(False))
                .where(Movie.vectorbox_score.isnot(None))
                .distinct()
            )
            result = await db.execute(stmt)
            movies_to_enrich = result.scalars().all()

            if not movies_to_enrich:
                logger.info(f"[Enrichment] No movies to enrich for user {user_id}")
                return

            logger.info(f"[Enrichment] Starting enrichment of {len(movies_to_enrich)} movies for user {user_id}")

            groq_key = os.getenv("GROQ_API_KEY")
            gemini_key = os.getenv("GEMINI_API_KEY")
            if groq_key:
                llm_client = AsyncOpenAI(
                    api_key=groq_key,
                    base_url="https://api.groq.com/openai/v1",
                    max_retries=0,
                    timeout=30.0,  # REL-4: bound LLM calls (SDK default is 600s)
                )
            elif gemini_key:
                llm_client = AsyncOpenAI(
                    api_key=gemini_key,
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                    timeout=30.0,  # REL-4: bound LLM calls (SDK default is 600s)
                )
            else:
                logger.warning("[Enrichment] No LLM API key available, skipping enrichment")
                return

            qdrant = await get_qdrant_service()
            embedding_service = await get_embedding_service()
            enriched_count = 0
            batch_size = 10

            try:
                for i in range(0, len(movies_to_enrich), batch_size):
                    batch = movies_to_enrich[i:i + batch_size]

                    for movie in batch:
                        try:
                            description, model_used = await generate_cinematic_description(
                                title=movie.title or "",
                                overview=movie.overview or "",
                                genres=movie.genres or [],
                                keywords=movie.keywords or [],
                                directors=movie.directors or [],
                                cast=movie.cast or [],
                                year=movie.year or 0,
                                groq_client=llm_client,
                            )
                            if not description or model_used is None:
                                continue

                            loop = asyncio.get_running_loop()
                            vector = await loop.run_in_executor(
                                None,
                                lambda d=description, m=movie: embedding_service.generate_embedding(
                                    {"title": m.title, "overview": m.overview, "genres": m.genres, "keywords": m.keywords or []},
                                    text_override=d,
                                )
                            )
                            if vector is None:
                                continue

                            # enriched=True: the row flag flips below, AFTER
                            # this payload is built.
                            payload = qdrant_payload(movie, enriched=True)
                            await qdrant.upsert_movie_vector(
                                movie_id=movie.tmdb_id,
                                vector=vector.tolist(),
                                metadata=payload,
                            )

                            movie.has_enriched_embedding = True
                            movie.enriched_by_model = model_used
                            movie.cinematic_description = description
                            db.add(movie)
                            enriched_count += 1

                        except Exception as e:
                            logger.warning(f"[Enrichment] Failed for movie {movie.id}: {e}")
                            continue

                    await db.commit()

                    if i + batch_size < len(movies_to_enrich):
                        await asyncio.sleep(1.0)

                logger.info(f"[Enrichment] Completed: {enriched_count}/{len(movies_to_enrich)} enriched for user {user_id}")

            finally:
                await llm_client.close()

            logger.info(f"[Enrichment] Re-clustering user {user_id} with enriched embeddings")
            clustering = ClusteringService(qdrant=qdrant)
            await clustering.create_user_clusters(user_id, db)

            # T-03: Sanity-check embeddings against an embeddinggemma reference vector built
            # from the shared name-free recipe (overview + genres + keywords — see
            # utils.embedding_reference). Restricted to medoids + top anchor candidates
            # (~10 movies) — these are the only movies that downstream feed sections actually
            # surface, so checking the rest wastes LLM/encoder budget.
            logger.info(f"[Sanity] Checking medoids + anchor candidates for user {user_id}")
            from models.database import UserCluster
            from sqlalchemy import desc
            import numpy as np

            clusters_result = await db.execute(
                select(UserCluster).where(UserCluster.user_id == user_id)
            )
            clusters = clusters_result.scalars().all()
            medoid_internal_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]

            anchor_stmt = (
                select(Movie)
                .join(UserRating, Movie.id == UserRating.movie_id)
                .where(UserRating.user_id == user_id)
                .where(UserRating.rating >= 4.0)
                .where(Movie.embedding_quality_score.is_(None))
                # nullslast: sin esto las películas sin fecha de diario salían
                # primero (Postgres ordena NULL antes en DESC) y estas 5 anclas
                # dejaban de ser "lo último que viste".
                .order_by(desc(UserRating.watched_date).nullslast())
                .limit(5)
            )
            anchor_movies = (await db.execute(anchor_stmt)).scalars().all()
            anchor_internal_ids = [m.id for m in anchor_movies]

            priority_ids = list(set(medoid_internal_ids + anchor_internal_ids))

            flagged = 0
            flagged_tmdb_ids: list[int] = []
            if priority_ids:
                movies_to_check_result = await db.execute(
                    select(Movie).where(Movie.id.in_(priority_ids))
                )
                movies_to_check = movies_to_check_result.scalars().all()

                # Batch-fetch all stored vectors in a single Qdrant call
                vectors_by_tmdb = await qdrant.get_vectors_batch([m.tmdb_id for m in movies_to_check])

                for movie in movies_to_check:
                    stored = vectors_by_tmdb.get(movie.tmdb_id)
                    if not stored:
                        continue
                    ref_text = build_embedding_reference_text(movie)
                    if not ref_text:
                        continue
                    loop = asyncio.get_running_loop()
                    try:
                        ref_vec = await loop.run_in_executor(
                            None,
                            lambda t=ref_text, m=movie: embedding_service.generate_embedding(
                                {"title": m.title or ""}, text_override=t
                            ),
                        )
                    except Exception as e:
                        logger.warning(f"[Sanity] reference embedding failed for {movie.title}: {e}")
                        continue
                    if ref_vec is None:
                        continue
                    a = np.array(stored)
                    b = np.array(ref_vec)
                    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
                    if denom == 0:
                        continue
                    quality = float(np.dot(a, b) / denom)
                    movie.embedding_quality_score = quality
                    if quality < 0.25:
                        flagged += 1
                        movie.has_enriched_embedding = False
                        flagged_tmdb_ids.append(movie.tmdb_id)
                        logger.warning(
                            f"[Sanity] Low quality anchor/medoid: {movie.title} "
                            f"({quality:.2f}) — marked for re-enrichment"
                        )

                await db.commit()

                # Mirror the flag flip into the Qdrant payload so the enriched-vector
                # gate stops recommending these until they are re-enriched (PG and
                # payload would otherwise drift: point stays True, row goes False).
                if flagged_tmdb_ids:
                    try:
                        await qdrant.client.set_payload(
                            collection_name=qdrant.COLLECTION_NAME,
                            payload={"has_enriched_embedding": False},
                            points=flagged_tmdb_ids,
                        )
                    except Exception as e:
                        logger.warning(f"[Sanity] Qdrant flag sync failed: {e}")
                logger.info(
                    f"[Sanity] Checked {len(movies_to_check)} priority movies, {flagged} flagged"
                )
            else:
                logger.info("[Sanity] No medoids/anchors to check — skipping")

            await invalidate_user_cache(user_id)
            logger.info(f"[Enrichment] Pipeline complete for user {user_id}")

        except Exception as e:
            logger.error(f"[Enrichment] Pipeline failed for user {user_id}: {e}")


# One Letterboxd lookup at a time across the whole import: process_single_movie
# runs under asyncio.gather, and a burst of parallel requests is what gets an IP
# blocked by Cloudflare. ScraperService paces each network fetch itself.
_LETTERBOXD_LOCK = asyncio.Lock()
_letterboxd: "ScraperService | None" = None


async def _letterboxd_tmdb_id(uri: str):
    global _letterboxd
    async with _LETTERBOXD_LOCK:
        if _letterboxd is None:
            _letterboxd = ScraperService()
        return await _letterboxd.resolve_film_url(uri)


async def resolve_tmdb_id(title, year, letterboxd_uri, tmdb_client, letterboxd_lookup=_letterboxd_tmdb_id):
    """Which TMDB film a CSV row is, or None. Order, cheapest first:

    1. The TMDB id inside a `letterboxd.com/tmdb/N` URI: exact, no request.
    2. TMDB search, strict: one result whose title matches, within a year.
    3. Only when 2 is in doubt (no title matches, or homonyms tie): ask
       Letterboxd what the row's own link is. Measured 2026-11-03 over the 889
       library links: 20 were wrong, almost all Spanish or Galician films
       matched to a more popular English namesake (As bestas → Fantastic
       Beasts) and series matched to whatever shared their name. A series page
       carries no TMDB id, so it comes back None and stays out, which is right.
    """
    tmdb_id = CSVParser.tmdb_id_from_letterboxd_uri(letterboxd_uri)
    if tmdb_id is not None:
        return tmdb_id

    tmdb_result = await tmdb_client.search_movie(title, year, strict=True)
    if tmdb_result and not (tmdb_result.get("first_air_date") and not tmdb_result.get("release_date")):
        result_date = tmdb_result.get("release_date") or ""
        result_year = int(result_date[:4]) if result_date[:4].isdigit() else None
        if not (year and result_year and abs(result_year - year) > 1):
            return tmdb_result["id"]

    if letterboxd_uri and letterboxd_lookup is not None:
        tmdb_id = await letterboxd_lookup(letterboxd_uri)
        logger.info(f"Letterboxd says '{title}' ({year}) {letterboxd_uri} is tmdb_id={tmdb_id}")
        return tmdb_id
    logger.debug(f"No TMDB match for '{title}' ({year}) — may be a TV show or regional title")
    return None


async def process_single_movie(
    movie_data: dict,
    tmdb_client: "TMDBClient",
    groq_client=None
):
    """
    Helper to process a single movie in a batch.
    Each call owns its own AsyncSession (safe for asyncio.gather).
    Returns: (movie_id, needs_vector_update) or (None, False) on failure.

    Matching priority:
      1. Local DB lookup by letterboxd_uri (most reliable, no HTTP)
      2. resolve_tmdb_id: the URI's own TMDB id, a strict TMDB search, and
         Letterboxd only when that search is in doubt
    """
    from config import AsyncSessionLocal
    from services.movie_service import MovieService

    title = movie_data.get("title")
    year = movie_data.get("year")
    letterboxd_uri = movie_data.get("letterboxd_uri")

    try:
        # Fresh session per concurrent task (Architect Rule §2)
        async with AsyncSessionLocal() as session:
            movie_service = MovieService(session, tmdb=tmdb_client, groq_client=groq_client)
            try:
                # --- Step 1: Local DB lookup by letterboxd_uri ---
                if letterboxd_uri:
                    # 26 URIs del catálogo apuntan a 2 filas (52 en total, p.ej.
                    # "The Test"/"The Beta Test"). scalar_one_or_none() LEVANTA
                    # ahí, y el except de abajo devolvía (None, False): la película
                    # desaparecía del import del usuario sin más aviso que un log.
                    result = await session.execute(
                        select(Movie)
                        .where(Movie.letterboxd_uri == letterboxd_uri)
                        .order_by(Movie.id)
                        .limit(1)
                    )
                    existing_movie = result.scalars().first()

                    if existing_movie:
                        logger.info(f"Found movie by letterboxd_uri: {existing_movie.title}")
                        updated = await movie_service.enrich_movie(existing_movie, skip_qdrant=True)
                        await session.commit()
                        return existing_movie.id, updated

                # --- Step 2: which TMDB film it is ---
                tmdb_id = await resolve_tmdb_id(title, year, letterboxd_uri, tmdb_client)
                if tmdb_id is None:
                    return None, False

                # Check if movie already exists in DB by tmdb_id
                result = await session.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))
                existing_movie = result.scalar_one_or_none()

                if existing_movie:
                    updated = await movie_service.enrich_movie(existing_movie, skip_qdrant=True)
                    await session.commit()
                    return existing_movie.id, updated
                else:
                    new_movie = await movie_service.ingest_movie(
                        tmdb_id=tmdb_id,
                        letterboxd_uri=letterboxd_uri,
                        skip_qdrant=True
                    )
                    await session.commit()
                    return new_movie.id if new_movie else None, True
            finally:
                await movie_service.close()

    except Exception as e:
        logger.error(f"Error processing movie {title}: {e}")
        return None, False


async def enrich_movies_background(
    movies_data: list,
    user_id: int,
    task_id: str = None
):
    """
    Background task to enrich movies with TMDB data and generate embeddings.
    Refactored v2.1: Owns its own AsyncSession (fixes MissingGreenlet).
    Chunked processing (Batch 50) + Parallel Fetch + Batch Upsert
    """
    from config import AsyncSessionLocal
    from services.movie_service import MovieService

    embedding_service = await get_embedding_service()
    qdrant = await get_qdrant_service()
    task_store = get_task_store()

    total_movies = len(movies_data)
    CHUNK_SIZE = 50
    enriched_count = 0

    if task_id:
        await task_store.update_progress(task_id, 0, f"Starting batch processing of {total_movies} movies...")

    import asyncio

    try:
        # Shared TMDB client for parallel HTTP lookups (HTTP-safe, no DB)
        tmdb_client = await get_tmdb_client()

        import os
        from openai import AsyncOpenAI
        if os.getenv("GROQ_API_KEY"):
            groq_client = AsyncOpenAI(
                api_key=os.getenv("GROQ_API_KEY"),
                base_url="https://api.groq.com/openai/v1",
                max_retries=0,
                timeout=30.0,  # REL-4: bound LLM calls (SDK default is 600s)
            )
        elif os.getenv("GEMINI_API_KEY"):
            groq_client = AsyncOpenAI(
                api_key=os.getenv("GEMINI_API_KEY"),
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                timeout=30.0,  # REL-4: bound LLM calls (SDK default is 600s)
            )
        else:
            groq_client = None

        try:
            async with AsyncSessionLocal() as db:
                # NO up-front delete. The rating write below is an idempotent
                # UPSERT, so a re-import overwrites in place without one — and
                # the old `DELETE … WHERE user_id` ran in a BACKGROUND task,
                # committed immediately, before any film had been resolved.
                # process_single_movie returns None on any TMDB failure, so a
                # TMDB outage (or an open circuit breaker) wiped the user's
                # entire library and re-inserted nothing, irreversibly, after
                # the endpoint had already returned 200.
                # Stale rows are pruned AFTER a successful import instead — see
                # the prune block below the chunk loop.
                imported_movie_ids: set[int] = set()
                unresolved: list = []  # export entries that found no film this time

                # Process in Chunks
                for i in range(0, total_movies, CHUNK_SIZE):
                    chunk = movies_data[i : i + CHUNK_SIZE]
                    chunk_idx = (i // CHUNK_SIZE) + 1
                    total_chunks = (total_movies + CHUNK_SIZE - 1) // CHUNK_SIZE

                    logger.info(f"Processing Batch {chunk_idx}/{total_chunks} ({len(chunk)} movies)...")

                    # Update Progress
                    progress = int((i / total_movies) * 80)
                    msg = f"Processing Batch {chunk_idx}/{total_chunks}"

                    if task_id:
                        await task_store.update_progress(task_id, progress, msg)

                    # 1. Parallel Resolve & Ingest (each task owns its own session)
                    # FIX 5: Skip LLM enrichment during bulk upload to preserve quota.
                    # The nightly enrich_vectors.py --enrich-embeddings script handles enrichment.
                    tasks = []
                    for m_data in chunk:
                        tasks.append(process_single_movie(m_data, tmdb_client, groq_client=None))

                    # Results: list of (movie_id | None, needs_vector)
                    results = await asyncio.gather(*tasks)

                    # 2. Update User Ratings — SERIAL on main session (safe)
                    movies_to_vectorize_ids = []

                    for movie_data, (movie_id, needs_vector) in zip(chunk, results):
                        if not movie_id:
                            unresolved.append(movie_data)
                            continue

                        # Resolved means "the export names this film": marked before the
                        # write, so a failed upsert leaves the old row instead of having the
                        # prune below delete it.
                        imported_movie_ids.add(movie_id)
                        try:
                            # 3. UPSERT Rating Safely
                            await db.execute(zip_rating_upsert(user_id, movie_id, movie_data))

                            if needs_vector:
                                movies_to_vectorize_ids.append(movie_id)

                        except Exception as e:
                            logger.error(f"Rating upsert failed for movie_id {movie_id}: {e}")

                    # Commit batch DB changes
                    try:
                        await db.commit()
                    except Exception as e:
                        await db.rollback()
                        logger.error(f"DB commit failed during movie batch update: {e}")
                        raise

                    # 3. Batch Vectorize & Upsert (Qdrant Phase)
                    if movies_to_vectorize_ids:
                        try:
                            # Fetch movie objects by IDs from main session
                            result = await db.execute(
                                select(Movie).where(Movie.id.in_(movies_to_vectorize_ids))
                            )
                            movies_to_vectorize = result.scalars().all()

                            logger.info(f"Generating vectors for {len(movies_to_vectorize)} movies in batch...")

                            # Prepare data dicts for embedding service
                            data_for_embedding = []
                            for m in movies_to_vectorize:
                                data_for_embedding.append({
                                    "title": m.title,
                                    "overview": m.overview,
                                    "genres": m.genres,
                                    "keywords": m.keywords or [],
                                    "text_override": m.cinematic_description or None,
                                })

                            # Generate Batch Embeddings (non-blocking)
                            loop = asyncio.get_running_loop()
                            vectors = await loop.run_in_executor(
                                None,
                                lambda: embedding_service.generate_batch_embeddings(data_for_embedding)
                            )

                            # Prepare Qdrant Points
                            from qdrant_client.models import PointStruct
                            points = []
                            for idx, m in enumerate(movies_to_vectorize):
                                # Canonical payload: the hand-written dict that was
                                # here wrote the old `rating` key and dropped the
                                # country, language and adult filters (E118).
                                points.append(PointStruct(
                                    id=m.tmdb_id,
                                    vector=vectors[idx].tolist(),
                                    payload=qdrant_payload(m),
                                ))

                            # Upsert Batch
                            if points:
                                await qdrant.upsert_batch(points)
                                enriched_count += len(points)

                        except Exception as e:
                            logger.error(f"Batch vector upsert failed: {e}")

                    # End of Chunk Loop

                # Prune rows this import did NOT touch (films the user removed
                # from Letterboxd). Replaces the old destructive up-front delete.
                #
                # Two guards the old version lacked:
                #  1. Resolution-health floor. If fewer than half the ZIP's films
                #     resolved, TMDB is degraded — skip the prune entirely rather
                #     than delete a library we failed to rebuild.
                #  2. watch_count == 0 marks WEB-WATCHES (rated in our carousel,
                #     not yet on Letterboxd). They are legitimately absent from
                #     every ZIP, so pruning them destroyed the watched-on-web
                #     list + CSV export on every single import.
                resolved_ratio = len(imported_movie_ids) / max(total_movies, 1)
                if resolved_ratio < 0.5:
                    logger.error(
                        f"[Upload] Only {len(imported_movie_ids)}/{total_movies} films resolved "
                        f"({resolved_ratio:.0%}) — skipping stale-row prune to avoid data loss. "
                        f"Existing ratings left untouched."
                    )
                else:
                    from sqlalchemy import delete as sa_delete
                    untouched = await untouched_rows(db, user_id, imported_movie_ids)
                    stale = stale_movie_ids(untouched, unresolved)
                    if stale:
                        await db.execute(
                            sa_delete(UserRating)
                            .where(UserRating.user_id == user_id)
                            .where(UserRating.movie_id.in_(stale))
                        )
                    await db.commit()
                    if untouched:
                        logger.info(
                            f"[Upload] Pruned {len(stale)} rows absent from this export, kept "
                            f"{len(untouched) - len(stale)} the export names but could not be "
                            f"matched this time (user_id={user_id})"
                        )

                if unresolved:
                    logger.warning(
                        f"[Upload] {len(unresolved)} of {total_movies} export entries found no "
                        f"film (user_id={user_id}): "
                        f"{[(u.get('title'), u.get('year')) for u in unresolved[:40]]}"
                    )

                # After all movies processed, create clusters
                if task_id:
                    await task_store.update_progress(task_id, 85, "Analyzing your taste profile...")

                try:
                    clustering = ClusteringService(qdrant=qdrant)
                    await clustering.create_user_clusters(user_id, db, groq_client=groq_client)
                    logger.info(f"Created clusters for user {user_id}")
                except Exception as e:
                    logger.error(f"Failed to create clusters: {e}")

                # v1.1: Pre-cache feed data (Eager Calculation)
                if task_id:
                    await task_store.update_progress(task_id, 95, "Pre-caching your feed...")

                try:
                    # Invalidate any existing cache for this user
                    from services.cache_service import invalidate_user_cache
                    await invalidate_user_cache(user_id)
                    logger.info(f"Invalidated cache for user {user_id}")
                except Exception as e:
                    logger.warning(f"Cache invalidation failed: {e}")

        finally:
            # Never close the shared TMDB singleton mid-request/background task;
            # dependencies.close_services() owns its lifecycle.
            if groq_client:
                await groq_client.close()

        if task_id:
            done = "Upload complete!"
            if unresolved:
                done = (f"Upload complete — {len(unresolved)} of {total_movies} films "
                        f"could not be matched")
            await task_store.complete_task(task_id, done)

        # F-37: flip onboarding_completed once the user crosses the rating
        # threshold via ZIP. Previously this was only updated by the carousel
        # /rate flow, so ZIP-imported users stayed flagged as in-onboarding.
        try:
            from services.onboarding_service import maybe_complete_onboarding
            await maybe_complete_onboarding(user_id, db)
        except Exception as e:
            logger.warning(f"[onboarding] post-ZIP flag refresh failed for user_id={user_id}: {e}")

        spawn_background(_enrich_user_movies_background(user_id))
        logger.info(f"[Upload] Scheduled post-upload enrichment for user {user_id}")

    except Exception as e:
        logger.error(f"Background enrichment failed for user {user_id}: {e}")
        if task_id:
            try:
                await task_store.update_progress(task_id, -1, "Error: Upload processing failed")
            except Exception as progress_err:
                logger.warning(f"Failed to record upload error state for task {task_id}: {progress_err}")



@router.post("/export", response_model=CSVUploadResponse)
@limiter.limit("5/minute")  # Security: Rate limit uploads
async def upload_export(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    force: bool = False,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Upload Letterboxd export ZIP file.
    Parses ratings, watchlist, likes, and watched history.

    F-35 idempotency:
      - Returns 409 if (user, sha256) already processed.
      - Returns 409 if max(Watched Date) in the new ZIP is older than the
        last successfully processed ZIP for this user. Pass `?force=true`
        to bypass the staleness check (user knows what they're doing).
    """
    user_id = current_user.user_id

    try:
        # Parse ZIP
        # Security: Validate file size
        MAX_FILE_SIZE = 10 * 1024 * 1024 # 10MB
        file.file.seek(0, 2)
        size = file.file.tell()
        file.file.seek(0)

        if size > MAX_FILE_SIZE:
             raise HTTPException(status_code=413, detail="File too large (Max 10MB)")

        # Security: Zip Bomb & Path Traversal Check
        import zipfile
        import io
        import posixpath

        content = await file.read()
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail="File too large (Max 10MB)")

        # Per-entry and aggregate caps. A real Letterboxd export is well under
        # both — these are paranoid limits, not user-facing knobs.
        MAX_ENTRY_SIZE = 50 * 1024 * 1024     # 50MB single CSV
        MAX_TOTAL_UNCOMPRESSED = 100 * 1024 * 1024  # 100MB total
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                total_size = 0
                for info in zf.infolist():
                    # Path traversal: normalize and reject anything that
                    # escapes the implied root or uses an absolute path.
                    # Covers '..', '..\\', 'C:\\foo', '/etc/passwd', NTFS
                    # alternate streams, and posixpath edge cases.
                    name = info.filename
                    if (
                        ".." in name.replace("\\", "/").split("/")
                        or posixpath.isabs(name)
                        or name.startswith(("/", "\\"))
                        or (len(name) >= 2 and name[1] == ":")  # Windows drive
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail="Malicious path in ZIP detected",
                        )

                    if info.is_dir():
                        continue

                    # Fast-reject spoofed/declared huge sizes, then enforce the
                    # cap on ACTUAL streamed decompressed bytes (ZipInfo.file_size
                    # is attacker-controlled central-directory metadata).
                    if info.file_size > MAX_ENTRY_SIZE:
                        raise HTTPException(
                            status_code=400,
                            detail="ZIP entry exceeds 50MB cap",
                        )

                    entry_bytes = 0
                    with zf.open(info, "r") as entry_stream:
                        while True:
                            chunk = entry_stream.read(65536)
                            if not chunk:
                                break
                            entry_bytes += len(chunk)
                            total_size += len(chunk)
                            if entry_bytes > MAX_ENTRY_SIZE:
                                raise HTTPException(
                                    status_code=400,
                                    detail="ZIP entry exceeds 50MB cap",
                                )
                            if total_size > MAX_TOTAL_UNCOMPRESSED:
                                raise HTTPException(
                                    status_code=400,
                                    detail="Decompression bomb detected",
                                )

        except zipfile.BadZipFile:
             raise HTTPException(status_code=400, detail="Invalid ZIP file")

        # F-35: idempotency by SHA-256 of the uploaded bytes. Duplicate uploads
        # (same user + same file) short-circuit here before any expensive
        # parsing / enrichment / Qdrant work runs.
        sha256_hash = hashlib.sha256(content).hexdigest()
        existing_zip = (await db.execute(
            select(ZipUpload)
            .where(ZipUpload.user_id == user_id)
            .where(ZipUpload.sha256 == sha256_hash)
        )).scalar_one_or_none()
        if existing_zip is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason": "duplicate_zip",
                    "message": (
                        f"This ZIP was already processed on "
                        f"{existing_zip.processed_at.date().isoformat()} "
                        f"({existing_zip.films_count or '?'} films). Nothing to do."
                    ),
                    "processed_at": existing_zip.processed_at.isoformat(),
                    "films_count": existing_zip.films_count,
                },
            )

        movies_data, errors = await DataProcessor.process_zip_export(file, raw_bytes=content)

        if not movies_data:
            raise HTTPException(
                status_code=400,
                detail="No valid movies found in ZIP export"
            )

        # F-35 staleness check. Compute the max Watched Date in this ZIP and
        # compare against the freshest previously-uploaded ZIP. If the new
        # ZIP is OLDER, the user is probably uploading a stale backup —
        # warn (409) so they confirm with `?force=true` before we overwrite
        # state with old data.
        zip_max_watched: _date | None = None
        for m in movies_data:
            wd = m.get("watched_date")
            if not wd:
                continue
            try:
                # watched_date might be date, datetime, or ISO string
                wd_date = wd if isinstance(wd, _date) else _date.fromisoformat(str(wd)[:10])
            except (ValueError, TypeError):
                continue
            if zip_max_watched is None or wd_date > zip_max_watched:
                zip_max_watched = wd_date

        if not force and zip_max_watched is not None:
            prev = (await db.execute(
                select(ZipUpload)
                .where(ZipUpload.user_id == user_id)
                .where(ZipUpload.max_watched_date.isnot(None))
                .order_by(ZipUpload.processed_at.desc())
                .limit(1)
            )).scalar_one_or_none()
            if prev is not None and prev.max_watched_date and zip_max_watched < prev.max_watched_date:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "reason": "stale_zip",
                        "message": (
                            f"This ZIP's most recent watched date "
                            f"({zip_max_watched.isoformat()}) is older than your "
                            f"previous upload ({prev.max_watched_date.isoformat()}). "
                            f"It looks like a stale backup. Re-submit with "
                            f"?force=true to proceed anyway."
                        ),
                        "zip_max_watched": zip_max_watched.isoformat(),
                        "previous_max_watched": prev.max_watched_date.isoformat(),
                    },
                )

        # Ensure user exists
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        
        if not user:
            # Create default user
            user = User(id=user_id, username=f"user_{user_id}")
            db.add(user)
            try:
                await db.commit()
            except Exception as e:
                await db.rollback()
                logger.error(f"DB commit failed creating default user: {e}")
                raise
        
        # v1.1: Strict Onboarding - Require linked Letterboxd username
        if not user.letterboxd_username:
            raise HTTPException(
                status_code=400, 
                detail="Please link your Letterboxd username before uploading."
            )
        
        # v1.1: Create task for progress tracking
        task_store = get_task_store()
        task_id = task_store.generate_task_id()
        await task_store.create_task(task_id, 100, "Preparing upload...", user_id=user_id)

        # F-35: persist the upload audit row now (NOT after the background
        # task finishes) so that an immediate re-upload during enrichment
        # short-circuits on the duplicate check. The UNIQUE(user_id, sha256)
        # constraint also guards against a concurrent duplicate request.
        db.add(ZipUpload(
            user_id=user_id,
            sha256=sha256_hash,
            films_count=len(movies_data),
            max_watched_date=zip_max_watched,
        ))
        try:
            await db.commit()
        except Exception as e:
            await db.rollback()
            logger.warning(f"[F-35] zip_uploads insert failed (likely race): {e}")

        # Process in background to avoid timeout
        background_tasks.add_task(
            enrich_movies_background,
            movies_data,
            user_id,
            task_id
        )

        return {
            "status": "processing",
            "message": f"Processing {len(movies_data)} movies from export",
            "movies_processed": len(movies_data),
            "movies_enriched": 0,
            "errors": errors[:10],
            "task_id": task_id  # v1.1: Return task_id for progress polling
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Upload failed: {e}")
        raise HTTPException(status_code=500, detail="Upload processing failed")
