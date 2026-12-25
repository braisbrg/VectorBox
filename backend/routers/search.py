import asyncio
import logging
import re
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
    NOT_UNDERSTOOD_MEAN,
    OPEN_REQUEST_MIN_VBS,
    QUALITY_MIDPOINT_DEFAULT,
    RELAXED_MIN_ROW,
    SEARCH_RESULT_LIMIT,
    has_descriptive_filters,
    is_low_confidence,
    is_quality_only_request,
    relaxable_dimension,
    search_confidence,
    search_fetch_limit,
)
from services.nlp_search import (
    BY_THEME,
    FILTERS_ONLY,
    MovieSearchIntent,
    detectar_watchlist,
    extract_local_fallback_intent,
    intent_from_phrase,
    parse_failed,
    parse_user_intent_cached,
    said_in,
    try_parse_simple_intent,
)
from services.phrase_lexicon import fact_clauses, load_known, match_expression, normalize_needle, theme_text, understand
from services.phrase_rules import MOOD_WORDS, SHORT_FILM_MINUTES, SHORT_MAX_MINUTES, SHORT_STRETCHED_MINUTES, Phrase, measured_against
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.recommendation_engine import SHORT_FILM_MAX_RUNTIME, movie_quality_gate
from services.search_pipeline import (
    AUDIENCE_SELECTION_REASONING,
    CATALOGUE_SELECTION_REASONING,
    CATALOGUE_SELECTION_SIZE,
    FUZZY_MIN_SIMILARITY,
    WATCHED_COUNT_LIMIT,
    build_qdrant_filters,
    catalogue_results as _catalogue_results,
    catalogue_selection as _catalogue_selection,
    filter_es_providers,
    fuzzy_title_rows as _fuzzy_title_rows,
    hydrate_and_rank_results,
    item_to_item_search as _item_to_item_search,
    names_one_director as _names_one_director,
    relax_and_trim_results,
    watched_near,
)
from services.tmdb_client import TMDBClient
from services.user_library import get_watchlist_tmdb_ids
from utils.input_validation import validate_user_query

logger = logging.getLogger(__name__)
router = APIRouter()

TRY_MAX_QUERY_LENGTH = 140
TITLE_MAX_CHARS = 60


CLEARABLE_INTENT_FILTERS = Literal[
    "reference_movie", "include_genres", "year_min", "year_max",
    "min_runtime_minutes", "max_runtime_minutes", "min_rating", "min_vectorbox_score",
    "popularity_vibe", "original_language", "countries", "spoken_languages",
    "awards", "production_companies", "crew_role", "crew_name",
    "mpaa_ratings", "min_oscar_wins", "min_imdb_rating", "min_metacritic",
    "tags", "providers", "facts", "mood", "exclude_genres", "exclude_countries", "exclude_terms",
]


class SearchRequest(BaseModel):
    query: constr(min_length=1, max_length=500)
    country_code: Optional[str] = Field("ES", pattern=r"^[A-Za-z]{2}$")
    forced_intent: Optional[MovieSearchIntent] = None
    cleared_filters: Optional[List[CLEARABLE_INTENT_FILTERS]] = None
    watchlist: Optional[bool] = False
    include_watched: Optional[bool] = False


class PublicSearchRequest(BaseModel):
    """Public request schema for POST /natural — rejects internal bypass fields."""
    model_config = ConfigDict(extra="forbid")

    query: constr(min_length=1, max_length=500)
    country_code: Optional[str] = Field("ES", pattern=r"^[A-Za-z]{2}$")
    cleared_filters: Optional[List[CLEARABLE_INTENT_FILTERS]] = None
    watchlist: Optional[bool] = False
    include_watched: Optional[bool] = False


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
    hidden_watched: int = 0  # films that would be in this list and are not, because the user has seen them


