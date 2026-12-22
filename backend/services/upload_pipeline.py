"""Background upload enrichment, ZIP validation, and TMDB resolution pipeline."""
import asyncio
import io
import logging
import os
import posixpath
import zipfile
from typing import Optional
from fastapi import HTTPException, UploadFile
from sqlalchemy import desc, select
from sqlalchemy.dialects.postgresql import insert

from config import AsyncSessionLocal
from models.database import Movie, UserCluster, UserRating
from models.external_schemas import qdrant_payload
from services.cache_service import invalidate_user_cache
from services.cinematic_enricher import generate_cinematic_description
from services.clustering_service import ClusteringService
from services.csv_parser import CSVParser
from services.llm_models import create_async_llm_client  # re-exported for callers
from services.movie_service import MovieService
from services.scraper_service import ScraperService
from utils.embedding_reference import build_embedding_reference_text

logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_ENTRY_SIZE = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED = 100 * 1024 * 1024

_LETTERBOXD_LOCK = asyncio.Lock()
_letterboxd: Optional[ScraperService] = None


def zip_rating_upsert(user_id: int, movie_id: int, movie_data: dict):
    """Overwrite-all upsert for a Letterboxd ZIP export row."""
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
        source="letterboxd",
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
            "source": "letterboxd",
        },
    )


async def read_and_validate_zip(file: UploadFile) -> bytes:
    """Read uploaded ZIP bytes with size, path-traversal, and zip-bomb checks."""
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    if size > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File too large (Max 10MB)")

    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File too large (Max 10MB)")

    await asyncio.to_thread(_check_zip, content)
    return content


