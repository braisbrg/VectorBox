"""Recalculate VectorBox scores from stored DB columns and sync Qdrant payloads.

Usage:
    docker compose exec backend python scripts/recalc_vbs_from_db.py
    docker compose exec backend python scripts/recalc_vbs_from_db.py --sync-payload-only
"""
import asyncio
import logging
import os
import sys

sys.path.append(os.getcwd())

from qdrant_client import models as qmodels
from sqlalchemy import select
from config import AsyncSessionLocal
from models.database import Movie
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("recalc_vbs_from_db")


async def sync_payloads() -> int:
    """Push PG `vectorbox_score` and `has_enriched_embedding` into Qdrant payloads."""
    qdrant = QdrantService()
    try:
        await qdrant.init_payload_indexes()
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(select(Movie.tmdb_id, Movie.vectorbox_score, Movie.has_enriched_embedding))
            ).all()
        batch_size = 500
        for i in range(0, len(rows), batch_size):
            ops = [
                qmodels.SetPayloadOperation(
                    set_payload=qmodels.SetPayload(
                        payload={"vectorbox_score": score, "has_enriched_embedding": bool(enriched)},
                        points=[tmdb_id],
                    )
                )
                for tmdb_id, score, enriched in rows[i : i + batch_size]
                if tmdb_id is not None
            ]
            if ops:
                await qdrant.client.batch_update_points(
                    collection_name=qdrant.COLLECTION_NAME, update_operations=ops
                )
            logger.info(f"  payload sync {min(i + batch_size, len(rows))}/{len(rows)}")
        logger.info("Qdrant payload sync complete.")
        return len(rows)
    finally:
        await qdrant.aclose()


async def recalc(dry_run: bool = False) -> dict:
    """Recompute VBS for all films from DB columns and sync Qdrant payloads."""
    omdb = OMDbClient.__new__(OMDbClient)
    stats = {"total": 0, "updated": 0, "cleared": 0, "unchanged": 0, "payload_synced": 0}
    delta_sum = 0.0

    async with AsyncSessionLocal() as db:
        movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
        stats["total"] = len(movies)
        logger.info(f"Recalculating VBS for {stats['total']} movies (DB-only)…")
        if dry_run or not movies:
            return stats

        for i, m in enumerate(movies, 1):
            previous = m.vectorbox_score
            vb = omdb.score_row(m)
            if vb.score is None:
                if previous is not None:
                    m.vectorbox_score = None
                    stats["cleared"] += 1
                else:
                    stats["unchanged"] += 1
            elif previous is None or abs(previous - vb.score) > 0.05:
                m.vectorbox_score = vb.score
                if previous is not None:
                    delta_sum += vb.score - previous
                stats["updated"] += 1
            else:
                stats["unchanged"] += 1
            if i % 500 == 0:
                await db.commit()
        await db.commit()

    logger.info(
        f"Done. Total={stats['total']} Updated={stats['updated']} "
        f"Cleared={stats['cleared']} Unchanged={stats['unchanged']}"
    )
    if stats["updated"]:
        logger.info(f"Average delta on updated rows: {delta_sum / stats['updated']:+.2f}")
    stats["payload_synced"] = await sync_payloads()
    return stats


if __name__ == "__main__":
    asyncio.run(sync_payloads() if "--sync-payload-only" in sys.argv else recalc())
