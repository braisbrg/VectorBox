"""Resumable TMDB extended metadata backfill (studios, crew, cast-8, budget/revenue, videos).

Targets rows where `Movie.production_companies IS NULL`, ordered by TMDB `vote_count DESC`
(matching partial index `ix_movies_tmdb_ext_missing`), using `TMDBClient.get_movie_details`
with zero paid API calls (only TMDB `/movie/{id}?append_to_response=...`).

Usage:
    docker compose run --rm --no-deps backend python scripts/backfill_tmdb_extended.py --limit 200
    docker compose run --rm --no-deps backend python scripts/backfill_tmdb_extended.py --limit 500 --dry-run
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qdrant_client import models as qm
from sqlalchemy import nulls_last, select

from config import AsyncSessionLocal
from models.database import Movie
from models.external_schemas import qdrant_payload
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient, extract_extended_tmdb_metadata

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("backfill_tmdb_extended")


def _apply_extended_fields(movie: Movie, details: dict) -> dict:
    """Apply extended TMDB fields to `movie` and return extracted metadata dict."""
    ext = extract_extended_tmdb_metadata(details)
    movie.production_companies = ext["production_companies"]
    movie.writers = ext["writers"]
    movie.composers = ext["composers"]
    movie.cinematographers = ext["cinematographers"]
    if ext["cast"]:
        movie.cast = ext["cast"]
    if ext["budget"] is not None:
        movie.budget = ext["budget"]
    if ext["revenue"] is not None:
        movie.revenue = ext["revenue"]
    movie.videos = ext["videos"]
    if not movie.tagline and details.get("tagline"):
        movie.tagline = details["tagline"]
    if not movie.backdrop_path and details.get("backdrop_path"):
        movie.backdrop_path = details["backdrop_path"]
    return ext


async def _sync_qdrant_payloads(qdrant: QdrantService, movies: list[Movie]) -> int:
    if not movies:
        return 0
    ids = [m.tmdb_id for m in movies if m.tmdb_id is not None]
    if not ids:
        return 0
    existing = await qdrant.client.retrieve(
        collection_name=qdrant.COLLECTION_NAME,
        ids=ids,
        with_payload=False,
        with_vectors=False,
    )
    present_ids = {int(p.id) for p in existing}
    ops = [
        qm.OverwritePayloadOperation(
            overwrite_payload=qm.SetPayload(payload=qdrant_payload(m), points=[int(m.tmdb_id)])
        )
        for m in movies
        if m.tmdb_id is not None and int(m.tmdb_id) in present_ids
    ]
    for i in range(0, len(ops), 100):
        await qdrant.client.batch_update_points(
            collection_name=qdrant.COLLECTION_NAME,
            update_operations=ops[i : i + 100],
            wait=True,
        )
    return len(ops)


async def run_backfill(limit: int, batch_size: int, sync_qdrant: bool, dry_run: bool) -> dict:
    t0 = time.perf_counter()
    tmdb = TMDBClient()
    qdrant = QdrantService() if sync_qdrant else None
    stats = {
        "selected": 0,
        "updated": 0,
        "failed": 0,
        "qdrant_synced": 0,
        "studio_hits": 0,
        "writer_hits": 0,
        "composer_hits": 0,
        "dop_hits": 0,
        "trailer_hits": 0,
        "budget_hits": 0,
        "revenue_hits": 0,
        "avg_cast_len": 0.0,
        "dry_run": dry_run,
    }
    cast_lengths: list[int] = []

    try:
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(Movie)
                    .where(Movie.production_companies.is_(None), Movie.tmdb_id.is_not(None))
                    .order_by(nulls_last(Movie.vote_count.desc()), Movie.id.asc())
                    .limit(limit)
                )
            ).scalars().all()
            stats["selected"] = len(rows)

            if dry_run or not rows:
                stats["elapsed_s"] = round(time.perf_counter() - t0, 2)
                return stats

            for start in range(0, len(rows), batch_size):
                batch = rows[start : start + batch_size]
                details_list = await asyncio.gather(
                    *(tmdb.get_movie_details(m.tmdb_id, force_refresh=True) for m in batch),
                    return_exceptions=True,
                )
                touched: list[Movie] = []
                for movie, details in zip(batch, details_list):
                    if isinstance(details, Exception) or not isinstance(details, dict):
                        stats["failed"] += 1
                        continue
                    ext = _apply_extended_fields(movie, details)
                    touched.append(movie)
                    stats["updated"] += 1
                    if ext["production_companies"]:
                        stats["studio_hits"] += 1
                    if ext["writers"]:
                        stats["writer_hits"] += 1
                    if ext["composers"]:
                        stats["composer_hits"] += 1
                    if ext["cinematographers"]:
                        stats["dop_hits"] += 1
                    if ext["videos"]:
                        stats["trailer_hits"] += 1
                    if ext["budget"] is not None:
                        stats["budget_hits"] += 1
                    if ext["revenue"] is not None:
                        stats["revenue_hits"] += 1
                    if movie.cast:
                        cast_lengths.append(len(movie.cast))

                await db.commit()
                if sync_qdrant and qdrant is not None and touched:
                    stats["qdrant_synced"] += await _sync_qdrant_payloads(qdrant, touched)

                logger.info(
                    "Batch %d-%d: updated=%d failed=%d qdrant_synced=%d",
                    start + 1,
                    start + len(batch),
                    stats["updated"],
                    stats["failed"],
                    stats["qdrant_synced"],
                )
    finally:
        await tmdb.close()

    if cast_lengths:
        stats["avg_cast_len"] = round(sum(cast_lengths) / len(cast_lengths), 2)
    stats["elapsed_s"] = round(time.perf_counter() - t0, 2)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=500, help="Max movies to backfill (default: 500)")
    parser.add_argument("--batch-size", type=int, default=50, help="Commit batch size (default: 50)")
    parser.add_argument(
        "--sync-qdrant",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Sync updated production_companies/cast into Qdrant payloads (default: True)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Count eligible rows without fetching")
    args = parser.parse_args()

    summary = asyncio.run(run_backfill(args.limit, args.batch_size, args.sync_qdrant, args.dry_run))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
