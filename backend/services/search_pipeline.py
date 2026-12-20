"""Search pipeline helpers: Qdrant filter building, ranking, enrichment, and autocomplete."""
import asyncio
import logging
import random
from typing import Callable, List, Optional
from sqlalchemy import and_, any_, func, nulls_last, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie
from services.magic_search_ranking import (
    OPEN_REQUEST_MIN_VBS,
    RELAX_TOP_COSINE_FLOOR,
    RELAXED_MIN_ROW,
    SEARCH_RESULT_LIMIT,
    compute_relevance,
    is_low_confidence,
    movie_passes_post_filter,
    needs_era_or_country_relaxation,
    relaxable_dimension,
    relaxed_filters,
    search_fetch_limit,
    trim_to_relevant,
)
from services.nlp_search import MovieSearchIntent, search_with_reasoning
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient
from utils.scoring import normalize_film_similarity_score

logger = logging.getLogger(__name__)

CATALOGUE_SELECTION_REASONING = "A varied selection of well-regarded films from the catalogue."
AUDIENCE_SELECTION_REASONING = "Films chosen for who is watching, ranked by the catalogue's own score."
CATALOGUE_SELECTION_SIZE = 12
CATALOGUE_SELECTION_POOL = 40
FUZZY_MIN_SIMILARITY = 0.45

# Direct 1:1 mapping from MovieSearchIntent fields to Qdrant filter keys.
_INTENT_FILTER_MAP = (
    ("include_genres", "include_genres"),
    ("year_min", "year_min"),
    ("year_max", "year_max"),
    ("min_runtime_minutes", "min_runtime"),
    ("max_runtime_minutes", "max_runtime"),
    ("min_rating", "min_rating"),
    ("original_language", "original_language"),
    ("mpaa_ratings", "mpaa_ratings"),
    ("min_oscar_wins", "min_oscar_wins"),
    ("min_imdb_rating", "min_imdb_rating"),
    ("min_metacritic", "min_metacritic"),
    ("countries", "countries"),
    ("spoken_languages", "spoken_languages"),
    ("production_companies", "production_companies"),
    ("min_vectorbox_score", "min_vectorbox_score"),
)


def filter_es_providers(all_providers: List[str]) -> List[str]:
    """Filter provider names against the ES streaming whitelist."""
    es_whitelist = {"Netflix", "Amazon Prime Video", "HBO Max", "Disney+", "Apple TV", "Movistar+", "Filmin"}
    return [p for p in all_providers if p in es_whitelist]


def build_qdrant_filters(
    intent: MovieSearchIntent,
    watchlist_ids: List[int],
    watched_tmdb_ids: List[int],
) -> dict:
    """Translate a parsed MovieSearchIntent + user sets into Qdrant filter kwargs."""
    qdrant_filters: dict = {}
    for intent_attr, qdrant_key in _INTENT_FILTER_MAP:
        val = getattr(intent, intent_attr, None)
        if val is not None and val != []:
            qdrant_filters[qdrant_key] = val

    if intent.popularity_vibe in ("blockbuster", "hidden_gem"):
        qdrant_filters["popularity_vibe"] = intent.popularity_vibe

    if intent.safe_mode:
        qdrant_filters["exclude_adult"] = True
    if watchlist_ids:
        qdrant_filters["include_tmdb_ids"] = watchlist_ids
    if watched_tmdb_ids:
        qdrant_filters["exclude_tmdb_ids"] = watched_tmdb_ids
    return qdrant_filters


_SHORTER_CUES = ("shorter", "mas corta", "más corta", "mas breve", "más breve")


