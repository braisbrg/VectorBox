"""Onboarding router — guest carousel flow and tag preferences."""
import asyncio
import logging
import random
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, conlist, constr
from sqlalchemy import select, desc, delete, literal_column, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import ARRAY, insert as pg_insert
from sqlalchemy import String, cast

from config import get_db, AsyncSessionLocal, IS_PRODUCTION, ANON_SESSION_MAX_AGE
from dependencies import (
    get_current_or_anonymous_user,
    get_optional_current_user,
    get_qdrant_service,
    get_anonymous_user,
    get_redis,
    sign_anon_session,
    ANON_COOKIE_NAME,
)
from limiter import limiter
from models.database import User, Movie, UserRating
from models.schemas import TokenResponse
from services import metrics
from services.phrase_lexicon import match_expression, normalize_needle
from services.recommendation_engine import movie_quality_gate
from services.qdrant_service import QdrantService
from services.onboarding_service import ONBOARDING_THRESHOLD, count_real_onboarding_ratings
from services.user_library import get_movie_by_tmdb_or_404, get_rated_tmdb_ids, get_user_or_404

logger = logging.getLogger(__name__)

router = APIRouter()

GENRE_POLES = {
    "arthouse": {"filters": {"max_popularity": 15, "min_vote_count": 5000}},
    "blockbuster": {"genres": ["Action", "Adventure"], "filters": {"min_popularity": 50, "min_vote_count": 10000}},
    "horror": {"genres": ["Horror"], "filters": {"min_vote_count": 5000}},
    "sci_fi": {"genres": ["Science Fiction"], "filters": {"min_vote_count": 5000}},
    "intl": {"filters": {"original_language_not_en": True, "min_vote_count": 8000}},
}

TAG_FILTERS = {
    "Jumpscares": {"include_genres": ["Horror"]},
    "Gore": {"include_genres": ["Horror"]},
    "Terror psicológico": {"include_genres": ["Horror", "Thriller"]},
    "Temáticas oscuras": {"include_genres": ["Crime", "Thriller"]},
    "Ritmo muy lento": {"min_popularity": 20},
    "Películas +3h": {"max_runtime": 180},
    "Animación": {"include_genres": ["Animation"]},
    "Documentales": {"include_genres": ["Documentary"]},
    "Musicales": {"include_genres": ["Music"]},
    "Contenido familiar": {"include_genres": ["Family"]},
    "Cine de superhéroes": {"exclude_keywords": ["superhero", "marvel", "dc comics"]},
}
TAG_WHITELIST = set(TAG_FILTERS.keys())

# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class TagsRequest(BaseModel):
    avoided: conlist(constr(max_length=40), max_length=30)

class RateRequest(BaseModel):
    tmdb_id: int
    signal: constr(max_length=10)  # "favorite" | "positive" | "neutral" | "negative" — enforced via SIGNAL_TO_RATING


class OnboardingMovie(BaseModel):
    tmdb_id: int
    title: str
    year: Optional[int] = None
    poster_path: Optional[str] = None
    overview: Optional[str] = None
    genres: Optional[List[str]] = None
    vote_average: Optional[float] = None
    vote_count: Optional[int] = None
    runtime: Optional[int] = None
    original_language: Optional[str] = None
    vectorbox_score: Optional[float] = None
    title_es: Optional[str] = None
    overview_es: Optional[str] = None