_CATALOGUE_FIELDS = (
    "mpaa_ratings", "production_companies", "max_runtime_minutes", "min_runtime_minutes", "year_min", "year_max",
    "min_oscar_wins", "min_imdb_rating", "min_metacritic", "min_rating", "countries", "original_language", "spoken_languages",
)

SHORT_ENOUGH = 3  # films of the theme under the 90 minutes for "corta" to stay at 90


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


async def _lookup(db: AsyncSession, needle: str, *, substring: bool, folded: bool):
    columns = [Movie.title, Movie.original_title, Movie.title_es]
    if substring:
        columns.append(Movie.collection_name)

    if folded:
        target = normalize_needle(needle)
        if not target:
            return None
        conditions = [
            match_expression(c).like(f"%{target}%") if substring else match_expression(c) == target
            for c in columns
        ]
        exact_clause = match_expression(Movie.title) == target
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


# A phrase that is only these, said in one word or two, is a kind of film before it is a title: "western", "terror de A24".
_KINDS = {"include_genres", "all_genres", "countries", "production_companies", "year_min", "year_max", "original_language", "providers"}


def _is_the_famous_one(film: Movie) -> bool:
    """"Heat" is a film before it is a tag; "Kurosawa" is a director before it is a documentary with four votes."""
    return "Documentary" not in (film.genres or []) and (film.vote_count or 0) >= 2500 and (film.vectorbox_score or 0) >= 70


def _like_film(film: Movie, intent: MovieSearchIntent, phrase: Optional[Phrase]) -> MovieSearchIntent:
    fields = measured_against(film, phrase.compare) if phrase else {}
    return intent.model_copy(update={"reference_movie": film.title, **fields}, deep=True)


async def _understand_request(
    db: AsyncSession, query: str, cleared: set, tmdb: TMDBClient, redis, embedding_service: EmbeddingService,
) -> tuple[MovieSearchIntent, Optional[int]]:
    """What is asked, and the film it is compared with. The rules first, then the titles, and the model only for a
    request with words neither knows."""
    phrase, film = await understand(db, query, await load_known(db))
    if "reference_movie" not in cleared:
        if film is not None:
            return _like_film(film, intent_from_phrase(phrase, semantic_query=phrase.subject or film.title, reasoning=FILTERS_ONLY), phrase), film.tmdb_id
        # "Fantasia" is Disney's film although it is also how a genre is said.
        is_a_kind = phrase.understood and not phrase.tags and set(phrase.fields) <= _KINDS and query.strip().lower() != "fantasia"
        if not is_a_kind and len(query) <= TITLE_MAX_CHARS:
            film = await _pick_reference_movie(db, query, substring=False)
            if film is not None and (not phrase.understood or _is_the_famous_one(film)):
                return MovieSearchIntent(semantic_query=film.title, reasoning=FILTERS_ONLY, reference_movie=film.title), film.tmdb_id
            if film is None and not phrase.understood and _could_be_exact_title(query):
                hits = await tmdb.search_movies_raw(query)
                # TMDB knows it by a title of its own; one the catalogue lacks has nothing to compare with.
                if hits and hits[0]["title"].lower() == query.lower() and await db.scalar(select(Movie.id).where(Movie.tmdb_id == hits[0]["id"])):
                    return MovieSearchIntent(semantic_query=query, reasoning=FILTERS_ONLY, reference_movie=hits[0]["title"]), hits[0]["id"]

    intent = try_parse_simple_intent(query, phrase)
    if intent is not None:
        if intent.reasoning == BY_THEME:
            intent.semantic_query = await theme_text(db, phrase.tags, phrase.subject)
        return intent, None
    try:
        intent = await parse_user_intent_cached(redis, query, embedding_service=embedding_service, phrase=phrase)
    except Exception as e:
        logger.warning(f"Groq intent parsing failed, falling back: {e}")
        intent = extract_local_fallback_intent(query, "LLM unavailable", phrase)
    if parse_failed(intent) and phrase.tags:
        intent.semantic_query = await theme_text(db, phrase.tags, phrase.subject)
    if intent.reference_movie and "reference_movie" not in cleared:
        film = await _pick_reference_movie(db, intent.reference_movie, substring=True)
        # A film the model thought of and nobody named is a guess, and the whole list would hang from it.
        names = [intent.reference_movie, *((film.title, film.title_es, film.original_title) if film else ())]
        if any(said_in(name, query) for name in names if name):
            if film is not None:
                return _like_film(film, intent, phrase), film.tmdb_id
            if found := await tmdb.search_movie(intent.reference_movie):
                return intent, found["id"]
        intent = intent.model_copy(update={"reference_movie": None})
    return intent, None


