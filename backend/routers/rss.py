from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request
from sqlalchemy import select, func, or_
from typing import List, Dict
from pydantic import BaseModel, Field, conlist, constr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import User, Movie, UserRating
from models.schemas import TokenResponse
from services.clustering_service import regroup_if_grown
from services.import_reconcile import stale_movie_ids, untouched_rows
from services.movie_service import MovieService
from services.provider_service import ProviderService, provider_names
from services.rss_service import RSSService
from services.scraper_service import ScraperService
from services.tmdb_client import TMDBClient, _norm_title
from services.qdrant_service import QdrantService
from config import get_db
from dependencies import get_tmdb_client, get_current_user, get_qdrant_service
from limiter import limiter
import logging
import os
import uuid
from difflib import SequenceMatcher
from typing import Optional

logger = logging.getLogger(__name__)


# Two-tier fuzzy watchlist-scrape thresholds (env-tunable via F-34).
_FUZZY_TITLE_RATIO_STRICT = float(os.getenv("WATCHLIST_FUZZY_TITLE_STRICT", "0.95"))
_FUZZY_TITLE_RATIO_MIN = float(os.getenv("WATCHLIST_FUZZY_TITLE_MIN", "0.85"))
_FUZZY_VOTE_COUNT_MIN = int(os.getenv("WATCHLIST_FUZZY_VOTE_MIN", "20"))
_FUZZY_YEAR_TOLERANCE = int(os.getenv("WATCHLIST_FUZZY_YEAR_TOLERANCE", "1"))


def _normalise_for_title_match(text: str) -> str:
    """Lowercase and strip non-alphanumerics for fuzzy title matching."""
    return "".join(ch.lower() for ch in (text or "") if ch.isalnum() or ch.isspace()).strip()


def _accept_fuzzy_match(
    candidate: dict,
    scraped_title: Optional[str],
    scraped_year: Optional[int],
    slug: str,
) -> bool:
    """Two-tier fuzzy gate for TMDB top-1: year tolerance -> title present -> Tier A (>=0.95) or Tier B (>=0.85 & votes>=20)."""
    cand_title = candidate.get("title") or ""
    cand_orig = candidate.get("original_title") or ""
    cand_release = candidate.get("release_date") or ""
    cand_year = int(cand_release[:4]) if len(cand_release) >= 4 and cand_release[:4].isdigit() else None
    cand_votes = candidate.get("vote_count") or 0
    cand_pop = candidate.get("popularity") or 0.0

    # Year (within tolerance, when both available)
    if scraped_year and cand_year and abs(scraped_year - cand_year) > _FUZZY_YEAR_TOLERANCE:
        logger.warning(
            f"[watchlist-fuzzy] REJECT slug={slug!r} reason=year_mismatch "
            f"scraped_year={scraped_year} cand_year={cand_year} cand_title={cand_title!r}"
        )
        return False

    # Title similarity — required gate. If we don't have a scraped title
    # (legacy poster layout), we cannot run the gate.
    if not scraped_title:
        logger.warning(
            f"[watchlist-fuzzy] REJECT slug={slug!r} reason=no_scraped_title "
            f"(legacy poster layout); fuzzy cannot be verified"
        )
        return False

    scraped_norm = _normalise_for_title_match(scraped_title)
    best_ratio = max(
        SequenceMatcher(None, scraped_norm, _normalise_for_title_match(cand_title)).ratio(),
        SequenceMatcher(None, scraped_norm, _normalise_for_title_match(cand_orig)).ratio(),
    )

    if best_ratio >= _FUZZY_TITLE_RATIO_STRICT:
        logger.info(
            f"[watchlist-fuzzy] ACCEPT(strict) slug={slug!r} cand_id={candidate.get('id')} "
            f"cand_title={cand_title!r} year={cand_year} votes={cand_votes} title_ratio={best_ratio:.2f}"
        )
        return True

    if best_ratio < _FUZZY_TITLE_RATIO_MIN:
        logger.warning(
            f"[watchlist-fuzzy] REJECT slug={slug!r} reason=title_drift "
            f"scraped={scraped_title!r} cand={cand_title!r} ratio={best_ratio:.2f}"
        )
        return False

    # Tier B — weak match still requires vote_count floor.
    if cand_votes < _FUZZY_VOTE_COUNT_MIN:
        logger.warning(
            f"[watchlist-fuzzy] REJECT slug={slug!r} reason=weak_title_and_low_votes "
            f"votes={cand_votes} popularity={cand_pop:.3f} cand_title={cand_title!r} ratio={best_ratio:.2f}"
        )
        return False

    logger.info(
        f"[watchlist-fuzzy] ACCEPT(weak) slug={slug!r} cand_id={candidate.get('id')} "
        f"cand_title={cand_title!r} year={cand_year} votes={cand_votes} title_ratio={best_ratio:.2f}"
    )
    return True

