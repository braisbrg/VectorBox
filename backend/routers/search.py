import asyncio
import logging
import re
import unicodedata
from typing import Dict, List, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, constr
from sqlalchemy import case, func, nulls_last, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_db
from dependencies import (
    get_current_user,
    get_embedding_service,
    get_qdrant_service,
    get_redis,
    get_tmdb_client,
)
from limiter import limiter
from models.database import Movie, UserRating
from models.schemas import TokenResponse
from services import lexical_channel, metrics, showcase_service
from services.embedding_service import EmbeddingService
from services.lexical_channel import load_vocabulary, terms_in
from services.magic_search_ranking import (
    CONFIDENCE_SAMPLE,
    LOW_CONFIDENCE_MEAN,
    OPEN_REQUEST_MIN_VBS,
    RELAXED_MIN_ROW,
    has_descriptive_filters,
    is_low_confidence,
    is_quality_only_request,
    search_confidence,
    search_fetch_limit,
)
from services.nlp_search import (
    MovieSearchIntent,
    _query_names_a_language,
    detectar_watchlist,
    extract_local_fallback_intent,
    parse_failed,
    parse_user_intent_cached,
    try_parse_simple_intent,
)
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.recommendation_engine import movie_quality_gate
from services.search_pipeline import (
    AUDIENCE_SELECTION_REASONING,
    CATALOGUE_SELECTION_REASONING,
    FUZZY_MIN_SIMILARITY,
    build_qdrant_filters,
    catalogue_results as _catalogue_results,
    catalogue_selection as _catalogue_selection,
    filter_es_providers,
    fuzzy_title_rows as _fuzzy_title_rows,
    hydrate_and_rank_results,
    item_to_item_search as _item_to_item_search_dict,
    names_one_director as _names_one_director,
    relax_and_trim_results,
)
from services.tmdb_client import TMDBClient
from services.user_library import get_watchlist_tmdb_ids
from utils.input_validation import validate_user_query

logger = logging.getLogger(__name__)
router = APIRouter()

TRY_MAX_QUERY_LENGTH = 140


CLEARABLE_INTENT_FILTERS = Literal[
    "reference_movie", "include_genres", "year_min", "year_max",
    "min_runtime_minutes", "max_runtime_minutes", "min_rating", "min_vectorbox_score",
    "popularity_vibe", "original_language", "countries", "spoken_languages",
    "awards_contains", "production_companies", "crew_role", "crew_name",
    "mpaa_ratings", "min_oscar_wins", "min_imdb_rating", "min_metacritic",
]


class SearchRequest(BaseModel):
    query: constr(min_length=1, max_length=500)
    use_deep_analysis: Optional[bool] = False
    country_code: Optional[str] = Field("ES", pattern=r"^[A-Za-z]{2}$")
    forced_intent: Optional[MovieSearchIntent] = None
    cleared_filters: Optional[List[CLEARABLE_INTENT_FILTERS]] = None
    watchlist: Optional[bool] = False


class PublicSearchRequest(BaseModel):
    """Public request schema for POST /natural — rejects internal bypass fields."""
    model_config = ConfigDict(extra="forbid")

    query: constr(min_length=1, max_length=500)
    use_deep_analysis: Optional[bool] = False
    country_code: Optional[str] = Field("ES", pattern=r"^[A-Za-z]{2}$")
    cleared_filters: Optional[List[CLEARABLE_INTENT_FILTERS]] = None
    watchlist: Optional[bool] = False


class TrySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: constr(min_length=1, max_length=TRY_MAX_QUERY_LENGTH)
    country_code: Optional[str] = Field("ES", pattern=r"^[A-Za-z]{2}$")


class SearchResponse(BaseModel):
    results: List[dict]
    intent: dict
    low_confidence: bool = False
    degraded: bool = False
    relaxed_filter: Optional[str] = None
    watchlist_applied: bool = False


async def _item_to_item_search(
    movie_id: int,
    movie_title: str,
    qdrant: QdrantService,
    watchlist_ids: Optional[List[int]] = None,
    watched_tmdb_ids: Optional[List[int]] = None,
    *,
    db: Optional[AsyncSession] = None,
    intent: Optional[MovieSearchIntent] = None,
    reference_runtime: Optional[int] = None,
    raw_query: Optional[str] = None,
) -> Optional[SearchResponse]:
    payload = await _item_to_item_search_dict(
        movie_id,
        movie_title,
        qdrant,
        watchlist_ids,
        watched_tmdb_ids,
        db=db,
        intent=intent,
        reference_runtime=reference_runtime,
        raw_query=raw_query,
    )
    return SearchResponse(**payload) if payload else None


