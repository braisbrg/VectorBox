"""Enrich movie metadata (keywords/credits/ES) and LLM-generated cinematic embeddings."""
import argparse
import asyncio
import logging
import os
import sys
import time
from typing import Optional

from sqlalchemy import func, or_, select, update
from tqdm import tqdm

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AsyncSessionLocal
from models.database import Movie
from models.external_schemas import qdrant_payload
from services.embedding_service import EmbeddingService
from services.llm_models import ENRICH_CHAIN, GEMINI_ENRICH_MODEL, create_async_llm_client
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

_QWEN = next(m for m in ENRICH_CHAIN if m.startswith("qwen/"))
MODEL_ALIASES = {
    "gemini": GEMINI_ENRICH_MODEL,
    "oss-120": "openai/gpt-oss-120b",
    "oss-20": "openai/gpt-oss-20b",
    _QWEN.split("/")[-1]: _QWEN,
}
STOP_AFTER_CONSECUTIVE_FALLBACKS = 8


async def enrich_vectors(missing_only: bool = True, limit: int = None):
    """Refetch missing TMDB keywords/credits/ES fields and regenerate vectors."""
    tmdb, qdrant, embedding_service = TMDBClient(), QdrantService(), EmbeddingService()
    await qdrant.init_collection()
    success_count = 0
    try:
        async with AsyncSessionLocal() as db:
            q = select(Movie)
            if missing_only:
                q = q.where(or_(Movie.keywords.is_(None), Movie.directors.is_(None), Movie.cast.is_(None)))
            if limit:
                q = q.limit(limit)
            candidates = (await db.execute(q)).scalars().all()
            if not candidates:
                return
            pbar = tqdm(total=len(candidates), desc="Enriching Metadata")
            for movie in candidates:
                try:
                    needs_kw = movie.keywords is None or not missing_only
                    needs_cr = movie.directors is None or movie.cast is None or not missing_only
                    details = await tmdb.get_movie_details(movie.tmdb_id) if (needs_kw or needs_cr) else None
                    if details:
                        if needs_kw:
                            movie.keywords = details.get("keywords_flat", [])
                        if needs_cr:
                            movie.directors = details.get("directors", [])
                            raw_cast = (details.get("credits") or {}).get("cast") or []
                            movie.cast = [m["name"] for m in sorted(raw_cast, key=lambda x: x.get("order", 999))[:8]]
                        for field in ("title_es", "overview_es"):
                            if not getattr(movie, field) and details.get(field):
                                setattr(movie, field, details[field])

                    text_override = (movie.cinematic_description or "").strip() or None
                    vector = embedding_service.generate_embedding(
                        {"title": movie.title or "", "overview": movie.overview or "", "genres": movie.genres or [], "keywords": movie.keywords or []},
                        text_override=text_override,
                    )
                    await qdrant.upsert_movie_vector(movie_id=movie.tmdb_id, vector=vector.tolist(), metadata=qdrant_payload(movie))
                    success_count += 1
                    if success_count % 50 == 0:
                        await db.commit()
                except Exception as e:
                    logger.error(f"Failed to enrich {movie.title} ({movie.id}): {e}")
                pbar.update(1)
            await db.commit()
            pbar.close()
    finally:
        await tmdb.aclose()
        await qdrant.aclose()
    logger.info(f"Enrichment complete. Updated {success_count} movies.")


async def _apply_enriched_embedding(
    movie: Movie, description: str, model_used: str,
    embedding_service: EmbeddingService, qdrant: QdrantService,
    embed_lock: Optional[asyncio.Lock] = None,
) -> None:
    """Embed `description`, upsert to Qdrant, and stamp Movie enrichment columns."""
    embed_args = {"title": movie.title, "overview": movie.overview, "genres": movie.genres, "keywords": movie.keywords or []}
    if embed_lock is not None:
        loop = asyncio.get_running_loop()
        async with embed_lock:
            vector = await loop.run_in_executor(None, lambda: embedding_service.generate_embedding(embed_args, text_override=description))
    else:
        vector = embedding_service.generate_embedding(embed_args, text_override=description)
    await qdrant.upsert_movie_vector(movie_id=movie.tmdb_id, vector=vector.tolist(), metadata=qdrant_payload(movie, enriched=True))
    movie.has_enriched_embedding = True
    movie.enriched_by_model = model_used
    movie.cinematic_description = description
    movie.embedding_quality_score = None


