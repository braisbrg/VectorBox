"""Hermetic tests for Trident v3.1 ranking (k=20, floor 62, G2 audience gate, R2/R3 anti-monopoly & rotation, upcoming gate)."""
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from qdrant_client.models import FieldCondition, Filter

from models.database import Movie
from services.qdrant_service import QdrantService
from services.recommendation_engine import movie_quality_gate
from services.recommendation_service import (
    PICKED_FOR_YOU_ANCHOR_SLOTS,
    PICKED_FOR_YOU_MAX_PER_DIRECTOR,
    PICKED_FOR_YOU_MAX_PURE_AUTEUR,
    SIGNAL_A_AUDIENCE_GATE,
    TRIDENT_MIN_QUALITY_SCORE,
    TRIDENT_RRF_K,
    RecommendationService,
)


class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def _mock_svc(movies, vectors):
    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult(movies))
    qdrant = MagicMock()
    qdrant.get_vectors_batch = AsyncMock(return_value=vectors)
    svc = RecommendationService(db=db, tmdb=MagicMock(), qdrant=qdrant, redis_client=None)
    provider_service = MagicMock()
    provider_service.get_providers_batch = AsyncMock(return_value={})
    return svc, provider_service


@pytest.mark.asyncio
async def test_hybrid_reranking_enforces_floor_62_and_normalizes_for_mmr():
    """Trident v3.1 drops sub-62 films at entry and scales remaining candidates to [0..1] before MMR."""
    m_taste = Movie(
        id=1, tmdb_id=1001, title="Taste Match", year=2022, runtime=110,
        genres=["Drama"], directors=["Director A"], vectorbox_score=65.0, is_excluded=False,
    )
    m_subfloor = Movie(
        id=2, tmdb_id=1002, title="Below Floor 62", year=2018, runtime=105,
        genres=["Drama"], directors=["Director B"], vectorbox_score=58.0, is_excluded=False,
    )
    m_canon = Movie(
        id=3, tmdb_id=1003, title="High VBS Canon", year=1960, runtime=110,
        genres=["Drama"], directors=["Director C"], vectorbox_score=95.0, is_excluded=False,
    )
    m_mid = Movie(
        id=4, tmdb_id=1004, title="Mid Match", year=2015, runtime=110,
        genres=["Drama"], directors=["Director D"], vectorbox_score=72.0, is_excluded=False,
    )

    svc, ps = _mock_svc(
        [m_taste, m_subfloor, m_canon, m_mid],
        {
            1001: [1.0, 0.0, 0.0, 0.0],
            1002: [0.0, 1.0, 0.0, 0.0],
            1003: [0.0, 0.0, 1.0, 0.0],
            1004: [0.0, 0.0, 0.0, 1.0],
        },
    )
    captured = []
    svc.clustering.mmr_rerank = lambda cands, vecs, lim, lmb=0.7: (captured.extend(cands), cands[:lim])[1]

    rrf_scores = {1: 1 / TRIDENT_RRF_K, 2: 0.9 / TRIDENT_RRF_K, 3: 0.7 / TRIDENT_RRF_K, 4: 0.5 / TRIDENT_RRF_K}
    items = await svc.hybrid_reranking(rrf_scores, "ES", ps)

    assert [i.id for i in items] == [1001, 1003, 1004]
    assert captured[0]["score"] == pytest.approx(1.0)
    assert all(0.0 < c["score"] <= 1.0 for c in captured)


@pytest.mark.asyncio
async def test_r2_anti_monopoly_caps_director_to_1_and_pure_auteur_to_3():
    """R2 keeps max 1 film/director and max 3 pure-auteur, without capping multi-signal auteur hits."""
    movies = [
        Movie(
            id=i, tmdb_id=2000 + i, title=f"Film {i}", year=2000 + i, runtime=100,
            genres=["Drama"],
            # Films 1 and 2 share Nolan; films 3..5 are distinct pure auteur; film 6 is vibe+auteur; films 7..10 pure vibe
            directors=["Christopher Nolan" if i in (1, 2) else f"Director {i}"],
            vectorbox_score=80.0, is_excluded=False,
        )
        for i in range(1, 12)
    ]
    vecs = {2000 + i: [float((i + k) % 3) for k in range(4)] for i in range(1, 12)}
    svc, ps = _mock_svc(movies, vecs)
    svc.clustering.mmr_rerank = lambda cands, vmap, lim, lmb=0.7: cands[:lim]

    signal_a_ids = {6: 0.04, 7: 0.039, 8: 0.038, 9: 0.037, 10: 0.036, 11: 0.035}
    signal_b_ids = {1: 0.05, 2: 0.049, 3: 0.048, 4: 0.047, 5: 0.046, 6: 0.045}
    rrf_scores = {i: 0.1 - i * 0.005 for i in range(1, 12)}

    items = await svc.hybrid_reranking(
        rrf_scores, "ES", ps, signal_a_ids=signal_a_ids, signal_b_ids=signal_b_ids, signal_c_ids={}
    )
    out_ids = [it.id - 2000 for it in items]
    # Film 2 dropped (same director as 1); Film 5 dropped (4th pure-auteur); Film 6 kept (vibe+auteur).
    assert 2 not in out_ids
    assert 5 not in out_ids
    assert 6 in out_ids


