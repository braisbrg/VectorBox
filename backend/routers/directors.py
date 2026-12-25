"""A person's profile and filmography in one trade: director, actor, writer... (Movie's arrays, no table of people)."""
import logging
from collections import Counter
from datetime import date, timedelta
from typing import Literal, Optional

import json
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_db
from dependencies import get_optional_current_user, get_redis, get_tmdb_client
from limiter import limiter
from models.database import Movie, UserRating
from models.schemas import TokenResponse
# La misma plegadura que usan los títulos (unaccent + lower + puntuación). Se
# importa en vez de copiarse: dos definiciones de "el mismo nombre" se separan.
from services.phrase_lexicon import match_expression, normalize_needle
from services.recommendation_engine import SHORT_FILM_MAX_RUNTIME
from services.tmdb_client import TMDBClient

logger = logging.getLogger(__name__)
router = APIRouter()

# Pagination avoids truncating large filmographies.
PAGE_MAX = 200

# Minimum rated films before computing vs_your_avg (prevents small-sample noise).
MIN_FILMS_TO_COMPARE = 3

# Split cache: public filmography/TMDB bio cached 6h (shared across users); personal `library` recomputed per user.
DIRECTOR_CACHE_TTL = timedelta(hours=6)
DIRECTOR_CACHE_VERSION = "v4"  # v4: trades, team, kinds of film

PersonRole = Literal["director", "actor", "writer", "composer", "cinematographer"]
CREDITS = {
    "director": Movie.directors, "actor": Movie.cast, "writer": Movie.writers,
    "composer": Movie.composers, "cinematographer": Movie.cinematographers,
}


def is_director(needle: str):
    """EXISTS predicate matching normalized director array entries against `needle`."""
    d = func.unnest(Movie.directors).column_valued("d")
    return select(1).where(match_expression(d) == needle).exists()


def credited(role: str, name: str):
    """Only a director is matched folded: folding the cast took 297 ms to join 11 spellings; as written, 1.5 ms by its GIN index.

    shortcut: writers, composers and cinematographers have no index (25 ms, cached 6 h), add it if their pages get read a lot.
    """
    return is_director(normalize_needle(name)) if role == "director" else CREDITS[role].contains([name])


def film_kind(film) -> str:
    """One kind each, so that the counts add up: a documentary of half an hour is a short."""
    if 0 < (film.runtime or 0) <= SHORT_FILM_MAX_RUNTIME:
        return "short"
    return "documentary" if "Documentary" in (film.genres or []) else "feature"


def person_shape(films: list, name: str = "") -> dict:
    """Who they repeat with (two films or more, themselves aside), the years, and the average Q of the features."""
    def repeated(names) -> list[dict]:
        return [{"name": n, "films": c} for n, c in Counter(names).most_common() if c >= 2 and n != name]

    team: dict = {}
    for role in ("writer", "composer", "cinematographer"):
        for person in repeated(n for f in films for n in getattr(f, CREDITS[role].key) or []):
            if person["films"] > team.get(person["name"], {"films": 0})["films"]:
                team[person["name"]] = {**person, "role": role}
    years = [f.year for f in films if f.year]
    scores = [f.vectorbox_score for f in films if f.vectorbox_score is not None and film_kind(f) == "feature"]
    return {
        "recurring_cast": repeated(a for f in films for a in f.cast or [])[:8],
        "directed_by": repeated(d for f in films for d in f.directors or [])[:8],
        "team": sorted(team.values(), key=lambda p: -p["films"])[:8],
        "span": {"from": min(years), "to": max(years)} if years else None,
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
    }


def _is_truly_upcoming(row) -> bool:
    """Guard stale `is_upcoming` flags using real release dates (>30d past = released)."""
    if not row[8]:
        return False
    if len(row) <= 9:
        return True
    release_es, release_us, release_ww = row[9], row[10], row[11]
    known_date = release_es or release_us or release_ww
    if known_date and known_date < date.today() - timedelta(days=30):
        return False
    return True


