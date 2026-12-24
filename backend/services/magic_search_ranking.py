"""Pure synchronous scoring and filtering helpers for Magic Search."""
from __future__ import annotations

import math
from difflib import SequenceMatcher
from typing import Optional

from models.database import Movie
from services.nlp_search import MovieSearchIntent
from utils.scoring import normalize_similarity_score

QUALITY_MIDPOINT_DEFAULT = 55
QUALITY_MIDPOINT_BYPASS = 25
QUALITY_STEEPNESS = 0.10
QUALITY_FLOOR_DEFAULT = 0.20
QUALITY_FLOOR_BYPASS = 0.10

LOW_CONFIDENCE_MEAN = 0.43  # below it the row is weak: relax a filter, or pick from the catalogue
# Below it the request is not about films. At 0.43 the door was shut on 8 of 12 good descriptions in Spanish and 4 of
# 12 in English; the best nonsense reaches 0.276 and the worst good one 0.316 (2026-12-24).
NOT_UNDERSTOOD_MEAN = 0.30
OPEN_REQUEST_MIN_VBS = 80
CONFIDENCE_SAMPLE = 10
RELEVANCE_CLIFF = 0.85
RELAXED_MIN_ROW = 8
RELAX_TOP_COSINE_FLOOR = 0.49

TITLE_BOOST_QUERY_MAX_LEN = 40
TITLE_BOOST_MIN_SIM = 0.85
TITLE_BOOST_VECTOR_WEIGHT = 0.70

# In one row the match runs from about 78 to 88 and the quality weight from 0.6 to 0.98, so their plain product was
# the VBS order: rho 0.94, against 0.08 with the match (22 queries, 2026-12-24). Cubed, what fits best opens the
# row and nDCG@10 holds (0.876 against 0.873). At 5 one query falls under its floor; the match alone gives 0.735.
MATCH_POWER = 3

SEARCH_FETCH_DEFAULT = 20
SEARCH_FETCH_POST_FILTERED = 150
SEARCH_RESULT_LIMIT = 20
TAG_BONUS = 8  # points of match for a film that carries a tag the request names

_SUBJECT_ATTRS = (
    "include_genres", "year_min", "year_max", "min_runtime_minutes", "max_runtime_minutes",
    "original_language", "mpaa_ratings", "countries", "spoken_languages",
    "awards_contains", "production_companies", "crew_name", "tags", "providers", "facts", "mood_bounds",
    "exclude_genres", "exclude_countries", "exclude_terms",
)
_QUALITY_ATTRS = ("min_vectorbox_score", "min_rating", "min_imdb_rating", "min_metacritic", "min_oscar_wins")
_DESCRIPTIVE_ATTRS = (*_SUBJECT_ATTRS, "min_rating", "min_oscar_wins", "min_imdb_rating", "min_metacritic", "min_vectorbox_score")
_CREW_ATTR_MAP = {
    "director": "directors", "writer": "writers",
    "composer": "composers", "cinematographer": "cinematographers", "actor": "cast",
}


def search_confidence(raw_cosines: list[float]) -> float:
    """Mean cosine of top-K raw neighbours before post-filtering."""
    if not raw_cosines:
        return 0.0
    top = sorted(raw_cosines, reverse=True)[:CONFIDENCE_SAMPLE]
    return sum(top) / len(top)


def is_low_confidence(raw_cosines: list[float]) -> bool:
    return search_confidence(raw_cosines) < LOW_CONFIDENCE_MEAN


def trim_to_relevant(raw_results: list[dict]) -> list[dict]:
    """Drop neighbours below 85% of the best cosine returned for this query."""
    if not raw_results or (best := max((r.get("score") or 0.0) for r in raw_results)) <= 0:
        return raw_results
    floor = best * RELEVANCE_CLIFF
    return [r for r in raw_results if (r.get("score") or 0.0) >= floor]


def needs_era_or_country_relaxation(trimmed: list[dict]) -> bool:
    cosines = [r.get("score") or 0.0 for r in trimmed]
    return len(trimmed) < RELAXED_MIN_ROW or is_low_confidence(cosines) or max(cosines, default=0.0) < RELAX_TOP_COSINE_FLOOR


def relaxable_dimension(intent: MovieSearchIntent) -> Optional[str]:
    if intent.year_min or intent.year_max:
        return "era"
    return "countries" if intent.countries else None


def relaxed_filters(qdrant_filters: dict, dimension: str) -> dict:
    dropped = {"era": ("year_min", "year_max"), "countries": ("countries",)}[dimension]
    return {k: v for k, v in qdrant_filters.items() if k not in dropped}