async def item_to_item_search(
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
) -> Optional[dict]:
    """Vector-similarity search anchored on a single reference film."""
    vector = await qdrant.get_vector(movie_id)
    if not vector:
        return None
    excluded_ids = list({movie_id, *(watched_tmdb_ids or [])})
    shorter_cap: Optional[int] = None
    if intent is not None:
        filters = build_qdrant_filters(intent, watchlist_ids or [], excluded_ids)
        filters["exclude_adult"] = True
        filters["exclude_tmdb_ids"] = excluded_ids
        if (
            intent.max_runtime_minutes is None
            and reference_runtime is not None
            and reference_runtime > 45
            and any(cue in (raw_query or "").lower() for cue in _SHORTER_CUES)
        ):
            shorter_cap = reference_runtime - 5
            filters["max_runtime"] = shorter_cap
    else:
        filters = {
            "exclude_tmdb_ids": excluded_ids,
            "exclude_adult": True,
        }
        if watchlist_ids:
            filters["include_tmdb_ids"] = watchlist_ids

    fetch_lim = 40 if (intent is not None or db is not None) else 25
    raw_results = await qdrant.search_similar(
        query_vector=vector,
        limit=fetch_lim,
        score_threshold=0.4,
        filters=filters,
    )
    filtered = []
    for r in raw_results:
        meta = r.get("metadata", {})
        if meta.get("is_adult") or meta.get("is_upcoming"):
            continue
        if meta.get("vote_count") is not None and meta["vote_count"] < 10:
            continue
        if meta.get("vote_average") is not None and meta["vote_average"] < 4.0:
            continue
        filtered.append(r)

    db_movies: dict[int, Movie] = {}
    if db is not None and filtered:
        cand_ids = [int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) for r in filtered]
        db_rows = (
            await db.execute(
                select(Movie).where(
                    Movie.tmdb_id.in_(cand_ids),
                    Movie.is_excluded.is_(False),
                    Movie.is_upcoming.is_(False),
                    Movie.year.is_not(None),
                    Movie.vote_count >= 10,
                )
            )
        ).scalars().all()
        db_movies = {m.tmdb_id: m for m in db_rows}

    results = []
    for r in filtered:
        meta = r.get("metadata", {})
        tid = int(meta.get("tmdb_id") or r["movie_id"])
        db_movie = db_movies.get(tid)
        if db is not None:
            if db_movie is None:
                continue
            if intent is not None and not movie_passes_post_filter(db_movie, intent):
                continue
        results.append({
            "movie_id": tid,
            "title": meta.get("title", "Unknown"),
            "overview": meta.get("overview", ""),
            "poster_path": meta.get("poster_path"),
            "score": round(normalize_film_similarity_score(r["score"]), 0),
            "year": meta.get("year"),
            "runtime": meta.get("runtime"),
            "genres": meta.get("genres", []),
            "vote_average": meta.get("vote_average"),
            "vectorbox_score": db_movie.vectorbox_score if db_movie else meta.get("vectorbox_score"),
            "imdb_rating": db_movie.imdb_rating if db_movie else None,
            "metacritic_rating": db_movie.metacritic_rating if db_movie else None,
            "title_es": db_movie.title_es if db_movie else None,
            "overview_es": db_movie.overview_es if db_movie else None,
        })
        if len(results) >= 20:
            break

    intent_out = (
        {
            **intent.model_dump(),
            **({"max_runtime_minutes": shorter_cap} if shorter_cap is not None else {}),
            "semantic_query": f"Movies like {movie_title}",
            "reasoning": f"Showing movies similar to '{movie_title}'.",
        }
        if intent is not None
        else {
            "semantic_query": f"Movies like {movie_title}",
            "reasoning": f"Showing movies similar to '{movie_title}'.",
        }
    )
    return {
        "results": results,
        "intent": intent_out,
        "watchlist_applied": bool(watchlist_ids),
    }


