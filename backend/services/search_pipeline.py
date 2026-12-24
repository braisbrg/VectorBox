"""Search pipeline helpers: Qdrant filter building, ranking, enrichment, and autocomplete."""
import asyncio
import logging
import random
from statistics import fmean, pstdev
from typing import Callable, List, Optional, Sequence

from sqlalchemy import and_, any_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie
from services.magic_search_ranking import (
    RELAX_TOP_COSINE_FLOOR, RELAXED_MIN_ROW, SEARCH_RESULT_LIMIT,
    TAG_BONUS, compute_relevance, has_descriptive_filters, movie_passes_post_filter, needs_era_or_country_relaxation, quality_gate_weight, rank_score,
    relaxable_dimension, relaxed_filters, search_fetch_limit, trim_to_relevant,
)
from services.nlp_search import MovieSearchIntent
from services.qdrant_service import QdrantService
from services.recommendation_engine import SHORT_FILM_MAX_RUNTIME
from services.tmdb_client import TMDBClient
from services.provider_service import provider_names
from utils.scoring import normalize_film_similarity_score

logger = logging.getLogger(__name__)

CATALOGUE_SELECTION_REASONING = "A varied selection of well-regarded films from the catalogue."
AUDIENCE_SELECTION_REASONING = "Films chosen for who is watching, ranked by the catalogue's own score."
CATALOGUE_SELECTION_SIZE = 12
CATALOGUE_SELECTION_POOL = 40
FUZZY_MIN_SIMILARITY = 0.45

_INTENT_FILTER_MAP = (
    ("include_genres", "include_genres"), ("year_min", "year_min"), ("year_max", "year_max"),
    ("min_runtime_minutes", "min_runtime"), ("max_runtime_minutes", "max_runtime"),
    ("min_rating", "min_rating"), ("original_language", "original_language"),
    ("mpaa_ratings", "mpaa_ratings"), ("min_oscar_wins", "min_oscar_wins"),
    ("min_imdb_rating", "min_imdb_rating"), ("min_metacritic", "min_metacritic"),
    ("countries", "countries"), ("spoken_languages", "spoken_languages"),
    ("production_companies", "production_companies"), ("min_vectorbox_score", "min_vectorbox_score"),
)
_ES_PROVIDER_WHITELIST = {"Netflix", "Amazon Prime Video", "HBO Max", "Disney Plus", "Apple TV", "Movistar Plus+", "Filmin"}
REFERENCE_FETCH = 60
NUDGE_POINTS = 5
WATCHED_COUNT_LIMIT = 99


def filter_es_providers(all_providers: List[str]) -> List[str]:
    return [p for p in all_providers if p in _ES_PROVIDER_WHITELIST]


def build_qdrant_filters(intent: MovieSearchIntent, watchlist_ids: List[int], watched_tmdb_ids: List[int]) -> dict:
    """Translate a parsed MovieSearchIntent and user sets into Qdrant filter kwargs."""
    qf = {qkey: val for attr, qkey in _INTENT_FILTER_MAP if (val := getattr(intent, attr, None)) is not None and val != []}
    if intent.popularity_vibe in ("blockbuster", "hidden_gem"):
        qf["popularity_vibe"] = intent.popularity_vibe
    if intent.safe_mode:
        qf["exclude_adult"] = True
    if not intent.max_runtime_minutes or intent.max_runtime_minutes > SHORT_FILM_MAX_RUNTIME:
        qf["exclude_shorts_to"] = SHORT_FILM_MAX_RUNTIME  # as in the lists that come from Postgres: only when asked for
    if watchlist_ids:
        qf["include_tmdb_ids"] = watchlist_ids
    if watched_tmdb_ids:
        qf["exclude_tmdb_ids"] = watched_tmdb_ids
    return qf