def has_descriptive_filters(intent: MovieSearchIntent) -> bool:
    return any(getattr(intent, a) for a in _DESCRIPTIVE_ATTRS)


def has_post_filters(intent: MovieSearchIntent) -> bool:
    return bool(intent.awards_contains)


def search_fetch_limit(intent: MovieSearchIntent) -> int:
    return SEARCH_FETCH_POST_FILTERED if (has_post_filters(intent) or intent.production_companies or intent.crew_name or intent.countries) else SEARCH_FETCH_DEFAULT


def is_quality_only_request(intent: MovieSearchIntent) -> bool:
    if intent.open_request or intent.reference_movie:
        return False
    return any(getattr(intent, a) for a in _QUALITY_ATTRS) and not any(getattr(intent, a) for a in _SUBJECT_ATTRS)


def title_boost_eligible(intent: MovieSearchIntent, query: str) -> bool:
    return not intent.reference_movie and not has_descriptive_filters(intent) and len(query.strip()) <= TITLE_BOOST_QUERY_MAX_LEN


def title_sim_score(query: str, title: str) -> float:
    return SequenceMatcher(None, query.lower(), (title or "").lower()).ratio()


def quality_gate_weight(vbs: Optional[float], quality_gate_bypass: bool) -> float:
    """Sigmoid weight from `vectorbox_score` (NULL VBS treated as 0)."""
    midpoint, floor = (QUALITY_MIDPOINT_BYPASS, QUALITY_FLOOR_BYPASS) if quality_gate_bypass else (QUALITY_MIDPOINT_DEFAULT, QUALITY_FLOOR_DEFAULT)
    sigmoid = 1.0 / (1.0 + math.exp(-QUALITY_STEEPNESS * ((vbs if vbs is not None else 0) - midpoint)))
    return floor + (1.0 - floor) * sigmoid


def rank_score(relevance: float, quality_weight: float) -> float:
    """What the results are ordered by: how well a film matches, held back by how good it is."""
    return (relevance / 100) ** MATCH_POWER * quality_weight


def compute_relevance(raw_cosine: float, query: str, intent: MovieSearchIntent, title: str, vbs: Optional[float]) -> tuple[float, Optional[float], float]:
    """Return `(display_relevance, title_sim_or_None, quality_weight)` — order by `rank_score`, display relevance."""
    score = normalize_similarity_score(raw_cosine)
    ts: Optional[float] = None
    if title_boost_eligible(intent, query) and (ts := title_sim_score(query, title)) >= TITLE_BOOST_MIN_SIM:
        score = TITLE_BOOST_VECTOR_WEIGHT * score + (1.0 - TITLE_BOOST_VECTOR_WEIGHT) * (90 + ts * 9)
    return score, ts, quality_gate_weight(vbs, intent.quality_gate_bypass)


def movie_passes_post_filter(movie: Movie, intent: MovieSearchIntent, relaxed: Optional[str] = None) -> bool:
    """Return True if `movie` satisfies every post-filter constraint on `intent`, but for the one `relaxed`."""
    if getattr(movie, "is_excluded", False) or (intent.safe_mode and bool(movie.is_adult)) or movie.is_upcoming:
        return False
    if intent.mpaa_ratings is not None and (movie.mpaa_rating or "") not in set(intent.mpaa_ratings):
        return False
    if intent.min_oscar_wins and (movie.oscar_wins or 0) < intent.min_oscar_wins:
        return False
    # The first country is whose film it is, as in the catalogue's own lists: Terminator 2 names France too.
    if intent.countries and relaxed != "countries" and (movie.omdb_countries or [None])[0] not in intent.countries:
        return False
    for wanted, attr in ((intent.spoken_languages, "omdb_languages"), (intent.production_companies, "production_companies")):
        if wanted is not None and set(getattr(movie, attr, None) or []).isdisjoint(wanted):
            return False
    if intent.awards_contains:
        haystack = (movie.awards_text or "").lower()
        if not all(n.lower() in haystack for n in intent.awards_contains):
            return False
    if intent.crew_role and intent.crew_name and (col_attr := _CREW_ATTR_MAP.get(intent.crew_role)):
        target = intent.crew_name.strip().lower()
        if not any(target in p.lower() for p in (getattr(movie, col_attr, None) or [])):
            return False
    return intent.min_vectorbox_score is None or (movie.vectorbox_score or 0) >= intent.min_vectorbox_score