async def catalogue_selection(
    db: AsyncSession,
    floor: float,
    genres: Optional[List[str]] = None,
    top_ranked: bool = False,
    *,
    require_all_genres: bool = False,
    watchlist_ids: Optional[List[int]] = None,
    watched_tmdb_ids: Optional[List[int]] = None,
    mpaa_ratings: Optional[List[str]] = None,
    exclude_genres: Optional[List[str]] = None,
    production_companies: Optional[List[str]] = None,
    max_runtime_minutes: Optional[int] = None,
    min_runtime_minutes: Optional[int] = None,
    year_min: Optional[int] = None,
    year_max: Optional[int] = None,
    min_oscar_wins: Optional[int] = None,
    min_imdb_rating: Optional[float] = None,
    min_metacritic: Optional[int] = None,
    min_rating: Optional[float] = None,
    countries: Optional[List[str]] = None,
    original_language: Optional[str] = None,
    spoken_languages: Optional[List[str]] = None,
):
    """Select quality-gated films directly from Postgres when vector search is bypassed."""
    from services.recommendation_engine import movie_quality_gate, runtime_at_most

    conds = [*movie_quality_gate(), Movie.vectorbox_score >= floor, Movie.poster_path.is_not(None)]
    if genres:
        if require_all_genres:
            for req_g in genres:
                conds.append(Movie.genres.contains([req_g]))
        else:
            conds.append(Movie.genres.overlap(genres))
    if exclude_genres:
        for ex_g in exclude_genres:
            conds.append(~Movie.genres.contains([ex_g]))
    if production_companies:
        conds.append(Movie.production_companies.overlap(production_companies))
    if max_runtime_minutes is not None:
        conds.append(runtime_at_most(max_runtime_minutes))
    if min_runtime_minutes is not None:
        conds.append(Movie.runtime >= min_runtime_minutes)
    if year_min is not None:
        conds.append(Movie.year >= year_min)
    if year_max is not None:
        conds.append(Movie.year <= year_max)
    if min_oscar_wins is not None:
        conds.append(Movie.oscar_wins >= min_oscar_wins)
    if min_imdb_rating is not None:
        conds.append(Movie.imdb_rating >= min_imdb_rating)
    if min_metacritic is not None:
        conds.append(Movie.metacritic_rating >= min_metacritic)
    if min_rating is not None:
        conds.append(Movie.vote_average >= min_rating)
    if countries:
        conds.append(Movie.omdb_countries.overlap(countries))
    if original_language:
        conds.append(Movie.original_language == original_language)
    if spoken_languages:
        conds.append(Movie.omdb_languages.overlap(spoken_languages))
    if watchlist_ids:
        conds.append(Movie.tmdb_id.in_(watchlist_ids))
    if watched_tmdb_ids:
        conds.append(Movie.tmdb_id.notin_(watched_tmdb_ids))
    if mpaa_ratings:
        conds.append(
            or_(
                Movie.mpaa_rating.in_(mpaa_ratings),
                and_(Movie.mpaa_rating.is_(None), any_(Movie.genres) == "Family"),
            )
        )

    if top_ranked:
        q = select(Movie).where(*conds)
        picks = list((await db.execute(q.order_by(Movie.vectorbox_score.desc().nulls_last()).limit(CATALOGUE_SELECTION_POOL))).scalars().all())
        if not production_companies:
            picks = random.sample(picks, min(len(picks), CATALOGUE_SELECTION_POOL))
    else:
        from services.recommendation_engine import _sample_cached_movie_ids
        base_id_q = select(Movie.id).where(*conds)
        tag_parts = [
            f"f={floor}",
            f"g={','.join(sorted(genres or []))}:all={int(require_all_genres)}",
            f"eg={','.join(sorted(exclude_genres or []))}",
            f"st={','.join(sorted(production_companies or []))}",
            f"mp={','.join(sorted(mpaa_ratings or []))}",
            f"rt={min_runtime_minutes}-{max_runtime_minutes}",
            f"yr={year_min}-{year_max}",
            f"ow={min_oscar_wins}:im={min_imdb_rating}:mc={min_metacritic}:r={min_rating}",
            f"co={','.join(sorted(countries or []))}:ol={original_language}:sl={','.join(sorted(spoken_languages or []))}",
        ]
        if watchlist_ids or watched_tmdb_ids:
            # User-scoped selections must not cross-contaminate global sample cache.
            rows = (
                await db.execute(
                    select(Movie).where(*conds).order_by(Movie.vectorbox_score.desc().nulls_last()).limit(CATALOGUE_SELECTION_POOL)
                )
            ).scalars().all()
            picks = list(rows)
            random.shuffle(picks)
        else:
            tag = "catalogue:" + "|".join(tag_parts)
            sampled_ids = await _sample_cached_movie_ids(db, base_id_q, tag, CATALOGUE_SELECTION_POOL)
            if not sampled_ids:
                return []
            rows = (await db.execute(select(Movie).where(Movie.id.in_(sampled_ids)))).scalars().all()
            by_id = {m.id: m for m in rows}
            picks = [by_id[mid] for mid in sampled_ids if mid in by_id]
    if any((genres, production_companies, countries, original_language, spoken_languages,
            min_oscar_wins, min_imdb_rating, min_metacritic, min_rating,
            max_runtime_minutes, min_runtime_minutes, year_min, year_max)):
        return picks[:CATALOGUE_SELECTION_SIZE]

    seen_genres: set[str] = set()
    varied: list[Movie] = []
    for m in picks:
        lead = (m.genres or ["?"])[0]
        if lead in seen_genres and len(varied) < CATALOGUE_SELECTION_SIZE:
            continue
        seen_genres.add(lead)
        varied.append(m)
        if len(varied) >= CATALOGUE_SELECTION_SIZE:
            break
    return varied


