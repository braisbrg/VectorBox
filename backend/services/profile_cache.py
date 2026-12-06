import logging
import time
from redis import asyncio as aioredis

logger = logging.getLogger(__name__)

# Reuse pooled async Redis clients per URL rather than opening and closing a
# brand-new TCP connection on every profile status check or dirty mark.
_redis_clients: dict[str, aioredis.Redis] = {}
_PROFILE_STATE_TTL_SECONDS = 30 * 86400  # 30 days — prevents orphaned guest key buildup


def _get_redis(redis_url: str) -> aioredis.Redis:
    client = _redis_clients.get(redis_url)
    if client is None:
        client = aioredis.from_url(redis_url, decode_responses=True)
        _redis_clients[redis_url] = client
    return client


async def close_profile_cache_clients() -> None:
    """Close all pooled Redis clients on FastAPI shutdown."""
    clients = list(_redis_clients.values())
    _redis_clients.clear()
    for client in clients:
        try:
            await client.aclose()
        except Exception as e:
            logger.debug(f"Closing profile_cache Redis client failed: {e}")


async def get_profile_summary_status(user_id: int, redis_url: str) -> tuple[bool, float]:
    """
    Check if profile is dirty and when the last summary was generated.
    Returns: (is_dirty, timestamp)
    """
    try:
        r = _get_redis(redis_url)
        is_dirty = await r.get(f"profile_dirty:{user_id}") == "true"
        timestamp = await r.get(f"profile_summary_timestamp:{user_id}")
        return is_dirty, float(timestamp) if timestamp else 0.0
    except Exception as e:
        logger.error(f"Failed to get profile summary status for user {user_id}: {e}")
        return False, 0.0


async def set_profile_dirty(user_id: int, redis_url: str):
    """Mark the profile as dirty (needs regeneration after 10 mins)"""
    try:
        r = _get_redis(redis_url)
        await r.set(f"profile_dirty:{user_id}", "true", ex=_PROFILE_STATE_TTL_SECONDS)
        exists = await r.exists(f"profile_summary_timestamp:{user_id}")
        if not exists:
            await r.set(
                f"profile_summary_timestamp:{user_id}",
                str(time.time()),
                ex=_PROFILE_STATE_TTL_SECONDS,
            )
        logger.info(f"Set profile_dirty=true for user {user_id}")
    except Exception as e:
        logger.error(f"Failed to set profile dirty for user {user_id}: {e}")


async def get_cached_profile_summary(user_id: int, redis_url: str) -> str | None:
    """Retrieve the cached natural language summary"""
    try:
        r = _get_redis(redis_url)
        return await r.get(f"profile_summary:{user_id}")
    except Exception as e:
        logger.error(f"Failed to get cached profile summary for user {user_id}: {e}")
        return None


async def set_cached_profile_summary(user_id: int, summary: str, redis_url: str):
    """Cache the profile summary and reset dirty flag"""
    try:
        r = _get_redis(redis_url)
        await r.set(f"profile_summary:{user_id}", summary, ex=86400)
        await r.set(
            f"profile_summary_timestamp:{user_id}",
            str(time.time()),
            ex=_PROFILE_STATE_TTL_SECONDS,
        )
        await r.set(f"profile_dirty:{user_id}", "false", ex=_PROFILE_STATE_TTL_SECONDS)
        logger.info(f"Cached profile summary and reset dirty flag for user {user_id}")
    except Exception as e:
        logger.error(f"Failed to set cached profile summary for user {user_id}: {e}")


async def invalidate_profile_summary(user_id: int, redis_url: str):
    """Force immediate invalidation (used for RSS sync)"""
    try:
        r = _get_redis(redis_url)
        await r.delete(f"profile_summary:{user_id}")
        await r.set(f"profile_dirty:{user_id}", "true", ex=_PROFILE_STATE_TTL_SECONDS)
        await r.set(f"profile_summary_timestamp:{user_id}", "0", ex=_PROFILE_STATE_TTL_SECONDS)
        logger.info(f"Forced profile summary invalidation for user {user_id}")
    except Exception as e:
        logger.error(f"Failed to invalidate profile summary for user {user_id}: {e}")