def library_shape(rows: list, global_avg: Optional[float]) -> dict:
    """Per-user stats (seen, rated, avg, best unseen, film_states) for a director's filmography."""
    seen = [r for r in rows if r[6]]
    ratings = [r[5] for r in seen if r[5] is not None]
    avg = round(sum(ratings) / len(ratings), 2) if ratings else None

    unseen = [
        r for r in rows
        if not r[6] and r[4] is not None and not _is_truly_upcoming(r)
        and not (len(r) > 15 and bool(r[15]))
    ]
    feature_unseen = [
        r for r in unseen
        if len(r) > 13
        and (r[12] is None or r[12] >= 50)
        and (r[13] is None or r[13] <= 0 or r[13] > 40)
    ]
    pool_best = feature_unseen or unseen
    best = max(pool_best, key=lambda r: r[4]) if pool_best else None

    film_states = {}
    for r in rows:
        is_liked = bool(r[14]) if len(r) > 14 else False
        if r[6] or r[7] or r[5] is not None or is_liked:
            film_states[str(r[0])] = {
                "seen": bool(r[6]),
                "rating": float(r[5]) if r[5] is not None else None,
                "is_watchlist": bool(r[7]),
                "is_liked": is_liked,
            }

    return {
        "seen": len(seen),
        "rated": len(ratings),
        "watchlisted": sum(1 for r in rows if r[7] and not r[6]),
        "avg_rating": avg,
        "vs_your_avg": (
            round(avg - global_avg, 2)
            if avg is not None and global_avg is not None and len(ratings) >= MIN_FILMS_TO_COMPARE
            else None
        ),
        "best_unseen": (
            {"tmdb_id": best[0], "title": best[1], "title_es": best[16] if len(best) > 16 else None, "year": best[2],
             "poster_path": best[3], "vectorbox_score": best[4]}
            if best else None
        ),
        "film_states": film_states,
    }


@router.get("/{name}")
@limiter.limit("60/minute")
async def director_films(
    request: Request,
    name: str,
    sort: Literal["popularity", "year", "score", "title"] = Query("popularity"),
    limit: int = Query(50, ge=1, le=PAGE_MAX),
    offset: int = Query(0, ge=0, le=5000),
    lang: Literal["en", "es"] = Query("en"),
    role: PersonRole = Query("director"),
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    redis=Depends(get_redis),
    # Opcional a propósito: la ficha es útil sin sesión y así invitados y
    # registrados comparten endpoint, igual que /onboarding/movies.
    current_user: Optional[TokenResponse] = Depends(get_optional_current_user),
):
    """Public filmography + optional per-user library stats (cached split by normalized name)."""
    needle = normalize_needle(name) if role == "director" else name.strip()
    cache_key = (f"{role}:{DIRECTOR_CACHE_VERSION}:{lang}:"
                 f"{needle}:{sort}:{limit}:{offset}")
    public = None
    try:
        cached = await redis.get(cache_key)
        if cached:
            public = json.loads(cached)
    except Exception as e:
        logger.warning("director cache read failed for %r: %s", name, e)

    if public is None:
        public = await _build_public(needle, sort, limit, offset, lang, db, tmdb, role)
        public["roles"] = await _roles(public["name"], public.pop("credits"), db)
        try:
            await redis.setex(cache_key, DIRECTOR_CACHE_TTL, json.dumps(public))
        except Exception as e:
            logger.warning("director cache write failed for %r: %s", name, e)

    library = None
    if current_user:
        known_ids = (
            [f["tmdb_id"] for f in public["films"]]
            if public.get("offset", 0) == 0 and len(public.get("films", [])) == public.get("total")
            else None
        )
        library = await _build_library(needle, current_user.user_id, db, known_tmdb_ids=known_ids, role=role)

    # `library` se inyecta aquí y sólo aquí. Mientras siga siendo la última
    # línea, ningún dato personal puede acabar en una clave compartida.
    return {**public, "library": library}


