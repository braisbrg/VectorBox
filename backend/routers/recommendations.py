from fastapi import APIRouter, Depends, HTTPException, Query, Request, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, desc, func, or_, select
from typing import List, Literal, Optional, Dict
import random
import logging

from config import get_db
from sqlalchemy.dialects.postgresql import insert as pg_insert
from models.database import MovieAvailability, UserRating, Movie
from models.schemas import (
    FeedResponse,
    FeedSection,
    FeedItem,
    FilteredSearchRequest
)
from services.explain_service import (
    build_vector_space,
    build_why_explanation,
    space_queries as _space_queries,
    why_library_query as _why_library_query,
)
from services.mood_axes import QUADRANTS
from services.movie_factory import upcoming_release
from services.tmdb_client import TMDBClient
from services.qdrant_service import QdrantService
from services.feed_service import FeedService
from services.provider_service import ProviderService, es_ruido, provider_names
from services.recommendation_engine import runtime_at_most
from services.cache_service import get_shared_redis, scan_and_delete
from services.user_library import get_excluded_movie_ids, get_movie_by_tmdb_or_404, hydrate_feed_items
from dependencies import get_tmdb_client, get_qdrant_service, get_current_user, get_current_or_anonymous_user, get_embedding_service, get_redis
from limiter import limiter
from models.schemas import TokenResponse
from services.embedding_service import EmbeddingService

router = APIRouter(
    tags=["recommendations"]
)

logger = logging.getLogger(__name__)


async def _invalidate_user_feed_cache(user_id: int) -> None:
    """Sweep section, signal, and rotation cache keys for a user."""
    from services.cache_service import invalidate_user_cache
    await invalidate_user_cache(user_id)

@router.post("/feed/filtered", response_model=FeedResponse)
@limiter.limit("20/minute")
async def filtered_feed(
    # slowapi needs the starlette Request named `request`.
    request: Request,
    payload: FilteredSearchRequest,
    # Anon-friendly (guest /explore rail), same as GET /feed.
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service),
    redis=Depends(get_redis),
    background_tasks: BackgroundTasks = None,
):
    """F8: rail EXECUTE_QUERY as a SECTIONED feed. Runs all feed rows with the
    filter applied at each section's source where supported, then post-filters
    and applies row caps after deduplication."""
    qf: Dict = {}
    if payload.year_min:
        qf["year_min"] = payload.year_min
    if payload.year_max:
        qf["year_max"] = payload.year_max
    if payload.max_runtime:
        qf["max_runtime"] = payload.max_runtime
    if payload.genres:
        qf["include_genres"] = payload.genres
    if payload.min_score:
        qf["min_vectorbox_score"] = payload.min_score
    if payload.mood:
        if payload.mood not in QUADRANTS:
            raise HTTPException(
                status_code=400,
                detail=f"unknown mood: {payload.mood}. one of {sorted(QUADRANTS)}",
            )
        qf.update(QUADRANTS[payload.mood])

    try:
        feed_service = FeedService(qdrant=qdrant, embedding_service=embedding)
        return await feed_service.get_main_feed(
            user_id=current_user.user_id,
            country_code=payload.country_code or "ES",
            streaming_providers=[],
            tmdb=tmdb,
            qdrant=qdrant,
            background_tasks=background_tasks,
            redis_client=redis,
            filters=qf or None,
            provider_filter=payload.providers or None,
            only_watchlist=payload.watchlist,
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        logger.error(f"Filtered feed generation failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate filtered feed")


@router.get("/why/{tmdb_id}")
@limiter.limit("30/minute")
async def why_this_film(
    request: Request,
    tmdb_id: int,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    qdrant: QdrantService = Depends(get_qdrant_service),
):
    """Recommendation-legibility breakdown for one film vs the current user."""
    from models.database import User
    user_min_vbs = None
    try:
        raw_min = await db.scalar(select(User.min_vbs).where(User.id == current_user.user_id))
        if isinstance(raw_min, int) and not isinstance(raw_min, bool):
            user_min_vbs = raw_min
    except Exception:
        user_min_vbs = None
    return await build_why_explanation(
        current_user.user_id, tmdb_id, db, qdrant, user_min_vbs=user_min_vbs
    )


@router.get("/space")
@limiter.limit("10/minute")
async def vector_space(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    qdrant: QdrantService = Depends(get_qdrant_service),
):
    """2-D projection of the user's taste map for the /space canvas."""
    return await build_vector_space(current_user.user_id, db, qdrant)


@router.get("/feed", response_model=FeedResponse)
@limiter.limit("20/minute")
async def get_feed(
    request: Request,
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    scope: str = "global",
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    streaming_providers: str = "",
    force_refresh: bool = False,
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service),
    redis=Depends(get_redis),
    background_tasks: BackgroundTasks = None
):
    """
    Get Netflix-style multi-strategy recommendation feed.
    """
    user_id = current_user.user_id

    try:
        provider_ids = _parse_provider_ids(streaming_providers)
        
        feed_service = FeedService(qdrant=qdrant, embedding_service=embedding)
        # `scope=watchlist` applies watchlist as a filter on the full feed rather than separate ORDER BYs.
        return await feed_service.get_main_feed(
            user_id=user_id,
            country_code=country_code,
            streaming_providers=provider_ids,
            tmdb=tmdb,
            qdrant=qdrant,
            background_tasks=background_tasks,
            redis_client=redis,
            only_watchlist=(scope == "watchlist"),
            force_refresh=force_refresh,
        )
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        logger.error(f"Feed generation failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate feed")