@pytest.mark.asyncio
async def test_r3_rotation_keeps_top3_anchors_and_varies_tail_deterministically():
    movies = [
        Movie(
            id=i, tmdb_id=3000 + i, title=f"Pool {i}", year=2010, runtime=100,
            genres=["Drama"], directors=[f"Dir {i}"], vectorbox_score=80.0, is_excluded=False,
        )
        for i in range(1, 19)
    ]
    vecs = {3000 + i: [float((i % 5) == k) for k in range(5)] for i in range(1, 19)}
    svc, ps = _mock_svc(movies, vecs)
    svc.clustering.mmr_rerank = lambda cands, vmap, lim, lmb=0.7: cands[:lim]
    rrf_scores = {i: 1.0 - i * 0.02 for i in range(1, 19)}

    day1 = await svc.hybrid_reranking(rrf_scores, "ES", ps, rotation_seed=20261214)
    day1_again = await svc.hybrid_reranking(rrf_scores, "ES", ps, rotation_seed=20261214)
    day2 = await svc.hybrid_reranking(rrf_scores, "ES", ps, rotation_seed=20261215)

    assert len(day1) == 10
    assert [it.id for it in day1] == [it.id for it in day1_again]
    assert [it.id for it in day1[:PICKED_FOR_YOU_ANCHOR_SLOTS]] == [3001, 3002, 3003]
    assert [it.id for it in day2[:PICKED_FOR_YOU_ANCHOR_SLOTS]] == [3001, 3002, 3003]
    assert [it.id for it in day1] != [it.id for it in day2]


def test_trident_v31_constants_and_quality_gate():
    assert TRIDENT_RRF_K == 20
    assert TRIDENT_MIN_QUALITY_SCORE == 62
    assert SIGNAL_A_AUDIENCE_GATE == {"tmdb": 200, "imdb": 2000, "letterboxd": 1500}
    assert PICKED_FOR_YOU_MAX_PER_DIRECTOR == 1
    assert PICKED_FOR_YOU_MAX_PURE_AUTEUR == 3
    rendered = " ".join(str(c) for c in movie_quality_gate(include_shorts=True))
    assert "is_upcoming" in rendered


@pytest.mark.asyncio
async def test_qdrant_search_similar_builds_or_audience_gate():
    """min_audience_gate builds a Qdrant Filter(should=[vote_count, imdb_vote_count, letterboxd_vote_count])."""
    qd = object.__new__(QdrantService)
    qd.COLLECTION_NAME = "movies"
    qd.VECTOR_SIZE = 768
    qd.FILTER_KEYS = QdrantService.FILTER_KEYS
    qd.SEARCH_PAYLOAD_FIELDS = QdrantService.SEARCH_PAYLOAD_FIELDS
    qd.client = MagicMock()
    qd.client.query_points = AsyncMock(return_value=MagicMock(points=[]))

    await qd.search_similar(
        query_vector=[0.1] * 768,
        limit=10,
        filters={"min_audience_gate": SIGNAL_A_AUDIENCE_GATE},
    )

    query_filter = qd.client.query_points.call_args.kwargs["query_filter"]
    should_filters = [c for c in query_filter.must if isinstance(c, Filter) and c.should]
    assert len(should_filters) == 1
    keys = [fc.key for fc in should_filters[0].should if isinstance(fc, FieldCondition)]
    assert keys == ["vote_count", "imdb_vote_count", "letterboxd_vote_count"]


@pytest.mark.asyncio
async def test_signal_a_uses_multi_platform_audience_gate_unless_explicit_min_votes():
    svc = RecommendationService(db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock(), redis_client=None)
    svc.clustering.get_user_centric_recommendations = AsyncMock(return_value=[])
    svc._get_anti_vector = AsyncMock(return_value=None)

    await svc._compute_vibe_signal_raw(user_id=212, exclude_ids=set(), filters=None, precomputed_anti_vector=None)
    default_filters = svc.clustering.get_user_centric_recommendations.call_args.kwargs["filters"]
    assert default_filters["min_audience_gate"] == SIGNAL_A_AUDIENCE_GATE

    await svc._compute_vibe_signal_raw(
        user_id=212,
        exclude_ids=set(),
        filters={"min_vote_count": 200},
        precomputed_anti_vector=None,
    )
    override_filters = svc.clustering.get_user_centric_recommendations.call_args.kwargs["filters"]
    assert override_filters["min_vote_count"] == 200
    assert "min_audience_gate" not in override_filters