def _apply_diversity_filters(candidates: List[Movie], limit: int) -> List[Movie]:
    """Apply diversity caps: max 2 per genre and max 2 per decade across candidates."""
    selected = []
    genre_counts: Dict[str, int] = {}
    decade_counts: Dict[int, int] = {}
    
    for movie in candidates:
        if len(selected) >= limit:
            break
        
        # Check genre cap (max 2 per genre)
        movie_genres = movie.genres or []
        genre_ok = all(genre_counts.get(g, 0) < 2 for g in movie_genres)
        
        # Check decade cap (max 2 per decade)
        decade = (movie.year // 10 * 10) if movie.year else 0
        decade_ok = decade_counts.get(decade, 0) < 2
        
        if genre_ok and decade_ok:
            selected.append(movie)
            for g in movie_genres:
                genre_counts[g] = genre_counts.get(g, 0) + 1
            decade_counts[decade] = decade_counts.get(decade, 0) + 1
    
    return selected

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SIGNAL_TO_RATING = {
    # 4-signal cold-start scale: "positive" -> 4.0; only explicit "favorite" hits 5.0 + is_liked.
    "favorite": 5.0,
    "positive": 4.0,
    "neutral": 3.0,
    "negative": 1.5,
}


def _movie_to_dict(movie: Movie) -> dict:
    return OnboardingMovie(
        tmdb_id=movie.tmdb_id,
        title=movie.title,
        year=movie.year,
        poster_path=movie.poster_path,
        overview=movie.overview,
        genres=movie.genres,
        vote_average=movie.vote_average,
        vote_count=movie.vote_count,
        runtime=movie.runtime,
        original_language=movie.original_language,
        vectorbox_score=movie.vectorbox_score,
        title_es=movie.title_es,
        overview_es=movie.overview_es,
    ).model_dump()


def _apply_tag_exclude_filters(query, avoided_tags: List[str]):
    """Translate avoided tags into WHERE-NOT SQL clauses."""
    from services.recommendation_engine import runtime_at_most

    logger.info(f"[Onboarding] Applying tag filters. Avoided: {avoided_tags}")
    for tag in avoided_tags:
        config = TAG_FILTERS.get(tag, {})
        genres_to_exclude = config.get("exclude_genres") or config.get("include_genres", [])
        if genres_to_exclude:
            query = query.where(
                ~Movie.genres.op('&&')(cast(genres_to_exclude, ARRAY(String)))
            )
        if config.get("exclude_keywords"):
            query = query.where(
                or_(
                    Movie.keywords.is_(None),
                    ~Movie.keywords.op('&&')(cast(config["exclude_keywords"], ARRAY(String))),
                )
            )
        if config.get("max_runtime"):
            query = query.where(runtime_at_most(config["max_runtime"]))
        if config.get("min_popularity"):
            query = query.where(Movie.popularity >= config["min_popularity"])
    return query


# ---------------------------------------------------------------------------
# GET /movies — 15 diverse films for the carousel (optional auth)
# ---------------------------------------------------------------------------

async def _query_onboarding_pool(
    db: AsyncSession,
    exclude_ids: set[int],
    avoided_tags: List[str],
    limit: int,
    order_col,
) -> list[Movie]:
    """Query the shared quality-gated onboarding movie pool."""
    q = (
        select(Movie)
        .where(*movie_quality_gate())
        .where(Movie.vote_count >= 500)
        .where(Movie.vectorbox_score >= 55)
        .where(Movie.poster_path.isnot(None))
    )
    if exclude_ids:
        q = q.where(Movie.tmdb_id.notin_(exclude_ids))
    if avoided_tags:
        q = _apply_tag_exclude_filters(q, avoided_tags)
    return (await db.execute(q.order_by(order_col).limit(limit))).scalars().all()


async def _fetch_pole_movie(
    db: AsyncSession,
    pole_config: dict,
    exclude_ids: set[int],
    avoided_tags: List[str],
) -> Optional[Movie]:
    """Pick a random top candidate for one diversity pole."""
    q = (
        select(Movie)
        .where(*movie_quality_gate())
        .where(Movie.vectorbox_score >= 55)
        .where(Movie.poster_path.isnot(None))
    )
    if pole_config.get("genres"):
        q = q.where(Movie.genres.overlap(cast(pole_config["genres"], ARRAY(String))))
    filters = pole_config.get("filters", {})
    if filters.get("min_vote_count"):
        q = q.where(Movie.vote_count >= filters["min_vote_count"])
    if filters.get("max_popularity") is not None:
        q = q.where(Movie.popularity <= filters["max_popularity"])
    if filters.get("min_popularity") is not None:
        q = q.where(Movie.popularity >= filters["min_popularity"])
    if filters.get("original_language_not_en"):
        q = q.where(Movie.original_language != "en")
    if exclude_ids:
        q = q.where(Movie.tmdb_id.notin_(exclude_ids))
    if avoided_tags:
        q = _apply_tag_exclude_filters(q, avoided_tags)
    candidates = (await db.execute(q.order_by(desc(Movie.vectorbox_score).nulls_last()).limit(5))).scalars().all()
    return random.choice(candidates) if candidates else None


@router.get("/movies")
@limiter.limit("30/minute")
async def get_onboarding_movies(
    request: Request,
    avoided_tags: str = "",
    page: int = Query(1, ge=1, le=200),
    exclude_ids: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
):
    """Return 15 diverse movies for the onboarding carousel (5 pole picks + 10 pool picks on page 1)."""
    rated_movie_ids: set[int] = set()
    tag_prefs: dict = {}
    if current_user:
        rated_movie_ids = await get_rated_tmdb_ids(db, current_user.user_id)
        tag_prefs = (await db.execute(select(User.tag_preferences).where(User.id == current_user.user_id))).scalar_one_or_none() or {}

    if current_user and tag_prefs:
        avoided_tags_list = tag_prefs.get("avoided", [])
    else:
        avoided_tags_list = [t.strip() for t in avoided_tags.split(",") if t.strip()] if avoided_tags else []

    if page > 1:
        shown_ids: list[int] = []
        if exclude_ids:
            raw_parts = [x.strip() for x in exclude_ids.split(",") if x.strip()]
            if len(raw_parts) > 500:
                raise HTTPException(status_code=400, detail="Too many exclude_ids (max 500)")
            try:
                shown_ids = [int(x) for x in raw_parts]
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid exclude_ids parameter")

        candidates = await _query_onboarding_pool(
            db, set(shown_ids) | rated_movie_ids, avoided_tags_list, 100, desc(Movie.popularity).nullslast()
        )
        return [_movie_to_dict(m) for m in _apply_diversity_filters(candidates, limit=15)]

    pole_movies: list[Movie] = []
    pole_tmdb_ids: set[int] = set()
    for pole_config in GENRE_POLES.values():
        chosen = await _fetch_pole_movie(db, pole_config, rated_movie_ids | pole_tmdb_ids, avoided_tags_list)
        if chosen:
            pole_movies.append(chosen)
            pole_tmdb_ids.add(chosen.tmdb_id)

    pool_candidates = await _query_onboarding_pool(
        db, pole_tmdb_ids | rated_movie_ids, avoided_tags_list, 80, desc(Movie.vectorbox_score).nulls_last()
    )
    return [_movie_to_dict(m) for m in (pole_movies + _apply_diversity_filters(pool_candidates, limit=10))]


# ---------------------------------------------------------------------------
# GET /search — Public title search for the carousel modal (no auth)
# ---------------------------------------------------------------------------

@router.get("/search")
@limiter.limit("30/minute")
async def search_onboarding_movies(
    request: Request,
    q: str = Query(..., min_length=1, max_length=140),
    db: AsyncSession = Depends(get_db),
):
    """Public DB-only accent/punctuation-folded title search for the onboarding modal."""
    needle = normalize_needle(q)
    if len(needle) < 2:
        return []

    result = await db.execute(
        select(Movie)
        .where(or_(*(
            match_expression(col).contains(needle)
            for col in (Movie.title, Movie.title_es, Movie.original_title)
        )))
        .where(Movie.poster_path.isnot(None))
        .where(Movie.vectorbox_score.isnot(None))
        .order_by(desc(Movie.vote_count))
        .limit(8)
    )
    return [_movie_to_dict(m) for m in result.scalars().all()]


# ---------------------------------------------------------------------------
# POST /init-session — Create/resume anonymous user (TASK 2)
# ---------------------------------------------------------------------------

@router.post("/init-session")
@limiter.limit("30/minute")
async def init_session(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    anon_user: Optional[User] = Depends(get_anonymous_user),
    current_user: Optional[TokenResponse] = Depends(get_optional_current_user),
    redis=Depends(get_redis),
):
    """Idempotent guest session initializer (no-op for Clerk-authenticated users)."""
    if current_user is not None:
        return {"user_id": current_user.user_id, "is_anonymous": False, "ratings_count": 0}

    if anon_user is not None:
        # Re-sign cookie on each active visit so the 30-day window slides forward.
        anon_user.last_active_at = datetime.now(timezone.utc)
        await db.commit()
        _set_anon_cookie(response, anon_user.id)
        return {"user_id": anon_user.id, "is_anonymous": True, "ratings_count": anon_user.onboarding_ratings_count}

    user = User(username=f"guest_{uuid.uuid4().hex[:8]}", is_anonymous=True, last_active_at=datetime.now(timezone.utc))
    db.add(user)
    await db.commit()
    await db.refresh(user)
    # Count only newly minted guest sessions (not page mounts or authed users).
    await metrics.bump(redis, "landing.cta.profile")
    _set_anon_cookie(response, user.id)
    logger.info(f"[init-session] Created anonymous user id={user.id} username={user.username}")
    return {"user_id": user.id, "is_anonymous": True, "ratings_count": 0}


def _set_anon_cookie(response: Response, user_id: int) -> None:
    """Sign and set SameSite=Strict guest cookie (must match auth._clear_anon_cookie)."""
    response.set_cookie(
        key=ANON_COOKIE_NAME, value=sign_anon_session(user_id), httponly=True,
        samesite="strict", secure=IS_PRODUCTION, max_age=ANON_SESSION_MAX_AGE, path="/",
    )


# ---------------------------------------------------------------------------
# POST /rate — Save a single carousel rating to DB (TASK 3)
# ---------------------------------------------------------------------------

@router.post("/rate")
@limiter.limit("60/minute")
async def rate_movie(
    request: Request,
    body: RateRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    qdrant: QdrantService = Depends(get_qdrant_service),
):
    """
    Save a single onboarding rating to DB. Works for both authenticated and
    anonymous users. Called on each carousel swipe instead of localStorage.
    """
    user_id = current_user.user_id

    if body.signal not in SIGNAL_TO_RATING:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid signal: {body.signal}. Must be favorite, positive, neutral, or negative.",
        )

    rating_value = SIGNAL_TO_RATING[body.signal]
    movie = await get_movie_by_tmdb_or_404(db, body.tmdb_id, detail=f"Movie tmdb_id={body.tmdb_id} not found in DB")

    # watch_count=0 marks web-origin rows; atomic upsert avoids races; xmax=0 detects fresh inserts.
    is_favorite = body.signal == "favorite"
    upsert = (
        pg_insert(UserRating)
        .values(
            user_id=user_id, movie_id=movie.id, rating=rating_value,
            is_watched=True, is_liked=is_favorite, watch_count=0, source="app",
        )
        .on_conflict_do_update(
            index_elements=[UserRating.user_id, UserRating.movie_id],
            set_={
                "rating": rating_value, "is_watched": True, "is_rejected": False,
                "is_liked": or_(UserRating.is_liked, is_favorite),
            },
        )
        .returning(literal_column("(xmax = 0)"))
    )
    was_new_rating = (await db.execute(upsert)).scalar_one()
    await db.flush()

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user:
        new_count = await count_real_onboarding_ratings(db, user_id)
        user.onboarding_ratings_count = new_count
        if new_count >= ONBOARDING_THRESHOLD:
            user.onboarding_completed = True
    await db.commit()
    background_tasks.add_task(_invalidate_after_rate, user_id)

    # Trigger clustering when enough ratings accumulate
    final_count = user.onboarding_ratings_count if user else 0
    if final_count >= 5 and was_new_rating:
        background_tasks.add_task(_cluster_after_rating, user_id, final_count, qdrant)

    return {
        "status": "ok",
        "tmdb_id": body.tmdb_id,
        "signal": body.signal,
        "ratings_count": final_count,
    }


