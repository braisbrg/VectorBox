"""Redis cache for Letterboxd slug -> TMDB ID (180d hit / 7d MISS sentinel)."""
from __future__ import annotations

import logging
from typing import Literal, Optional, Union

logger = logging.getLogger(__name__)

_POSITIVE_TTL_S = 180 * 24 * 60 * 60  # a slug does not change film; at 30 days a whole watchlist was asked again each month
_NEGATIVE_TTL_S = 7 * 24 * 60 * 60    # 7 days
_MISS_SENTINEL = "MISS"


def _key(slug: str) -> str:
    return f"letterboxd:slug2tmdb:{slug}"


# Three-state return:
#   int   -> cached positive hit
#   "MISS" -> cached negative hit (do not retry)
#   None  -> not in cache, caller should resolve
CacheResult = Union[int, Literal["MISS"], None]


async def get_cached_tmdb_id(slug: str, redis) -> CacheResult:
    """Look up a slug. Returns int (hit), "MISS" (known unresolvable), or
    None (not cached — caller should attempt resolution)."""
    if not slug:
        return None
    try:
        raw = await redis.get(_key(slug))
    except Exception as e:
        logger.warning(f"slug cache GET failed for {slug}: {e}")
        return None
    if raw is None:
        return None
    if raw == _MISS_SENTINEL:
        return _MISS_SENTINEL
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


async def set_cached_tmdb_id(slug: str, tmdb_id: Optional[int], redis) -> None:
    """Store a slug resolution. Pass `tmdb_id=None` to record a negative hit."""
    if not slug:
        return
    try:
        if tmdb_id is None:
            await redis.set(_key(slug), _MISS_SENTINEL, ex=_NEGATIVE_TTL_S)
        else:
            await redis.set(_key(slug), str(int(tmdb_id)), ex=_POSITIVE_TTL_S)
    except Exception as e:
        logger.warning(f"slug cache SET failed for {slug}: {e}")
