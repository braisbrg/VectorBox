"""Deterministic keyword-based lexical retrieval channel (complements dense embeddings)."""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Iterable, Optional

from sqlalchemy import text

logger = logging.getLogger(__name__)

# 1% DF cutoff drops generic tags (sequel, based-on-novel, woman director).
KEYWORD_MAX_DOC_FREQ = 0.01
MAX_PHRASE_WORDS = 3
MAX_TERMS = 6
ENABLED = True

_vocabulary: Optional[frozenset[str]] = None


def _fold(s: str) -> str:
    """Lowercase, strip accents, collapse anything else to single spaces."""
    stripped = "".join(
        c for c in unicodedata.normalize("NFKD", s or "")
        if not unicodedata.combining(c)
    )
    return re.sub(r"[^a-z0-9]+", " ", stripped.lower()).strip()


async def load_vocabulary(db, force: bool = False) -> frozenset[str]:
    """Catalogue keywords that are specific enough to retrieve on.

    Cached per process after the first call: 23k short strings is about two
    megabytes, and the set only changes when the catalogue is re-seeded.
    """
    global _vocabulary
    if _vocabulary is not None and not force:
        return _vocabulary
    # The cutoff is computed here rather than inside the SQL: as a bound float
    # parameter asyncpg typed `COUNT(*) * :max_df` in a way that matched nothing
    # and returned an EMPTY vocabulary with no error — the same query with the
    # value inlined returned 23,324. A silent zero would have disabled this whole
    # channel while every test still passed. An integer bound is unambiguous.
    total = (await db.execute(text(
        "SELECT COUNT(*) FROM movies WHERE is_excluded IS FALSE"
    ))).scalar() or 0
    cutoff = max(1, int(total * KEYWORD_MAX_DOC_FREQ))
    rows = await db.execute(text(
        """
        SELECT k FROM (
            SELECT k, COUNT(*) AS df
            FROM movies, unnest(keywords) k
            WHERE is_excluded IS FALSE
            GROUP BY k
        ) x
        WHERE df <= :cutoff
        """
    ), {"cutoff": cutoff})
    _vocabulary = frozenset(_fold(r[0]) for r in rows if r[0])
    if not _vocabulary:
        logger.error("Lexical vocabulary is EMPTY — the keyword channel is off")
    logger.info("Lexical vocabulary loaded: %d keywords", len(_vocabulary))
    return _vocabulary


def terms_in(query: str, vocabulary: Iterable[str]) -> list[str]:
    """Catalogue keywords the query actually contains, longest phrase first.

    Pure and deterministic: a term is returned only when it already exists as a
    keyword on some film, so this can never invent a filter. Longest-first means
    "found footage" is taken as one term instead of contributing a useless
    "footage" — and once taken, its words are consumed so it cannot double-count.
    """
    vocab = vocabulary if isinstance(vocabulary, (set, frozenset)) else frozenset(vocabulary)
    words = _fold(query).split()
    found: list[str] = []
    used = [False] * len(words)
    for size in range(MAX_PHRASE_WORDS, 0, -1):
        for i in range(len(words) - size + 1):
            if any(used[i:i + size]):
                continue
            phrase = " ".join(words[i:i + size])
            if phrase in vocab and phrase not in found:
                found.append(phrase)
                for j in range(i, i + size):
                    used[j] = True
    return found[:MAX_TERMS]
