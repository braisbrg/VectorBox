"""Embedding sanity check — cosine similarity between stored Qdrant vector and reference."""
import argparse
import asyncio
import logging
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from sqlalchemy import select

from config import AsyncSessionLocal
from models.database import Movie, UserRating
from services.embedding_service import EmbeddingService
from services.llm_models import create_async_llm_client
from services.qdrant_service import QdrantService
from utils.embedding_reference import build_embedding_reference_text

logging.basicConfig(level=logging.WARNING, format="%(message)s")
logger = logging.getLogger("check_embeddings")


async def check_movie_embedding(
    movie: Movie,
    qdrant: QdrantService,
    embedding_service: EmbeddingService,
    return_debug: bool = False,
):
    """Return cosine similarity against the name-free reference embedding (or None)."""
    stored_vector = await qdrant.get_vector(movie.tmdb_id)
    if not stored_vector:
        return None
    reference_text = build_embedding_reference_text(movie)
    if not reference_text:
        return None
    loop = asyncio.get_running_loop()
    try:
        reference_vector = await loop.run_in_executor(
            None,
            lambda: embedding_service.generate_embedding(
                {"title": movie.title or ""}, text_override=reference_text
            ),
        )
    except Exception as e:
        logger.warning(f"Reference embedding failed for {movie.title}: {e}")
        return None
    if reference_vector is None:
        return None

    a, b = np.array(stored_vector), np.array(reference_vector)
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0:
        return None
    quality = float(np.dot(a, b) / denom)
    if return_debug:
        return {
            "quality": quality,
            "reference_text": reference_text,
            "stored_vector": stored_vector,
            "reference_vector": reference_vector,
        }
    return quality


async def _re_enrich_movie(
    movie: Movie,
    llm_client,
    qdrant: QdrantService,
    embedding_service: EmbeddingService,
    model_chain_override: "list[str] | None" = None,
) -> bool:
    """Re-run cinematic enrichment and Qdrant upsert for one movie."""
    from scripts.reembed_catalog import _qdrant_payload
    from services.cinematic_enricher import DailyLimitExhausted, generate_cinematic_description_for_movie

    try:
        description, model_used = await generate_cinematic_description_for_movie(
            movie, llm_client, model_chain_override=model_chain_override, prefer_gemini=True
        )
    except DailyLimitExhausted:
        raise
    except Exception as e:
        logger.warning(f"Re-enrich LLM failed for {movie.title}: {e}")
        return False
    if not description or model_used is None:
        return False

    loop = asyncio.get_running_loop()
    try:
        vector = await loop.run_in_executor(
            None,
            lambda: embedding_service.generate_embedding(
                {"title": movie.title, "overview": movie.overview, "genres": movie.genres, "keywords": movie.keywords or []},
                text_override=description,
            ),
        )
    except Exception as e:
        logger.warning(f"Re-enrich encode failed for {movie.title}: {e}")
        return False
    if vector is None:
        return False

    # enriched=True because the row flag flips right after the upsert succeeds.
    payload = _qdrant_payload(movie, enriched=True)
    try:
        await qdrant.upsert_movie_vector(movie_id=movie.tmdb_id, vector=vector.tolist(), metadata=payload)
    except Exception as e:
        logger.warning(f"Re-enrich upsert failed for {movie.title}: {e}")
        return False

    movie.has_enriched_embedding = True
    movie.enriched_by_model = model_used
    movie.cinematic_description = description
    movie.embedding_quality_score = None
    return True


async def main():
    parser = argparse.ArgumentParser(description="Embedding sanity check.")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--threshold", type=float, default=0.25)
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--user-id", type=int)
    parser.add_argument("--update-db", action="store_true")
    parser.add_argument("--recheck", action="store_true")
    parser.add_argument("--tmdb-id", type=int)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.tmdb_id is not None:
        args.limit = 1

    llm_client = None
    if args.fix:
        llm_client = create_async_llm_client(timeout=30.0)
        if llm_client is None:
            print("--fix requires GROQ_API_KEY or GEMINI_API_KEY; aborting.")
            return

    qdrant = QdrantService()
    embedding_service = EmbeddingService()
    flagged = ok = no_vector = fixed = 0

    try:
        async with AsyncSessionLocal() as db:
            if args.tmdb_id is not None:
                stmt = select(Movie).where(Movie.tmdb_id == args.tmdb_id).limit(1)
            elif args.user_id is not None:
                stmt = (
                    select(Movie)
                    .join(UserRating, Movie.id == UserRating.movie_id)
                    .where(UserRating.user_id == args.user_id)
                    .distinct()
                    .limit(args.limit)
                )
            else:
                stmt = select(Movie).where(Movie.tmdb_id.isnot(None)).order_by(Movie.id).limit(args.limit)
            if not args.recheck and args.tmdb_id is None:
                stmt = stmt.where(Movie.embedding_quality_score.is_(None))
            movies = (await db.execute(stmt)).scalars().all()
            print(f"Checking {len(movies)} movies (threshold={args.threshold})...")

            for movie in movies:
                result_data = await check_movie_embedding(movie, qdrant, embedding_service, return_debug=args.verbose)
                if result_data is None:
                    no_vector += 1
                    continue
                quality = result_data["quality"] if args.verbose else result_data
                marker = "✓" if quality >= args.threshold else "⚠"
                note = "  ← FLAGGED" if quality < args.threshold else ""
                print(f"{marker} {(movie.title or '')[:35]:35s} quality={quality:.3f}{note}")
                if args.verbose:
                    print(f"  Ref: {result_data['reference_text'][:100]}...")
                    print(f"  Stored[:5]: {list(result_data['stored_vector'])[:5]} | Ref[:5]: {list(result_data['reference_vector'])[:5]}")
                if args.update_db:
                    movie.embedding_quality_score = quality
                if quality < args.threshold:
                    flagged += 1
                    if args.update_db:
                        movie.has_enriched_embedding = False
                    if args.fix and llm_client is not None:
                        if await _re_enrich_movie(movie, llm_client, qdrant, embedding_service):
                            fixed += 1
                else:
                    ok += 1

            if args.update_db:
                await db.commit()
                print("DB updated with embedding_quality_score values.")
    finally:
        if llm_client is not None:
            await llm_client.close()
        await qdrant.aclose()

    print(
        f"\nSummary: {ok}/{ok + flagged} OK | {flagged} flagged (< {args.threshold}) | "
        f"{no_vector} without Qdrant vector" + (f" | {fixed} re-enriched" if args.fix else "")
    )


if __name__ == "__main__":
    asyncio.run(main())
