"""Pure scoring / filtering helpers for Magic Search.

Extracted from `routers/search.py` so each piece of the post-Qdrant pipeline
can be exercised without spinning up the full FastAPI request — the route
handler glues these together with the embedding model, the Qdrant client,
and the SQLAlchemy session, but the *decisions* (which films pass, how
they're scored, when to trigger Tier-2 LLM) live here as plain functions.

Everything in this module is synchronous and side-effect-free. Inputs are
the parsed `MovieSearchIntent`, the candidate Movie rows, and the original
query string. Outputs are filter verdicts, complexity counts, and blended
scores — no DB, no Qdrant, no HTTP.
"""
from __future__ import annotations

import math
from difflib import SequenceMatcher
from typing import Optional

from models.database import Movie
from services.nlp_search import MovieSearchIntent
from utils.scoring import normalize_similarity_score


# --- Quality gate parameters -------------------------------------------------

# Catalog VBS median sits around 55, so we anchor the sigmoid midpoint there.
# Floor (0.20) keeps a strong vector match alive even for low-VBS films, so
# legitimate cult/foreign/obscure cinema isn't fully zeroed.
QUALITY_MIDPOINT_DEFAULT = 55
QUALITY_MIDPOINT_BYPASS = 25   # `quality_gate_bypass=True` softens the gate
QUALITY_STEEPNESS = 0.10
QUALITY_FLOOR_DEFAULT = 0.20
QUALITY_FLOOR_BYPASS = 0.10

# Confidence gate: mean top-10 raw cosine below 0.43 flags off-domain/gibberish queries.
LOW_CONFIDENCE_MEAN = 0.43
OPEN_REQUEST_MIN_VBS = 80
CONFIDENCE_SAMPLE = 10


def search_confidence(raw_cosines: list[float]) -> float:
    """Mean cosine of top-K raw neighbours before post-filtering."""
    if not raw_cosines:
        return 0.0
    top = sorted(raw_cosines, reverse=True)[:CONFIDENCE_SAMPLE]
    return sum(top) / len(top)


def is_low_confidence(raw_cosines: list[float]) -> bool:
    """True when the catalogue has nothing close enough to be a recommendation."""
    return search_confidence(raw_cosines) < LOW_CONFIDENCE_MEAN


# Relevance cliff: drop tail neighbours below 85% of best match before VBS blending.
RELEVANCE_CLIFF = 0.85


def trim_to_relevant(raw_results: list[dict]) -> list[dict]:
    """Drop neighbours far below the best one this query found."""
    if not raw_results:
        return raw_results
    best = max((r.get("score") or 0.0) for r in raw_results)
    if best <= 0:
        return raw_results
    floor = best * RELEVANCE_CLIFF
    return [r for r in raw_results if (r.get("score") or 0.0) >= floor]


# Relax modifier dimensions (era first, then countries) when strict results fall below 8 films,
# or when top in-box semantic match is weak filler (E102 measured: cyberpunk 1950s = 0.4706 vs
# healthy narrow rows >= 0.5182). Kept separate from LOW_CONFIDENCE_MEAN (0.43).
RELAXED_MIN_ROW = 8
RELAX_TOP_COSINE_FLOOR = 0.49


def needs_era_or_country_relaxation(trimmed: list[dict]) -> bool:
    """True when strict hits are sparse, low-confidence, or only weak topical filler."""
    cosines = [r.get("score") or 0.0 for r in trimmed]
    if len(trimmed) < RELAXED_MIN_ROW or is_low_confidence(cosines):
        return True
    return max(cosines, default=0.0) < RELAX_TOP_COSINE_FLOOR


def relaxable_dimension(intent: MovieSearchIntent) -> Optional[str]:
    """Return the first relaxable modifier ('era' then 'countries'), or None."""
    if intent.year_min or intent.year_max:
        return "era"
    if intent.countries:
        return "countries"
    return None


def relaxed_filters(qdrant_filters: dict, dimension: str) -> dict:
    """`qdrant_filters` minus the relaxed dimension."""
    dropped = {"era": ("year_min", "year_max"), "countries": ("countries",)}[dimension]
    return {k: v for k, v in qdrant_filters.items() if k not in dropped}


# --- Title-boost parameters --------------------------------------------------

TITLE_BOOST_QUERY_MAX_LEN = 40
TITLE_BOOST_MIN_SIM = 0.85
TITLE_BOOST_VECTOR_WEIGHT = 0.70   # 70% semantic, 30% title


# --- 1. intent_complexity ----------------------------------------------------