async def _cluster_after_rating(uid: int, count: int, qdrant: QdrantService) -> None:
    """Rebuild the clusters once per burst of ratings: only the last one does the work."""
    from services.clustering_service import ClusteringService
    await asyncio.sleep(1)
    async with AsyncSessionLocal() as session:
        try:
            if await count_real_onboarding_ratings(session, uid) > count:
                return  # a newer rating has its own task, and sees more films
            await ClusteringService(qdrant=qdrant).create_user_clusters(uid, session, groq_client=None)
        except Exception as e:
            logger.error(f"[rate] Clustering failed for user {uid}: {e}")
    await _invalidate_after_rate(uid)


async def _invalidate_after_rate(uid: int) -> None:
    """Sweep the user's feed + signal caches after a carousel rate or undo."""
    from services.cache_service import invalidate_user_cache
    await invalidate_user_cache(uid)


async def remove_carousel_rating(db: AsyncSession, user_id: int, tmdb_id: int) -> int:
    """Undo one carousel rating (only deletes watch_count=0 app rows)."""
    # Only remove carousel-written rows (watch_count=0); never delete Letterboxd imports.
    movie_id = select(Movie.id).where(Movie.tmdb_id == tmdb_id).scalar_subquery()
    mine = (UserRating.user_id == user_id, UserRating.movie_id == movie_id, UserRating.watch_count == 0)
    # A film already on the watchlist (rated from the search modal) goes back to just that.
    await db.execute(
        update(UserRating).where(*mine, UserRating.is_watchlist.is_(True))
        .values(rating=None, is_watched=False, is_liked=False)
    )
    await db.execute(delete(UserRating).where(*mine, UserRating.is_watchlist.isnot(True)))
    count = await count_real_onboarding_ratings(db, user_id)
    user = await db.get(User, user_id)
    if user is not None:
        user.onboarding_ratings_count = count
    return count


