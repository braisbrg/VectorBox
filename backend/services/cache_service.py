import asyncio
import logging
from weakref import WeakKeyDictionary
import redis.asyncio as aioredis

logger = logging.getLogger(__name__)

# Per-event-loop pooled Redis clients: production shares one pool for the whole
# lifespan, while pytest's function-scoped loops each get their own client.
_loop_clients: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, aioredis.Redis]] = WeakKeyDictionary()


def get_shared_redis(redis_url: str | None = None) -> aioredis.Redis:
    """Return a shared async Redis client for the running event loop."""
    from config import REDIS_URL

    url = redis_url or REDIS_URL
    loop = asyncio.get_running_loop()
    by_url = _loop_clients.setdefault(loop, {})
    client = by_url.get(url)
    if client is None:
        client = aioredis.from_url(url, decode_responses=True)
        by_url[url] = client
    return client


async def close_shared_redis() -> None:
    """Close shared Redis clients for the current event loop on shutdown."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    by_url = _loop_clients.pop(loop, None) or {}
    for client in by_url.values():
        try:
            await (client.aclose() if hasattr(client, "aclose") else client.close())
        except Exception as e:
            logger.debug(f"Closing shared Redis client failed: {e}")


async def cache_get(r, key: str):
    """Read a cached value; a Redis that does not answer is a miss, not an error."""
    try:
        return await r.get(key)
    except aioredis.RedisError as e:
        logger.warning(f"Cache read failed: {e}")
        return None


async def cache_set(r, key: str, ttl, value) -> None:
    """Store a value if Redis answers; the caller already has what it computed."""
    try:
        await r.setex(key, ttl, value)
    except aioredis.RedisError as e:
        logger.warning(f"Cache write failed: {e}")


async def release_interrupted_jobs() -> None:
    """Undo the marks of the imports and syncs a restart cut short.

    Their locks refused a second upload for half an hour, and the bar of the first never moved again.
    shortcut: one process serves the app; with more workers a start would free the others' locks.
    """
    from services.task_store import get_task_store

    try:
        r = get_shared_redis()
        for pattern in ("upload:processing:*", "rss:syncing:*"):
            await scan_and_delete(r, pattern)
        store = get_task_store()
        async for key in r.scan_iter(match=f"{store.TASK_PREFIX}*", count=1000):
            task = await store.get_status(key.removeprefix(store.TASK_PREFIX))
            if task and task["status"] in ("pending", "processing"):
                await store.fail_task(task["task_id"], "The server restarted. Upload the file again: what was already saved is kept.")
    except Exception as e:
        logger.warning(f"Could not release interrupted jobs: {e}")


async def scan_and_delete(r, pattern: str) -> int:
    """SCAN-and-DELETE every key matching `pattern` (never KEYS)."""
    deleted = 0
    cursor = 0
    while True:
        cursor, keys = await r.scan(cursor, match=pattern, count=1000)
        if keys:
            await r.delete(*keys)
            deleted += len(keys)
        if cursor == 0:
            break
    return deleted


async def invalidate_user_cache(user_id: int) -> None:
    """Invalidate all feed and signal cache keys for a user."""
    try:
        from config import FEED_CACHE_VERSION

        r = get_shared_redis()
        deleted_count = 0
        for pattern in (
            f"section:{FEED_CACHE_VERSION}:{user_id}:*",
            f"signal_cache:{user_id}:*",
        ):
            deleted_count += await scan_and_delete(r, pattern)
        await r.delete(f"cluster_rotation:{FEED_CACHE_VERSION}:{user_id}")
        await r.delete(f"niche_theme_rotation:{FEED_CACHE_VERSION}:{user_id}")
        if deleted_count:
            logger.info(f"Invalidated {deleted_count} feed/signal cache keys for user_id={user_id}")
    except Exception as e:
        logger.error(f"Failed to invalidate cache for user {user_id}: {e}")


_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)


async def acquire_lock(r, key: str, token: str, ex: int) -> bool:
    """Acquire a Redis lock key with NX+EX semantics."""
    return bool(await r.set(key, token, nx=True, ex=ex))


async def release_lock(r, key: str, token: str) -> bool:
    """Release a Redis lock only if held by `token`."""
    try:
        return bool(await r.eval(_RELEASE_LOCK_LUA, 1, key, token))
    except Exception as e:
        logger.debug(f"Releasing lock {key} failed: {e}")
        return False


_INCR_EXPIRE_LUA = (
    "local cur = tonumber(redis.call('GET', KEYS[1]) or '0') "
    "local amt = tonumber(ARGV[1]) "
    "if cur + amt > tonumber(ARGV[3]) then return 0 end "
    "local v = redis.call('INCRBY', KEYS[1], amt) "
    "if v == amt or redis.call('TTL', KEYS[1]) == -1 then "
    "redis.call('EXPIRE', KEYS[1], ARGV[2]) end "
    "return 1"
)


async def consume_ingest_budget(
    user_id: int,
    count: int = 1,
    *,
    limit: int = 40,
    ttl: int = 3600,
) -> bool:
    """Enforce a per-user hourly cap on user-triggered catalogue ingestions."""
    if count <= 0:
        return True
    try:
        r = get_shared_redis()
        key = f"ingest_budget:{user_id}"
        if hasattr(r, "eval"):
            return bool(await r.eval(_INCR_EXPIRE_LUA, 1, key, count, ttl, limit))
        cur = int(await r.get(key) or 0) if hasattr(r, "get") else 0
        if cur + count > limit:
            return False
        new_val = await r.incrby(key, count)
        if new_val == count:
            await r.expire(key, ttl)
        return int(new_val) <= limit
    except Exception:
        return True