def _catalogue_kwargs_from_intent(
    intent: MovieSearchIntent, watchlist_ids: List[int], watched_tmdb_ids: List[int], *,
    exclude_genres: Optional[List[str]] = None, require_all_genres: bool = False,
) -> dict:
    return {
        "watchlist_ids": watchlist_ids, "watched_tmdb_ids": watched_tmdb_ids,
        "mpaa_ratings": intent.mpaa_ratings, "exclude_genres": exclude_genres,
        "require_all_genres": require_all_genres, "production_companies": intent.production_companies,
        "max_runtime_minutes": intent.max_runtime_minutes, "min_runtime_minutes": intent.min_runtime_minutes,
        "year_min": intent.year_min, "year_max": intent.year_max,
        "min_oscar_wins": intent.min_oscar_wins, "min_imdb_rating": intent.min_imdb_rating,
        "min_metacritic": intent.min_metacritic, "min_rating": intent.min_rating,
        "countries": intent.countries, "original_language": intent.original_language,
        "spoken_languages": intent.spoken_languages,
    }


_NON_TITLE_MARKERS = (
    ",", "?", "¿", "pelicula", "película", "pelis", "movies", "films",
    "algo ", "something ", "para ver", "to watch", "como ", "like ",
    "sobre ", "about ", "sin ", "without ", "de los ", "from the ",
    "años ", "hidden gem", "joya", "clasic", "clásic", "classic",
    "best ", "mejor", "acclaimed", "aclamad", "terror ", "horror ",
    "comedia ", "comedy ", "sci-fi", "sci fi",
)


def _could_be_exact_title(query: str) -> bool:
    """True only when `query` looks like a film title rather than a prose search."""
    q = (query or "").strip()
    if not q or len(q) > 45 or len(q.split()) > 6:
        return False
    low = q.lower()
    if any(m in low for m in _NON_TITLE_MARKERS):
        return False
    if re.search(r"\b(?:19|20)?[2-9]0s\b", low):
        return False
    return True


_DIRECTOR_PREFIX_RE = re.compile(
    r"^(?:pel[ií]culas?|pelis|cine|movies?|films?)\s+(?:de|by|of|directed\s+by)\s+",
    re.IGNORECASE,
)


def _dominant_director_name(rows: list, low: str) -> Optional[str]:
    """Return canonical director name when `rows` unambiguously point to one filmmaker."""
    if not rows:
        return None
    matched = {n for m in rows for n in (m.directors or []) if low in n.lower()}
    if len(matched) == 1:
        return next(iter(matched))
    if _names_one_director([m.directors for m in rows[:8]], low):
        top8 = {n for m in rows[:8] for n in (m.directors or []) if low in n.lower()}
        if len(top8) == 1:
            return next(iter(top8))
    return None


async def _query_person_rows(
    db: AsyncSession, col, needle: str, watchlist_ids: List[int]
) -> list:
    stmt = (
        select(Movie)
        .where(*movie_quality_gate(), func.array_to_string(col, "|").icontains(needle, autoescape=True))
        .order_by(nulls_last(Movie.vectorbox_score.desc()))
        .limit(100)  # Watched films are dropped afterwards: 24 left a fan of the director with nothing.
    )
    if watchlist_ids:
        stmt = stmt.where(Movie.tmdb_id.in_(watchlist_ids))
    return (await db.execute(stmt)).scalars().all()