def intent_complexity(intent: MovieSearchIntent) -> int:
    """Count of populated filter dimensions.

    Used as the Deep-Analysis auto-trigger: queries that fill ≥ 3 fields
    almost always benefit from Tier-2 LLM nuance, and Groq Patron makes the
    extra call effectively free. `popularity_vibe != "any"` counts because
    it constrains the result set.
    """
    n = sum(
        1 for v in (
            intent.include_genres, intent.year_min, intent.year_max,
            intent.min_runtime_minutes, intent.max_runtime_minutes,
            intent.min_rating, intent.original_language,
            intent.reference_movie, intent.mpaa_ratings,
            intent.min_oscar_wins, intent.min_imdb_rating,
            intent.min_metacritic, intent.countries,
            intent.spoken_languages, intent.awards_contains,
            intent.production_companies, intent.crew_name,
        ) if v
    )
    if intent.popularity_vibe != "any":
        n += 1
    return n


# --- 2. title_boost_eligible -------------------------------------------------


def has_descriptive_filters(intent: MovieSearchIntent) -> bool:
    """True if the intent populates any filter that signals a descriptive
    query (the user is describing what they want, not naming a specific
    title)."""
    return bool(
        intent.year_min or intent.year_max or intent.include_genres
        or intent.min_runtime_minutes or intent.max_runtime_minutes
        or intent.min_rating or intent.original_language
        or intent.mpaa_ratings or intent.min_oscar_wins
        or intent.min_imdb_rating or intent.min_metacritic
        or intent.countries or intent.spoken_languages
        or intent.awards_contains
        or intent.production_companies or intent.crew_name
        # min_vectorbox_score was missing (added 2026-07-29): a query whose only
        # criterion was quality did not count as "descriptive", so the confidence
        # gate refused it even though the catalogue could answer it perfectly.
        or intent.min_vectorbox_score
    )


# Only awards_contains remains post-filtered in Postgres; countries/spoken_languages/min_vbs filter in Qdrant.
SEARCH_FETCH_DEFAULT = 20
SEARCH_FETCH_POST_FILTERED = 150
SEARCH_RESULT_LIMIT = 20


def has_post_filters(intent: MovieSearchIntent) -> bool:
    """True when a filter dimension is enforced in Postgres rather than Qdrant."""
    return bool(intent.awards_contains)


def search_fetch_limit(intent: MovieSearchIntent) -> int:
    if has_post_filters(intent) or intent.production_companies or intent.crew_name:
        return SEARCH_FETCH_POST_FILTERED
    return SEARCH_FETCH_DEFAULT


def is_quality_only_request(intent: MovieSearchIntent) -> bool:
    """True when the user asked for quality without naming any subject/filter."""
    if intent.open_request or intent.reference_movie:
        return False
    has_bar = any((
        intent.min_vectorbox_score, intent.min_rating,
        intent.min_imdb_rating, intent.min_metacritic, intent.min_oscar_wins,
    ))
    has_subject = any((
        intent.include_genres, intent.year_min, intent.year_max,
        intent.min_runtime_minutes, intent.max_runtime_minutes,
        intent.original_language, intent.mpaa_ratings, intent.countries,
        intent.spoken_languages, intent.awards_contains,
        intent.production_companies, intent.crew_name,
    ))
    return has_bar and not has_subject


def title_boost_eligible(intent: MovieSearchIntent, query: str) -> bool:
    """Is the user doing a literal-title lookup? Gates the title-match boost.

    Four conditions must all hold:
      1. No `reference_movie` — LLM hasn't tagged "movies like X".
      2. No descriptive filters populated.
      3. Query is short (≤ 40 chars) — long queries are never title lookups.
      4. (The caller still checks title_sim ≥ 0.85 per candidate.)

    The bar is high because Sprint-3 made this boost actually affect order,
    and the "Deprisa, deprisa → Fast and Furious" class of error becomes
    one nudge away when the gate is too permissive.
    """
    if intent.reference_movie:
        return False
    if has_descriptive_filters(intent):
        return False
    if len(query.strip()) > TITLE_BOOST_QUERY_MAX_LEN:
        return False
    return True


def title_sim_score(query: str, title: str) -> float:
    """SequenceMatcher ratio between lowercased query and title. Pulled out
    so the validation script and tests can reproduce it."""
    return SequenceMatcher(None, query.lower(), (title or "").lower()).ratio()


# --- 3. quality_gate_weight --------------------------------------------------


