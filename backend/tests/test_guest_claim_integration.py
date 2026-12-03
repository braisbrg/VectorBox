"""Signing in keeps everything the guest did (found 2026-11-10).

When a guest signs in, their rows move to the account. A film BOTH had used to keep the
account's row and delete the guest's whole, so a guest who rated or rejected a film the
account had only on its watchlist lost that on signing in. Now the rows merge: what the
account already says stays, the guest fills what it lacks.

`integration`: the merge is an UPDATE ... FROM that only Postgres runs. Everything happens
in one transaction that is rolled back, and the engine's pool is disposed at the end so
the next test's event loop gets fresh connections.
"""
import uuid

import pytest
from sqlalchemy import select


@pytest.mark.integration
@pytest.mark.asyncio
async def test_signing_in_merges_the_guests_rows_into_the_account():
    from config import AsyncSessionLocal, engine
    from models.database import Movie, User, UserRating
    from routers.auth import move_guest_rows

    try:
        async with AsyncSessionLocal() as s:
            try:
                account = User(username=f"it-acc-{uuid.uuid4().hex[:12]}")
                guest = User(username=f"it-guest-{uuid.uuid4().hex[:12]}", is_anonymous=True)
                s.add_all([account, guest])
                await s.flush()
                both, guest_only = (await s.execute(
                    select(Movie.id).order_by(Movie.id).limit(2))).scalars().all()

                s.add_all([
                    UserRating(user_id=account.id, movie_id=both, is_watchlist=True,
                               is_watched=False, is_liked=False, is_rejected=False),
                    UserRating(user_id=guest.id, movie_id=both, rating=4.0, is_watched=True,
                               is_watchlist=False, is_liked=False, is_rejected=False),
                    UserRating(user_id=guest.id, movie_id=guest_only, is_rejected=True,
                               is_watched=False, is_watchlist=False, is_liked=False),
                ])
                await s.flush()

                moved = await move_guest_rows(s, guest.id, account.id)

                rows = {r.movie_id: r for r in (await s.execute(
                    select(UserRating).where(UserRating.user_id == account.id)
                    .execution_options(populate_existing=True))).scalars().all()}
                left = (await s.execute(
                    select(UserRating).where(UserRating.user_id == guest.id))).scalars().all()

                assert moved == 1 and left == []
                merged = rows[both]
                assert (merged.rating, merged.is_watched, merged.is_watchlist) == (4.0, True, True)
                assert rows[guest_only].is_rejected is True
            finally:
                await s.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_claim_sweeps_the_feed_cache_before_answering_and_reclusters(monkeypatch):
    """The first feed after signing in reads what the claim left (found 2026-11-21).

    The feed-cache sweep was a background task queued BEHIND the clustering, and the
    browser asks for /feed right after the claim answers: an account that already had a
    cached feed got it back, pre-claim, guest films included. And re-clustering waited
    for 5 MOVED rows, so a guest with 2 ratings signing into an account with 5 never
    reached the clusters. Now the sweep is awaited before answering, and the threshold
    counts the account's rows after the merge.

    `integration`: the claim runs on Postgres and commits, so the rows are deleted by id
    at the end. The sweep is recorded instead of run, so Redis is not needed.
    """
    from fastapi import BackgroundTasks, Response
    from sqlalchemy import delete
    from starlette.requests import Request

    import routers.auth as auth
    from config import AsyncSessionLocal, engine
    from dependencies import ANON_COOKIE_NAME, sign_anon_session
    from models.database import Movie, User, UserRating
    from models.schemas import TokenResponse

    swept = []

    async def record_sweep(user_id):
        swept.append(user_id)

    monkeypatch.setattr(auth, "_invalidate_user_feed_cache", record_sweep)
    ids = []
    try:
        async with AsyncSessionLocal() as s:
            account = User(username=f"it-acc-{uuid.uuid4().hex[:12]}")
            guest = User(username=f"it-guest-{uuid.uuid4().hex[:12]}", is_anonymous=True)
            s.add_all([account, guest])
            await s.flush()
            ids = [account.id, guest.id]
            films = (await s.execute(select(Movie.id).order_by(Movie.id).limit(7))).scalars().all()
            s.add_all([
                UserRating(user_id=owner, movie_id=film, rating=4.0, is_watched=True,
                           is_liked=False, is_watchlist=False, is_rejected=False)
                for owner, film in [(account.id, f) for f in films[:5]]
                + [(guest.id, f) for f in films[5:]]
            ])
            await s.commit()

        cookie = f"{ANON_COOKIE_NAME}={sign_anon_session(ids[1])}"
        request = Request({"type": "http", "method": "POST", "path": "/api/auth/claim-anonymous",
                           "headers": [(b"cookie", cookie.encode())]})
        tasks = BackgroundTasks()
        async with AsyncSessionLocal() as s:
            out = await auth.claim_anonymous.__wrapped__(
                request=request, response=Response(), background_tasks=tasks, db=s,
                current_user=TokenResponse(token="-", user_id=ids[0], username="it"),
                qdrant=None,
            )

        assert out["migrated"] is True and out["ratings_transferred"] == 2
        assert swept == [ids[0]]  # awaited before the answer, not queued behind clustering
        assert [t.func for t in tasks.tasks] == [auth._run_post_claim_clustering]
    finally:
        async with AsyncSessionLocal() as s:
            await s.execute(delete(UserRating).where(UserRating.user_id.in_(ids)))
            await s.execute(delete(User).where(User.id.in_(ids)))
            await s.commit()
        await engine.dispose()