async def _build_public(needle: str, sort: str, limit: int, offset: int,
                        lang: str, db: AsyncSession, tmdb: TMDBClient, role: str = "director") -> dict:
    """Public filmography + shape + TMDB bio collapsed into a single catalogue query."""
    all_movies = list((await db.execute(
        select(Movie)
        .where(credited(role, needle))
        .where(Movie.is_excluded.is_(False))
    )).scalars().all())
    if not all_movies:
        raise HTTPException(status_code=404, detail="No films by that name")

    shown_title = lambda m: (m.title_es if lang == "es" else None) or m.title or ""
    attr_map = {
        # The most seen: TMDB's popularity is this week's, and named another film first for 46% of 515 directors.
        "popularity": lambda m: (-(m.letterboxd_vote_count or 0), -(m.vote_count or 0), m.title or ""),
        "year": lambda m: (m.year is None, -(m.year or 0), m.title or ""),
        "score": lambda m: (m.vectorbox_score is None, -(m.vectorbox_score or 0), m.title or ""),
        # Folded: "Él" and "¡Átame!" came after Z.
        "title": lambda m: (normalize_needle(shown_title(m)) or shown_title(m).casefold(), shown_title(m)),
    }
    sorted_movies = sorted(all_movies, key=attr_map[sort])
    rows = sorted_movies[offset:offset + limit]

    name = next(
        (d for m in all_movies for d in (m.directors or []) if normalize_needle(d) == needle),
        needle,
    )

    try:
        person = await tmdb.get_person(name, lang=lang, role=role, films=[m.tmdb_id for m in all_movies])
    except Exception as e:
        logger.warning("TMDB person lookup failed for %r: %s", name, e)
        person = None

    return {
        "name": name,
        "total": len(all_movies),
        "sort": sort,
        # The most seen first: on a tie, whoever is in the best known film. Unsorted, ties changed place on their own.
        **person_shape(sorted(all_movies, key=attr_map["popularity"]), name),
        "credits": (person or {}).get("credits"),
        "profile_path": (person or {}).get("profile_path"),
        "biography": (person or {}).get("biography"),
        "birthday": (person or {}).get("birthday"),
        "deathday": (person or {}).get("deathday"),
        "place_of_birth": (person or {}).get("place_of_birth"),
        "wikidata_id": (person or {}).get("wikidata_id"),
        "offset": offset,
        "films": [
            {
                "tmdb_id": m.tmdb_id,
                "title": m.title,
                "title_es": m.title_es,
                "year": m.year,
                "poster_path": m.poster_path,
                "vectorbox_score": m.vectorbox_score,
                "runtime": m.runtime,
                "kind": film_kind(m),
                "genres": m.genres or [],
            }
            for m in rows
        ],
    }


async def _roles(name: str, credits: Optional[list], db: AsyncSession) -> dict:
    """How many films they have in each trade. A namesake's trade is left out: none of its films is among this person's `credits`."""
    has = {role: column.contains([name]) for role, column in CREDITS.items()}
    rows = (await db.execute(
        select(Movie.tmdb_id, *(clause.label(role) for role, clause in has.items()))
        .where(or_(*has.values()), Movie.is_excluded.is_(False))
    )).all()
    films = {role: {r.tmdb_id for r in rows if getattr(r, role)} for role in CREDITS}
    return {role: len(ids) for role, ids in films.items() if ids and (credits is None or ids & set(credits))}


async def _build_library(
    needle: str,
    user_id: int,
    db: AsyncSession,
    known_tmdb_ids: Optional[list[int]] = None,
    role: str = "director",
) -> dict:
    """Personal half (never cached): seen count, avg rating, and best unseen film."""
    movie_filter = (
        Movie.tmdb_id.in_(known_tmdb_ids)
        if known_tmdb_ids
        else and_(credited(role, needle), Movie.is_excluded.is_(False))
    )
    lib_rows = (await db.execute(
        select(Movie.tmdb_id, Movie.title, Movie.year, Movie.poster_path,
               Movie.vectorbox_score, UserRating.rating, UserRating.is_watched,
               UserRating.is_watchlist, Movie.is_upcoming,
               Movie.release_date_es, Movie.release_date_us, Movie.release_date_ww,
               Movie.vote_count, Movie.runtime, UserRating.is_liked, UserRating.is_rejected, Movie.title_es)
        .outerjoin(UserRating, and_(
            UserRating.movie_id == Movie.id,
            UserRating.user_id == user_id,
        ))
        .where(movie_filter)
    )).all()
    global_avg = await db.scalar(
        select(func.avg(UserRating.rating)).where(
            UserRating.user_id == user_id,
            UserRating.rating.isnot(None),
        )
    )
    return library_shape(lib_rows, float(global_avg) if global_avg is not None else None)