def _print_summary(total: int, ok: int, fallbacks: int, qdrant_errs: int, model_counts: dict, samples: dict) -> None:
    print(f"\n=== LLM ENRICHMENT SUMMARY: {ok}/{total} OK ({ok / max(total, 1) * 100:.1f}%) | fallbacks={fallbacks} | qdrant_err={qdrant_errs} ===")
    for model_id, count in model_counts.items():
        print(f"  {model_id.split('/')[-1]:40s} {count:>5d}")
    for model_id, (title, preview) in samples.items():
        print(f"  [{model_id.split('/')[-1]}] {title}: {preview}")


async def enrich_embeddings_via_groq(
    limit: int = None, model_only: str = None, model_chain_override: list[str] | None = None, llm_batch_size: int = 5
):
    """Generate cinematic descriptions for unenriched movies (Gemini preferred, Groq fallback)."""
    from services.cinematic_enricher import (
        DailyLimitExhausted, MIN_OVERVIEW_CHARS,
        generate_cinematic_description_for_movie, generate_cinematic_descriptions_batch,
    )
    llm_batch_size = max(1, min(10, int(llm_batch_size or 1)))
    llm_client = create_async_llm_client(timeout=40.0)
    if not llm_client:
        logger.error("Neither GEMINI_API_KEY nor GROQ_API_KEY is set. Aborting.")
        return
    batch_size, batch_delay = (10, 30.0) if os.environ.get("GROQ_API_KEY") else (30, 0.3)
    qdrant, embedding_service = QdrantService(), EmbeddingService()
    await qdrant.init_collection()

    total = ok = fallbacks = qdrant_errs = consecutive_fallbacks = 0
    model_counts: dict[str, int] = {}
    samples: dict[str, tuple[str, str]] = {}
    try:
        async with AsyncSessionLocal() as db:
            usable = func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS
            q = select(Movie).where(Movie.has_enriched_embedding.is_(False), usable)
            if limit:
                q = q.limit(limit)
            candidates = (await db.execute(q)).scalars().all()
            skipped = await db.scalar(select(func.count()).select_from(Movie).where(Movie.has_enriched_embedding.is_(False), ~usable))
            logger.info(f"Found {len(candidates)} movies to enrich ({skipped} skipped: short synopsis)")
            if not candidates:
                return

            for start in range(0, len(candidates), batch_size):
                batch = candidates[start : start + batch_size]
                descs: dict[int, tuple[str, str | None]] = {}
                if llm_batch_size > 1:
                    for sub_start in range(0, len(batch), llm_batch_size):
                        sub = batch[sub_start : sub_start + llm_batch_size]
                        meta = [{k: getattr(m, k) or ([] if k in ("genres", "keywords", "directors", "cast") else (0 if k == "year" else "")) for k in ("tmdb_id", "title", "overview", "genres", "keywords", "directors", "cast", "year")} for m in sub]
                        descs.update(await generate_cinematic_descriptions_batch(meta, llm_client, force_model=model_only, model_chain_override=model_chain_override))

                for movie in batch:
                    total += 1
                    try:
                        if movie.tmdb_id in descs:
                            desc, used = descs[movie.tmdb_id]
                        else:
                            desc, used = await generate_cinematic_description_for_movie(movie, llm_client, force_model=model_only, model_chain_override=model_chain_override)
                        if used is None:
                            await asyncio.sleep(10)
                            desc, used = await generate_cinematic_description_for_movie(movie, llm_client, force_model=model_only, model_chain_override=model_chain_override)
                        if used is None:
                            fallbacks += 1
                            consecutive_fallbacks += 1
                            if consecutive_fallbacks >= STOP_AFTER_CONSECUTIVE_FALLBACKS:
                                await db.commit()
                                _print_summary(total, ok, fallbacks, qdrant_errs, model_counts, samples)
                                return
                            continue
                        consecutive_fallbacks = 0
                        try:
                            await _apply_enriched_embedding(movie, desc, used, embedding_service, qdrant)
                        except Exception as e:
                            logger.error(f"Qdrant upsert failed for {movie.title}: {e}")
                            qdrant_errs += 1
                            continue
                        ok += 1
                        model_counts[used] = model_counts.get(used, 0) + 1
                        samples.setdefault(used, (movie.title, desc[:200] + ("..." if len(desc) > 200 else "")))
                    except DailyLimitExhausted as e:
                        await db.commit()
                        logger.warning(f"{e}. Stopping early.")
                        _print_summary(total, ok, fallbacks, qdrant_errs, model_counts, samples)
                        sys.exit(0)
                    except Exception as e:
                        logger.error(f"Failed to enrich {movie.title}: {e}")
                        fallbacks += 1
                await db.commit()
                if start + batch_size < len(candidates):
                    await asyncio.sleep(batch_delay)
    finally:
        await llm_client.close()
        await qdrant.aclose()
    _print_summary(total, ok, fallbacks, qdrant_errs, model_counts, samples)