@router.delete("/rate/{tmdb_id}")
@limiter.limit("60/minute")
async def unrate_movie(
    request: Request,
    tmdb_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
):
    """Undo a carousel rating (the carousel's ← / undo). Idempotent."""
    count = await remove_carousel_rating(db, current_user.user_id, tmdb_id)
    await db.commit()
    background_tasks.add_task(_invalidate_after_rate, current_user.user_id)
    return {"status": "ok", "tmdb_id": tmdb_id, "ratings_count": count}


# ---------------------------------------------------------------------------
# POST /tags — Save tag preferences (Settings UI)
# ---------------------------------------------------------------------------

@router.post("/tags")
@limiter.limit("30/minute")
async def save_tags(
    request: Request,
    body: TagsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
):
    """Save content tag preferences (used by Settings UI and guest /onboarding/tags)."""
    # Validate against whitelist
    unknown_avoided = set(body.avoided) - TAG_WHITELIST
    if unknown_avoided:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown tags: {unknown_avoided}",
        )

    user = await get_user_or_404(db, current_user.user_id)
    user.tag_preferences = {"avoided": body.avoided}
    await db.commit()
    return {"status": "ok"}


@router.get("/status")
@limiter.limit("60/minute")
async def get_onboarding_status(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
):
    """Return onboarding state for the current user (authenticated or anonymous)."""
    user = await get_user_or_404(db, current_user.user_id)
    return {
        "ratings_count": user.onboarding_ratings_count,
        "completed": user.onboarding_completed,
        "tags_set": user.tag_preferences is not None,
        "tag_preferences": user.tag_preferences,
    }