async def _try_director_fast_path(
    db: AsyncSession, query: str, watchlist_ids: List[int], watched_tmdb_ids: Optional[List[int]] = None,
) -> Optional[SearchResponse]:
    """Resolve an unambiguous single-director query in Postgres without calling Groq."""
    if try_parse_simple_intent(query) is not None:
        return None
    stripped = _DIRECTOR_PREFIX_RE.sub("", (query or "").strip()).strip()
    if not stripped or len(stripped) < 4 or len(stripped.split()) > 4 or any(ch.isdigit() for ch in stripped) or _query_names_a_language(stripped):
        return None
    low = stripped.lower()
    if any(m in low for m in _NON_TITLE_MARKERS):
        return None
    rows = await _query_person_rows(db, Movie.directors, stripped, watchlist_ids)
    director_name = _dominant_director_name(rows, low)
    if not director_name:
        return None
    if not (director_name.lower() == low or (len(stripped.split()) == 1 and any(p.lower().startswith(low) for p in director_name.split()))):
        return None
    excluded = set(watched_tmdb_ids or [])
    picks = [m for m in rows if director_name in (m.directors or []) and m.tmdb_id not in excluded][:12]
    if len(picks) < 2:
        return None
    return SearchResponse(
        results=_catalogue_results(picks),
        intent={"crew_role": "director", "crew_name": director_name, "semantic_query": f"Directed by {director_name}", "reasoning": f"Director fast-path: {director_name}"},
        watchlist_applied=bool(watchlist_ids),
    )


_CREW_FAST_PATTERNS = (
    ("composer", Movie.composers, "composers", re.compile(r"^(?:(?:pel[ií]culas?|pelis|cine|movies?|films?)\s+(?:con\s+)?)?(?:m[uú]sica|banda\s+sonora|bso|score|music|soundtrack|composed)\s+(?:de|by|of|por)\s+", re.IGNORECASE)),
    ("writer", Movie.writers, "writers", re.compile(r"^(?:(?:pel[ií]culas?|pelis|cine|movies?|films?)\s+(?:con\s+)?)?(?:gui[oó]n|guionista|escrita|written|screenplay|script)\s+(?:de|by|of|por)\s+", re.IGNORECASE)),
    ("cinematographer", Movie.cinematographers, "cinematographers", re.compile(r"^(?:(?:pel[ií]culas?|pelis|cine|movies?|films?)\s+(?:con\s+)?)?(?:fotograf[ií]a|director\s+de\s+fotograf[ií]a|cinematography|shot)\s+(?:de|by|of|por)\s+", re.IGNORECASE)),
)


async def _try_crew_fast_path(
    db: AsyncSession, query: str, watchlist_ids: List[int], watched_tmdb_ids: Optional[List[int]] = None,
) -> Optional[SearchResponse]:
    """Resolve explicit composer / writer / cinematographer queries directly in Postgres (0 LLM calls)."""
    raw = (query or "").strip()
    if not raw:
        return None
    for role, col, attr, pattern in _CREW_FAST_PATTERNS:
        m = pattern.match(raw)
        if not m:
            continue
        needle = raw[m.end():].strip(" ?!.,\"'")
        if not needle or len(needle) < 4 or len(needle.split()) > 4 or any(ch.isdigit() for ch in needle):
            return None
        rows = await _query_person_rows(db, col, needle, watchlist_ids)
        low = needle.lower()
        matched = {n for row in rows for n in (getattr(row, attr) or []) if low in n.lower()}
        if len(matched) != 1:
            return None
        person_name = next(iter(matched))
        excluded = set(watched_tmdb_ids or [])
        picks = [row for row in rows if row.tmdb_id not in excluded][:12]
        if len(picks) < 2:
            return None
        return SearchResponse(
            results=_catalogue_results(picks),
            intent={"crew_role": role, "crew_name": person_name, "semantic_query": f"{role.title()} credit: {person_name}", "reasoning": f"Crew fast-path ({role}): {person_name}"},
            watchlist_applied=bool(watchlist_ids),
        )
    return None


async def _resolve_crew_tmdb_ids(
    db: AsyncSession,
    crew_role: Optional[str],
    crew_name: Optional[str],
    watchlist_ids: List[int],
) -> Optional[List[int]]:
    if not crew_role or not crew_name:
        return None
    col = {
        "director": Movie.directors,
        "writer": Movie.writers,
        "composer": Movie.composers,
        "cinematographer": Movie.cinematographers,
    }.get(crew_role)
    if col is None:
        return None
    stmt = (
        select(Movie.tmdb_id)
        .where(*movie_quality_gate(), func.array_to_string(col, "|").icontains(crew_name.strip(), autoescape=True))
        .order_by(nulls_last(Movie.vectorbox_score.desc()))
        .limit(200)
    )
    if watchlist_ids:
        stmt = stmt.where(Movie.tmdb_id.in_(watchlist_ids))
    rows = (await db.execute(stmt)).scalars().all()
    return [int(tid) for tid in rows if tid is not None]