async def enrich_embeddings_parallel(models: list[str], limit: int = None):
    """Run one concurrent Groq worker per model so independent TPM/RPM buckets drain in parallel."""
    from openai import AsyncOpenAI
    from services.cinematic_enricher import DailyLimitExhausted, generate_cinematic_description_for_movie

    if not os.environ.get("GROQ_API_KEY"):
        logger.error("GROQ_API_KEY not set. Aborting.")
        return
    client = AsyncOpenAI(api_key=os.environ["GROQ_API_KEY"], base_url="https://api.groq.com/openai/v1", max_retries=0, timeout=40.0)
    qdrant, embedding_service, embed_lock = QdrantService(), EmbeddingService(), asyncio.Lock()
    await qdrant.init_collection()

    async with AsyncSessionLocal() as db:
        q = select(Movie.id).where(Movie.has_enriched_embedding.is_(False))
        if limit:
            q = q.limit(limit)
        ids = list((await db.execute(q)).scalars().all())
    if not ids:
        return
    queue: asyncio.Queue = asyncio.Queue()
    for mid in ids:
        queue.put_nowait(mid)
    stats = {"success": 0, "fallback": 0, "by_model": {}}

    async def worker(model_id: str):
        done = 0
        async with AsyncSessionLocal() as db:
            while not queue.empty():
                movie_id = queue.get_nowait()
                try:
                    movie = await db.get(Movie, movie_id)
                    if movie is None or movie.has_enriched_embedding:
                        continue
                    try:
                        desc, used = await generate_cinematic_description_for_movie(movie, client, force_model=model_id)
                    except DailyLimitExhausted:
                        queue.put_nowait(movie_id)
                        await db.commit()
                        return
                    if not desc or used is None:
                        stats["fallback"] += 1
                        await asyncio.sleep(2)
                        continue
                    await _apply_enriched_embedding(movie, desc, used, embedding_service, qdrant, embed_lock=embed_lock)
                    stats["success"] += 1
                    stats["by_model"][used] = stats["by_model"].get(used, 0) + 1
                    done += 1
                    if done % 10 == 0:
                        await db.commit()
                except Exception as e:
                    logger.warning(f"[{model_id}] transient error on {movie_id}: {e}")
                    await db.rollback()
                    await asyncio.sleep(5)
            await db.commit()

    t0 = time.time()
    try:
        await asyncio.gather(*[worker(m) for m in models], return_exceptions=True)
    finally:
        await client.close()
        await qdrant.aclose()
    print(f"Parallel session done in {time.time() - t0:.0f}s: {stats}")


def _resolve_alias(alias: str) -> str:
    if alias not in MODEL_ALIASES:
        print(f"Error: Invalid model alias '{alias}'. Valid: {', '.join(MODEL_ALIASES)}")
        sys.exit(1)
    return MODEL_ALIASES[alias]


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--enrich-embeddings", action="store_true")
    parser.add_argument("--model-only", type=str, default=None)
    parser.add_argument("--smart", action="store_true")
    parser.add_argument("--chain", type=str, default=None)
    parser.add_argument("--parallel", action="store_true")
    parser.add_argument("--llm-batch-size", type=int, default=5)
    parser.add_argument("--reset-enrichment", action="store_true")
    args = parser.parse_args()

    if args.reset_enrichment:
        async def _reset():
            async with AsyncSessionLocal() as db:
                await db.execute(update(Movie).values(has_enriched_embedding=False, enriched_by_model=None))
                await db.commit()
        asyncio.run(_reset())
        sys.exit(0)

    if sum(bool(x) for x in (args.model_only, args.smart, args.chain)) > 1:
        parser.error("--model-only, --smart, and --chain are mutually exclusive.")
    model_only_id = _resolve_alias(args.model_only) if args.model_only else None
    chain_override = (
        [_resolve_alias(a.strip()) for a in args.chain.split(",") if a.strip()]
        if args.chain else (list(ENRICH_CHAIN) if args.smart else None)
    )
    if args.parallel:
        if not args.enrich_embeddings or not chain_override or len(chain_override) < 2:
            parser.error("--parallel requires --enrich-embeddings and --chain with 2+ models.")
        asyncio.run(enrich_embeddings_parallel(models=chain_override, limit=args.limit))
    elif args.enrich_embeddings:
        asyncio.run(enrich_embeddings_via_groq(limit=args.limit, model_only=model_only_id, model_chain_override=chain_override, llm_batch_size=args.llm_batch_size))
    else:
        asyncio.run(enrich_vectors(missing_only=not args.all, limit=args.limit))
