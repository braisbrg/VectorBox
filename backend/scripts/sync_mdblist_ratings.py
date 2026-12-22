"""Backfill Letterboxd ratings & vote counts from MDBList without touching VBS v2."""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import and_, case, or_, select

from config import AsyncSessionLocal
from models.database import Movie
from services.mdblist_client import MDBListClient

logger = logging.getLogger(__name__)
RETRY_DAYS = 30


async def run_sync(
    limit: int,
    batch_size: int,
    dry_run: bool,
    only_recommendable: bool,
    delay: float = 0.4,
) -> dict:
    batch_size = max(1, min(batch_size, MDBListClient.MAX_BATCH_SIZE))
    stats = {
        "selected": 0,
        "synced": 0,
        "with_letterboxd": 0,
        "missing_letterboxd": 0,
        "quota_remaining": None,
        "stopped_reason": None,
    }

    priority_col = case(
        (Movie.has_enriched_embedding.is_(True) & Movie.is_excluded.is_(False), 0),
        else_=1,
    )
    # Asked once and never again, a film seeded before its release stayed without a rating for good.
    now = datetime.now(timezone.utc)
    stmt = select(Movie).where(or_(
        Movie.mdblist_synced_at.is_(None),
        and_(
            Movie.mdblist_synced_at < now - timedelta(days=RETRY_DAYS),
            or_(Movie.letterboxd_rating.is_(None), Movie.year >= now.year - 1),
        ),
    ))
    if only_recommendable:
        stmt = stmt.where(Movie.has_enriched_embedding.is_(True), Movie.is_excluded.is_(False))
    stmt = stmt.order_by(Movie.mdblist_synced_at.is_not(None), priority_col, Movie.vote_count.desc().nullslast()).limit(limit)

    client = MDBListClient()
    try:
        async with AsyncSessionLocal() as db:
            movies = (await db.execute(stmt)).scalars().all()
            stats["selected"] = len(movies)
            if not movies or dry_run:
                return stats

            for batch_idx, start in enumerate(range(0, len(movies), batch_size), start=1):
                if batch_idx > 1 and delay > 0:
                    await asyncio.sleep(delay)
                chunk = movies[start : start + batch_size]
                chunk_ids = [m.tmdb_id for m in chunk]
                parsed_map, quota = await client.fetch_movies_batch(chunk_ids)
                if quota.get("remaining") is not None:
                    stats["quota_remaining"] = quota["remaining"]

                if quota.get("status_code") == 429:
                    stats["stopped_reason"] = "http_429"
                    break
                if quota.get("status_code") not in (200,):
                    stats["stopped_reason"] = f"http_{quota.get('status_code')}"
                    break

                now = datetime.now(timezone.utc)
                for m in chunk:
                    entry = parsed_map.get(m.tmdb_id)
                    if entry and entry.get("letterboxd_rating") is not None:
                        m.letterboxd_rating = entry["letterboxd_rating"]
                        m.letterboxd_vote_count = entry["letterboxd_vote_count"]
                        stats["with_letterboxd"] += 1
                    else:
                        stats["missing_letterboxd"] += 1
                    # Stamp mdblist_synced_at even when missing so quota is not re-spent.
                    m.mdblist_synced_at = now
                    stats["synced"] += 1

                await db.commit()
                if batch_idx % 25 == 0:
                    print(
                        f"batch={batch_idx} synced={stats['synced']}/{stats['selected']} "
                        f"with_lb={stats['with_letterboxd']} quota_remaining={stats['quota_remaining']}",
                        flush=True,
                    )
                if quota.get("remaining") is not None and quota["remaining"] <= 50:
                    stats["stopped_reason"] = "quota_guard_50"
                    break
    finally:
        await client.close()

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Letterboxd ratings via MDBList API")
    parser.add_argument("--limit", type=int, default=900, help="Max films to sync in this run")
    parser.add_argument("--batch-size", type=int, default=100, help="IDs per MDBList POST request (<=100)")
    parser.add_argument("--delay", type=float, default=0.4, help="Seconds to sleep between batch requests")
    parser.add_argument("--dry-run", action="store_true", help="Count targets without calling MDBList or writing DB")
    parser.add_argument(
        "--include-all",
        action="store_true",
        help="Include non-enriched/excluded rows after enriched recommendable rows",
    )
    args = parser.parse_args()

    result = asyncio.run(
        run_sync(
            limit=args.limit,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            only_recommendable=not args.include_all,
            delay=args.delay,
        )
    )
    print(result, flush=True)


if __name__ == "__main__":
    main()