async def _resolve_single_director_best_film(db: AsyncSession, needle: str) -> Optional[Movie]:
    """Return top-VBS film if `needle` unambiguously identifies one quality-gated director."""
    cleaned = (needle or "").strip()
    if len(cleaned) < 4 or len(cleaned.split()) > 4 or any(ch.isdigit() for ch in cleaned):
        return None
    stmt = (
        select(Movie)
        .where(*movie_quality_gate(), func.array_to_string(Movie.directors, "|").icontains(cleaned, autoescape=True))
        .order_by(nulls_last(Movie.vectorbox_score.desc()))
        .limit(24)
    )
    rows = (await db.execute(stmt)).scalars().all()
    person = _dominant_director_name(rows, cleaned.lower())
    if not person:
        return None
    return next((r for r in rows if person in (r.directors or [])), rows[0])


async def _pick_reference_movie(db: AsyncSession, needle: str, *, substring: bool):
    """Best-scored matching movie for `needle` (plain pass, then accent/punctuation-folded)."""
    hit = await _lookup(db, needle, substring=substring, folded=False)
    if hit is None:
        hit = await _lookup(db, needle, substring=substring, folded=True)
    if substring and (hit is None or (hit.vote_count or 0) < 50):
        director_top = await _resolve_single_director_best_film(db, needle)
        if director_top is not None:
            return director_top
    return hit


def _normalize_needle(s: str) -> str:
    """Fold accents and punctuation to match `_match_expression`."""
    stripped = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", stripped.lower()).strip()


def _match_expression(column):
    return func.trim(func.regexp_replace(func.unaccent(func.lower(column)), r"[^a-z0-9]+", " ", "g"))


async def _lookup(db: AsyncSession, needle: str, *, substring: bool, folded: bool):
    columns = [Movie.title, Movie.original_title, Movie.title_es]
    if substring:
        columns.append(Movie.collection_name)

    if folded:
        target = _normalize_needle(needle)
        if not target:
            return None
        conditions = [
            _match_expression(c).like(f"%{target}%") if substring else _match_expression(c) == target
            for c in columns
        ]
        exact_clause = _match_expression(Movie.title) == target
    else:
        pattern = f"%{needle}%" if substring else needle
        conditions = [c.ilike(pattern) for c in columns]
        exact_clause = Movie.title.ilike(needle)

    result = await db.execute(
        select(Movie)
        .where(Movie.is_excluded.is_(False), Movie.is_upcoming.is_(False), or_(*conditions))
        .order_by(case((exact_clause, 0), else_=1), nulls_last(Movie.vectorbox_score.desc()))
        .limit(1)
    )
    return result.scalars().first()