def _parse_provider_ids(raw: str | None) -> list[int]:
    if not raw:
        return []
    out: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if not (token.isascii() and token.isdigit()):
            raise HTTPException(status_code=400, detail=f"Invalid provider ID: {token!r}")
        out.append(int(token))
    return out


def _watchlist_where(user_id: int, include_watched: bool = False) -> list:
    clauses = [UserRating.user_id == user_id, UserRating.is_watchlist.is_(True)]
    if not include_watched:
        clauses.append(UserRating.is_watched.is_(False))
    return clauses


@router.get("/watchlist/random")
@limiter.limit("30/minute")
async def watchlist_roulette(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service),
):
    """Pick one random unwatched film from the user's watchlist as a FeedItem."""
    movie = (await db.execute(
        select(Movie).join(UserRating, Movie.id == UserRating.movie_id)
        .where(*_watchlist_where(current_user.user_id)).order_by(func.random()).limit(1)
    )).scalars().first()
    if not movie:
        raise HTTPException(status_code=404, detail="Watchlist is empty")
    items = await hydrate_feed_items(FeedService(qdrant=qdrant, embedding_service=embedding).engine, [movie], country_code, tmdb, provider_service=ProviderService(db, tmdb))
    return items[0]


@router.get("/watchlist/ids", response_model=List[int])
@limiter.limit("60/minute")
async def get_watchlist_ids(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """TMDB ids of every saved film: tells each card whether it is already on the list."""
    return list((await db.execute(
        select(Movie.tmdb_id).join(UserRating, Movie.id == UserRating.movie_id)
        .where(*_watchlist_where(current_user.user_id, include_watched=True))
    )).scalars().all())


@router.get("/watchlist/index")
@limiter.limit("30/minute")
async def get_watchlist_index(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    include_watched: bool = False,
    db: AsyncSession = Depends(get_db),
):
    """Lightweight watchlist index from Postgres only (zero TMDB calls) for instant client search."""
    rows = (await db.execute(
        select(Movie, UserRating.is_watched, MovieAvailability.providers)
        .join(UserRating, Movie.id == UserRating.movie_id)
        .outerjoin(MovieAvailability, (MovieAvailability.movie_id == Movie.id) & (MovieAvailability.country_code == country_code.upper()))
        .where(*_watchlist_where(current_user.user_id, include_watched))
        .order_by(UserRating.watchlist_rank.asc().nulls_last(), Movie.id.desc()).limit(2000)
    )).all()
    items = []
    for m, is_watched, provs in rows:
        clean_provs = [p for p in (provs or []) if not es_ruido(p.get("provider_name"))]
        items.append({
            "id": m.tmdb_id, "title": m.title, "title_es": m.title_es, "year": m.year, "runtime": m.runtime,
            "genres": m.genres or [], "directors": m.directors or [], "poster_url": m.poster_path,
            "vectorbox_score": m.vectorbox_score, "streaming_providers": provider_names(clean_provs),
            "streaming_provider_ids": [p["provider_id"] for p in clean_provs if p.get("provider_id") is not None],
            "is_watched": bool(is_watched), "overview": m.overview, "overview_es": m.overview_es,
            "contributors": [r] if (r := upcoming_release(m, country_code)) else [],
        })
    return {"items": items}


@router.get("/watchlist")
@limiter.limit("20/minute")
async def get_watchlist(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    page: int = Query(1, ge=1, le=1000),
    limit: int = Query(20, ge=1, le=100),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    sort_by: str = "date_added",
    lang: Literal["en", "es"] = Query("en"),
    runtime_min: Optional[int] = None,
    runtime_max: Optional[int] = None,
    year_min: Optional[int] = None,
    year_max: Optional[int] = None,
    genres: Optional[str] = None,
    min_rating: Optional[float] = None,
    streaming_providers: Optional[str] = None,
    include_watched: bool = False,
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service)
):
    """Get filtered watchlist items for grid view."""
    feed_service = FeedService(qdrant=qdrant, embedding_service=embedding)
    watch_filters = _watchlist_where(current_user.user_id, include_watched)
    stmt = select(Movie).join(UserRating, Movie.id == UserRating.movie_id).where(*watch_filters)
    if runtime_min: stmt = stmt.where(Movie.runtime >= runtime_min)
    if runtime_max: stmt = stmt.where(runtime_at_most(runtime_max))
    if year_min: stmt = stmt.where(Movie.year >= year_min)
    if year_max: stmt = stmt.where(Movie.year <= year_max)
    if min_rating: stmt = stmt.where(Movie.vectorbox_score >= min_rating)
    if genres:
        stmt = stmt.where(Movie.genres.overlap([g.strip() for g in genres.split(",")]))
    if sort_by == "date_added":
        stmt = stmt.order_by(UserRating.watchlist_rank.asc().nulls_last(), Movie.id.desc())
    elif sort_by == "title":
        shown_title = func.coalesce(func.nullif(Movie.title_es, ""), Movie.title) if lang == "es" else Movie.title
        stmt = stmt.order_by(func.lower(shown_title), Movie.id)
    elif sort_by == "rating":
        stmt = stmt.order_by(Movie.vectorbox_score.desc().nulls_last())

    provider_service = ProviderService(db, tmdb)
    if provider_ids := _parse_provider_ids(streaming_providers):
        from services.recommendation_engine import available_on
        stmt = stmt.where(available_on(provider_ids, (country_code or "ES").upper()))

    total_items = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    paginated_movies = (await db.execute(stmt.limit(limit).offset((page - 1) * limit))).scalars().all()
    providers_map = await provider_service.get_providers_batch([m.id for m in paginated_movies], country_code)
    final_items = await hydrate_feed_items(feed_service.engine, paginated_movies, country_code, tmdb, provider_service=provider_service, providers_map=providers_map)
    stats_row = (await db.execute(
        select(func.coalesce(func.sum(Movie.runtime), 0), func.count(), func.count().filter(Movie.is_upcoming.is_(True)))
        .select_from(Movie).join(UserRating, Movie.id == UserRating.movie_id).where(*watch_filters)
    )).first()
    stats = {"total_runtime_min": int(stats_row[0] or 0), "total_films": int(stats_row[1] or 0), "upcoming": int(stats_row[2] or 0)}
    return {"items": final_items, "total": total_items, "page": page, "limit": limit, "stats": stats}


