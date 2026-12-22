"""Reset computed user taste clusters and clear Redis cache, optionally re-clustering."""
import argparse
import asyncio
import logging
import os
import sys
from sqlalchemy import select, text

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AsyncSessionLocal
from models.database import User, UserRating
from services.cache_service import close_shared_redis, get_shared_redis, scan_and_delete
from services.clustering_service import ClusteringService
from services.llm_models import create_async_llm_client
from services.qdrant_service import QdrantService

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("reset_profiles")


async def reset_profiles(force: bool = False, recluster: bool = True):
    logger.info("Starting User Profile Reset...")
    if not force:
        if input("Delete ALL calculated User Taste Clusters? (y/N): ").lower() != 'y':
            logger.info("Operation cancelled.")
            return

    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text("TRUNCATE TABLE user_clusters RESTART IDENTITY CASCADE"))
            await db.commit()
            logger.info("Database User Clusters cleared.")
    except Exception as e:
        logger.error(f"Database error: {e}")
        return

    try:
        r = get_shared_redis()
        deleted = sum([await scan_and_delete(r, f"*{t}*") for t in ("feed", "section", "signal", "profile", "fastapi-cache")])
        logger.info(f"Invalidated {deleted} Redis cache keys." if deleted else "No relevant Redis cache keys found.")
        await close_shared_redis()
    except Exception as e:
        logger.error(f"Failed to clear Redis: {e}")

    if not recluster:
        logger.info("Re-clustering skipped.")
        return

    groq_client, qdrant = create_async_llm_client(), QdrantService()
    clustering = ClusteringService(qdrant=qdrant)
    try:
        async with AsyncSessionLocal() as db:
            user_ids = (await db.execute(select(User.id).join(UserRating, User.id == UserRating.user_id).distinct())).scalars().all()
            logger.info(f"Triggering clustering for {len(user_ids)} users...")
            for idx, uid in enumerate(user_ids):
                try:
                    if idx > 0:
                        await asyncio.sleep(1.0)
                    await clustering.create_user_clusters(uid, db, groq_client=groq_client)
                    logger.info(f"User {uid} re-clustered.")
                except Exception as e:
                    logger.error(f"Failed for user {uid}: {e}")
                    await db.rollback()  # or every user after this one fails too
    finally:
        await qdrant.aclose()
        if groq_client:
            await groq_client.close()
    logger.info("Re-clustering Complete!")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    parser = argparse.ArgumentParser(description="Reset User Taste Profiles")
    parser.add_argument("--force", action="store_true", help="Skip confirmation prompt")
    parser.add_argument("--no-recluster", action="store_true", help="Skip immediate re-analysis")
    args = parser.parse_args()
    asyncio.run(reset_profiles(force=args.force, recluster=not args.no_recluster))
