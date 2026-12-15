
import asyncio
import os
import sys
import logging
import argparse
from sqlalchemy import text
# Fix paths for imports
current_dir = os.path.dirname(os.path.abspath(__file__))
backend_dir = os.path.dirname(current_dir)
sys.path.append(backend_dir)

from config import AsyncSessionLocal
from models.database import UserCluster, User, UserRating
from services.cache_service import close_shared_redis, get_shared_redis, scan_and_delete
from services.clustering_service import ClusteringService
from services.llm_models import create_async_llm_client
from services.qdrant_service import QdrantService
from sqlalchemy import select

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("reset_profiles")

async def reset_profiles(force: bool = False, recluster: bool = True):
    """
    Resets all computed user profile data (Clusters) and clears the application cache.
    This forces a re-analysis of all users' tastes on their next visit.
    
    Persisted Data (Safe):
    - User Accounts
    - User Ratings / Watchlist
    - Movie Metadata
    
    Deleted Data (Reset):
    - User Clusters (Taste Profiles)
    - API Cache (FastAPI Cache)
    """
    logger.info("Starting User Profile Reset...")
    
    if not force:
        print("\nWARNING: This will delete ALL calculated User Taste Clusters.")
        print("Users will need to refresh their feed to regenerate their profile.")
        print("Existing ratings and watched history will remain intact.")
        confirm = input("Are you sure? (y/N): ")
        if confirm.lower() != 'y':
            logger.info("Operation cancelled.")
            return

    # 1. Clear Database Clusters
    try:
        async with AsyncSessionLocal() as db:
            logger.info("Truncating user_clusters table...")
            # CASCADE might be risky if we add more tables linked to clusters, but for now it's fine.
            # Using DELETE ensures cascading if Foreign Keys are set up, but TRUNCATE is faster.
            # Given we want a clean slate, TRUNCATE is good.
            await db.execute(text("TRUNCATE TABLE user_clusters RESTART IDENTITY CASCADE"))
            await db.commit()
            logger.info("✅ Database User Clusters cleared.")
    except Exception as e:
        logger.error(f"❌ Database error: {e}")
        return

    # 2. Clear Redis Cache
    try:
        r = get_shared_redis()
        deleted = 0
        for token in ("feed", "section", "signal", "profile", "fastapi-cache"):
            deleted += await scan_and_delete(r, f"*{token}*")
        logger.info(
            f"✅ Invalidated {deleted} Redis cache keys." if deleted else "ℹ️ No relevant Redis cache keys found to clear."
        )
        await close_shared_redis()
    except Exception as e:
        logger.error(f"❌ Failed to clear Redis: {e}")

    logger.info("🎉 User Profile Reset Complete!")

    if recluster:
        logger.info("Starting Re-clustering for all users with ratings...")
        groq_client = create_async_llm_client()
    
        qdrant = QdrantService()
        clustering = ClusteringService(qdrant=qdrant)

        async with AsyncSessionLocal() as db:
            stmt = select(User.id).join(UserRating, User.id == UserRating.user_id).distinct()
            result = await db.execute(stmt)
            user_ids = result.scalars().all()

            logger.info(f"Triggering clustering for {len(user_ids)} users...")
            for idx, uid in enumerate(user_ids):
                try:
                    if idx > 0:
                        await asyncio.sleep(1.0)
                    logger.info(f"Re-clustering User {uid}...")
                    await clustering.create_user_clusters(uid, db, groq_client=groq_client)
                    logger.info(f"✅ User {uid} re-clustered.")
                except Exception as e:
                    logger.error(f"❌ Failed for user {uid}: {e}")

        await qdrant.aclose()
        if groq_client:
            await groq_client.close()
    
        logger.info("🎉 Re-clustering Complete!")
    else:
        logger.info("Re-clustering skipped. Next user request will trigger fresh Cluster Generation.")

if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    
    parser = argparse.ArgumentParser(description="Reset User Taste Profiles")
    parser.add_argument("--force", action="store_true", help="Skip confirmation prompt")
    parser.add_argument("--no-recluster", action="store_true", help="Skip immediate re-analysis for users with ratings")
    args = parser.parse_args()
    
    asyncio.run(reset_profiles(force=args.force, recluster=not args.no_recluster))