def _format_movie_result(meta: dict, tid: int, db_movie: Optional[Movie], score: Optional[float], **extra) -> dict:
    poster_path = extra.pop("poster_path", meta.get("poster_path"))
    fallback_vbs = extra.pop("fallback_vbs", None)
    return {
        "movie_id": tid,
        "title": meta.get("title", "Unknown"),
        "overview": meta.get("overview", ""),
        "poster_path": poster_path,
        "score": score,
        "year": meta.get("year"),
        "runtime": meta.get("runtime"),
        "genres": meta.get("genres", []),
        "vote_average": meta.get("vote_average"),
        "vectorbox_score": db_movie.vectorbox_score if db_movie else fallback_vbs,
        "imdb_rating": db_movie.imdb_rating if db_movie else None,
        "metacritic_rating": db_movie.metacritic_rating if db_movie else None,
        "title_es": db_movie.title_es if db_movie else None,
        "overview_es": db_movie.overview_es if db_movie else None,
        **extra,
    }


def _tmdb_id(hit: dict) -> int:
    return int((hit.get("metadata") or {}).get("tmdb_id") or hit["movie_id"])


async def watched_near(
    qdrant: QdrantService, vector: List[float], filters: dict, watched: List[int], include_ids: Optional[List[int]], shown: List[float],
) -> int:
    """How many films the user has seen that are as near as the ones `shown` (their cosines)."""
    within = list(set(watched).intersection(include_ids or watched))
    if not within or not shown:
        return 0
    asked = {k: v for k, v in filters.items() if k != "exclude_tmdb_ids"}
    return len(await qdrant.search_similar(
        query_vector=vector, limit=WATCHED_COUNT_LIMIT, score_threshold=min(shown), filters={**asked, "include_tmdb_ids": within}))


async def item_to_item_search(
    movie_id: int, movie_title: str, qdrant: QdrantService,
    include_ids: Optional[List[int]] = None, watched_tmdb_ids: Optional[List[int]] = None,
    *, db: Optional[AsyncSession] = None, intent: Optional[MovieSearchIntent] = None, nudge: Optional[List[float]] = None,
) -> Optional[dict]:
    """Films like one film, by the same order as every other list: how near, held back by how good. `nudge` is what
    else was asked ("like Alien but under water"): it reorders the near ones and brings in no others."""
    vector = await qdrant.get_vector(movie_id)
    if not vector:
        return None
    seen = list({movie_id, *(watched_tmdb_ids or [])})
    filters = build_qdrant_filters(intent, include_ids or [], seen) if intent is not None else {"exclude_tmdb_ids": seen, **({"include_tmdb_ids": include_ids} if include_ids else {})}
    filters["exclude_adult"] = True
    raw_results = await qdrant.search_similar(query_vector=vector, limit=REFERENCE_FETCH, score_threshold=0.4, filters=filters)
    filtered = [
        r for r in raw_results
        if not (m := r.get("metadata", {})).get("is_adult") and not m.get("is_upcoming")
        and (m.get("vote_count") is None or m["vote_count"] >= 10)
        and (m.get("vote_average") is None or m["vote_average"] >= 4.0)
    ]
    db_movies: dict[int, Movie] = {}
    if db is not None and filtered:
        rows = (await db.execute(select(Movie).where(
            Movie.tmdb_id.in_([_tmdb_id(r) for r in filtered]), Movie.is_excluded.is_(False),
            Movie.is_upcoming.is_(False), Movie.year.is_not(None), Movie.vote_count >= 10,
        ))).scalars().all()
        db_movies = {m.tmdb_id: m for m in rows}
        filtered = [r for r in filtered if (m := db_movies.get(_tmdb_id(r))) and (intent is None or movie_passes_post_filter(m, intent))]

    extra: dict[int, float] = {}
    if nudge and len(filtered) > 1:
        near = {_tmdb_id(r): r["score"] for r in await qdrant.search_similar(
            query_vector=nudge, limit=len(filtered), score_threshold=0.0, filters={"include_tmdb_ids": [_tmdb_id(r) for r in filtered]})}
        if len(near) > 1 and (spread := pstdev(near.values())):
            middle = fmean(near.values())
            extra = {tid: NUDGE_POINTS * (score - middle) / spread for tid, score in near.items()}

    results, order = [], {}
    for r in filtered:
        meta, tid = r.get("metadata", {}), _tmdb_id(r)
        db_movie = db_movies.get(tid)
        match = normalize_film_similarity_score(r["score"])
        vbs = db_movie.vectorbox_score if db_movie else meta.get("vectorbox_score")
        order[tid] = rank_score(match + extra.get(tid, 0.0), quality_gate_weight(vbs, bool(intent and intent.quality_gate_bypass)))
        results.append(_format_movie_result(meta, tid, db_movie, round(match, 0), fallback_vbs=vbs))
    results.sort(key=lambda r: -order[r["movie_id"]])
    del results[SEARCH_RESULT_LIMIT:]

    cosines = {_tmdb_id(r): r["score"] for r in filtered}
    hidden = await watched_near(qdrant, vector, filters, [w for w in watched_tmdb_ids or [] if w != movie_id], include_ids, [cosines[r["movie_id"]] for r in results])
    base_intent = {"semantic_query": f"Movies like {movie_title}", "reasoning": f"Showing movies similar to '{movie_title}'."}
    return {"results": results, "intent": {**intent.model_dump(), **base_intent} if intent is not None else base_intent, "hidden_watched": hidden}