async def _run_natural_search(
    search_req: SearchRequest,
    current_user: Optional[TokenResponse],
    db: AsyncSession,
    tmdb: TMDBClient,
    qdrant: QdrantService,
    embedding_service: EmbeddingService,
    redis=None,
):
    """Shared Magic Box body for /natural and /try; callers enforce auth & budget."""
    try:
        search_req.query = validate_user_query(search_req.query)

        watchlist_ids: List[int] = []
        if current_user is not None:
            search_req.query, detected_wl = detectar_watchlist(search_req.query)
            if search_req.watchlist or detected_wl:
                watchlist_ids = await get_watchlist_tmdb_ids(db, current_user.user_id)
                if not watchlist_ids:
                    return SearchResponse(
                        results=[],
                        intent={"semantic_query": search_req.query, "reasoning": "Your watchlist is empty."},
                        watchlist_applied=True,
                    )

        watched_tmdb_ids: list[int] = []
        if current_user is not None:
            watched_rows = await db.execute(
                select(Movie.tmdb_id)
                .join(UserRating, Movie.id == UserRating.movie_id)
                .where(UserRating.user_id == current_user.user_id)
                .where(or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True), UserRating.is_watched.is_(True)))
            )
            watched_tmdb_ids = [r[0] for r in watched_rows.all() if r[0] is not None]

        cleared = set(search_req.cleared_filters or [])

        # 0-1. Parse intent (forced_intent -> crew/simple fast-paths -> exact-title vs director -> cached/LLM)
        if search_req.forced_intent:
            intent = search_req.forced_intent
        else:
            if "crew_name" not in cleared and "crew_role" not in cleared:
                crew_res = await _try_crew_fast_path(db, search_req.query, watchlist_ids, watched_tmdb_ids)
                if crew_res is not None:
                    return crew_res
                if _DIRECTOR_PREFIX_RE.match(search_req.query.strip()):
                    dir_pref = await _try_director_fast_path(db, search_req.query, watchlist_ids, watched_tmdb_ids)
                    if dir_pref is not None:
                        return dir_pref

            simple_intent = try_parse_simple_intent(search_req.query)
            # Keep bare "Fantasia" eligible for Disney's 1940 film lookup; unambiguous genre/studio/era phrases take fast-path first.
            prefer_exact_fantasia = (search_req.query or "").strip().lower() == "fantasia"
            if simple_intent is not None and not prefer_exact_fantasia:
                intent = simple_intent
            else:
                if "reference_movie" not in cleared and _could_be_exact_title(search_req.query):
                    local_movie = await _pick_reference_movie(db, search_req.query, substring=False)
                    director_res = None if "crew_name" in cleared else await _try_director_fast_path(
                        db, search_req.query, watchlist_ids, watched_tmdb_ids
                    )
                    if director_res is not None and (
                        _DIRECTOR_PREFIX_RE.match(search_req.query.strip())
                        or local_movie is None
                        or "Documentary" in (local_movie.genres or [])
                        or (local_movie.vote_count or 0) < 2500
                        or (local_movie.vectorbox_score or 0) < 70
                    ):
                        return director_res
                    if local_movie:
                        res = await _item_to_item_search(
                            local_movie.tmdb_id, local_movie.title, qdrant, watchlist_ids, watched_tmdb_ids, db=db
                        )
                        if res:
                            return res
                    elif not _DIRECTOR_PREFIX_RE.match(search_req.query.strip()):
                        tmdb_hits = await (
                            tmdb.search_movies_raw(search_req.query)
                            if hasattr(tmdb, "search_movies_raw")
                            else tmdb._make_request("/search/movie", {"query": search_req.query})
                        )
                        if isinstance(tmdb_hits, dict):
                            tmdb_hits = tmdb_hits.get("results") or []
                        if tmdb_hits and tmdb_hits[0]["title"].lower() == search_req.query.lower():
                            res = await _item_to_item_search(
                                tmdb_hits[0]["id"], tmdb_hits[0]["title"], qdrant, watchlist_ids, watched_tmdb_ids, db=db
                            )
                            if res:
                                return res

                if simple_intent is not None:
                    intent = simple_intent
                else:
                    try:
                        intent = await parse_user_intent_cached(redis, search_req.query, embedding_service=embedding_service)
                    except Exception as e:
                        logger.warning(f"Groq intent parsing failed, falling back: {e}")
                        intent = extract_local_fallback_intent(search_req.query, "LLM unavailable")

        if cleared:
            intent = intent.model_copy(deep=True)
            for field_name in cleared:
                if field_name == "popularity_vibe":
                    intent.popularity_vibe = "any"
                elif hasattr(intent, field_name):
                    setattr(intent, field_name, None)

        if current_user is None:
            intent.safe_mode = True

        if intent.reference_movie:
            ref_movie = await _pick_reference_movie(db, intent.reference_movie, substring=True)
            ref_id = ref_movie.tmdb_id if ref_movie else None
            ref_title = ref_movie.title if ref_movie else None
            ref_runtime = ref_movie.runtime if ref_movie else None
            if not ref_id:
                tmdb_ref = await tmdb.search_movie(intent.reference_movie)
                if tmdb_ref:
                    ref_id, ref_title = tmdb_ref["id"], tmdb_ref["title"]
            if ref_id:
                res = await _item_to_item_search(
                    ref_id,
                    ref_title,
                    qdrant,
                    watchlist_ids,
                    watched_tmdb_ids,
                    db=db,
                    intent=intent,
                    reference_runtime=ref_runtime,
                    raw_query=search_req.query,
                )
                if res and res.results:
                    return res

        degraded = parse_failed(intent)
        if degraded:
            await metrics.bump(redis, "search.degraded")

        if intent.audience_request and intent.include_genres:
            picks = await _catalogue_selection(
                db,
                OPEN_REQUEST_MIN_VBS,
                intent.include_genres,
                **_catalogue_kwargs_from_intent(
                    intent,
                    watchlist_ids,
                    watched_tmdb_ids,
                    exclude_genres=["Horror"],
                    require_all_genres=len(intent.include_genres) > 1,
                ),
            )
            return SearchResponse(
                results=_catalogue_results(picks),
                intent={**intent.model_dump(), "reasoning": AUDIENCE_SELECTION_REASONING},
                degraded=degraded,
                watchlist_applied=bool(watchlist_ids),
            )

        # Filters and no subject: there is nothing to compare films with. Until 2026-12-24 "cine francés" was compared
        # with the word "cinema" and brought documentaries about cinema.
        filters_only = (intent.reasoning or "").startswith("Deterministic") and intent.popularity_vibe == "any"
        no_subject = (
            (intent.production_companies or intent.max_runtime_minutes)
            and (intent.semantic_query or "").strip().lower() in ("", "films", "movies", "films, cinema", "cinema")
            and not (intent.include_genres or intent.crew_name or intent.awards_contains)
        )
        if filters_only or no_subject:
            picks = await _catalogue_selection(
                db,
                intent.min_vectorbox_score or 70,
                genres=intent.include_genres,
                top_ranked=True,
                **_catalogue_kwargs_from_intent(
                    intent,
                    watchlist_ids,
                    watched_tmdb_ids,
                    exclude_genres=[g for g in (["Horror", "Documentary"] if intent.audience_request else ["Documentary"]) if g not in (intent.include_genres or [])],
                    require_all_genres=True,
                ),
            )
            if len(picks) >= RELAXED_MIN_ROW or (picks and no_subject):
                return SearchResponse(
                    results=_catalogue_results(picks),
                    intent={**intent.model_dump(), "reasoning": CATALOGUE_SELECTION_REASONING},
                    degraded=degraded,
                    watchlist_applied=bool(watchlist_ids),
                )

        crew_tmdb_ids = await _resolve_crew_tmdb_ids(db, intent.crew_role, intent.crew_name, watchlist_ids)
        if crew_tmdb_ids == []:
            return SearchResponse(
                results=[],
                intent=intent.model_dump(),
                low_confidence=True,
                degraded=degraded,
                watchlist_applied=bool(watchlist_ids),
            )

        # 2. Embed query directly (descriptions have no "Genres: ..." suffix) + build Qdrant filters
        loop = asyncio.get_running_loop()
        query_vector = await loop.run_in_executor(
            None,
            lambda: embedding_service.generate_embedding(
                {"title": intent.semantic_query, "overview": intent.semantic_query, "genres": [], "keywords": []},
                text_override=intent.semantic_query,
            ).tolist(),
        )

        effective_include_ids = crew_tmdb_ids if crew_tmdb_ids is not None else watchlist_ids
        qdrant_filters = build_qdrant_filters(intent, effective_include_ids, watched_tmdb_ids)

        # 3. Vector + lexical retrieval
        # Studio names live in payload metadata rather than embeddings; lower score floor so studio-only queries don't come back empty.
        vec_threshold = 0.0 if (intent.production_companies or crew_tmdb_ids is not None) else 0.3
        lexical_terms = terms_in(intent.semantic_query, await load_vocabulary(db)) if lexical_channel.ENABLED else []
        filter_sets = [qdrant_filters]
        if lexical_terms:
            filter_sets.append({**qdrant_filters, "include_keywords": lexical_terms})
        raw_results, *lexical = await asyncio.gather(*[
            qdrant.search_similar(
                query_vector=query_vector,
                limit=search_fetch_limit(intent),
                score_threshold=vec_threshold,
                filters=f,
            )
            for f in filter_sets
        ])
        for lexical_hits in lexical:
            seen = {r["movie_id"] for r in raw_results}
            for r in lexical_hits or []:
                if r["movie_id"] not in seen:
                    r["lexical_match"] = True
                    raw_results.append(r)

        # 4. Confidence gate / catalogue fallback
        cosines = [r.get("score") or 0.0 for r in raw_results]
        confidence = search_confidence(cosines)
        if (
            is_low_confidence(cosines)
            and not has_descriptive_filters(intent)
            and not intent.open_request
            and not intent.audience_request
        ):
            logger.info("Low-confidence query (mean top-%d cosine %.3f < %.2f): %r", CONFIDENCE_SAMPLE, confidence, LOW_CONFIDENCE_MEAN, search_req.query)
            return SearchResponse(
                results=[],
                intent={**intent.model_dump(), "confidence": round(confidence, 3)},
                low_confidence=True,
                degraded=degraded,
                watchlist_applied=bool(watchlist_ids),
            )

        if is_low_confidence(cosines) and (
            intent.open_request
            or intent.audience_request
            or is_quality_only_request(intent)
            or (degraded and has_descriptive_filters(intent))
        ):
            floor = intent.min_vectorbox_score or (62 if (degraded and has_descriptive_filters(intent)) else OPEN_REQUEST_MIN_VBS)
            picks = await _catalogue_selection(
                db,
                floor,
                genres=intent.include_genres,
                top_ranked=bool(intent.min_vectorbox_score or intent.production_companies),
                **_catalogue_kwargs_from_intent(
                    intent,
                    watchlist_ids,
                    watched_tmdb_ids,
                    exclude_genres=["Horror"] if intent.audience_request else None,
                    require_all_genres=bool(intent.audience_request and len(intent.include_genres or []) > 1),
                ),
            )
            return SearchResponse(
                results=_catalogue_results(picks),
                intent={**intent.model_dump(), "confidence": round(confidence, 3), "reasoning": CATALOGUE_SELECTION_REASONING},
                degraded=degraded,
                watchlist_applied=bool(watchlist_ids),
            )

        # 5. Trim, relax if short, hydrate, rank, and optional Tier-2 deep analysis
        raw_results, relaxed_dimension = await relax_and_trim_results(
            raw_results, intent, qdrant, query_vector, qdrant_filters, watched_tmdb_ids,
            lexical_terms=lexical_terms,
        )
        results = await hydrate_and_rank_results(
            raw_results,
            search_req.query,
            intent,
            search_req.country_code or "ES",
            db,
            tmdb,
            provider_service_cls=ProviderService,
            es_filter_fn=filter_es_providers,
            allow_deep_analysis=current_user is not None,
            use_deep_analysis=search_req.use_deep_analysis,
        )
        return SearchResponse(
            results=results,
            intent=intent.model_dump(),
            degraded=degraded,
            relaxed_filter=relaxed_dimension,
            watchlist_applied=bool(watchlist_ids),
        )
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        logger.error(f"Search failed: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Search service unavailable")


