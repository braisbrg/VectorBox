"""Hermetic tests for adaptive G8 clustering, proportional dynamic anchors, and RRF caps."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from services.clustering_service import (
    ClusteringService,
    _adaptive_genre_alpha,
    _build_cluster_feature_matrix,
    _cluster_k_bounds,
    _compute_kmeans_weights,
    _merge_small_clusters,
    _score_rated_rows,
    apply_proportional_cluster_cap,
    compute_cluster_importance,
    compute_dynamic_anchor_count,
    select_cluster_anchors,
)


def _ur(rating=None, is_liked=False, watch_count=1, days_ago=30):
    return SimpleNamespace(
        rating=rating,
        is_liked=is_liked,
        watch_count=watch_count,
        watched_date=datetime(2026, 12, 1, tzinfo=timezone.utc) - timedelta(days=days_ago),
    )


def _movie(tmdb_id, genres=None, collection_id=None):
    return SimpleNamespace(
        id=tmdb_id,
        tmdb_id=tmdb_id,
        title=f"Film {tmdb_id}",
        genres=genres or ["Drama"],
        collection_id=collection_id,
    )


def test_compute_kmeans_weights_aligned_even_after_skipped_rows():
    # Entry 0: 5.0★ watch_count=1 -> tier 1.0
    # Entry 1: 3.0★ watch_count=3 -> tier 0.35 (unworthy rewatch is NOT boosted)
    # Entry 2: 4.5★ watch_count=3 -> tier 0.80 * 1.5 = 1.0 (capped)
    # Index alignment stays 1:1 regardless of earlier dropped/unrated DB rows.
    aligned = [
        (_ur(rating=5.0, watch_count=1, days_ago=10), 5.0),
        (_ur(rating=3.0, watch_count=3, days_ago=20), 3.0),
        (_ur(rating=4.5, watch_count=3, days_ago=20), 4.5),
    ]
    w = _compute_kmeans_weights(aligned, use_recency_bias=False)
    assert len(w) == 3
    assert float(w[0]) == pytest.approx(1.0)
    assert float(w[1]) == pytest.approx(0.35)
    assert float(w[2]) == pytest.approx(1.0)


def test_adaptive_genre_alpha_and_feature_matrix_by_size():
    assert _adaptive_genre_alpha(15) == 0.0
    assert _adaptive_genre_alpha(39) == 0.0
    assert _adaptive_genre_alpha(80) == pytest.approx(0.075)
    assert _adaptive_genre_alpha(120) == pytest.approx(0.15)
    assert _adaptive_genre_alpha(500) == pytest.approx(0.15)

    assert _cluster_k_bounds(15) == (2, 3)
    assert _cluster_k_bounds(1165) == (8, 8)

    rng = np.random.default_rng(7)
    X_small = rng.normal(size=(25, 16))
    genres_small = [["Horror"] if i < 12 else ["Animation"] for i in range(25)]
    Xc_s, Xcl_s = _build_cluster_feature_matrix(X_small, genres_small, alpha_target=0.15)
    assert np.allclose(Xc_s, Xcl_s)

    X_large = rng.normal(size=(150, 16))
    genres_large = [["Horror"] if i < 75 else ["Comedy", "Romance"] for i in range(150)]
    Xc_l, Xcl_l = _build_cluster_feature_matrix(X_large, genres_large, alpha_target=0.15)
    assert Xcl_l.shape[1] > Xc_l.shape[1]
    norms = np.linalg.norm(Xcl_l, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)


def test_merge_small_clusters_keeps_every_film_and_merges_into_nearest():
    # Two clear 7-film axes + one 2-film tiny cluster closer to cluster 0
    X = np.zeros((16, 4), dtype=np.float32)
    X[:7, 0] = 1.0
    X[7:14, 1] = 1.0
    X[14:, 0] = 0.9
    X[14:, 2] = 0.43
    raw_labels = np.array([0] * 7 + [1] * 7 + [2] * 2)

    merged = _merge_small_clusters(raw_labels, X, min_size=5)
    assert len(merged) == 16
    assert sorted(np.bincount(merged).tolist()) == [7, 9]


def test_score_rated_rows_preserves_unrated_like_below_explicit_five_stars():
    now_rows = [
        (_ur(rating=5.0, is_liked=True, days_ago=10), _movie(1)),
        (_ur(rating=4.5, is_liked=True, days_ago=10), _movie(2)),
        (_ur(rating=5.0, is_liked=False, days_ago=10), _movie(3)),
        (_ur(rating=4.0, is_liked=True, days_ago=10), _movie(4)),
        (_ur(rating=None, is_liked=True, days_ago=10), _movie(5)),   # unrated like = 4.5★ (0.80)
        (_ur(rating=4.0, is_liked=False, days_ago=10), _movie(6)),  # 0.60
        (_ur(rating=None, is_liked=False, watch_count=2, days_ago=10), _movie(7)),  # 0.40 + rewatch
    ]
    scored, _ = _score_rated_rows(now_rows, half_life_days=1095.0)
    ranked_ids = [m.tmdb_id for _, _, m in sorted(scored, key=lambda x: -x[0])]
    assert ranked_ids == [1, 2, 3, 4, 5, 6, 7]


def test_dynamic_anchor_count_and_proportional_cluster_anchors_80_20_and_dedup():
    assert compute_dynamic_anchor_count(10) == 7
    assert compute_dynamic_anchor_count(70) == 7
    assert compute_dynamic_anchor_count(215) == 12
    assert compute_dynamic_anchor_count(1165) == 15

    # 80/20 specialist: c0 has 80 films, c1 has 20 films; c0 also has two sequels in collection 999
    scored_rows = [
        (1.5 - i * 0.01, _movie(100 + i, collection_id=(999 if i in (0, 1) else None)))
        for i in range(16)
    ] + [
        (1.2 - j * 0.01, _movie(200 + j))
        for j in range(6)
    ]
    scored_rows.sort(key=lambda x: -x[0])
    cluster_by_tmdb = {m.tmdb_id: (0 if m.tmdb_id < 200 else 1) for _, m in scored_rows}
    imp = {
        0: compute_cluster_importance(80, 4.2, 0.2),
        1: compute_cluster_importance(20, 4.2, 0.2),
    }

    chosen = select_cluster_anchors(scored_rows, recent=[], n_anchors=10, cluster_by_tmdb=cluster_by_tmdb, cluster_importance=imp)
    chosen_ids = [m.tmdb_id for m in chosen]
    assert len(chosen_ids) == 10
    # Collection 999 only picked once (100 kept, sequel 101 skipped)
    assert not (100 in chosen_ids and 101 in chosen_ids)
    # 80% dominant cluster gets proportional share (>=7), 20% secondary still gets >=2
    c0_cnt = sum(1 for tid in chosen_ids if cluster_by_tmdb[tid] == 0)
    c1_cnt = sum(1 for tid in chosen_ids if cluster_by_tmdb[tid] == 1)
    assert c0_cnt >= 7
    assert c1_cnt >= 2


def test_apply_proportional_cluster_cap_respects_both_specialist_and_balanced():
    # 1. 80/20 specialist: c0 gets ~77% importance -> should retain >= 15/20 of Top-20
    imp_spec = {
        0: compute_cluster_importance(80, 4.2, 0.2),
        1: compute_cluster_importance(20, 4.2, 0.2),
    }
    ordered_spec = [100 + i for i in range(18)] + [200 + i for i in range(8)]
    cmap_spec = {mid: (0 if mid < 200 else 1) for mid in ordered_spec}
    out_spec = apply_proportional_cluster_cap(ordered_spec, cmap_spec, imp_spec, pool_size=20)[:20]
    c0_top20 = sum(1 for mid in out_spec if cmap_spec[mid] == 0)
    c1_top20 = sum(1 for mid in out_spec if cmap_spec[mid] == 1)
    assert c0_top20 >= 15
    assert c1_top20 >= 3

    # 2. 8-cluster balanced user: c0 dominates raw top-15 -> capped gently (<=4/20), others surface
    imp_bal = {c: 10.0 for c in range(8)}
    ordered_bal = [1000 + i for i in range(15)] + [2000 + c * 10 + k for c in range(1, 8) for k in range(3)]
    cmap_bal = {mid: (0 if mid < 2000 else (mid - 2000) // 10) for mid in ordered_bal}
    out_bal = apply_proportional_cluster_cap(ordered_bal, cmap_bal, imp_bal, pool_size=20)[:20]
    c0_bal = sum(1 for mid in out_bal if cmap_bal[mid] == 0)
    assert c0_bal <= 4
    assert len({cmap_bal[mid] for mid in out_bal}) >= 6


def test_generate_cluster_label_forbids_meta_filler_and_strips_punctuation(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")

    captured = {}

    async def _fake_create(**kwargs):
        captured["messages"] = kwargs["messages"]
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="  Hardboiled 40s Noir. "), finish_reason="stop")]
        )

    groq_client = MagicMock()
    groq_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

    label = asyncio.run(
        ClusteringService.generate_cluster_label(
            sample_films=[{"title": "Out of the Past", "year": 1947}, {"title": "The Big Sleep", "year": 1946}],
            dominant_genres=["Crime", "Thriller"],
            groq_client=groq_client,
            cluster_size=45,
            avg_rating=4.3,
        )
    )
    assert label == "Hardboiled 40s Noir"
    full_prompt = captured["messages"][0]["content"] + " " + captured["messages"][1]["content"]
    assert "Critically Acclaimed" in full_prompt
    assert "Mainstream" in full_prompt