async def catalogue_selection(
    db: AsyncSession, floor: float, genres: Optional[List[str]] = None, top_ranked: bool = False, *,
    require_all_genres: bool = False, watchlist_ids: Optional[List[int]] = None, watched_tmdb_ids: Optional[List[int]] = None,
    mpaa_ratings: Optional[List[str]] = None, exclude_genres: Optional[List[str]] = None,
    production_companies: Optional[List[str]] = None, max_runtime_minutes: Optional[int] = None,
    min_runtime_minutes: Optional[int] = None, year_min: Optional[int] = None, year_max: Optional[int] = None,
    min_oscar_wins: Optional[int] = None, min_imdb_rating: Optional[float] = None, min_metacritic: Optional[int] = None,
    min_rating: Optional[float] = None, countries: Optional[List[str]] = None,
    original_language: Optional[str] = None, spoken_languages: Optional[List[str]] = None,
    clauses: Sequence = (), size: int = CATALOGUE_SELECTION_SIZE,
):
    """Select quality-gated films directly from Postgres when vector search is bypassed. `top_ranked` is the best `size`
    by Q, the same ones every time; without it they are drawn from the best."""
    from services.recommendation_engine import _sample_cached_movie_ids, movie_quality_gate, runtime_at_most

    shorts = bool(max_runtime_minutes) and max_runtime_minutes <= SHORT_FILM_MAX_RUNTIME
    conds = [*movie_quality_gate(include_shorts=shorts), Movie.vectorbox_score >= floor, Movie.poster_path.is_not(None)]
    if genres:
        conds.extend([Movie.genres.contains([g]) for g in genres] if require_all_genres else [Movie.genres.overlap(genres)])
    if exclude_genres:
        conds.extend(~Movie.genres.contains([g]) for g in exclude_genres)
    for val, clause in (
        (production_companies, lambda v: Movie.production_companies.overlap(v)),
        (max_runtime_minutes, runtime_at_most),
        (min_runtime_minutes, lambda v: Movie.runtime >= v),
        (year_min, lambda v: Movie.year >= v),
        (year_max, lambda v: Movie.year <= v),
        (min_oscar_wins, lambda v: Movie.oscar_wins >= v),
        (min_imdb_rating, lambda v: Movie.imdb_rating >= v),
        (min_metacritic, lambda v: Movie.metacritic_rating >= v),
        (min_rating, lambda v: Movie.vote_average >= v),
        # The first country is whose film it is: Terminator 2 lists France too.
        (countries, lambda v: Movie.omdb_countries[1].in_(v)),
        (original_language, lambda v: Movie.original_language == v),
        (spoken_languages, lambda v: Movie.omdb_languages.overlap(v)),
        (watchlist_ids, lambda v: Movie.tmdb_id.in_(v)),
        (watched_tmdb_ids, lambda v: Movie.tmdb_id.notin_(v)),
    ):
        if val is not None and val != [] and val != "":
            conds.append(clause(val))
    if mpaa_ratings:
        conds.append(or_(Movie.mpaa_rating.in_(mpaa_ratings), and_(Movie.mpaa_rating.is_(None), any_(Movie.genres) == "Family")))

    conds.extend(clauses)  # last: the dearest of them reads the text of every film left

    if top_ranked or watchlist_ids or watched_tmdb_ids or clauses:
        best = select(Movie).where(*conds).order_by(Movie.vectorbox_score.desc().nulls_last(), Movie.tmdb_id).limit(max(size, CATALOGUE_SELECTION_POOL))
        picks = list((await db.execute(best)).scalars().all())
        if top_ranked:
            return picks[:size]
        random.shuffle(picks)
    else:
        tag = f"catalogue:f={floor}|g={','.join(sorted(genres or []))}:{int(require_all_genres)}|eg={','.join(sorted(exclude_genres or []))}|st={','.join(sorted(production_companies or []))}|mp={','.join(sorted(mpaa_ratings or []))}|rt={min_runtime_minutes}-{max_runtime_minutes}|yr={year_min}-{year_max}|ow={min_oscar_wins}:im={min_imdb_rating}:mc={min_metacritic}:r={min_rating}|co={','.join(sorted(countries or []))}:ol={original_language}:sl={','.join(sorted(spoken_languages or []))}"
        sampled_ids = await _sample_cached_movie_ids(db, select(Movie.id).where(*conds), tag, CATALOGUE_SELECTION_POOL)
        if not sampled_ids:
            return []
        by_id = {m.id: m for m in (await db.execute(select(Movie).where(Movie.id.in_(sampled_ids)))).scalars().all()}
        picks = [by_id[mid] for mid in sampled_ids if mid in by_id]

    if any((genres, production_companies, countries, original_language, spoken_languages, min_oscar_wins, min_imdb_rating, min_metacritic, min_rating, max_runtime_minutes, min_runtime_minutes, year_min, year_max)):
        return picks[:size]

    seen_genres, varied = set(), []
    for m in picks:
        lead = (m.genres or ["?"])[0]
        if lead not in seen_genres:
            seen_genres.add(lead)
            varied.append(m)
            if len(varied) >= size:
                break
    return varied