@router.post("/natural", response_model=SearchResponse)
@limiter.limit("10/minute")
async def natural_language_search(
    request: Request,
    search_req: PublicSearchRequest,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding_service: EmbeddingService = Depends(get_embedding_service),
    redis=Depends(get_redis),
):
    """Magic Box for signed-in users. Full budget."""
    internal_req = SearchRequest(
        query=search_req.query,
        use_deep_analysis=search_req.use_deep_analysis,
        country_code=search_req.country_code,
        cleared_filters=search_req.cleared_filters,
        watchlist=search_req.watchlist,
        forced_intent=None,
    )
    return await _run_natural_search(internal_req, current_user, db, tmdb, qdrant, embedding_service, redis)


@router.post("/try", response_model=SearchResponse)
@limiter.limit("5/minute")
async def try_search(
    request: Request,
    try_req: TrySearchRequest,
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding_service: EmbeddingService = Depends(get_embedding_service),
    redis=Depends(get_redis),
):
    """Public Magic Box door: bounded (140 chars, 5/min, no Tier-2 deep analysis)."""
    await metrics.bump(redis, "landing.query.free")
    return await _run_natural_search(
        SearchRequest(query=try_req.query, country_code=try_req.country_code, use_deep_analysis=False, forced_intent=None),
        None, db, tmdb, qdrant, embedding_service, redis,
    )