@router.get("/random-row", response_model=FeedSection)
@limiter.limit("20/minute")
async def get_random_row(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    scope: str = "global",
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service)
):
    """Get a fresh set of random recommendations (Reroll functionality)."""
    user_id = current_user.user_id
    feed_service = FeedService(qdrant=qdrant, embedding_service=embedding)
    try:
        if scope == "watchlist":
            wl_ids = (await db.execute(select(Movie.id).join(UserRating, Movie.id == UserRating.movie_id).where(*_watchlist_where(user_id)))).scalars().all()
            if not wl_ids:
                raise HTTPException(status_code=404, detail="Watchlist empty")
            picked_ids = random.sample(list(wl_ids), min(10, len(wl_ids)))
            selected = (await db.execute(select(Movie).where(Movie.id.in_(picked_ids)))).scalars().all()
            items = await hydrate_feed_items(feed_service.engine, selected, country_code, tmdb, provider_service=ProviderService(db, tmdb))
            return FeedSection(id="random_watchlist", title="Shuffle: From Your Watchlist", type="watchlist_random", items=items)
        from services.feed_service import get_cached_feed_tmdb_ids
        seen_ids = await get_cached_feed_tmdb_ids(user_id)
        prov_svc = ProviderService(db, tmdb)
        section = (
            await feed_service.get_wildcard_section(user_id, db, tmdb, seen_ids, country_code, provider_service=prov_svc)
            or await feed_service.get_random_recommendations_section(user_id, db, tmdb, seen_ids, country_code, provider_service=prov_svc)
        )
        if not section:
            raise HTTPException(status_code=404, detail="Could not generate wildcard recommendations")
        return section
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Random row failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate random recommendations")