def catalogue_results(movies) -> List[dict]:
    return [{
        "movie_id": m.tmdb_id, "title": m.title, "overview": m.overview, "poster_path": m.poster_path,
        "score": None, "year": m.year, "runtime": m.runtime, "genres": m.genres or [],
        "vote_average": m.vote_average, "vectorbox_score": m.vectorbox_score,
        "title_es": m.title_es, "overview_es": m.overview_es,
    } for m in movies]


async def fuzzy_title_rows(db: AsyncSession, needle: str, limit: int = 8) -> list[dict]:
    """Trigram-similarity fallback for misspelled titles in autocomplete."""
    rows = await db.execute(
        text(
            """
            SELECT tmdb_id, title, year, poster_path, overview,
                   GREATEST(
                       similarity(lower(title), :q),
                       similarity(lower(COALESCE(title_es, '')), :q),
                       similarity(lower(COALESCE(original_title, '')), :q)
                   ) AS sim
            FROM movies
            WHERE is_excluded IS FALSE AND poster_path IS NOT NULL
              AND (lower(title) % :q OR lower(COALESCE(title_es, '')) % :q OR lower(COALESCE(original_title, '')) % :q)
            ORDER BY sim DESC, vectorbox_score DESC NULLS LAST
            LIMIT :lim
            """
        ),
        {"q": needle.lower(), "lim": limit},
    )
    out = []
    for r in rows.mappings():
        if r["sim"] < FUZZY_MIN_SIMILARITY:
            break
        out.append({
            "id": r["tmdb_id"], "title": r["title"], "release_date": str(r["year"]) if r["year"] else None,
            "poster_path": r["poster_path"], "overview": r["overview"] or "", "vote_count": 0, "popularity": 0,
        })
    return out