def catalogue_results(movies) -> List[dict]:
    return [{
        "movie_id": m.tmdb_id,
        "title": m.title,
        "overview": m.overview,
        "poster_path": m.poster_path,
        "score": None,
        "year": m.year,
        "runtime": m.runtime,
        "genres": m.genres or [],
        "vote_average": m.vote_average,
        "vectorbox_score": m.vectorbox_score,
        "title_es": m.title_es,
        "overview_es": m.overview_es,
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
            WHERE is_excluded IS FALSE
              AND poster_path IS NOT NULL
              AND (
                  lower(title) % :q
                  OR lower(COALESCE(title_es, '')) % :q
                  OR lower(COALESCE(original_title, '')) % :q
              )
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
            "id": r["tmdb_id"],
            "title": r["title"],
            "release_date": str(r["year"]) if r["year"] else None,
            "poster_path": r["poster_path"],
            "overview": r["overview"] or "",
            "vote_count": 0,
            "popularity": 0,
        })
    return out


def names_one_director(director_lists, lower: str) -> bool:
    """True when `lower` unambiguously names a single director across matched rows."""
    matched = {n for names in director_lists for n in (names or []) if lower in n.lower()}
    return len(matched) == 1 and any(
        part.lower().startswith(lower) for part in next(iter(matched)).split()
    )


def _passes_basic_quality(hit: dict, *, safe_mode: bool = True) -> bool:
    """Fast payload-level quality & adult gate before relaxation-threshold decisions."""
    meta = hit.get("metadata") or {}
    if safe_mode and meta.get("is_adult"):
        return False
    return (meta.get("vote_count") or 0) >= 10 and (meta.get("vote_average") or 0) >= 4.0