@router.get("/hidden-gems", response_model=FeedSection)
@limiter.limit("20/minute")
async def get_hidden_gems_row(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
    country_code: str = Query("ES", pattern=r"^[A-Za-z]{2}$"),
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    embedding: EmbeddingService = Depends(get_embedding_service)
):
    """Get a fresh set of hidden gems (Reroll functionality)."""
    user_id = current_user.user_id
    feed_service = FeedService(qdrant=qdrant, embedding_service=embedding)
    try:
        from services.feed_service import get_cached_feed_tmdb_ids
        from services.recommendation_engine import SIGNAL_C_MAX_VOTES, movie_quality_gate, _get_signal_c_thresholds
        user_movie_count = (await db.execute(select(func.count(UserRating.id)).where(UserRating.user_id == user_id, UserRating.is_watched.is_(True)))).scalar() or 0
        thresholds = _get_signal_c_thresholds(user_movie_count)
        excluded_internal_ids = await get_excluded_movie_ids(db, user_id)
        feed_tmdb_ids = await get_cached_feed_tmdb_ids(user_id)
        pool = (await db.execute(
            select(Movie).where(
                *movie_quality_gate(), Movie.has_enriched_embedding.is_(True),
                Movie.vectorbox_score >= thresholds["min_score"], Movie.imdb_vote_count <= SIGNAL_C_MAX_VOTES,
                Movie.vote_count >= thresholds["min_votes"],
                Movie.id.notin_(excluded_internal_ids) if excluded_internal_ids else True,
                Movie.tmdb_id.notin_(feed_tmdb_ids) if feed_tmdb_ids else True,
            ).order_by(desc(Movie.vectorbox_score)).limit(200)
        )).scalars().all()
        if not pool:
            raise HTTPException(status_code=404, detail="No hidden gems found")
        items = await hydrate_feed_items(feed_service.engine, random.sample(pool, min(10, len(pool))), country_code, tmdb, provider_service=ProviderService(db, tmdb))
        return FeedSection(id="hidden_gems", title="Hidden Gems", items=items)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Hidden gems failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate hidden gems")