def _without(intent: MovieSearchIntent, cleared: set) -> MovieSearchIntent:
    """The intent minus the labels the user took off."""
    if not cleared:
        return intent
    gone = {name: "any" if name == "popularity_vibe" else None for name in cleared}
    if "mood" in cleared:
        gone["mood_bounds"] = None
    kept = intent.model_copy(update=gone, deep=True)
    if not intent.reference_movie and (intent.reasoning == FILTERS_ONLY or (intent.reasoning == BY_THEME and "tags" in cleared)):
        kept.reasoning, kept.semantic_query = FILTERS_ONLY, ", ".join(kept.include_genres or ["films"])  # nor the words of what went
    return kept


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

        watched: list[int] = []
        if current_user is not None:
            watched_rows = await db.execute(
                select(Movie.tmdb_id)
                .join(UserRating, Movie.id == UserRating.movie_id)
                .where(UserRating.user_id == current_user.user_id)
                .where(or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True), UserRating.is_watched.is_(True)))
            )
            watched = [r[0] for r in watched_rows.all() if r[0] is not None]
        left_out = [] if search_req.include_watched else watched

        cleared = set(search_req.cleared_filters or [])
        reference_id: Optional[int] = None
        if search_req.forced_intent:
            intent = search_req.forced_intent
            if intent.reference_movie and "reference_movie" not in cleared:
                film = await _pick_reference_movie(db, intent.reference_movie, substring=True)
                reference_id = film.tmdb_id if film else None
        else:
            intent, reference_id = await _understand_request(db, search_req.query, cleared, tmdb, redis, embedding_service)
        intent = _without(intent, cleared)
        if current_user is None:
            intent.safe_mode = True

        degraded = parse_failed(intent)
        if degraded:
            await metrics.bump(redis, "search.degraded")

        def respond(results: List[dict], **extra) -> SearchResponse:
            if search_req.include_watched:
                already = set(watched)
                for r in results:
                    r["is_watched"] = r["movie_id"] in already
            return SearchResponse(**{"results": results, "intent": intent.model_dump(), "degraded": degraded, "watchlist_applied": bool(watchlist_ids), **extra})

        clauses = fact_clauses(intent, (search_req.country_code or "ES").upper())

        async def from_catalogue(floor: float, *, top_ranked: bool, exclude_genres: Optional[List[str]] = None, reasoning: str = CATALOGUE_SELECTION_REASONING) -> SearchResponse:
            """The best of the catalogue that meets the request, for when there is nothing to compare films with."""
            asked = {name: getattr(intent, name) for name in _CATALOGUE_FIELDS}
            common = dict(genres=intent.include_genres, require_all_genres=len(intent.include_genres or []) > 1,
                          exclude_genres=[g for g in exclude_genres or [] if g not in (intent.include_genres or [])], clauses=clauses, **asked)
            picks = await _catalogue_selection(
                db, floor, top_ranked=top_ranked, watchlist_ids=watchlist_ids, watched_tmdb_ids=left_out,
                size=SEARCH_RESULT_LIMIT if top_ranked else CATALOGUE_SELECTION_SIZE, **common)
            hidden: list = []
            if left_out and top_ranked:
                within = set(left_out).intersection(watchlist_ids or left_out)
                last = picks[-1].vectorbox_score if len(picks) >= SEARCH_RESULT_LIMIT else floor
                hidden = await _catalogue_selection(db, last, top_ranked=True, watchlist_ids=list(within), size=WATCHED_COUNT_LIMIT, **common) if within else []
            return respond(_catalogue_results(picks), intent={**intent.model_dump(), "reasoning": reasoning}, hidden_watched=len(hidden))

        if intent.mood_bounds and intent.mood in MOOD_WORDS and reference_id is None and len((await from_catalogue(0, top_ranked=True)).results) < RELAXED_MIN_ROW:
            by_rules = intent.reasoning == FILTERS_ONLY
            intent = intent.model_copy(update={
                "mood_bounds": None, "semantic_query": MOOD_WORDS[intent.mood] if by_rules else f"{MOOD_WORDS[intent.mood]}, {intent.semantic_query}",
                "reasoning": BY_THEME if by_rules else intent.reasoning})
            clauses = fact_clauses(intent, (search_req.country_code or "ES").upper())

        # "Corta" is a loose word and its 90 minutes are ours: the theme goes first. A limit given in minutes has no lower one.
        if intent.tags and reference_id is None and (intent.min_runtime_minutes, intent.max_runtime_minutes) == (SHORT_FILM_MINUTES, SHORT_MAX_MINUTES):
            of_the_theme = await _catalogue_selection(
                db, 0, top_ranked=True, size=SHORT_ENOUGH, watchlist_ids=watchlist_ids, watched_tmdb_ids=left_out,
                genres=intent.include_genres, clauses=[*clauses, Movie.keywords.overlap(intent.tags)], **{name: getattr(intent, name) for name in _CATALOGUE_FIELDS})
            if len(of_the_theme) < SHORT_ENOUGH:
                intent = intent.model_copy(update={"max_runtime_minutes": SHORT_STRETCHED_MINUTES})

        filters_only = intent.reasoning == FILTERS_ONLY and reference_id is None
        # The model's way of saying the same.
        no_subject = (intent.semantic_query or "").strip().lower() in ("", "films", "movies", "films, cinema", "cinema") and has_descriptive_filters(intent)
        if reference_id is None and intent.audience_request and intent.include_genres and not intent.tags:
            return await from_catalogue(QUALITY_MIDPOINT_DEFAULT, top_ranked=True, exclude_genres=["Horror"], reasoning=AUDIENCE_SELECTION_REASONING)
        if filters_only or (no_subject and reference_id is None):
            surprise = intent.open_request and not intent.min_vectorbox_score
            floor = intent.min_vectorbox_score or (0 if intent.crew_name else OPEN_REQUEST_MIN_VBS if surprise else QUALITY_MIDPOINT_DEFAULT)
            no_documentaries = [] if intent.crew_name else ["Documentary"]
            chosen = await from_catalogue(floor, top_ranked=not surprise, exclude_genres=no_documentaries)
            if len(chosen.results) < RELAXED_MIN_ROW and floor and not surprise and not intent.min_vectorbox_score:
                # The floor was ours: "un thriller de A24 de menos de 90 minutos" has one answer, and it is under it.
                chosen = await from_catalogue(0, top_ranked=True, exclude_genres=no_documentaries)
            if len(chosen.results) >= RELAXED_MIN_ROW or not relaxable_dimension(intent):
                return chosen

        include_ids: Optional[List[int]] = watchlist_ids or None
        if clauses:
            shorts = bool(intent.max_runtime_minutes) and intent.max_runtime_minutes <= SHORT_FILM_MAX_RUNTIME
            within = [*([Movie.tmdb_id.in_(watchlist_ids)] if watchlist_ids else []), *([Movie.genres.overlap(intent.include_genres)] if intent.include_genres else [])]
            include_ids = list((await db.execute(select(Movie.tmdb_id).where(*movie_quality_gate(shorts), *within, *clauses))).scalars().all())
            if not include_ids:
                return respond([])

        loop = asyncio.get_running_loop()

        async def embed(words: str) -> List[float]:
            # Descriptions have no "Genres: ..." suffix.
            return await loop.run_in_executor(None, lambda: embedding_service.generate_embedding(
                {"title": words, "overview": words, "genres": [], "keywords": []}, text_override=words).tolist())

        if reference_id is not None:
            nudge = await embed(intent.semantic_query) if intent.tags else None
            found = await _item_to_item_search(reference_id, intent.reference_movie, qdrant, include_ids, left_out, db=db, intent=intent, nudge=nudge)
            if found and (found["results"] or clauses):
                return respond(**found)

        query_vector = await embed(intent.semantic_query)
        qdrant_filters = build_qdrant_filters(intent, include_ids or [], left_out)

        # What meets the filters is an answer, however far: "la de un pianista en la guerra" left The Pianist out and came back empty.
        vec_threshold = 0.0 if has_descriptive_filters(intent) or clauses else 0.3
        lexical_terms = list(intent.tags or [])
        if lexical_channel.ENABLED and intent.reasoning != BY_THEME and not (degraded and intent.tags):  # there the other words are neighbours, not requests
            lexical_terms = list(dict.fromkeys([*lexical_terms, *terms_in(intent.semantic_query, await load_vocabulary(db))]))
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

        cosines = [r.get("score") or 0.0 for r in raw_results]
        confidence = search_confidence(cosines)
        if confidence < NOT_UNDERSTOOD_MEAN and not has_descriptive_filters(intent) and not intent.open_request and not intent.audience_request:
            logger.info("Not understood (mean top-%d cosine %.3f < %.2f): %r", CONFIDENCE_SAMPLE, confidence, NOT_UNDERSTOOD_MEAN, search_req.query)
            return respond([], intent={**intent.model_dump(), "confidence": round(confidence, 3)}, low_confidence=True)

        if is_low_confidence(cosines) and (
            intent.open_request
            or intent.audience_request
            or is_quality_only_request(intent)
            or (degraded and confidence < NOT_UNDERSTOOD_MEAN)  # nothing near what was written: at least the filters
        ):
            floor = intent.min_vectorbox_score or (62 if (degraded and has_descriptive_filters(intent)) else OPEN_REQUEST_MIN_VBS)
            return await from_catalogue(floor, top_ranked=not intent.open_request, exclude_genres=["Horror"] if intent.audience_request else None)

        raw_results, relaxed_dimension = await relax_and_trim_results(
            raw_results, intent, qdrant, query_vector, qdrant_filters, left_out,
            lexical_terms=lexical_terms,
        )
        by_id = {int(r["movie_id"]): r.get("score") or 0.0 for r in raw_results}
        results = await hydrate_and_rank_results(
            raw_results,
            search_req.query,
            intent,
            search_req.country_code or "ES",
            db,
            tmdb,
            provider_service_cls=ProviderService,
            es_filter_fn=filter_es_providers,
        )
        if filters_only:  # nothing was asked to be near: the best first, as in the list that needed no relaxing
            results.sort(key=lambda r: (bool(r.get("outside_filters")), -(r.get("vectorbox_score") or 0)))
        shown = [by_id[r["movie_id"]] for r in results if not r.get("outside_filters")]
        hidden = await watched_near(qdrant, query_vector, qdrant_filters, left_out, include_ids, shown)
        return respond(results, relaxed_filter=relaxed_dimension, hidden_watched=hidden)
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
        country_code=search_req.country_code,
        cleared_filters=search_req.cleared_filters,
        watchlist=search_req.watchlist,
        include_watched=search_req.include_watched,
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
    """Public Magic Box door: bounded (140 chars, 5/min)."""
    await metrics.bump(redis, "landing.query.free")
    return await _run_natural_search(
        SearchRequest(query=try_req.query, country_code=try_req.country_code, forced_intent=None),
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
