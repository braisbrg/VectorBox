"""Showcase — pre-warmed landing queries read from Redis (never triggers Groq/Qdrant/PG)."""
import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)

SHOWCASE_VERSION = "v1"
CACHE_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
SHOWCASE_QUERIES: list[dict[str, str]] = [
    {"slug": "grief", "es": "algo lento y triste sobre el duelo, sin sustos", "en": "something slow and sad about grief, no jump scares"},
    {"slug": "heist70", "es": "atracos con mucho estilo, cine de los 70", "en": "stylish heists, cinema of the 70s"},
    {"slug": "loneliness", "es": "la soledad de vivir en una ciudad enorme", "en": "the loneliness of living in a huge city"},
]
MIN_RESULTS = 6
_BY_SLUG = {q["slug"]: q for q in SHOWCASE_QUERIES}
_LANGS = ("es", "en")


def is_valid_slug(slug: str) -> bool:
    """The whole security model in one function: unknown slug, no work done."""
    return slug in _BY_SLUG


def query_for(slug: str, lang: str) -> Optional[str]:
    """The natural-language query behind a slug, or None if the slug is unknown."""
    entry = _BY_SLUG.get(slug)
    if not entry:
        return None
    return entry.get(lang if lang in _LANGS else "es")


def cache_key(slug: str, lang: str) -> str:
    return f"showcase:{SHOWCASE_VERSION}:{slug}:{lang if lang in _LANGS else 'es'}"


async def read(redis, slug: str, lang: str) -> Optional[dict]:
    """Cached answer for a slug, or None on a miss. Never computes."""
    if not is_valid_slug(slug):
        return None
    raw = await redis.get(cache_key(slug, lang))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # A corrupt entry is a miss, not a 500 — the warm script will replace it.
        logger.warning("Corrupt showcase cache entry for %s/%s; treating as miss", slug, lang)
        return None


async def write(redis, slug: str, lang: str, payload: dict) -> None:
    """Store one answer. Called by scripts/warm_showcase.py, not by a request."""
    await redis.setex(cache_key(slug, lang), CACHE_TTL_SECONDS, json.dumps(payload))