async def relax_and_trim_results(
    raw_results: list[dict],
    intent: MovieSearchIntent,
    qdrant: QdrantService,
    query_vector: list[float],
    qdrant_filters: dict,
    watched_tmdb_ids: list[int],
    *,
    lexical_terms: Optional[List[str]] = None,
) -> tuple[list[dict], Optional[str]]:
    """Quality-gate, apply per-channel relevance cliff, and relax when short or low-confidence."""
    gated = [r for r in raw_results if _passes_basic_quality(r, safe_mode=intent.safe_mode)]
    dense_hits = [r for r in gated if not r.get("lexical_match")]
    lexical_hits = [r for r in gated if r.get("lexical_match")]
    # Explicit studio or crew queries narrow to an entity pool where semantic similarity
    # to generic anchors like "Horror" or "films" shouldn't drop canonical matches at an 85% cliff.
    apply_cliff = not (intent.production_companies or intent.crew_name)
    trimmed = (trim_to_relevant(dense_hits) if apply_cliff else dense_hits) + (
        trim_to_relevant(lexical_hits) if apply_cliff else lexical_hits
    )

    relaxed_dimension: Optional[str] = None
    if needs_era_or_country_relaxation(trimmed):
        dimension = relaxable_dimension(intent)
        if dimension:
            seen_ids = {int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) for r in trimmed}
            relaxed_qdrant = {
                **relaxed_filters(qdrant_filters, dimension),
                "exclude_tmdb_ids": list(seen_ids | set(watched_tmdb_ids)),
            }
            if lexical_terms:
                raw_dense, raw_lex = await asyncio.gather(
                    qdrant.search_similar(
                        query_vector=query_vector,
                        limit=search_fetch_limit(intent),
                        score_threshold=0.3,
                        filters=relaxed_qdrant,
                    ),
                    qdrant.search_similar(
                        query_vector=query_vector,
                        limit=search_fetch_limit(intent),
                        score_threshold=0.3,
                        filters={**relaxed_qdrant, "include_keywords": lexical_terms},
                    ),
                )
            else:
                raw_dense = await qdrant.search_similar(
                    query_vector=query_vector,
                    limit=search_fetch_limit(intent),
                    score_threshold=0.3,
                    filters=relaxed_qdrant,
                )
                raw_lex = []
            extra_dense = [r for r in raw_dense if _passes_basic_quality(r, safe_mode=intent.safe_mode)]
            extra = trim_to_relevant(extra_dense)
            if lexical_terms:
                extra_lex = [r for r in raw_lex if _passes_basic_quality(r, safe_mode=intent.safe_mode)]
                seen_extra = {int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) for r in extra}
                for r in trim_to_relevant(extra_lex):
                    tid = int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
                    if tid not in seen_extra:
                        r["lexical_match"] = True
                        extra.append(r)
                        seen_extra.add(tid)
            if extra:
                best_inbox = max((r.get("score") or 0.0 for r in trimmed), default=0.0)
                best_extra = max((r.get("score") or 0.0 for r in extra), default=0.0)
                # Only trigger filler-triggered relaxation when relaxing genuinely raises relevance;
                # cap weak in-box filler at 10 slots so rescued matches stay visible inside top-20.
                top_filler_only = len(trimmed) >= RELAXED_MIN_ROW and best_inbox < RELAX_TOP_COSINE_FLOOR
                if not top_filler_only or best_extra >= best_inbox + 0.04:
                    if top_filler_only and len(trimmed) > SEARCH_RESULT_LIMIT // 2:
                        trimmed = sorted(trimmed, key=lambda r: r.get("score") or 0.0, reverse=True)[: SEARCH_RESULT_LIMIT // 2]
                    for r in extra:
                        r["outside_filters"] = dimension
                    relaxed_dimension = dimension
                    trimmed = trimmed + extra

    return trimmed, relaxed_dimension


async def hydrate_and_rank_results(
    raw_results: list[dict],
    query: str,
    intent: MovieSearchIntent,
    country_code: str,
    db: AsyncSession,
    tmdb: TMDBClient,
    *,
    provider_service_cls,
    es_filter_fn: Callable[[List[str]], List[str]],
    allow_deep_analysis: bool,
    use_deep_analysis: Optional[bool],
) -> list[dict]:
    """Post-filter via DB metadata, hydrate posters/providers, rank, and optionally deep-analyze."""
    tmdb_ids = [
        int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
        for r in raw_results
        if (r.get("metadata", {}).get("tmdb_id") or r.get("movie_id"))
    ]
    db_movies = {}
    if tmdb_ids:
        rows = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(tmdb_ids)))).scalars().all()
        db_movies = {m.tmdb_id: m for m in rows}

    dropped = {tid for tid, m in db_movies.items() if not movie_passes_post_filter(m, intent)}
    if dropped:
        raw_results = [
            r for r in raw_results
            if int(r.get("metadata", {}).get("tmdb_id") or r["movie_id"]) not in dropped
        ]

    missing_ids = [
        (r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
        for r in raw_results
        if (not r.get("metadata", {}).get("poster_path") or not r.get("metadata", {}).get("overview"))
        and (r.get("metadata", {}).get("tmdb_id") or r["movie_id"])
    ]
    tmdb_details_map = {}
    if missing_ids:
        details_res = await asyncio.gather(
            *[tmdb.get_movie_details(mid) for mid in missing_ids], return_exceptions=True
        )
        for tid, res in zip(missing_ids, details_res):
            if res and not isinstance(res, Exception):
                tmdb_details_map[tid] = res

    results = []
    for r in raw_results:
        meta = r.get("metadata", {})
        tmdb_id = meta.get("tmdb_id") or r["movie_id"]
        poster_path = meta.get("poster_path")
        db_movie = db_movies.get(int(tmdb_id)) if tmdb_id else None
        if (not poster_path or not meta.get("overview")) and tmdb_id:
            det = tmdb_details_map.get(tmdb_id)
            if det:
                poster_path = poster_path or det.get("poster_path")
                if not meta.get("overview"):
                    meta["overview"] = det.get("overview", "")

        relevance, _, quality_weight = compute_relevance(
            raw_cosine=r["score"],
            query=query,
            intent=intent,
            title=meta.get("title") or "",
            vbs=(db_movie.vectorbox_score if db_movie else None),
        )
        results.append({
            "movie_id": tmdb_id,
            "title": meta.get("title", "Unknown"),
            "overview": meta.get("overview", ""),
            "poster_path": poster_path,
            "score": round(relevance, 0),
            "_rank": relevance * quality_weight,
            "outside_filters": r.get("outside_filters"),
            "lexical_match": bool(r.get("lexical_match")),
            "year": meta.get("year"),
            "runtime": meta.get("runtime"),
            "genres": meta.get("genres", []),
            "vote_average": meta.get("vote_average"),
            "vectorbox_score": db_movie.vectorbox_score if db_movie else None,
            "imdb_rating": db_movie.imdb_rating if db_movie else None,
            "metacritic_rating": db_movie.metacritic_rating if db_movie else None,
            "title_es": db_movie.title_es if db_movie else None,
            "overview_es": db_movie.overview_es if db_movie else None,
        })

    results.sort(key=lambda r: (r.get("outside_filters") is not None, -r.get("_rank", 0.0)))
    del results[SEARCH_RESULT_LIMIT:]
    for r in results:
        r.pop("_rank", None)

    try:
        provider_service = provider_service_cls(db, tmdb)
        tmdb_to_internal = {
            int(r["movie_id"]): db_movies[int(r["movie_id"])].id
            for r in results
            if r.get("movie_id") and int(r["movie_id"]) in db_movies
        }
        country = (country_code or "ES").upper()
        providers_map = await provider_service.get_providers_batch(list(dict.fromkeys(tmdb_to_internal.values())), country)
        for r in results:
            mid = r.get("movie_id")
            internal_id = tmdb_to_internal.get(int(mid)) if mid else None
            all_prov = [p["provider_name"] for p in providers_map.get(internal_id, [])] if internal_id else []
            r["streaming_providers"] = es_filter_fn(all_prov) if country == "ES" else all_prov
    except Exception as e:
        logger.error(f"Failed to fetch providers for search results: {e}")
        for r in results:
            r["streaming_providers"] = []

    from services.magic_search_ranking import should_run_deep_analysis
    if allow_deep_analysis and should_run_deep_analysis(intent, user_requested=use_deep_analysis) and results:
        try:
            picked = await search_with_reasoning(query, results)
            if picked:
                reasons = {p.movie_id: p.ai_reason for p in picked}
                curated = []
                for r in results:
                    if r["movie_id"] in reasons:
                        r["ai_reason"] = reasons[r["movie_id"]]
                        curated.append(r)
                if curated:
                    results = curated
        except Exception as e:
            logger.error(f"Deep Analysis failed (graceful fallback): {e}")

    return results
