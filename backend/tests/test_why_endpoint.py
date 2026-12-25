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

import numpy as np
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


def _qdrant(target, vectors):
    """Qdrant stub: the search ranks `vectors` by cosine, as the real one does."""
    async def search(vec, limit=20, score_threshold=0.5, filters=None, with_payload=True):
        def cos(v):
            return float(np.dot(vec, v) / (np.linalg.norm(vec) * np.linalg.norm(v)))
        hits = [{"movie_id": i, "score": cos(vectors[i]), "metadata": {}} for i in filters["include_tmdb_ids"] if i in vectors]
        return sorted((h for h in hits if h["score"] >= score_threshold), key=lambda h: -h["score"])[:limit]

    qdrant = Mock()
    qdrant.get_vector = AsyncMock(return_value=target)
    qdrant.get_vectors_batch = AsyncMock(side_effect=lambda ids: {i: vectors[i] for i in ids if i in vectors})
    qdrant.search_similar = AsyncMock(side_effect=search)
    return qdrant


def _handler():
    from routers.recommendations import why_this_film
    return why_this_film.__wrapped__ if hasattr(why_this_film, "__wrapped__") else why_this_film


def _token(user_id=1):
    from models.schemas import TokenResponse
    return TokenResponse(token="t", user_id=user_id, username="hermetic")


@pytest.mark.asyncio
async def test_why_happy_path_shape_and_ordering():
    target = _movie(1, 100, "Target Film", vectorbox_score=88.0, directors=["Jane Doe"], imdb_vote_count=3000,
                    letterboxd_rating=4.2, imdb_rating=8.0, vote_average=0.0, vote_count=0)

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
        _scalars_all_result([["Jane Doe"]] * 3),  # loved films by the same directors, whole library
    ])

    qdrant = _qdrant([1.0, 0.0, 0.0], {
        201: [0.9, 0.1, 0.0],   # most similar
        202: [0.5, 0.6, 0.0],   # no closer than two random films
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
    # 2026-12-23: a film without Metacritic (half the catalogue) still showed "Metacritic 20%"; nor does a 0.0 nobody voted count.
    weights = {k: s["weight"] for k, s in out["quality_breakdown"]["sources"].items()}
    assert weights == {"letterboxd": 0.62, "imdb": 0.38, "metacritic": 0.0, "tmdb": 0.0}
    # auteur signal fired: "Jane Doe" also directed a 4★+ film in the library
    assert out["auteur"] is not None and out["auteur"]["name"] == "Jane Doe"
    # 2026-12-23: counted inside the 400 rows used for the neighbours, short for a library of 1,737.
    assert out["auteur"]["films_rated"] == 3
    # neighbors sorted ascending by distance, nearest first
    dists = [n["dist"] for n in out["neighbors"]]
    assert dists == sorted(dists)
    assert out["neighbors"][0]["tmdb_id"] == 201
    # 2026-12-25: the list always named three, so Parasite "looked like" Rear Window at 0.579, when two random
    # films are at 0.48. In a library of 23 liked films the third was noise in 97% of the recommended ones.
    assert [a["tmdb_id"] for a in out["anchors"]] == [201]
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
        _scalars_all_result([["Co Dir"]]),
    ])
    qdrant = _qdrant([1.0, 0.0, 0.0], {
        201: [0.85, 0.15, 0.0],
        202: [0.95, 0.05, 0.0],
    })
    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)
    assert out["auteur"] is not None and out["auteur"]["name"] == "Co Dir"
    assert any(a["tmdb_id"] == 201 and a["reason"] == "liked" for a in out["anchors"])
    assert out["anti_vector_warning"] is not None
    assert out["anti_vector_warning"]["closest_tmdb_id"] == 202


@pytest.mark.asyncio
async def test_why_names_the_cluster_the_map_draws():
    """2026-12-23: /why compared raw vectors and the map centred ones, so one film had two clusters:
    19% of the films of the largest library. The shared direction decided the raw comparison."""
    from models.database import UserCluster

    clusters = [UserCluster(cluster_id=i, cluster_label=name, medoid_movie_id=10 + i) for i, name in enumerate(("Raw", "Map"))]
    db = _db_with_results([
        _scalar_result(_movie(1, 100, "Target", vectorbox_score=80.0)),
        _rows_result([(_rating(4.0), _movie(2, 201, "A")), (_rating(4.0), _movie(3, 202, "B"))]),
        _scalars_all_result(clusters),
        _scalars_all_result([_movie(10, 300, "Medoid raw"), _movie(11, 301, "Medoid map")]),
    ])
    vectors = {201: [1.0, 0.0, 0.0], 202: [1.0, 0.2, 0.0], 300: [1.0, 0.0, 0.05], 301: [1.0, 0.9, 0.0]}
    qdrant = _qdrant([1.0, 0.3, 0.0], vectors)

    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)
    assert out["cluster"]["name"] == "Map"


@pytest.mark.asyncio
async def test_a_film_close_only_to_one_you_hated_is_not_your_taste():
    """2026-12-25: the closest of ALL rated films switched the taste signal on, so a film next to a 1★ read "close to your taste"."""
    db = _db_with_results([
        _scalar_result(_movie(1, 100, "Target", vectorbox_score=80.0)),
        _rows_result([(_rating(5.0), _movie(2, 201, "Loved")), (_rating(1.0), _movie(3, 202, "Hated"))]),
        _scalars_all_result([]),
    ])
    qdrant = _qdrant([1.0, 0.0, 0.0], {201: [0.2, 1.0, 0.0], 202: [0.95, 0.05, 0.0]})
    out = await _handler()(request=None, tmdb_id=100, current_user=_token(), db=db, qdrant=qdrant)
    assert out["anchors"] == [] and out["trident"]["vibe"] == 0.0
    assert out["signals_present"]["vibe"] is False
    assert out["anti_vector_warning"]["closest_tmdb_id"] == 202
