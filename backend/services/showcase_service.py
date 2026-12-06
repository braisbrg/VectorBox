"""Showcase — pre-warmed landing queries read from Redis (never triggers Groq/Qdrant/PG)."""
import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Bump to invalidate every cached showcase answer at once. Deliberately NOT
# FEED_CACHE_VERSION: nothing here depends on feed logic, and sharing a version
# forces unrelated invalidations on both sides.
SHOWCASE_VERSION = "v1"

CACHE_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days; the catalogue moves slowly

# Avoid stacking two narrow filters (e.g. Europe + 1970s + heist) and name subjects, not audiences.
SHOWCASE_QUERIES: list[dict[str, str]] = [
    {
        "slug": "grief",
        "es": "algo lento y triste sobre el duelo, sin sustos",
        "en": "something slow and sad about grief, no jump scares",
    },
    {
        "slug": "heist70",
        "es": "atracos con mucho estilo, cine de los 70",
        "en": "stylish heists, cinema of the 70s",
    },
    {
        "slug": "loneliness",
        "es": "la soledad de vivir en una ciudad enorme",
        "en": "the loneliness of living in a huge city",
    },
]

MIN_RESULTS = 6

# NO reads raw confidence, and the obvious fix does not work — measured
# 2026-07-30 before writing it. The score below is the BLENDED one (cosine ×
# the VBS sigmoid), so a shelf of acclaimed non-answers passes it: heist70's
# broken row averaged 69.5 against a floor of 55. Swapping it for the engine's
# honest signal (search_confidence, mean raw cosine of the top ten) does not
# separate the cases either:
#
#   giallo italiano      0.643      loneliness (fila buena)  0.524
#   grief (fila buena)   0.614      heist70 (fila MALA)      0.478
#   audiencia INRESPONDIBLE 0.551   <- above a row we ship
#
# The unanswerable audience query outscores a good row, exactly as
# nlp_search.py:423 documents ("not weakly right, confidently wrong"). No
# threshold orders these correctly, so none is added: the checks below catch
# gross breakage (too few films, a failed parse) and a human still has to look
# at the row. A real bar needs a labelled panel, not another constant.
#
# `MIN_MEAN_SCORE = 55` used to live here and warm_showcase.py enforced it. It
# could never fire: the mean it read is `normalize_similarity_score`, which
# FLOORS AT 60, so the check was `mean >= 60 < 55`. The 44.7 that calibrated it
# was measured when that field still carried the VBS value. Deleted 2026-08-11 —
# a gate that can only say "fine" is worse than no gate, because it reads like
# one is watching.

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
