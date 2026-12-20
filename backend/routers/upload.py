"""Upload router for Letterboxd ZIP export processing."""
import asyncio
from datetime import date as _date
import hashlib
import logging
import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import AsyncSessionLocal, get_db
from dependencies import (
    get_current_user,
    get_embedding_service,
    get_qdrant_service,
    get_tmdb_client,
)
from limiter import limiter
from models.database import User, UserRating, ZipUpload
from models.schemas import CSVUploadResponse, TokenResponse
from services.cache_service import get_shared_redis, invalidate_user_cache
from services.clustering_service import ClusteringService
from services.data_processor import DataProcessor
from services.import_reconcile import stale_movie_ids, untouched_rows
from services.onboarding_service import maybe_complete_onboarding
from services.task_store import get_task_store
from services.user_library import get_user_or_404
from services.upload_pipeline import (
    create_async_llm_client,
    enrich_user_movies_background,
    process_single_movie,
    read_and_validate_zip,
    resolve_tmdb_id,
    vectorize_movie_batch,
    zip_rating_upsert,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_BACKGROUND_TASKS: set = set()


def spawn_background(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


async def _enrich_user_movies_background(user_id: int) -> None:
    await enrich_user_movies_background(
        user_id,
        qdrant=await get_qdrant_service(),
        embedding_service=await get_embedding_service(),
    )


_RELEASE_UPLOAD_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] "
    "then return redis.call('del', KEYS[1]) else return 0 end"
)
_LOCAL_UPLOAD_LOCKS: set[int] = set()


