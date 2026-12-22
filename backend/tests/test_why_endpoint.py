"""Hermetic tests for GET /api/recommendations/why/{tmdb_id} (ACID why-this).

Covers:
  - response shape + trident normalization (sums to ~1) on the happy path
  - neighbors sorted by ascending distance; anchors restricted to 3.5★+
  - graceful degrade when the film has no stored Qdrant vector
  - 404 when the film is not in the catalogue

All hermetic: no DB, no Qdrant, no Redis (mock stubs only).
"""
import os
import sys
from datetime import datetime

import pytest

sys.path.append(os.getcwd())

from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException


def _movie(internal_id, tmdb_id, title, **extra):
    from models.database import Movie
    m = Movie(tmdb_id=tmdb_id, title=title, genres=extra.pop("genres", ["Drama"]), **extra)
    m.id = internal_id
    return m


def _rating(rating, watch_count=1, watched_date=None, created_at=None, is_liked=False):
    r = Mock()
    r.rating = rating
    r.is_liked = is_liked
    r.watch_count = watch_count
    r.watched_date = watched_date or datetime(2026, 3, 1)
    r.created_at = created_at or datetime(2026, 3, 1)
    return r


def _db_with_results(results):
    """AsyncSession stub: each execute() pops the next prepared result."""
    db = Mock()
    db.execute = AsyncMock(side_effect=results)
    return db


def _scalar_result(value):
    res = Mock()
    res.scalar_one_or_none.return_value = value
    return res


def _rows_result(rows):
    res = Mock()
    res.all.return_value = rows
    return res


def _scalars_all_result(values):
    res = Mock()
    res.scalars.return_value.all.return_value = values
    return res


def _handler():
    from routers.recommendations import why_this_film
    return why_this_film.__wrapped__ if hasattr(why_this_film, "__wrapped__") else why_this_film


def _token(user_id=1):
    from models.schemas import TokenResponse
    return TokenResponse(token="t", user_id=user_id, username="hermetic")


@pytest.mark.asyncio
async def test_why_happy_path_shape_and_ordering():
    target = _movie(1, 100, "Target Film", vectorbox_score=88.0, directors=["Jane Doe"], imdb_vote_count=3000)

    near = _movie(2, 201, "Nearest", directors=["Jane Doe"])
    mid = _movie(3, 202, "Mid")
    low_rated = _movie(4, 203, "Low Rated")  # 2★ → excluded from anchors, still a neighbor

    rated_rows = [
        (_rating(4.5), near),
        (_rating(4.0), mid),
        (_rating(2.0), low_rated),
    ]

    db = _db_with_results([
        _scalar_result(target),          # target movie lookup
        _rows_result(rated_rows),        # rated library
        _scalars_all_result([]),         # user clusters (none)
    ])

    qdrant = Mock()
    qdrant.get_vector = AsyncMock(return_value=[1.0, 0.0, 0.0])
    qdrant.get_vectors_batch = AsyncMock(return_value={
        201: [0.9, 0.1, 0.0],   # most similar
        202: [0.5, 0.5, 0.0],
        203: [0.0, 1.0, 0.0],   # orthogonal
    })

    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)

    # Trident v4 exposes real signals (vibe, auteur, crowd) normalizing to ~1 when active.
    t = out["trident"]
    assert set(t.keys()) == {"vibe", "auteur", "crowd"}
    assert abs(t["vibe"] + t["auteur"] + t["crowd"] - 1.0) < 0.03
    # 2026-12-22: a film outside the cached signals read "VIBE · INACTIVE · 43%".
    assert out["signals_present"] == {k: share > 0 for k, share in t.items()}
    assert out["quality_breakdown"]["passes_min_vbs"] is True
    assert out["quality_breakdown"]["sources"]["letterboxd"]["weight"] == 0.40
    # auteur signal fired: "Jane Doe" also directed a 4★+ film in the library
    assert out["auteur"] is not None and out["auteur"]["name"] == "Jane Doe"
    # neighbors sorted ascending by distance, nearest first
    dists = [n["dist"] for n in out["neighbors"]]
    assert dists == sorted(dists)
    assert out["neighbors"][0]["tmdb_id"] == 201
    # anchors exclude the 2★ film and weights sum to ~1
    anchor_ids = {a["tmdb_id"] for a in out["anchors"]}
    assert 203 not in anchor_ids
    assert abs(sum(a["weight"] for a in out["anchors"]) - 1.0) < 0.05
    # rank not yet computable → explicit nulls (UI hides)
    assert out["rank"] is None and out["rank_pool"] is None


