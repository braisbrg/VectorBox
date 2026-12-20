"""PII-free daily event counters in Redis (`metrics:{date}:{event}:{lang}`, 90d TTL)."""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

TTL_SECONDS = 60 * 60 * 24 * 90  # 90 días

# Closed allowlist prevents unbounded Redis key creation.
EVENTS = frozenset({
    "landing.view", "landing.query.chip", "landing.query.free",
    "landing.mode.title", "landing.cta.profile", "landing.cta.letterboxd", "search.degraded",
})


async def bump(redis, event: str, *, lang: str = "-") -> None:
    """Increment daily event counter (best-effort, never raises)."""
    if event not in EVENTS:
        logger.warning("[metrics] evento desconocido, no se cuenta: %r", event)
        return
    if redis is None:
        return
    lang = lang if lang in {"en", "es"} else "-"
    key = f"metrics:{date.today().isoformat()}:{event}:{lang}"
    try:
        await redis.incr(key)
        await redis.expire(key, TTL_SECONDS)
    except Exception as e:
        logger.warning("[metrics] %s falló: %s", key, e)