async def enrich_movies_background(
    movies_data: list,
    user_id: int,
    task_id: str = None,
    zip_meta: dict | None = None,
    lock_token: str | None = None,
):
    """Background task to resolve, upsert ratings, vectorize, cluster, and invalidate cache."""
    task_store = get_task_store()
    total_movies = len(movies_data)
    CHUNK_SIZE = 50

    if task_id:
        await task_store.update_progress(task_id, 0, f"Starting batch processing of {total_movies} movies...")

    try:
        embedding_service = await get_embedding_service()
        qdrant = await get_qdrant_service()
        tmdb_client = await get_tmdb_client()
        groq_client = create_async_llm_client()
        unresolved: list = []

        try:
            async with AsyncSessionLocal() as db:
                imported_movie_ids: set[int] = set()

                for i in range(0, total_movies, CHUNK_SIZE):
                    chunk = movies_data[i : i + CHUNK_SIZE]
                    chunk_idx = (i // CHUNK_SIZE) + 1
                    total_chunks = (total_movies + CHUNK_SIZE - 1) // CHUNK_SIZE
                    if task_id:
                        await task_store.update_progress(
                            task_id, int((i / total_movies) * 80), f"Processing Batch {chunk_idx}/{total_chunks}"
                        )

                    results = await asyncio.gather(*[process_single_movie(m, tmdb_client, groq_client=None) for m in chunk])
                    movies_to_vectorize_ids = []
                    for movie_data, (movie_id, needs_vector) in zip(chunk, results):
                        if not movie_id:
                            unresolved.append(movie_data)
                            continue
                        imported_movie_ids.add(movie_id)
                        try:
                            await db.execute(zip_rating_upsert(user_id, movie_id, movie_data))
                            if needs_vector:
                                movies_to_vectorize_ids.append(movie_id)
                        except Exception as e:
                            logger.error(f"Rating upsert failed for movie_id {movie_id}: {e}")

                    try:
                        await db.commit()
                    except Exception as e:
                        await db.rollback()
                        logger.error(f"DB commit failed during movie batch update: {e}")
                        raise

                    if movies_to_vectorize_ids:
                        try:
                            await vectorize_movie_batch(db, movies_to_vectorize_ids, embedding_service, qdrant)
                        except Exception as e:
                            logger.error(f"Batch vector upsert failed: {e}")

                resolved_ratio = len(imported_movie_ids) / max(total_movies, 1)
                if resolved_ratio < 0.5:
                    logger.error(f"[Upload] Only {len(imported_movie_ids)}/{total_movies} resolved — skipping prune")
                else:
                    untouched = await untouched_rows(db, user_id, imported_movie_ids)
                    stale = stale_movie_ids(untouched, unresolved)
                    if stale:
                        await db.execute(
                            sa_delete(UserRating).where(UserRating.user_id == user_id, UserRating.movie_id.in_(stale))
                        )
                    await db.commit()

                if task_id:
                    await task_store.update_progress(task_id, 85, "Analyzing your taste profile...")
                try:
                    await ClusteringService(qdrant=qdrant).create_user_clusters(user_id, db, groq_client=groq_client)
                except Exception as e:
                    logger.error(f"Failed to create clusters: {e}")

                if task_id:
                    await task_store.update_progress(task_id, 95, "Pre-caching your feed...")
                try:
                    await invalidate_user_cache(user_id)
                except Exception as e:
                    logger.warning(f"Cache invalidation failed: {e}")

                try:
                    await maybe_complete_onboarding(user_id, db)
                except Exception as e:
                    await db.rollback()
                    logger.warning(f"[onboarding] post-ZIP flag refresh failed for user_id={user_id}: {e}")

                if zip_meta:
                    try:
                        db.add(
                            ZipUpload(
                                user_id=user_id,
                                sha256=zip_meta["sha256"],
                                films_count=zip_meta["films_count"],
                                max_watched_date=zip_meta["max_watched_date"],
                            )
                        )
                        await db.commit()
                    except Exception as e:
                        await db.rollback()
                        logger.warning(f"[F-35] zip_uploads insert failed (likely race): {e}")
        finally:
            if groq_client:
                await groq_client.close()

        if task_id:
            done = (
                f"Upload complete — {len(unresolved)} of {total_movies} films could not be matched"
                if unresolved
                else "Upload complete!"
            )
            await task_store.complete_task(task_id, done)

        spawn_background(_enrich_user_movies_background(user_id))
    except Exception as e:
        logger.error(f"Background enrichment failed for user {user_id}: {e}")
        if task_id:
            try:
                await task_store.fail_task(task_id, "Error: Upload processing failed")
            except Exception as progress_err:
                logger.warning(f"Failed to record upload error state for task {task_id}: {progress_err}")
    finally:
        _LOCAL_UPLOAD_LOCKS.discard(user_id)
        if lock_token:
            try:
                await get_shared_redis().eval(
                    _RELEASE_UPLOAD_LOCK_LUA, 1, f"upload:processing:{user_id}", lock_token
                )
            except Exception:
                pass


@router.post("/export", response_model=CSVUploadResponse)
@limiter.limit("5/minute")
async def upload_export(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    force: bool = False,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload Letterboxd export ZIP file (idempotent by SHA-256 and max Watched Date)."""
    user_id = current_user.user_id
    try:
        user = await get_user_or_404(db, user_id)

        if not user.letterboxd_username:
            raise HTTPException(status_code=400, detail="Please link your Letterboxd username before uploading.")

        content = await read_and_validate_zip(file)
        sha256_hash = hashlib.sha256(content).hexdigest()
        existing_zip = (
            await db.execute(
                select(ZipUpload).where(ZipUpload.user_id == user_id, ZipUpload.sha256 == sha256_hash)
            )
        ).scalar_one_or_none()
        if existing_zip is not None:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason": "duplicate_zip",
                    "message": f"This ZIP was already processed on {existing_zip.processed_at.date().isoformat()} ({existing_zip.films_count or '?'} films). Nothing to do.",
                    "processed_at": existing_zip.processed_at.isoformat(),
                    "films_count": existing_zip.films_count,
                },
            )

        movies_data, errors = await DataProcessor.process_zip_export(file, raw_bytes=content)
        if not movies_data:
            raise HTTPException(status_code=400, detail="No valid movies found in ZIP export")

        zip_max_watched: _date | None = None
        for m in movies_data:
            wd = m.get("watched_date")
            if not wd:
                continue
            try:
                wd_date = wd if isinstance(wd, _date) else _date.fromisoformat(str(wd)[:10])
                if zip_max_watched is None or wd_date > zip_max_watched:
                    zip_max_watched = wd_date
            except (ValueError, TypeError):
                continue

        if not force and zip_max_watched is not None:
            prev = (
                await db.execute(
                    select(ZipUpload)
                    .where(ZipUpload.user_id == user_id, ZipUpload.max_watched_date.isnot(None))
                    .order_by(ZipUpload.processed_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if prev is not None and prev.max_watched_date and zip_max_watched < prev.max_watched_date:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "reason": "stale_zip",
                        "message": f"This ZIP's most recent watched date ({zip_max_watched.isoformat()}) is older than your previous upload ({prev.max_watched_date.isoformat()}). Re-submit with ?force=true to proceed anyway.",
                        "zip_max_watched": zip_max_watched.isoformat(),
                        "previous_max_watched": prev.max_watched_date.isoformat(),
                    },
                )

        lock_token = uuid.uuid4().hex
        using_local_lock = False
        try:
            r = get_shared_redis()
            acquired = bool(await r.set(f"upload:processing:{user_id}", lock_token, nx=True, ex=1800))
            if not acquired:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "reason": "upload_in_progress",
                        "message": "An export upload is already being processed.",
                    },
                )
        except HTTPException:
            raise
        except Exception:
            lock_token = None
            if user_id in _LOCAL_UPLOAD_LOCKS:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "reason": "upload_in_progress",
                        "message": "An export upload is already being processed.",
                    },
                )
            _LOCAL_UPLOAD_LOCKS.add(user_id)
            using_local_lock = True

        task_store = get_task_store()
        task_id = task_store.generate_task_id()
        try:
            await task_store.create_task(task_id, 100, "Preparing upload...", user_id=user_id)
            zip_meta = {
                "sha256": sha256_hash,
                "films_count": len(movies_data),
                "max_watched_date": zip_max_watched,
            }
            background_tasks.add_task(
                enrich_movies_background, movies_data, user_id, task_id, zip_meta, lock_token
            )
        except Exception:
            if using_local_lock:
                _LOCAL_UPLOAD_LOCKS.discard(user_id)
            if lock_token:
                try:
                    await get_shared_redis().eval(
                        _RELEASE_UPLOAD_LOCK_LUA, 1, f"upload:processing:{user_id}", lock_token
                    )
                except Exception:
                    pass
            raise
        return {
            "status": "processing",
            "message": f"Processing {len(movies_data)} movies from export",
            "movies_processed": len(movies_data),
            "movies_enriched": 0,
            "errors": errors[:10],
            "task_id": task_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Upload failed: {e}")
        raise HTTPException(status_code=500, detail="Upload processing failed")
