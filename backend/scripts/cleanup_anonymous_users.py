"""Delete stale anonymous users (default: 90+ days inactive)."""
import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from sqlalchemy import delete, func, select

sys.path.insert(0, "/app")
from config import AsyncSessionLocal
from models.database import User

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("cleanup_anonymous")
BATCH_SIZE = 100


async def cleanup(days: int, dry_run: bool):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    logger.info(f"Cutoff: {cutoff.isoformat()} ({days}d) | Mode: {'DRY RUN' if dry_run else 'LIVE DELETE'}")
    stale = (User.is_anonymous.is_(True), func.coalesce(User.last_active_at, User.created_at) < cutoff)
    async with AsyncSessionLocal() as db:
        total = await db.scalar(select(func.count(User.id)).where(*stale))
        logger.info(f"Found {total} anonymous users inactive for {days}+ days")
        if total == 0 or dry_run:
            if dry_run and total > 0:
                sample = await db.execute(select(User.id, User.username, User.created_at, User.last_active_at).where(*stale).limit(10))
                for row in sample:
                    logger.info(f"  [DRY RUN] id={row.id} username={row.username} created={row.created_at} last_active={row.last_active_at}")
            return total

        deleted_total = 0
        while deleted_total < total:
            batch_ids = [r[0] for r in await db.execute(select(User.id).where(*stale).limit(BATCH_SIZE))]
            if not batch_ids:
                break
            await db.execute(delete(User).where(User.id.in_(batch_ids)))
            await db.commit()
            deleted_total += len(batch_ids)
            logger.info(f"  Deleted batch: {len(batch_ids)} (total: {deleted_total}/{total})")
        logger.info(f"Cleanup complete. Deleted {deleted_total} anonymous users.")
        return deleted_total


def main():
    parser = argparse.ArgumentParser(description="Clean up stale anonymous users")
    parser.add_argument("--dry-run", action="store_true", help="Preview without deleting")
    parser.add_argument("--days", type=int, default=90, help="Inactivity threshold in days (default: 90)")
    args = parser.parse_args()
    sys.exit(0 if asyncio.run(cleanup(days=args.days, dry_run=args.dry_run)) is not None else 1)


if __name__ == "__main__":
    main()
