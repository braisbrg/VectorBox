"""Maintenance says when it failed, and one odd point does not stop it (found 2026-12-22).

A phase that crashed was logged and the run still ended with 0, so a cron job could never tell. And
the integrity phase raised KeyError on a Qdrant point with no row in Postgres, which is what a seed
cut between its two writes leaves behind.
"""
from types import SimpleNamespace

import pytest

from models.database import Movie
from models.external_schemas import qdrant_payload
from scripts import check_integrity, maintenance_orchestrator


@pytest.mark.asyncio
async def test_a_failed_phase_is_reported_and_the_rest_still_run(monkeypatch):
    ran = []

    async def crashes(dry_run):
        raise RuntimeError("boom")

    async def works(dry_run):
        ran.append("works")
        return {"done": 1}

    monkeypatch.setattr(maintenance_orchestrator, "PHASE_FNS", {6: ("crashes", crashes), 7: ("works", works)})
    failed = await maintenance_orchestrator.run([6, 7], 0, 0, 0, 0, dry_run=False)
    assert failed == ["crashes"]
    assert ran == ["works"]


@pytest.mark.asyncio
async def test_a_point_without_a_row_is_counted_not_a_crash(monkeypatch):
    movie = Movie(id=1, tmdb_id=1, title="Heat", overview="A thief and a detective.", genres=["Crime"], keywords=[])

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [movie]), all=lambda: [(1,)])

    class Qdrant:
        COLLECTION_NAME = "movies"
        _dense_of = staticmethod(lambda vector: vector)

        def __init__(self):
            self.client = self

        async def scroll(self, **_kwargs):
            return [
                SimpleNamespace(id=1, payload=qdrant_payload(movie), vector=[1.0, 0.0]),
                SimpleNamespace(id=999, payload={}, vector=[0.0, 1.0]),
            ], None

        async def aclose(self):
            return None

    model = SimpleNamespace(encode=lambda texts, **_kwargs: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(check_integrity, "AsyncSessionLocal", Session)
    monkeypatch.setattr(check_integrity, "QdrantService", Qdrant)
    monkeypatch.setattr("services.embedding_service.get_model", lambda: model)

    summary = await check_integrity.run(sample=10)
    assert summary["orphan_points"] == 1
    assert summary["vectors"]["checked"] == 1
    assert summary["ok"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("films, outage, refreshed, stops", [(60, range(10, 40), 30, False), (400, range(10, 400), 10, True)])
async def test_a_network_cut_pauses_the_refresh_and_only_a_long_one_ends_it(monkeypatch, films, outage, refreshed, stops):
    """2026-12-22: TMDB was unreachable for about 40 seconds and phase 1 stopped at 658 of 21,903 films, as a success."""
    movies = [Movie(id=i, tmdb_id=i, title=str(i), imdb_id="tt1") for i in range(films)]
    pauses = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def commit(self):
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: movies))

    class Client:
        async def aclose(self):
            return None

        close = aclose

    async def budget(_db):
        return SimpleNamespace(omdb_calls_used=0, omdb_calls_limit=1000)

    async def refresh(movie, _tmdb, _omdb):
        return movie.id not in outage

    async def nothing(*_args):
        return None

    async def sleep(seconds):
        pauses.append(seconds)

    for name, fake in {
        "AsyncSessionLocal": Session, "TMDBClient": Client, "OMDbClient": Client, "refresh_movie": refresh,
        "get_or_create_today_budget": budget, "increment_omdb_used": nothing,
        "asyncio": SimpleNamespace(sleep=sleep),
    }.items():
        monkeypatch.setattr(maintenance_orchestrator, name, fake)

    stats = await maintenance_orchestrator.phase_refresh_metadata(1000, dry_run=False)
    assert stats["refreshed"] == refreshed
    assert bool(stats.get("error")) is stops
    assert len(pauses) == (10 if stops else 1)
