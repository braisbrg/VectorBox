"""2026-12-22: rating 15 films in a row on the carousel started one clustering per film
from the fifth on, all at once. Fourteen collided on `idx_user_cluster` in a single run, and the
one that committed first could be missing the last films."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from routers import onboarding


@pytest.mark.asyncio
async def test_a_burst_of_ratings_clusters_once(monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr("services.clustering_service.ClusteringService",
                        lambda qdrant: MagicMock(create_user_clusters=create))
    session = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setattr(onboarding, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(onboarding, "count_real_onboarding_ratings", AsyncMock(return_value=15))
    monkeypatch.setattr(onboarding, "_invalidate_after_rate", AsyncMock())

    await asyncio.gather(*(onboarding._cluster_after_rating(7, n, None) for n in range(5, 16)))

    assert create.await_count == 1