def names_one_director(director_lists, lower: str) -> bool:
    matched = {n for names in director_lists for n in (names or []) if lower in n.lower()}
    return len(matched) == 1 and any(part.lower().startswith(lower) for part in next(iter(matched)).split())


def _passes_basic_quality(hit: dict) -> bool:
    meta = hit.get("metadata") or {}
    return (meta.get("vote_count") or 0) >= 10 and (meta.get("vote_average") or 0) >= 4.0


async def relax_and_trim_results(
    raw_results: list[dict], intent: MovieSearchIntent, qdrant: QdrantService,
    query_vector: list[float], qdrant_filters: dict, watched_tmdb_ids: list[int],
    *, lexical_terms: Optional[List[str]] = None,
) -> tuple[list[dict], Optional[str]]:
    """Quality-gate, apply relevance cliff, and relax era/country when sparse or weak."""
    gated = [r for r in raw_results if _passes_basic_quality(r)]
    apply_cliff = not (intent.production_companies or intent.crew_name)
    dense_hits = [r for r in gated if not r.get("lexical_match")]
    lex_hits = [r for r in gated if r.get("lexical_match")]
    trimmed = (trim_to_relevant(dense_hits) if apply_cliff else dense_hits) + (trim_to_relevant(lex_hits) if apply_cliff else lex_hits)
    if len(trimmed) < RELAXED_MIN_ROW and has_descriptive_filters(intent) and not relaxable_dimension(intent):
        # Few are near, but all meet what was asked: "an epic over three hours" is not only four films.
        trimmed = sorted(gated, key=lambda r: r.get("score") or 0.0, reverse=True)[:RELAXED_MIN_ROW]
    elif len(trimmed) < RELAXED_MIN_ROW and intent.tags:
        have = {r["movie_id"] for r in trimmed}  # the ones with the tag itself, before going out of the years asked
        trimmed += sorted((r for r in lex_hits if r["movie_id"] not in have), key=lambda r: r.get("score") or 0.0, reverse=True)[:RELAXED_MIN_ROW - len(trimmed)]

    relaxed_dimension: Optional[str] = None
    if needs_era_or_country_relaxation(trimmed) and (dimension := relaxable_dimension(intent)):
        seen_ids = {int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) for r in trimmed}
        relaxed_q = {**relaxed_filters(qdrant_filters, dimension), "exclude_tmdb_ids": list(seen_ids | set(watched_tmdb_ids))}
        lim = search_fetch_limit(intent)
        if lexical_terms:
            raw_dense, raw_lex = await asyncio.gather(
                qdrant.search_similar(query_vector=query_vector, limit=lim, score_threshold=0.3, filters=relaxed_q),
                qdrant.search_similar(query_vector=query_vector, limit=lim, score_threshold=0.3, filters={**relaxed_q, "include_keywords": lexical_terms}),
            )
        else:
            raw_dense, raw_lex = await qdrant.search_similar(query_vector=query_vector, limit=lim, score_threshold=0.3, filters=relaxed_q), []

        extra = trim_to_relevant([r for r in raw_dense if _passes_basic_quality(r)])
        if lexical_terms:
            seen_extra = {int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) for r in extra}
            for r in trim_to_relevant([r for r in raw_lex if _passes_basic_quality(r)]):
                tid = int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
                if tid not in seen_extra:
                    r["lexical_match"] = True
                    extra.append(r)
                    seen_extra.add(tid)
        if extra:
            best_inbox = max((r.get("score") or 0.0 for r in trimmed), default=0.0)
            best_extra = max((r.get("score") or 0.0 for r in extra), default=0.0)
            top_filler = len(trimmed) >= RELAXED_MIN_ROW and best_inbox < RELAX_TOP_COSINE_FLOOR
            if not top_filler or best_extra >= best_inbox + 0.04:
                if top_filler and len(trimmed) > SEARCH_RESULT_LIMIT // 2:
                    trimmed = sorted(trimmed, key=lambda r: r.get("score") or 0.0, reverse=True)[: SEARCH_RESULT_LIMIT // 2]
                for r in extra:
                    r["outside_filters"] = dimension
                relaxed_dimension = dimension
                trimmed += extra
    return trimmed, relaxed_dimension


async def hydrate_and_rank_results(
    raw_results: list[dict], query: str, intent: MovieSearchIntent, country_code: str,
    db: AsyncSession, tmdb: TMDBClient, *, provider_service_cls,
    es_filter_fn: Callable[[List[str]], List[str]],
) -> list[dict]:
    """Post-filter via DB metadata, hydrate posters/providers and rank."""
    tmdb_ids = [int(tid) for r in raw_results if (tid := r.get("metadata", {}).get("tmdb_id") or r.get("movie_id"))]
    db_movies = {m.tmdb_id: m for m in (await db.execute(select(Movie).where(Movie.tmdb_id.in_(tmdb_ids)))).scalars().all()} if tmdb_ids else {}
    # What came in with a filter relaxed is not asked for that filter again: no film from another country ever got past.
    raw_results = [r for r in raw_results if (m := db_movies.get(_tmdb_id(r))) is None or movie_passes_post_filter(m, intent, r.get("outside_filters"))]

    missing_ids = [
        tid for r in raw_results
        if (tid := r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
        and (not r.get("metadata", {}).get("poster_path") or not r.get("metadata", {}).get("overview"))
    ]
    tmdb_details_map = {}
    if missing_ids:
        for tid, res in zip(missing_ids, await asyncio.gather(*[tmdb.get_movie_details(mid) for mid in missing_ids], return_exceptions=True)):
            if res and not isinstance(res, Exception):
                tmdb_details_map[tid] = res

    results = []
    for r in raw_results:
        meta = r.get("metadata", {})
        tmdb_id = meta.get("tmdb_id") or r["movie_id"]
        poster_path = meta.get("poster_path")
        db_movie = db_movies.get(int(tmdb_id)) if tmdb_id else None
        if (not poster_path or not meta.get("overview")) and (det := tmdb_details_map.get(tmdb_id)):
            poster_path = poster_path or det.get("poster_path")
            meta.setdefault("overview", det.get("overview", ""))
            if not meta.get("overview"):
                meta["overview"] = det.get("overview", "")
        relevance, _, qw = compute_relevance(r["score"], query, intent, meta.get("title") or "", db_movie.vectorbox_score if db_movie else None)
        if intent.tags and set(intent.tags).intersection(k.lower() for k in getattr(db_movie, "keywords", None) or ()):
            relevance = min(relevance + TAG_BONUS, 99.0)
        results.append(_format_movie_result(
            meta, tmdb_id, db_movie, round(relevance, 0),
            poster_path=poster_path, _rank=rank_score(relevance, qw),
            outside_filters=r.get("outside_filters"), lexical_match=bool(r.get("lexical_match")),
        ))

    results.sort(key=lambda r: (r.get("outside_filters") is not None, -r.get("_rank", 0.0)))
    del results[SEARCH_RESULT_LIMIT:]
    for r in results:
        r.pop("_rank", None)

    try:
        tmdb_to_internal = {int(r["movie_id"]): db_movies[int(r["movie_id"])].id for r in results if r.get("movie_id") and int(r["movie_id"]) in db_movies}
        country = (country_code or "ES").upper()
        providers_map = await provider_service_cls(db, tmdb).get_providers_batch(list(dict.fromkeys(tmdb_to_internal.values())), country)
        for r in results:
            internal_id = tmdb_to_internal.get(int(r["movie_id"])) if r.get("movie_id") else None
            all_prov = provider_names(providers_map.get(internal_id))
            r["streaming_providers"] = es_filter_fn(all_prov) if country == "ES" else all_prov
    except Exception as e:
        logger.error(f"Failed to fetch providers for search results: {e}")
        for r in results:
            r["streaming_providers"] = []
    return results