async def _execute_flag_upsert(
    db: AsyncSession,
    background_tasks: BackgroundTasks,
    user_id: int,
    stmt,
) -> None:
    """Execute an atomic UserRating upsert and schedule background feed cache invalidation."""
    await db.execute(stmt)
    await db.commit()
    background_tasks.add_task(_invalidate_user_feed_cache, user_id)


@router.post("/reject/{tmdb_id}")
@limiter.limit("60/minute")
async def reject_movie(
    request: Request,
    tmdb_id: int,
    background_tasks: BackgroundTasks,
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    db: AsyncSession = Depends(get_db),
):
    """Mark a movie as 'Not Interested'."""
    movie = await get_movie_by_tmdb_or_404(db, tmdb_id)
    stmt = pg_insert(UserRating).values(
        user_id=current_user.user_id,
        movie_id=movie.id,
        is_rejected=True,
        is_watched=False,
        is_watchlist=False,
        watch_count=0,
        source="app",
    ).on_conflict_do_update(
        index_elements=[UserRating.user_id, UserRating.movie_id],
        set_={"is_rejected": True, "is_watchlist": False},
    )
    await _execute_flag_upsert(db, background_tasks, current_user.user_id, stmt)
    return {"status": "ok", "tmdb_id": tmdb_id, "rejected": True}


@router.get("/movies/rejected")
async def get_rejected_movies(
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    db: AsyncSession = Depends(get_db),
):
    """List all movies the user has marked as 'Not Interested'."""
    rows = (
        await db.execute(
            select(Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year, Movie.poster_path)
            .join(UserRating, Movie.id == UserRating.movie_id)
            .where(UserRating.user_id == current_user.user_id, UserRating.is_rejected.is_(True))
            .order_by(UserRating.created_at.desc())
        )
    ).all()
    return [
        {"tmdb_id": r.tmdb_id, "title": r.title, "title_es": r.title_es, "year": r.year, "poster_path": r.poster_path}
        for r in rows
    ]


@router.delete("/movies/{tmdb_id}/reject")
@limiter.limit("60/minute")
async def unreject_movie(
    request: Request,
    tmdb_id: int,
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    db: AsyncSession = Depends(get_db),
):
    """Undo a 'Not Interested' rejection."""
    user_id = current_user.user_id
    movie = await get_movie_by_tmdb_or_404(db, tmdb_id)
    existing = (
        await db.execute(select(UserRating).where(UserRating.user_id == user_id, UserRating.movie_id == movie.id))
    ).scalar_one_or_none()
    if not existing or not existing.is_rejected:
        raise HTTPException(status_code=404, detail="Movie is not rejected")
    existing.is_rejected = False
    await db.commit()
    await _invalidate_user_feed_cache(user_id)
    return {"status": "ok", "tmdb_id": tmdb_id, "rejected": False}


@router.post("/movies/{tmdb_id}/watched")
@limiter.limit("60/minute")
async def mark_watched(
    request: Request,
    tmdb_id: int,
    background_tasks: BackgroundTasks,
    current_user: TokenResponse = Depends(get_current_or_anonymous_user),
    db: AsyncSession = Depends(get_db),
):
    """Mark a movie as watched from the web (watch_count=0 sentinel preserves existing watch_count on conflict)."""
    movie = await get_movie_by_tmdb_or_404(db, tmdb_id)
    is_fresh_web_watch = (
        UserRating.is_watched.is_(False)
        & UserRating.rating.is_(None)
        & UserRating.watched_date.is_(None)
    )
    stmt = pg_insert(UserRating).values(
        user_id=current_user.user_id, movie_id=movie.id, is_watched=True, watch_count=0, source="app", is_rejected=False
    ).on_conflict_do_update(
        index_elements=[UserRating.user_id, UserRating.movie_id],
        set_={
            "is_watched": True,
            "is_rejected": False,
            "watch_count": case((is_fresh_web_watch, 0), else_=UserRating.watch_count),
            "source": case((is_fresh_web_watch, "app"), else_=UserRating.source),
        },
    )
    await _execute_flag_upsert(db, background_tasks, current_user.user_id, stmt)
    return {"status": "ok", "tmdb_id": tmdb_id, "watched": True}