def quality_gate_weight(vbs: Optional[float], quality_gate_bypass: bool) -> float:
    """Sigmoid weight applied to the score based on `vectorbox_score`.

    NULL VBS is treated as 0 (lowest known quality) so films with no
    OMDb/TMDB vote signal don't bypass the gate — pre-Sprint-3 they did,
    and crowded the top of any Magic Search answer.
    """
    if quality_gate_bypass:
        midpoint, floor = QUALITY_MIDPOINT_BYPASS, QUALITY_FLOOR_BYPASS
    else:
        midpoint, floor = QUALITY_MIDPOINT_DEFAULT, QUALITY_FLOOR_DEFAULT
    vbs_effective = vbs if vbs is not None else 0
    sigmoid = 1.0 / (1.0 + math.exp(-QUALITY_STEEPNESS * (vbs_effective - midpoint)))
    return floor + (1.0 - floor) * sigmoid


# --- 4. relevance + quality weight -------------------------------------------


def compute_relevance(
    raw_cosine: float,
    query: str,
    intent: MovieSearchIntent,
    title: str,
    vbs: Optional[float],
) -> tuple[float, Optional[float], float]:
    """Returns (relevance, title_sim_or_None, quality_weight).

    RANK by `relevance * weight`, DISPLAY `relevance`. Two different questions:
    "how close is this to what you asked" and "which of these do we put first".
    VBS answers the second and has no business in the first — "muy bien
    valoradas" showed 99 while a precise, correctly-answered giallo query showed
    83, because the vague query matched acclaimed films (2026-07-31).

    This used to return the product and the route divided the weight back out to
    display it, which is the same two numbers with a cancellation in between.
    """
    score = normalize_similarity_score(raw_cosine)

    ts: Optional[float] = None
    if title_boost_eligible(intent, query):
        ts = title_sim_score(query, title)
        if ts >= TITLE_BOOST_MIN_SIM:
            title_score = 90 + (ts * 9)
            score = (
                TITLE_BOOST_VECTOR_WEIGHT * score
                + (1.0 - TITLE_BOOST_VECTOR_WEIGHT) * title_score
            )

    weight = quality_gate_weight(vbs, intent.quality_gate_bypass)
    return score, ts, weight


# --- 5. post-filter ---------------------------------------------------------


def movie_passes_post_filter(movie: Movie, intent: MovieSearchIntent) -> bool:
    """Return True if `movie` clears every Sprint-1+2 post-filter dimension
    that the intent has populated.

    Kept pure (no DB / no Qdrant) so the test suite can pin every branch
    against synthetic Movie objects.
    """
    if getattr(movie, "is_excluded", False):
        return False

    if intent.safe_mode and bool(movie.is_adult):
        return False

    # A film nobody can watch yet is not a recommendation. Found 2026-07-30 while
    # measuring the landing: "atracos con estilo" returned `Untitled Ocean's
    # Prequel (2027)` in the top twelve. 184 unreleased films carry a searchable
    # vector, so this is not a one-off. rss.py:573 already refuses them for the
    # same reason; the upcoming RAIL keeps its own query and is unaffected.
    if movie.is_upcoming:
        return False

    if intent.mpaa_ratings is not None:
        allowed = set(intent.mpaa_ratings)
        if (movie.mpaa_rating or "") not in allowed:
            return False

    if intent.min_oscar_wins and (movie.oscar_wins or 0) < intent.min_oscar_wins:
        return False

    if intent.countries is not None:
        wanted = set(intent.countries)
        if set(movie.omdb_countries or []).isdisjoint(wanted):
            return False

    if intent.spoken_languages is not None:
        wanted = set(intent.spoken_languages)
        if set(movie.omdb_languages or []).isdisjoint(wanted):
            return False

    if intent.awards_contains:
        haystack = (movie.awards_text or "").lower()
        needles = [s.lower() for s in intent.awards_contains]
        if not all(n in haystack for n in needles):
            return False

    if intent.production_companies is not None:
        wanted = set(intent.production_companies)
        if set(getattr(movie, "production_companies", None) or []).isdisjoint(wanted):
            return False

    if intent.crew_role and intent.crew_name:
        col_attr = {
            "director": "directors",
            "writer": "writers",
            "composer": "composers",
            "cinematographer": "cinematographers",
        }.get(intent.crew_role)
        if col_attr:
            target = intent.crew_name.strip().lower()
            people = getattr(movie, col_attr, None) or []
            if not any(target in p.lower() for p in people):
                return False

    if intent.min_vectorbox_score is not None and (movie.vectorbox_score or 0) < intent.min_vectorbox_score:
        return False

    return True


# --- 6. should_run_deep_analysis --------------------------------------------


DEEP_ANALYSIS_COMPLEXITY_THRESHOLD = 3


def should_run_deep_analysis(intent: MovieSearchIntent, user_requested: bool = False) -> bool:
    """Tier-2 LLM trigger. Explicit user opt-in always wins; otherwise the
    complexity heuristic decides."""
    if user_requested:
        return True
    return intent_complexity(intent) >= DEEP_ANALYSIS_COMPLEXITY_THRESHOLD