router = APIRouter(
    tags=["rss"],
    responses={404: {"description": "Not found"}},
)

class SyncResponse(BaseModel):
    status: str
    stats: Dict[str, int]
    message: str

_GROUP_HANDLE = constr(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._+\-]+$")


class GroupVibeRequest(BaseModel):
    usernames: conlist(_GROUP_HANDLE, min_length=2, max_length=8)
    sources: Optional[Dict[str, str]] = None
    focus: Optional[_GROUP_HANDLE] = None
    max_runtime: Optional[int] = None
    providers: Optional[List[str]] = None
    year_min: Optional[int] = Field(None, ge=1800, le=2100)
    year_max: Optional[int] = Field(None, ge=1800, le=2100)
    country_code: constr(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$") = "ES"
    min_score: Optional[float] = Field(None, ge=0, le=100)

    @field_validator("usernames")
    @classmethod
    def _dedupe_usernames(cls, values: List[str]) -> List[str]:
        seen: set[str] = set()
        out: List[str] = []
        for raw in values:
            handle = raw.strip()
            key = handle.lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(handle)
        if len(out) < 2:
            raise ValueError("Provide at least 2 distinct Letterboxd handles")
        return out

async def _invalidate_feed_cache(user_id: int) -> None:
    """Delete all cached feed keys for this user after RSS sync or upload."""
    from services.cache_service import invalidate_user_cache
    await invalidate_user_cache(user_id)

def _watchlist_settled(last_lb_count: "int | None", lb_total: "int | None") -> bool:
    """Allow early-exit on page 1 when Letterboxd's total did not drop below the baseline."""
    if lb_total is None:
        return True
    return last_lb_count is not None and lb_total >= last_lb_count


def _scrape_was_complete(films_seen: int, lb_total: "int | None") -> bool:
    """Guard removal reconcile against mid-scrape blocks (empty page vs full traversal)."""
    return lb_total is None or films_seen >= lb_total


async def _upsert_watchlist_entry(db: AsyncSession, user_id: int, movie_id: int, lb_rank: int) -> int:
    existing = (
        await db.execute(select(UserRating).where(UserRating.user_id == user_id, UserRating.movie_id == movie_id))
    ).scalars().first()
    if existing:
        existing.watchlist_rank = lb_rank
        if not existing.is_watchlist:
            existing.is_watchlist = True
            return 1
        return 0
    db.add(UserRating(user_id=user_id, movie_id=movie_id, is_watchlist=True, watchlist_rank=lb_rank))
    return 1


async def _demote_from_watchlist(db: AsyncSession, user_id: int, movie_ids) -> int:
    from sqlalchemy import update as sql_update

    if movie_ids:
        await db.execute(
            sql_update(UserRating)
            .where(UserRating.user_id == user_id, UserRating.movie_id.in_(movie_ids))
            .values(is_watchlist=False)
        )
    return len(movie_ids)


async def _reconcile_watchlist_removals(
    db: AsyncSession,
    user_id: int,
    *,
    full_scrape: bool,
    lb_rank: int,
    lb_total: Optional[int],
    resolved_movie_ids: set[int],
    unresolved: list,
) -> int:
    """Demote rows missing from Letterboxd only when a complete full scrape ran."""
    if not full_scrape:
        return 0
    if not _scrape_was_complete(lb_rank, lb_total):
        logger.warning(
            f"[watchlist-reconcile] user_id={user_id} scrape came back SHORT "
            f"({lb_rank}/{lb_total} films — blocked or rate-limited mid-list); skipping reconcile"
        )
        return 0
    if not resolved_movie_ids:
        return 0
    untouched = await untouched_rows(db, user_id, resolved_movie_ids, watchlist_only=True)
    return await _demote_from_watchlist(db, user_id, stale_movie_ids(untouched, unresolved))


async def _resolve_watchlist_tmdb_id(item: dict, scraper: ScraperService, tmdb: TMDBClient) -> Optional[int]:
    from services.cache_service import get_shared_redis
    from services.letterboxd_slug_cache import get_cached_tmdb_id

    film_slug, film_year, film_title = item["film_slug"], item.get("year"), item.get("title")
    cached = await get_cached_tmdb_id(film_slug, get_shared_redis())
    if cached == "MISS":
        return None
    if isinstance(cached, int):
        return cached

    tmdb_id = await scraper.get_tmdb_id(film_slug, film_title, film_year)
    if tmdb_id:
        return tmdb_id
    # If the film page explicitly resolved to non-movie / negative cache ("MISS"), do not overwrite with fuzzy search.
    if await get_cached_tmdb_id(film_slug, get_shared_redis()) == "MISS":
        return None
    if not film_title:
        await scraper.set_resolved_tmdb_id(film_slug, None)
        return None

    candidate = await tmdb.search_movie(film_title, film_year, strict=True)
    tmdb_id = candidate["id"] if candidate and _accept_fuzzy_match(candidate, film_title, film_year, film_slug) else None
    await scraper.set_resolved_tmdb_id(film_slug, tmdb_id)
    return tmdb_id


# shortcut: 4 pages are 200 viewings per sync; older gaps need the ZIP, raise it if readers sync that rarely
MAX_DIARY_PAGES = 4
MAX_UNLOGGED_PER_SYNC = 500  # each may be a new film to fetch from TMDB; the next sync walks the list again for the rest
MAX_WATCHLIST_PAGES = 200


def _film_uri(slug: str) -> str:
    return f"https://letterboxd.com/film/{slug}/"


async def _unseen_diary_viewings(
    db: AsyncSession, user_id: int, username: str, scraper: ScraperService, tmdb: TMDBClient
) -> list[dict]:
    """Diary viewings we lack, oldest first: Letterboxd's RSS stops at the ten latest films."""
    rows = await db.execute(
        select(Movie.tmdb_id, UserRating.watched_date)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
    )
    last_seen = {tmdb_id: watched_date for tmdb_id, watched_date in rows.all()}
    unseen: list[dict] = []
    for page in range(1, MAX_DIARY_PAGES + 1):
        viewings, has_more = await scraper.scrape_diary_page(username, page)
        oldest_is_new = False
        for viewing in viewings:
            tmdb_id = await _resolve_watchlist_tmdb_id(viewing, scraper, tmdb)
            if not tmdb_id:
                continue
            known = last_seen.get(tmdb_id)
            oldest_is_new = known is None or known < viewing["watched_date"]
            if oldest_is_new:
                unseen.append({**viewing, "tmdb_id": tmdb_id, "uri": _film_uri(viewing["film_slug"])})
        if not oldest_is_new or not has_more:
            break
    return unseen[::-1]


async def _watched_count(db: AsyncSession, user_id: int) -> int:
    return await db.scalar(
        select(func.count()).where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
    )


async def _sync_unlogged_films(
    db: AsyncSession, user_id: int, username: str, rss_service: RSSService, scraper: ScraperService, tmdb: TMDBClient,
    just_logged: int,
) -> Optional[dict]:
    """Add the films marked as watched and never logged: neither the RSS nor the diary carries them.

    Only adds: what we already hold as watched keeps its rating and like.
    `just_logged`: films this sync got from the diary. If Letterboxd's total grew by exactly
    those, nothing was marked outside it and the list is not walked.
    """
    from services.cache_service import get_shared_redis

    redis, key = get_shared_redis(), f"rss:films_count:{user_id}"
    known_total = await redis.get(key)
    expected = int(known_total) + just_logged if known_total else None
    films, total = await scraper.scrape_films(username, expected)
    if total is not None and total == expected:
        await redis.set(key, total)
    if not films:
        return None
    rows = (await db.execute(
        select(Movie.tmdb_id, Movie.title, Movie.original_title, Movie.year, Movie.letterboxd_uri)
        .join(UserRating, UserRating.movie_id == Movie.id)
        .where(UserRating.user_id == user_id, UserRating.is_watched.is_(True))
    )).all()
    ids = {row[0] for row in rows}
    uris = {row[4] for row in rows}
    # Same rule as the import: exact normalised title, year within one. It saves a request per film we hold.
    names = {
        (_norm_title(name), year + shift)
        for _, title, original, year, _ in rows if year
        for name in (title, original) if name
        for shift in (-1, 0, 1)
    }
    lacking = []
    for film in films:
        uri = _film_uri(film["film_slug"])
        if uri in uris or (_norm_title(film["title"] or ""), film["year"]) in names:
            continue
        tmdb_id = await _resolve_watchlist_tmdb_id(film, scraper, tmdb)
        if tmdb_id and tmdb_id not in ids:
            lacking.append({**film, "tmdb_id": tmdb_id, "uri": uri})
            if len(lacking) == MAX_UNLOGGED_PER_SYNC:
                break
    stats = await rss_service.sync_items(lacking, user_id)
    if total and len(films) >= total and len(lacking) < MAX_UNLOGGED_PER_SYNC:
        await redis.set(key, total)
    return stats


from services.cache_service import acquire_lock, release_lock

_LOCAL_SYNC_LOCKS: set[int] = set()


async def _run_sync_background(
    user_id: int,
    letterboxd_profile: str,
    tmdb: TMDBClient,
    force_reconcile: bool = False,
    lock_token: str | None = None,
) -> None:
    """Background task — owns its own session. Never re-raises."""
    from config import AsyncSessionLocal
    from services.cache_service import get_shared_redis

    _LOCAL_SYNC_LOCKS.add(user_id)
    async with AsyncSessionLocal() as db:
        rss_service = None
        try:
            rss_service = RSSService(db, tmdb=tmdb)
            scraper = ScraperService()
            diary: list[dict] = []
            diary_stats = None
            watched_before = await _watched_count(db, user_id)
            try:
                diary = await _unseen_diary_viewings(db, user_id, letterboxd_profile, scraper, tmdb)
                diary_stats = await rss_service.sync_items(diary, user_id)
            except Exception as e:
                await db.rollback()
                logger.warning(f"[diary] user_id={user_id} skipped, the RSS still runs: {e}")
            rss_stats = await rss_service.sync_user_rss(letterboxd_profile, user_id)
            unlogged_stats = None
            try:
                just_logged = await _watched_count(db, user_id) - watched_before
                unlogged_stats = await _sync_unlogged_films(
                    db, user_id, letterboxd_profile, rss_service, scraper, tmdb, just_logged)
            except Exception as e:
                await db.rollback()
                logger.warning(f"[films] user_id={user_id} skipped, the watchlist still runs: {e}")

            movie_service = MovieService(db, tmdb=tmdb)
            watchlist_added = 0
            rds = get_shared_redis()
            lb_total: "int | None" = None

            try:
                try:
                    _raw = await rds.get(f"rss:wl_lb_count:{user_id}")
                    last_lb_count = int(_raw) if _raw is not None else None
                except Exception:
                    last_lb_count = None

                known_rows = await db.execute(
                    select(Movie.tmdb_id, Movie.id)
                    .join(UserRating, UserRating.movie_id == Movie.id)
                    .where(UserRating.user_id == user_id, UserRating.is_watchlist.is_(True))
                )
                known_ids = {tmdb_id: movie_id for tmdb_id, movie_id in known_rows.all()}
                # Letterboxd takes a film off the watchlist when it is logged. That drop is no news,
                # and it made every day with a film in it walk the whole list (25 pages, 2026-12-24).
                logged = {known_ids[v["tmdb_id"]] for v in diary if v["tmdb_id"] in known_ids}
                watchlist_removed = 0
                resolved_movie_ids: set[int] = set()
                full_scrape = True
                may_early_exit = False
                lb_rank = 0
                unresolved: list = []

                for page in range(1, MAX_WATCHLIST_PAGES + 1):
                    page_films, has_more, page_total = await scraper._scrape_listing_page(
                        letterboxd_profile, "watchlist", page
                    )
                    if page == 1:
                        lb_total = page_total
                        baseline = None if last_lb_count is None else last_lb_count - len(logged)
                        may_early_exit = not force_reconcile and _watchlist_settled(baseline, lb_total)
                    if not page_films:
                        break

                    page_tmdb_ids: list[int] = []
                    for item in page_films:
                        lb_rank += 1
                        film_slug = item["film_slug"]
                        tmdb_id = await _resolve_watchlist_tmdb_id(item, scraper, tmdb)
                        film_uri = f"https://letterboxd.com/film/{film_slug}/"
                        named = {
                            "title": item.get("title") or film_slug.replace("-", " "),
                            "year": item.get("year"),
                            "letterboxd_uri": film_uri,
                        }
                        if not tmdb_id:
                            unresolved.append(named)
                            continue
                        page_tmdb_ids.append(tmdb_id)
                        movie = await movie_service.get_or_create_movie(tmdb_id=tmdb_id, letterboxd_uri=film_uri)
                        if not movie:
                            unresolved.append(named)
                            continue
                        resolved_movie_ids.add(movie.id)
                        watchlist_added += await _upsert_watchlist_entry(db, user_id, movie.id, lb_rank)

                    if may_early_exit and page_tmdb_ids and all(t in known_ids for t in page_tmdb_ids):
                        full_scrape = False
                        break
                    if not has_more or (lb_total and lb_rank >= lb_total):
                        break

                if not full_scrape and logged and last_lb_count is not None and lb_total == (
                    last_lb_count + watchlist_added - len(logged)
                ):
                    watchlist_removed = await _demote_from_watchlist(db, user_id, logged - resolved_movie_ids)
                watchlist_removed += await _reconcile_watchlist_removals(
                    db, user_id,
                    full_scrape=full_scrape,
                    lb_rank=lb_rank,
                    lb_total=lb_total,
                    resolved_movie_ids=resolved_movie_ids,
                    unresolved=unresolved,
                )

                # A list cut short keeps the old count, so the next sync walks it again.
                if lb_total is not None and (not full_scrape or _scrape_was_complete(lb_rank, lb_total)):
                    try:
                        await rds.set(f"rss:wl_lb_count:{user_id}", lb_total)
                    except Exception:
                        pass
            finally:
                await scraper.close()
                await movie_service.close()

            await db.commit()
            try:
                from services.onboarding_service import maybe_complete_onboarding
                await maybe_complete_onboarding(user_id, db)
            except Exception as e:
                logger.warning(f"[onboarding] post-RSS flag refresh failed for user_id={user_id}: {e}")

            await _invalidate_feed_cache(user_id)
            await regroup_if_grown(user_id, await get_qdrant_service())
            logger.info(
                f"Background sync complete for user_id={user_id}. Diary: {diary_stats}, RSS: {rss_stats}, "
                f"never logged: {unlogged_stats}. "
                f"Watchlist added: {watchlist_added}, demoted by reconcile: {watchlist_removed}"
            )
        except Exception as e:
            logger.error(f"Background sync failed for user_id={user_id}: {e}")
        finally:
            if rss_service is not None:
                await rss_service.aclose()
            try:
                if lock_token:
                    await release_lock(get_shared_redis(), f"rss:syncing:{user_id}", lock_token)
            except Exception:
                pass
            _LOCAL_SYNC_LOCKS.discard(user_id)


@router.get("/sync-status")
async def rss_sync_status(current_user: TokenResponse = Depends(get_current_user)):
    """Whether a background RSS sync is currently running for this user
    (drives the sidebar sync spinner)."""
    from services.cache_service import get_shared_redis
    # The lock lasts ten minutes; a first sync that waits its turn in the queue can take longer.
    syncing = current_user.user_id in _LOCAL_SYNC_LOCKS
    try:
        syncing = syncing or bool(await get_shared_redis().get(f"rss:syncing:{current_user.user_id}"))
    except Exception:
        pass
    return {"syncing": syncing}


@router.post("/sync/{username}", response_model=SyncResponse)
@limiter.limit("2/hour")
async def sync_user_data(
    username: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    current_user: TokenResponse = Depends(get_current_user)
):
# Fetch the authenticated user
    stmt = select(User).where(User.id == current_user.user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # L-3: require an explicit prior link before sync. Without this, a user with no
    # linked profile could trigger sync against any letterboxd handle.
    if not user.letterboxd_username:
        raise HTTPException(
            status_code=400,
            detail="Link your Letterboxd profile before syncing.",
        )
    if user.letterboxd_username != username:
        raise HTTPException(status_code=403, detail="Cannot sync another user's Letterboxd account")
    letterboxd_profile = user.letterboxd_username

    # Weekly safety-net full scrape catches removals masked by equal additions.
    from services.cache_service import get_shared_redis
    if user.id in _LOCAL_SYNC_LOCKS:
        return {
            "status": "already_running",
            "stats": {},
            "message": f"Sync already in progress for {letterboxd_profile}",
        }
    force_reconcile = False
    lock_token: str | None = uuid.uuid4().hex
    try:
        r = get_shared_redis()
        if not await acquire_lock(r, f"rss:syncing:{user.id}", lock_token, ex=600):
            return {
                "status": "already_running",
                "stats": {},
                "message": f"Sync already in progress for {letterboxd_profile}",
            }
        try:
            force_reconcile = bool(await r.set(f"rss:reconcile:{user.id}", "1", nx=True, ex=604800))
        except Exception:
            force_reconcile = False
    except Exception:
        lock_token = None

    _LOCAL_SYNC_LOCKS.add(user.id)
    background_tasks.add_task(
        _run_sync_background, user.id, letterboxd_profile, tmdb, force_reconcile, lock_token
    )

    return {
        "status": "started",
        "stats": {},
        "message": f"Sync started for {letterboxd_profile}"
    }

@router.post("/group/vibe")
@limiter.limit("10/minute")
async def get_group_recommendations(
    request: Request,
    payload: GroupVibeRequest,
    db: AsyncSession = Depends(get_db),
    tmdb: TMDBClient = Depends(get_tmdb_client),
    qdrant: QdrantService = Depends(get_qdrant_service),
    current_user: TokenResponse = Depends(get_current_user)
):
    """Group Vibe recommendations for any signed-in user (auth + 10/min rate limit)."""
    rss_service = RSSService(db, tmdb=tmdb, qdrant=qdrant)
    try:
        # Get Hybrid Recommendations
        # Más candidatos SÓLO cuando hay filtros que puedan agotarlos. Sin filtros, los
        # 50 de siempre: el coste extra no compra nada y esta ruta ya es la más lenta.
        hay_filtros = bool(
            payload.max_runtime or payload.providers
            or payload.year_min or payload.year_max or payload.min_score is not None
        )
        member_statuses: Dict[str, str] = {}
        scored_results = await rss_service.get_group_recommendations_hybrid(
            payload.usernames, sources=payload.sources, focus=payload.focus,
            limit=200 if hay_filtros else 50,
            # En ORIGEN, como las filas anchas del feed: la fusión excluye lo no elegible
            # Year/score/runtime filter at source before fusion; providers stay a post-filter.
            session_filters={
                "year_min": payload.year_min,
                "year_max": payload.year_max,
                "min_score": payload.min_score,
                "max_runtime": payload.max_runtime,
            } if hay_filtros else None,
            member_statuses=member_statuses,
            requester_user_id=current_user.user_id,
        )
    finally:
        await rss_service.aclose()

    # Member summaries (batch lookup; registered accounts only, guests via RSS).
    db_lookup_names = [u for u in payload.usernames if (payload.sources or {}).get(u) != "letterboxd"]
    db_users_by_name: Dict[str, User] = {}
    rating_counts_by_uid: Dict[int, int] = {}
    if db_lookup_names:
        user_rows = (
            await db.execute(
                select(User).where(
                    User.username.in_(db_lookup_names),
                    User.is_anonymous.is_(False),
                    or_(User.group_discoverable.is_(True), User.id == current_user.user_id),
                )
            )
        ).scalars().all()
        db_users_by_name = {u.username: u for u in user_rows}
        if user_rows:
            count_rows = (
                await db.execute(
                    select(UserRating.user_id, func.count())
                    .where(UserRating.user_id.in_([u.id for u in user_rows]), UserRating.rating.isnot(None))
                    .group_by(UserRating.user_id)
                )
            ).all()
            rating_counts_by_uid = {uid: int(cnt) for uid, cnt in count_rows}

    members = []
    db_member_ids: Dict[str, int] = {}
    for username in payload.usernames:
        member = db_users_by_name.get(username)
        m_status = member_statuses.get(username, "unavailable")
        if member:
            db_member_ids[username] = member.id
            members.append({
                "username": username,
                "source": "vectorbox",
                "films": rating_counts_by_uid.get(member.id, 0),
                "status": m_status,
            })
        else:
            members.append({
                "username": username,
                "source": "letterboxd",
                "films": None,
                "status": m_status,
            })

    if not scored_results:
        return {"members": members, "recommendations": []}

    # Fetch full movie details
    tmdb_ids = [res['tmdb_id'] for res in scored_results]

    stmt = select(Movie).where(Movie.tmdb_id.in_(tmdb_ids))
    result = await db.execute(stmt)
    db_movies = result.scalars().all()

    # Map back to results to keep order/score
    movie_map = {m.tmdb_id: m for m in db_movies}

    # Inline ingest only for the small set of misses (cap to 5 to bound latency)
    missing = [res['tmdb_id'] for res in scored_results[:20] if res['tmdb_id'] not in movie_map][:5]
    if missing:
        from services.cache_service import consume_ingest_budget
        if not await consume_ingest_budget(current_user.user_id, count=len(missing)):
            missing = []
    if missing:
        from services.movie_service import MovieService
        movie_svc = MovieService(db, tmdb=tmdb)
        try:
            for tmdb_id in missing:
                try:
                    m = await movie_svc.get_or_create_movie(tmdb_id)
                    if m:
                        movie_map[tmdb_id] = m
                except Exception as e:
                    logger.error(f"Group vibe movie ingest failed for tmdb_id={tmdb_id}: {e}")
        finally:
            await movie_svc.close()

    # Per-peer watchlist flags for the agreement matrix (DB members only —
    # guest watchlists aren't reachable via RSS).
    watchlisted_by: Dict[int, List[str]] = {}
    if db_member_ids and movie_map:
        movie_id_by_tmdb = {m.tmdb_id: m.id for m in movie_map.values()}
        rows = (
            await db.execute(
                select(UserRating.user_id, UserRating.movie_id).where(
                    UserRating.user_id.in_(list(db_member_ids.values())),
                    UserRating.movie_id.in_(list(movie_id_by_tmdb.values())),
                    UserRating.is_watchlist.is_(True),
                )
            )
        ).all()
        uid_to_name = {v: k for k, v in db_member_ids.items()}
        tmdb_by_movie_id = {v: k for k, v in movie_id_by_tmdb.items()}
        for uid, mid in rows:
            tid = tmdb_by_movie_id.get(mid)
            if tid is not None:
                watchlisted_by.setdefault(tid, []).append(uid_to_name[uid])

    # Resolve providers for all movies in parallel.
    # B-24 fix: serialize movies to plain dicts — the raw SQLAlchemy ORM object
    # in "movie" crashed FastAPI's jsonable_encoder (_sa_instance_state) → 500.
    import asyncio

    wanted_providers = {p.strip().lower() for p in (payload.providers or []) if p.strip()}

    def _passes_local(movie) -> bool:
        """Apply cheap Postgres-only filters before per-film TMDB provider lookups."""
        # Require a released past-or-present year and real runtime for "watch tonight".
        from datetime import date as _date
        if movie.is_excluded or movie.is_adult or (movie.vote_count or 0) < 10:
            return False
        if movie.is_upcoming or not movie.year or movie.year > _date.today().year or not movie.runtime:
            return False
        if payload.max_runtime and movie.runtime > payload.max_runtime:
            return False
        if payload.year_min and movie.year < payload.year_min:
            return False
        if payload.year_max and movie.year > payload.year_max:
            return False
        # Require non-null VBS >= min_score when requested.
        if payload.min_score is not None and (
            movie.vectorbox_score is None or movie.vectorbox_score < payload.min_score
        ):
            return False
        return True

    providers_map: dict = {}

    async def _build(res):
        movie = movie_map.get(res["tmdb_id"])
        if not movie:
            return None
        if wanted_providers and not any(p["provider_name"].lower() in wanted_providers for p in providers_map.get(movie.id, [])):
            return None
        return {
            "movie": {
                "tmdb_id": movie.tmdb_id,
                "title": movie.title,
                "year": movie.year,
                "runtime": movie.runtime,
                "genres": movie.genres or [],
                "overview": movie.overview,
                "poster_path": movie.poster_path,
                "vote_average": movie.vote_average,
                "vectorbox_score": movie.vectorbox_score,
                "title_es": movie.title_es,
                "overview_es": movie.overview_es,
            },
            "similarity_score": res["score"],
            "streaming_providers": provider_names(providers_map.get(movie.id)),
            "watchlisted_by": watchlisted_by.get(res["tmdb_id"], []),
            "contributors": [
                {"username": c["username"], "score": c["score"]}
                for c in res.get("contributors", [])
            ],
        }

    supervivientes = [
        res for res in scored_results
        if res["tmdb_id"] in movie_map and _passes_local(movie_map[res["tmdb_id"]])
    ]
    if len(supervivientes) < 20:
        logger.info(
            "[group] filtros locales dejan %d de %d candidatos",
            len(supervivientes), len(scored_results),
        )
    pool = supervivientes[:50] if wanted_providers else supervivientes[:20]
    pool_movies = [movie_map[res["tmdb_id"]] for res in pool]
    provider_service = ProviderService(db, rss_service.tmdb)
    country = (payload.country_code or "ES").upper()
    providers_map = await provider_service.get_providers_batch([m.id for m in pool_movies], country)
    tasks = [_build(res) for res in pool]
    final_results = [r for r in await asyncio.gather(*tasks) if r is not None][:20]

    return {"members": members, "recommendations": final_results}
