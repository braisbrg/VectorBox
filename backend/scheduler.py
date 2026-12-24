import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

# APScheduler drops a job that starts more than 1 s late: a machine asleep at midnight skipped the day.
scheduler = AsyncIOScheduler(job_defaults={"misfire_grace_time": 6 * 3600, "coalesce": True})

MAX_AUTO_SYNC_USERS = 15
AUTO_SYNC_ACTIVE_DAYS = 14


async def _not_done_lately(name: str) -> bool:
    """Claim a daily job. It is also tried after each boot, for the nights the machine is off, and a restart must not repeat it."""
    from services.cache_service import get_shared_redis

    return bool(await get_shared_redis().set(f"job:{name}", "1", nx=True, ex=12 * 3600))


async def run_trending_update():
    try:
        if not await _not_done_lately("update_popular"):
            return
        logger.info("Running scheduled job: Update Letterboxd Popular")
        from scripts.maintenance_orchestrator import phase_popular_refresh
        # Do not close the shared Redis client belonging to FastAPI's live event loop.
        stats = await phase_popular_refresh(dry_run=False, close_redis=False)
        logger.info(f"Popular refresh done: {stats}")
    except Exception as e:
        logger.error(f"Trending update failed: {e}")


def _showcase_host_header() -> dict[str, str]:
    """Pick a concrete Host header allowed by TRUSTED_HOSTS so loopback self-calls never 400."""
    raw = os.getenv("TRUSTED_HOSTS", "")
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    if not hosts or "*" in hosts or "localhost" in hosts or "127.0.0.1" in hosts:
        return {}
    concrete = [h for h in hosts if "*" not in h]
    return {"Host": concrete[0]} if concrete else {}

async def warm_showcase_if_cold():
    """Warm only cold showcase rows in Redis (pacing 13s matches /try 5/min limit)."""
    import httpx

    from scripts.warm_showcase import BASE_URL, warm_one
    from services import showcase_service
    from services.cache_service import get_shared_redis

    redis = get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379"))
    try:
        frias = [
            (q["slug"], lang)
            for q in showcase_service.SHOWCASE_QUERIES
            for lang in ("es", "en")
            if await showcase_service.read(redis, q["slug"], lang) is None
        ]
        if not frias:
            return
        logger.info("[showcase] %d filas frías: %s", len(frias), frias)
        async with httpx.AsyncClient(base_url=BASE_URL, headers=_showcase_host_header()) as client:
            for i, (slug, lang) in enumerate(frias):
                if i:
                    await asyncio.sleep(13)
                await warm_one(client, redis, slug, lang, False)
    except Exception as e:
        logger.error(f"[showcase] warm falló: {e}")


async def build_neighbor_table_if_missing():
    """Rebuild the table group sync reads. It lives only in Redis, so a flush loses it in silence."""
    from services.cache_service import get_shared_redis

    try:
        if await get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379")).get("knn:v1:meta"):
            return
        # A process of its own: the matrix product would hold the event loop for seconds.
        proc = await asyncio.create_subprocess_exec(sys.executable, "scripts/build_neighbor_table.py")
        logger.info("[neighbours] table was missing, rebuilt (exit=%s)", await proc.wait())
    except Exception as e:
        logger.error(f"[neighbours] rebuild failed: {e}")


async def run_anonymous_cleanup():
    """Delete anonymous guest accounts inactive beyond `ANONYMOUS_CLEANUP_DAYS`."""
    days = int(os.getenv("ANONYMOUS_CLEANUP_DAYS", "90"))
    try:
        from scripts.cleanup_anonymous_users import cleanup as cleanup_stale_guests
        deleted = await cleanup_stale_guests(days=days, dry_run=False)
        logger.info("Anonymous user cleanup done (days=%d, deleted=%s)", days, deleted)
    except Exception as e:
        logger.error(f"Anonymous user cleanup failed: {e}")


async def run_rss_auto_sync():
    """Lightweight daily RSS sync for recently active linked users."""
    import uuid
    from sqlalchemy import select
    from config import AsyncSessionLocal
    from models.database import User
    from routers.rss import _run_sync_background
    from services.cache_service import get_shared_redis
    from services.tmdb_client import TMDBClient

    cutoff = datetime.now(timezone.utc) - timedelta(days=AUTO_SYNC_ACTIVE_DAYS)
    try:
        if not await _not_done_lately("rss_auto_sync"):
            return
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(User.id, User.letterboxd_username)
                    .where(
                        User.letterboxd_username.is_not(None),
                        User.rss_auto_sync.is_(True),
                        User.is_anonymous.is_(False),
                        User.last_active_at >= cutoff,
                    )
                    .order_by(User.last_active_at.desc())
                    .limit(MAX_AUTO_SYNC_USERS)
                )
            ).all()
        if not rows:
            return
        r = get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379"))
        tmdb = TMDBClient()
        try:
            for idx, (uid, lb_user) in enumerate(rows):
                if idx:
                    await asyncio.sleep(5)
                lock_token = uuid.uuid4().hex
                try:
                    acquired = bool(await r.set(f"rss:syncing:{uid}", lock_token, nx=True, ex=600))
                except Exception:
                    acquired = False
                if not acquired:
                    continue
                try:
                    await _run_sync_background(uid, lb_user, tmdb, force_reconcile=False, lock_token=lock_token)
                except Exception as e:
                    logger.warning("[rss-auto-sync] user_id=%s failed: %s", uid, e)
        finally:
            await tmdb.close()
        logger.info("[rss-auto-sync] completed for %d active user(s)", len(rows))
    except Exception as e:
        logger.error("RSS auto-sync job failed: %s", e)


def start_scheduler():
    # Run every day at 00:00 UTC
    scheduler.add_job(
        run_trending_update,
        CronTrigger(hour=0, minute=0),
        id="update_popular",
        replace_existing=True
    )
    # Lightweight daily RSS sync at 04:00 UTC for active linked accounts
    scheduler.add_job(
        run_rss_auto_sync,
        CronTrigger(hour=4, minute=0),
        id="rss_auto_sync",
        replace_existing=True,
    )
    for minutes, job in ((7, run_trending_update), (10, run_rss_auto_sync)):
        scheduler.add_job(job, DateTrigger(datetime.now(timezone.utc) + timedelta(minutes=minutes)), id=f"{job.__name__}_after_boot", replace_existing=True)
    # Run 3m after boot (once uvicorn and embeddings are warm), then every 6h.
    scheduler.add_job(
        warm_showcase_if_cold,
        IntervalTrigger(hours=6),
        id="warm_showcase",
        next_run_time=datetime.now(timezone.utc) + timedelta(minutes=3),
        replace_existing=True
    )
    scheduler.add_job(
        build_neighbor_table_if_missing,
        IntervalTrigger(hours=6),
        id="neighbor_table",
        next_run_time=datetime.now(timezone.utc) + timedelta(minutes=5),
        replace_existing=True,
    )
    if os.getenv("ENVIRONMENT", "development") == "production":
        scheduler.add_job(
            run_anonymous_cleanup,
            CronTrigger(hour=3, minute=0),
            id="cleanup_anonymous_users",
            replace_existing=True,
        )
    scheduler.start()
    logger.info("Scheduler started.")
