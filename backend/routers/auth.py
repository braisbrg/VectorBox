"""
Auth router — Clerk-only.
Legacy PIN/cookie endpoints were removed; Clerk handles sign-in, sign-up, and
session lifecycle. `/me` remains to hydrate VectorBox user data after Clerk login.
`/claim-anonymous` promotes a guest cookie session to the authenticated user.
"""
import logging
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy import case, exists, select, update, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from config import AsyncSessionLocal, REDIS_URL, get_db, IS_PRODUCTION
from models.database import User, UserRating
from models.schemas import TokenResponse
from limiter import limiter
from dependencies import (
    get_current_user,
    get_anonymous_user,
    get_qdrant_service,
    verify_anon_session,
    ANON_COOKIE_NAME,
)
from services.onboarding_service import maybe_complete_onboarding, real_onboarding_rating_clause
from services.qdrant_service import QdrantService

logger = logging.getLogger(__name__)

router = APIRouter()


async def move_guest_rows(db: AsyncSession, guest_id: int, account_id: int) -> int:
    """Hand the guest's rows to the account. Returns how many rows changed hands.

    A film both have is MERGED: what the account already says stays, and the guest fills
    what it lacks (a rating, a watched, liked, watchlist or rejected mark). It used to drop
    the guest's row whole, so a guest who rated or rejected a film the account had only on
    its watchlist lost that on signing in (2026-11-10). Bulk SQL on purpose: the ORM
    cascade from User.ratings would otherwise delete the reassigned rows (see the caller).
    """
    guest = aliased(UserRating)
    same_film = (guest.user_id == guest_id) & (guest.movie_id == UserRating.movie_id)
    merged_rating = func.coalesce(UserRating.rating, guest.rating)
    merged_watched = func.coalesce(UserRating.is_watched, False) | func.coalesce(guest.is_watched, False)
    merged_liked = func.coalesce(UserRating.is_liked, False) | func.coalesce(guest.is_liked, False)
    merged_has_positive = merged_watched | merged_rating.isnot(None) | merged_liked
    merged_rejected = case(
        (merged_has_positive, False),
        else_=func.coalesce(UserRating.is_rejected, False) | func.coalesce(guest.is_rejected, False),
    )
    merged_watchlist = case(
        (merged_rejected.is_(True), False),
        else_=func.coalesce(UserRating.is_watchlist, False) | func.coalesce(guest.is_watchlist, False),
    )
    # Preserve Letterboxd provenance when either side came from Letterboxd (watch_count > 0).
    merged_source = case(
        ((UserRating.source == "letterboxd") | (guest.source == "letterboxd"), "letterboxd"),
        else_=UserRating.source,
    )
    merged_watch_count = func.greatest(
        func.coalesce(UserRating.watch_count, 0),
        func.coalesce(guest.watch_count, 0),
    )
    await db.execute(
        update(UserRating)
        .where(UserRating.user_id == account_id, same_film)
        .values(
            rating=merged_rating,
            is_watched=merged_watched,
            is_liked=merged_liked,
            is_watchlist=merged_watchlist,
            is_rejected=merged_rejected,
            source=merged_source,
            watch_count=merged_watch_count,
        )
        .execution_options(synchronize_session=False)
    )
    account_films = select(UserRating.movie_id).where(UserRating.user_id == account_id)
    await db.execute(
        delete(UserRating)
        .where(UserRating.user_id == guest_id, UserRating.movie_id.in_(account_films))
        .execution_options(synchronize_session=False)
    )
    moved = await db.execute(
        update(UserRating)
        .where(UserRating.user_id == guest_id)
        .values(user_id=account_id)
        .execution_options(synchronize_session=False)
    )
    return moved.rowcount or 0