def _check_zip(content: bytes) -> None:
    """Inflate every entry against the caps; runs in a thread, up to 100 MB would freeze the event loop."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            total_size = 0
            for info in zf.infolist():
                name = info.filename
                if (
                    ".." in name.replace("\\", "/").split("/")
                    or posixpath.isabs(name)
                    or name.startswith(("/", "\\"))
                    or (len(name) >= 2 and name[1] == ":")
                ):
                    raise HTTPException(status_code=400, detail="Malicious path in ZIP detected")
                if info.is_dir():
                    continue
                if info.file_size > MAX_ENTRY_SIZE:
                    raise HTTPException(status_code=400, detail="ZIP entry exceeds 50MB cap")

                entry_bytes = 0
                with zf.open(info, "r") as entry_stream:
                    while chunk := entry_stream.read(65536):
                        entry_bytes += len(chunk)
                        total_size += len(chunk)
                        if entry_bytes > MAX_ENTRY_SIZE:
                            raise HTTPException(status_code=400, detail="ZIP entry exceeds 50MB cap")
                        if total_size > MAX_TOTAL_UNCOMPRESSED:
                            raise HTTPException(status_code=400, detail="Decompression bomb detected")
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Invalid ZIP file")


async def _letterboxd_tmdb_id(uri: str):
    global _letterboxd
    async with _LETTERBOXD_LOCK:
        if _letterboxd is None:
            _letterboxd = ScraperService()
        scraper = _letterboxd
    return await scraper.resolve_film_url(uri)


async def resolve_tmdb_id(title, year, letterboxd_uri, tmdb_client, letterboxd_lookup=_letterboxd_tmdb_id):
    """Resolve a CSV row to a TMDB ID: URI TMDB ID -> strict TMDB search -> Letterboxd page."""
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
    return None


async def process_single_movie(movie_data: dict, tmdb_client, groq_client=None):
    """Resolve and enrich/ingest one movie using its own isolated AsyncSession."""
    title = movie_data.get("title")
    year = movie_data.get("year")
    letterboxd_uri = movie_data.get("letterboxd_uri")
    lookup_uri = letterboxd_uri or movie_data.get("raw_letterboxd_uri")

    try:
        async with AsyncSessionLocal() as session:
            movie_service = MovieService(session, tmdb=tmdb_client, groq_client=groq_client)
            try:
                if letterboxd_uri:
                    existing = (
                        await session.execute(
                            select(Movie).where(Movie.letterboxd_uri == letterboxd_uri).order_by(Movie.id).limit(1)
                        )
                    ).scalars().first()
                    if existing:
                        updated = await movie_service.enrich_movie(existing, skip_qdrant=True)
                        await session.commit()
                        return existing.id, updated

                tmdb_id = await resolve_tmdb_id(title, year, lookup_uri, tmdb_client)
                if tmdb_id is None:
                    return None, False

                existing = (await session.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()
                if existing:
                    if letterboxd_uri and not existing.letterboxd_uri:
                        existing.letterboxd_uri = letterboxd_uri
                    updated = await movie_service.enrich_movie(existing, skip_qdrant=True)
                    await session.commit()
                    return existing.id, updated

                new_movie = await movie_service.ingest_movie(tmdb_id=tmdb_id, letterboxd_uri=letterboxd_uri, skip_qdrant=True)
                await session.commit()
                return (new_movie.id if new_movie else None), True
            finally:
                await movie_service.close()
    except Exception as e:
        logger.error(f"Error processing movie {title}: {e}")
        return None, False


async def vectorize_movie_batch(db, movie_ids: list[int], embedding_service, qdrant) -> int:
    """Embed and upsert a batch of newly-ingested/updated movies into Qdrant."""
    from qdrant_client.models import PointStruct

    movies = (await db.execute(select(Movie).where(Movie.id.in_(movie_ids)))).scalars().all()
    if not movies:
        return 0
    payload_inputs = [
        {
            "title": m.title,
            "overview": m.overview,
            "genres": m.genres,
            "keywords": m.keywords or [],
            "text_override": m.cinematic_description or None,
        }
        for m in movies
    ]
    loop = asyncio.get_running_loop()
    vectors = await loop.run_in_executor(None, lambda: embedding_service.generate_batch_embeddings(payload_inputs))
    points = [
        PointStruct(id=m.tmdb_id, vector=vectors[idx].tolist(), payload=qdrant_payload(m))
        for idx, m in enumerate(movies)
    ]
    if points:
        await qdrant.upsert_batch(points)
    return len(points)


async def enrich_user_movies_background(
    user_id: int,
    *,
    qdrant,
    embedding_service,
) -> None:
    """Post-upload LLM enrichment, re-clustering, and medoid/anchor sanity check."""
    import numpy as np

    async with AsyncSessionLocal() as db:
        try:
            movies_to_enrich = (
                await db.execute(
                    select(Movie)
                    .join(UserRating, Movie.id == UserRating.movie_id)
                    .where(UserRating.user_id == user_id)
                    .where(Movie.has_enriched_embedding.is_(False))
                    .where(Movie.vectorbox_score.isnot(None))
                    .distinct()
                    .limit(50)
                )
            ).scalars().all()

            if not movies_to_enrich:
                return

            llm_client = create_async_llm_client()
            has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
            if not llm_client and not has_gemini:
                logger.warning("[Enrichment] No LLM API key available, skipping enrichment")
                return

            enriched_count = 0
            batch_size = 10
            try:
                for i in range(0, len(movies_to_enrich), batch_size):
                    for movie in movies_to_enrich[i : i + batch_size]:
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
                                original_language=movie.original_language,
                                countries=movie.omdb_countries,
                                runtime=movie.runtime,
                                mpaa_rating=movie.mpaa_rating,
                                tagline=movie.tagline,
                                overview_alt=movie.overview_es,
                                prefer_gemini=True,
                            )
                            if not description or model_used is None:
                                continue

                            loop = asyncio.get_running_loop()
                            vector = await loop.run_in_executor(
                                None,
                                lambda d=description, m=movie: embedding_service.generate_embedding(
                                    {"title": m.title, "overview": m.overview, "genres": m.genres, "keywords": m.keywords or []},
                                    text_override=d,
                                ),
                            )
                            if vector is None:
                                continue

                            await qdrant.upsert_movie_vector(
                                movie_id=movie.tmdb_id,
                                vector=vector.tolist(),
                                metadata=qdrant_payload(movie, enriched=True),
                            )
                            movie.has_enriched_embedding = True
                            movie.enriched_by_model = model_used
                            movie.cinematic_description = description
                            db.add(movie)
                            enriched_count += 1
                        except Exception as e:
                            logger.warning(f"[Enrichment] Failed for movie {movie.id}: {e}")
                    await db.commit()
                    if i + batch_size < len(movies_to_enrich):
                        await asyncio.sleep(1.0)
                logger.info(f"[Enrichment] Completed: {enriched_count}/{len(movies_to_enrich)} for user {user_id}")
            finally:
                if llm_client:
                    await llm_client.close()

            await ClusteringService(qdrant=qdrant).create_user_clusters(user_id, db)

            clusters = (await db.execute(select(UserCluster).where(UserCluster.user_id == user_id))).scalars().all()
            medoid_ids = [c.medoid_movie_id for c in clusters if c.medoid_movie_id]
            anchor_movies = (
                await db.execute(
                    select(Movie)
                    .join(UserRating, Movie.id == UserRating.movie_id)
                    .where(UserRating.user_id == user_id, UserRating.rating >= 4.0, Movie.embedding_quality_score.is_(None))
                    .order_by(desc(UserRating.watched_date).nullslast())
                    .limit(5)
                )
            ).scalars().all()
            priority_ids = list(set(medoid_ids + [m.id for m in anchor_movies]))

            if priority_ids:
                movies_to_check = (await db.execute(select(Movie).where(Movie.id.in_(priority_ids)))).scalars().all()
                vectors_by_tmdb = await qdrant.get_vectors_batch([m.tmdb_id for m in movies_to_check])
                flagged_tmdb_ids: list[int] = []
                for movie in movies_to_check:
                    stored = vectors_by_tmdb.get(movie.tmdb_id)
                    ref_text = build_embedding_reference_text(movie) if stored else None
                    if not stored or not ref_text:
                        continue
                    try:
                        ref_vec = await asyncio.get_running_loop().run_in_executor(
                            None,
                            lambda t=ref_text, m=movie: embedding_service.generate_embedding(
                                {"title": m.title or ""}, text_override=t
                            ),
                        )
                    except Exception:
                        continue
                    if ref_vec is None:
                        continue
                    a, b = np.array(stored), np.array(ref_vec)
                    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
                    if denom == 0:
                        continue
                    quality = float(np.dot(a, b) / denom)
                    movie.embedding_quality_score = quality
                    if quality < 0.25:
                        movie.has_enriched_embedding = False
                        flagged_tmdb_ids.append(movie.tmdb_id)
                await db.commit()
                if flagged_tmdb_ids:
                    try:
                        await qdrant.client.set_payload(
                            collection_name=qdrant.COLLECTION_NAME,
                            payload={"has_enriched_embedding": False},
                            points=flagged_tmdb_ids,
                        )
                    except Exception as e:
                        logger.warning(f"[Sanity] Qdrant flag sync failed: {e}")

            await invalidate_user_cache(user_id)
        except Exception as e:
            logger.error(f"[Enrichment] Pipeline failed for user {user_id}: {e}")