@pytest.mark.asyncio
async def test_why_degrades_without_stored_vector():
    target = _movie(1, 100, "No Vector Film", vectorbox_score=90.0, imdb_vote_count=1000)
    db = _db_with_results([
        _scalar_result(target),
        _rows_result([(_rating(5.0), _movie(2, 201, "Rated"))]),
        _scalars_all_result([]),
    ])
    qdrant = Mock()
    qdrant.get_vector = AsyncMock(return_value=None)
    qdrant.get_vectors_batch = AsyncMock(return_value={})

    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)

    assert out["anchors"] == [] and out["neighbors"] == []
    assert out["cluster"] is None
    t = out["trident"]
    assert set(t.keys()) == {"vibe", "auteur", "crowd"}
    assert t == {"vibe": 0.0, "auteur": 0.0, "crowd": 0.0}


@pytest.mark.asyncio
async def test_why_404_when_movie_missing():
    db = _db_with_results([_scalar_result(None)])
    qdrant = Mock()

    with pytest.raises(HTTPException) as exc:
        await _handler()(request=None, tmdb_id=999999, current_user=_token(), db=db, qdrant=qdrant)
    assert exc.value.status_code == 404


async def _why_for(target):
    db = _db_with_results([_scalar_result(target), _rows_result([]), _scalars_all_result([])])
    qdrant = Mock()
    qdrant.get_vector = AsyncMock(return_value=None)
    qdrant.get_vectors_batch = AsyncMock(return_value={})
    return await _handler()(request=None, tmdb_id=target.tmdb_id, current_user=_token(), db=db, qdrant=qdrant)


@pytest.mark.asyncio
async def test_gem_reads_tmdb_votes_on_their_own_scale():
    """2026-11-21: without an IMDb count the TMDB count was compared with the IMDb
    thresholds as is, ~40x too obscure (users.py scales it; median ratio 41). 1.500 TMDB
    votes is a ~60k-vote film on IMDb, not an under-watched one."""
    out = await _why_for(_movie(1, 100, "Known on TMDB only", vectorbox_score=80.0,
                                imdb_vote_count=None, vote_count=1500))
    assert out["gem"] is None


@pytest.mark.asyncio
async def test_no_q_gives_no_gem_and_fails_floor():
    """Without VBS, gem metadata is None and quality_breakdown marks floor check False."""
    out = await _why_for(_movie(1, 100, "No Q", vectorbox_score=None, imdb_vote_count=1000))
    assert out["gem"] is None
    assert out["quality_breakdown"]["vbs"] is None
    assert out["quality_breakdown"]["passes_min_vbs"] is False


@pytest.mark.asyncio
async def test_why_credits_co_director_and_unrated_like():
    target = _movie(1, 100, "Target", vectorbox_score=85.0, directors=["First Dir", "Co Dir"])
    liked_co = _movie(2, 201, "Liked Co", directors=["Co Dir"])
    disliked = _movie(3, 202, "Hated")

    db = _db_with_results([
        _scalar_result(target),
        _rows_result([
            (_rating(None, is_liked=True), liked_co),
            (_rating(1.0), disliked),
        ]),
        _scalars_all_result([]),
    ])
    qdrant = Mock()
    qdrant.get_vector = AsyncMock(return_value=[1.0, 0.0, 0.0])
    qdrant.get_vectors_batch = AsyncMock(return_value={
        201: [0.85, 0.15, 0.0],
        202: [0.95, 0.05, 0.0],
    })
    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)
    assert out["auteur"] is not None and out["auteur"]["name"] == "Co Dir"
    assert any(a["tmdb_id"] == 201 and a["reason"] == "liked" for a in out["anchors"])
    assert out["anti_vector_warning"] is not None
    assert out["anti_vector_warning"]["closest_tmdb_id"] == 202