@router.get("/showcase")
@limiter.limit("60/minute")
async def showcase_search(
    request: Request,
    slug: str,
    lang: Literal["en", "es"] = "es",
    redis=Depends(get_redis),
):
    """Landing canned queries. Reads pre-warmed Redis cache only."""
    if not showcase_service.is_valid_slug(slug):
        raise HTTPException(status_code=404, detail="Unknown showcase slug")
    await metrics.bump(redis, "landing.query.chip", lang=lang)
    if redis is None:
        raise HTTPException(status_code=503, detail="Showcase cache unavailable")
    payload = await showcase_service.read(redis, slug, lang)
    if payload is None:
        raise HTTPException(status_code=503, detail="Showcase not warmed yet")
    return payload


@router.get("/autocomplete")
@limiter.limit("60/minute")
async def autocomplete_search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=140),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    db: AsyncSession = Depends(get_db),
):
    """Fast title + director autocomplete backing More Like This."""
    term = q.strip()
    if len(term) < 2:
        return []

    async def by_title():
        if hasattr(tmdb, "search_movies_raw"):
            return await tmdb.search_movies_raw(term, include_adult=False)
        data = await tmdb._make_request("/search/movie", {"query": term, "include_adult": "false"})
        return (data or {}).get("results") or []

    async def by_director():
        stmt = (
            select(Movie)
            .where(func.array_to_string(Movie.directors, "|").icontains(term, autoescape=True))
            .where(Movie.poster_path.isnot(None))
            .order_by(nulls_last(Movie.vectorbox_score.desc()))
            .limit(8)
        )
        return (await db.execute(stmt)).scalars().all()

    tmdb_rows, director_rows = await asyncio.gather(by_title(), by_director())
    fuzzy = False
    if not tmdb_rows:
        tmdb_rows = await _fuzzy_title_rows(db, term)
        fuzzy = bool(tmdb_rows)

    posterful = [m for m in tmdb_rows if m.get("poster_path")]
    tmdb_rows = posterful or ([] if director_rows else tmdb_rows)
    lower = term.lower()
    if not fuzzy:
        tmdb_rows.sort(
            key=lambda m: (
                (m.get("title") or "").strip().lower() != lower,
                -(m.get("vote_count") or 0),
                -(m.get("popularity") or 0),
            )
        )
    tmdb_rows = tmdb_rows[: (5 if director_rows else 8)]

    tmdb_ids = [m["id"] for m in tmdb_rows]
    known: dict = {}
    if tmdb_ids:
        rows = await db.execute(select(Movie.tmdb_id, Movie.directors, Movie.title_es).where(Movie.tmdb_id.in_(tmdb_ids)))
        known = {tid: (d[0] if d else None, es) for tid, d, es in rows.all()}

    director_card = None
    if _names_one_director([mv.directors for mv in director_rows], lower) and director_rows:
        person_name = next(
            n for names in (mv.directors for mv in director_rows) for n in (names or []) if lower in n.lower()
        )
        total = await db.scalar(
            select(func.count()).select_from(
                select(Movie.id).where(Movie.directors.contains([person_name]), Movie.is_excluded.is_(False)).subquery()
            )
        )
        profile_path = None
        try:
            profile_path = ((await tmdb.get_person(person_name)) or {}).get("profile_path")
        except Exception as e:
            logger.warning("TMDB person lookup failed for %r: %s", person_name, e)
        director_card = {"name": person_name, "film_count": total or 0, "profile_path": profile_path}

    def _to_item(tmdb_id: int, title: str, year: Optional[int], poster_path: Optional[str], overview: str, director: Optional[str], title_es: Optional[str]) -> Dict:
        return {
            "tmdb_id": tmdb_id,
            "title": title,
            "title_es": title_es,
            "year": year,
            "poster_path": poster_path,
            "overview": overview,
            "director": director,
        }

    tmdb_out, director_out, seen = [], [], set()
    for m in tmdb_rows:
        seen.add(m["id"])
        tmdb_out.append(_to_item(
            m["id"], m["title"],
            int(m["release_date"][:4]) if m.get("release_date") else None,
            m.get("poster_path"), m.get("overview", ""), *known.get(m["id"], (None, None)),
        ))
    for mv in director_rows:
        if mv.tmdb_id in seen or len(tmdb_out) + len(director_out) >= 12:
            continue
        seen.add(mv.tmdb_id)
        director_out.append(_to_item(
            mv.tmdb_id, mv.title, mv.year, mv.poster_path, mv.overview or "",
            mv.directors[0] if mv.directors else None, mv.title_es,
        ))

    films = (director_out + tmdb_out) if director_card else (tmdb_out + director_out)
    return {"director": director_card, "films": films}