def _web_watches_query(user_id: int, *, ascending: bool):
    """Films marked watched on VectorBox (watch_count=0 or source='app')."""
    order = UserRating.created_at.asc() if ascending else UserRating.created_at.desc()
    return (
        select(
            Movie.tmdb_id, Movie.title, Movie.title_es, Movie.year,
            Movie.letterboxd_uri, Movie.poster_path,
        )
        .join(UserRating, Movie.id == UserRating.movie_id)
        .where(UserRating.user_id == user_id)
        .where(UserRating.is_watched.is_(True))
        .where(or_(UserRating.watch_count == 0, UserRating.source == "app"))
        .order_by(order)
    )


@router.get("/movies/watched-on-web")
async def list_web_watches(
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """F-22: list films the user marked as watched directly on VectorBox.
    These never made it to Letterboxd because we can't write there; the UI
    uses this for manual reconciliation or to trigger the CSV export."""
    rows = (await db.execute(_web_watches_query(current_user.user_id, ascending=False))).all()
    return [
        {
            "tmdb_id": r.tmdb_id,
            "title": r.title,
            "title_es": r.title_es,
            "year": r.year,
            "letterboxd_uri": r.letterboxd_uri,
            "poster_path": r.poster_path,
        }
        for r in rows
    ]


def _csv_safe(value) -> str:
    """Prefix leading formula chars with `'` to block spreadsheet formula injection."""
    s = "" if value is None else str(value)
    return ("'" + s) if (s and s[0] in ("=", "+", "-", "@", "\t", "\r")) else s


@router.get("/movies/watched-on-web.csv")
async def export_web_watches_csv(
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Export web-marked watches as Letterboxd CSV (omits WatchedDate since created_at != watch date)."""
    import csv
    import io
    from fastapi.responses import StreamingResponse

    user_id = current_user.user_id
    rows = (await db.execute(_web_watches_query(user_id, ascending=True))).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Letterboxd URI", "Title", "Year"])
    for r in rows:
        writer.writerow([
            _csv_safe(r.letterboxd_uri),
            _csv_safe(r.title),
            _csv_safe(r.year),
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="vectorbox-web-watches-{user_id}.csv"'
        },
    )


@router.post("/feed/reroll-cluster")
@limiter.limit("10/minute")
async def reroll_cluster(
    request: Request,
    current_user: TokenResponse = Depends(get_current_user),
):
    """Advance niche_theme_rotation and invalidate niche_picks cache."""
    user_id = current_user.user_id
    deleted = 0
    try:
        from services.feed_service import FEED_CACHE_VERSION
        from services.recommendation_engine import GLOBAL_THEMES
        r = get_shared_redis()
        rotation_key = f"niche_theme_rotation:{FEED_CACHE_VERSION}:{user_id}"
        current = await r.get(rotation_key)
        n_themes = len(GLOBAL_THEMES)
        next_index = ((int(current) + 1) if current is not None else 1) % n_themes
        await r.setex(rotation_key, 60 * 60 * 24 * 7, str(next_index))

        deleted += await scan_and_delete(r, f"section:{FEED_CACHE_VERSION}:{user_id}:niche_picks:*")
        logger.info(
            f"Niche theme reroll user {user_id}: theme → {next_index} "
            f"({GLOBAL_THEMES[next_index]['title']}), deleted {deleted} niche_picks keys"
        )
    except Exception as e:
        logger.warning(f"Niche theme reroll failed: {e}")
        raise HTTPException(status_code=503, detail="Could not change the theme, try again")

    return {"status": "ok", "message": "Niche theme will rotate on next feed load"}