@router.get("/me", response_model=TokenResponse)
async def read_users_me(
    current_user: TokenResponse = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the authenticated user's VectorBox profile."""
    has_data = bool(await db.scalar(
        select(exists().where(UserRating.user_id == current_user.user_id))
    ))
    return current_user.model_copy(update={"has_data": has_data})


@router.post("/claim-anonymous")
@limiter.limit("10/minute")
async def claim_anonymous(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: TokenResponse = Depends(get_current_user),
    qdrant: QdrantService = Depends(get_qdrant_service),
):
    """
    Promote an anonymous session to the authenticated Clerk user.
    Transfers all ratings from the anonymous user to the authenticated user,
    then deletes the anonymous user and clears the cookie.
    Idempotent: returns success if no anonymous session exists.
    """
    cookie_value = request.cookies.get(ANON_COOKIE_NAME)
    if not cookie_value:
        return {"status": "ok", "migrated": False, "message": "No anonymous session to claim"}

    anon_user_id = verify_anon_session(cookie_value)
    if anon_user_id is None:
        # Expired or invalid cookie — just clear it
        _clear_anon_cookie(response)
        return {"status": "ok", "migrated": False, "message": "Anonymous session expired"}

    # Load anonymous user
    result = await db.execute(
        select(User).where(User.id == anon_user_id, User.is_anonymous.is_(True))
    )
    anon_user = result.scalar_one_or_none()
    if anon_user is None:
        _clear_anon_cookie(response)
        return {"status": "ok", "migrated": False, "message": "Anonymous user not found"}

    registered_user_id = current_user.user_id

    # Don't self-merge
    if anon_user.id == registered_user_id:
        _clear_anon_cookie(response)
        return {"status": "ok", "migrated": False, "message": "Same user"}

    # Transfer ratings via BULK SQL — NOT via ORM in-place mutation.
    #
    # The User.ratings relationship in models/database.py:39 is configured with
    # `cascade="all, delete-orphan"`. The previous implementation loaded ratings
    # into the ORM session and mutated `rating.user_id` directly. That changes
    # the FK on the row but leaves the rating objects "attached" to anon_user
    # in SQLAlchemy's identity map. The subsequent `db.delete(anon_user)` then
    # triggered the cascade and SQLAlchemy issued
    #   DELETE FROM user_ratings WHERE user_id = <anon_id>
    # BEFORE flushing the UPDATEs, wiping all the just-reassigned ratings.
    #
    # Result: log said "Migrated N" (count was correct) but the new user ended
    # up with 0 ratings. Bulk SQL bypasses the ORM identity map → cascade has
    # nothing to cascade to.
    # `synchronize_session=False` is safe — we delete anon_user immediately after and
    # don't read its ratings collection again.
    guest_rows = await db.scalar(
        select(func.count(UserRating.id)).where(UserRating.user_id == anon_user.id)
    ) or 0
    migrated_count = await move_guest_rows(db, anon_user.id, registered_user_id)
    account_rows = await db.scalar(
        select(func.count(UserRating.id)).where(
            UserRating.user_id == registered_user_id,
            real_onboarding_rating_clause(),
        )
    ) or 0

    # Copy tag_preferences from anon → registered if registered has none yet.
    # Guests now save tags server-side directly to the anon row via the same
    # POST /api/onboarding/tags endpoint (round 7 — opened to anon sessions),
    # so anon_user.tag_preferences is the authoritative source. The dead
    # `not onboarding_completed` gate from the round-4 version is intentionally
    # dropped — it never fires for fresh signups (count<15 keeps the flag
    # False) but it can falsely fire for re-used test emails where the row
    # is adopted via the IntegrityError race.
    # onboarding_completed / onboarding_ratings_count are recomputed below by
    # `maybe_complete_onboarding` from the post-merge row count.
    registered_result = await db.execute(
        select(User).where(User.id == registered_user_id)
    )
    registered_user = registered_result.scalar_one_or_none()
    if (
        registered_user
        and anon_user.tag_preferences
        and not (registered_user.tag_preferences or {}).get("avoided")
    ):
        registered_user.tag_preferences = anon_user.tag_preferences

    # Delete the anonymous user. All its ratings have already been moved or
    # deleted via the bulk SQL above, so no orphan-cascade fires. The user
    # row's own CASCADE FKs (clusters, streaming_providers) clean up correctly.
    await db.delete(anon_user)
    await db.flush()  # ensure delete + tag_pref copy are visible to maybe_complete_onboarding

    # Recompute onboarding counter from the authoritative row count + flip
    # onboarding_completed when the threshold is met. Single source of truth
    # for onboarding promotion (`services/onboarding_service.maybe_complete_onboarding`).
    await maybe_complete_onboarding(registered_user_id, db, commit=False)

    await db.commit()

    # Clear cookie
    _clear_anon_cookie(response)

    # Swept BEFORE answering: the browser asks for /feed right after this response.
    # Queued as a background task behind the clustering, the sweep let that first
    # feed read the account's pre-claim cache, guest films included (2026-11-21).
    await _invalidate_user_feed_cache(registered_user_id)

    # The account just inherited ratings; its clusters must include them so BYW /
    # picked_for_you / cult_actor are not empty or stale. Same 5-row threshold as
    # the carousel, counted on the account after the merge: `migrated_count` misses
    # merged rows and every row an existing account already had.
    if guest_rows and account_rows >= 5:
        background_tasks.add_task(_run_post_claim_clustering, registered_user_id, qdrant)

    logger.info(
        f"[claim-anonymous] Migrated {migrated_count} ratings from "
        f"anon_user={anon_user_id} to user={registered_user_id}"
    )

    return {
        "status": "ok",
        "migrated": True,
        "ratings_transferred": migrated_count,
    }


async def _run_post_claim_clustering(user_id: int, qdrant: QdrantService) -> None:
    """Build clusters for the user who just claimed an anonymous session, then sweep
    the feed cache again: sections cached while it ran were built without them.
    Background task — owns its own session, never re-raises (AGENTS.md)."""
    from services.clustering_service import ClusteringService
    async with AsyncSessionLocal() as session:
        try:
            clustering = ClusteringService(qdrant=qdrant)
            await clustering.create_user_clusters(user_id, session, groq_client=None)
        except Exception as e:
            logger.error(f"[claim-anonymous] Clustering failed for user {user_id}: {e}")
    await _invalidate_user_feed_cache(user_id)


async def _invalidate_user_feed_cache(user_id: int) -> None:
    """Sweep section + signal cache keys for the freshly-claimed user so the
    first feed render after migration doesn't serve stale empty sections."""
    from services.cache_service import invalidate_user_cache
    await invalidate_user_cache(user_id)


def _clear_anon_cookie(response: Response):
    """Expire the anonymous session cookie. SameSite=Strict matches the
    attributes used when the cookie was originally set in /onboarding/init-session;
    browsers require the clearing cookie to share SameSite/Secure/Path to
    reliably overwrite the original."""
    response.set_cookie(
        key=ANON_COOKIE_NAME,
        value="",
        httponly=True,
        samesite="strict",
        secure=IS_PRODUCTION,
        max_age=0,
        path="/",
    )
