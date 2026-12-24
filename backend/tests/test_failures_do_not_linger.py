"""What a service failing for a moment, or a restart, used to leave behind (measured 2026-12-24).

A feed asked for while Qdrant did not answer stored an empty taste signal for 24 hours. Without Redis
the title search answered 500 and three signals of the feed were lost, though both only wanted a cache.
Two readers opening the feed at once added the same new film twice: TMDB, OMDb and the LLM paid double
and the second insert broke. A restart half way through an import refused the next upload for 30 minutes.
"""
import asyncio
import fnmatch
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import redis.asyncio as aioredis

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scheduler
from models.schemas import FeedSection
from services import cache_service, feed_service, qdrant_service, task_store
from services.movie_service import MovieService
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService
from services.recommendation_service import RecommendationService
from services.tmdb_client import TMDBClient


class Redis:
    def __init__(self, **values):
        self.values, self.ttl = dict(values), {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key], self.ttl[key] = value, ex
        return True

    async def setex(self, key, ttl, value):
        self.values[key], self.ttl[key] = value, ttl

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    async def eval(self, _script, _n, key, _token):
        self.values.pop(key, None)

    async def scan(self, _cursor, match, count):
        return 0, fnmatch.filter(self.values, match)

    async def scan_iter(self, match, count):
        for key in fnmatch.filter(self.values, match):
            yield key


class NoRedis:
    """Every command fails the way redis-py reports a server that is not there."""

    def __getattr__(self, _name):
        async def refuse(*_a, **_k):
            raise aioredis.ConnectionError("Error 111 connecting to redis:6379")
        return refuse


@pytest.fixture(autouse=True)
def qdrant_was_fine(monkeypatch):
    monkeypatch.setattr(qdrant_service, "_last_failure", float("-inf"))


async def _qdrant_blinks():
    qdrant = QdrantService()
    qdrant.client = SimpleNamespace(
        retrieve=AsyncMock(side_effect=ConnectionError("down")), query_points=AsyncMock(side_effect=ConnectionError("down")))
    return qdrant


def _signals(redis, films):
    service = RecommendationService.__new__(RecommendationService)
    service.redis, compute = redis, AsyncMock(return_value=films)
    return compute, service._get_signal_with_cache_and_lock(SimpleNamespace(id=7), "vibe", {"exclude_ids": [3]}, compute)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [
    lambda q: q.get_vectors_batch([1]),
    lambda q: q.search_similar([0.1] * QdrantService.VECTOR_SIZE),
])
async def test_what_qdrant_did_not_answer_is_kept_one_minute_and_not_a_day(call):
    redis = Redis()
    await _signals(redis, [])[1]
    assert list(redis.ttl.values())[-1] == 86400, "a reader with no signal of their own is not a failure"

    redis = Redis()
    assert not await call(await _qdrant_blinks())
    await _signals(redis, [])[1]
    await feed_service._cache_section(redis, 7, FeedSection(id="picked_for_you", title="x", items=[]), "ES", "")
    kept = {k.split(":")[0]: ttl for k, ttl in redis.ttl.items() if not k.startswith("lock:")}
    assert kept == {"signal_cache": 60, "section": 60}


@pytest.mark.asyncio
async def test_without_redis_the_signal_is_computed():
    films = [SimpleNamespace(id=n, tmdb_id=n) for n in (1, 2, 3)]
    compute, pending = _signals(NoRedis(), films)
    assert [f.id for f in await pending] == [1, 2]
    assert compute.await_count == 1


@pytest.mark.asyncio
async def test_without_redis_tmdb_and_omdb_still_answer(monkeypatch):
    monkeypatch.setenv("OMDB_API_KEY", "test")
    tmdb = TMDBClient(client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"results": [{"id": 603}]})), base_url="https://tmdb.test"))
    tmdb.redis_client = NoRedis()
    assert await tmdb.search_movies_raw("matrix") == [{"id": 603}]

    omdb = OMDbClient()
    omdb.api_key = "test"
    omdb._get_redis = AsyncMock(return_value=NoRedis())
    answers = iter([{"Response": "True", "Title": "The Matrix", "imdbID": "tt0133093"}, {"Response": "False"}])
    omdb.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=next(answers))))
    assert (await omdb.fetch_movie_data("tt0133093")).Title == "The Matrix"
    assert await omdb.fetch_movie_data("tt0000000") is None
    assert omdb.cb_failure_count == 0, "a film OMDb does not have is not a failure of OMDb"


class _Shelf:
    """The movies table as two sessions see it: only what is committed."""

    def __init__(self):
        self.films = {}

    def session(self):
        new = []

        async def commit():
            for film in new:
                assert film.tmdb_id not in self.films, "duplicate key value violates unique constraint"
                self.films[film.tmdb_id] = film

        async def execute(statement):
            wanted = next(iter(statement.compile().params.values()))
            return MagicMock(scalar_one_or_none=lambda: self.films.get(wanted))
        return SimpleNamespace(execute=execute, add=new.append, commit=commit, refresh=AsyncMock(), rollback=AsyncMock())


def _movies(shelf, build):
    service = MovieService(shelf.session(), tmdb=MagicMock())
    service._factory, service._qdrant = SimpleNamespace(build_movie=build), SimpleNamespace(upsert_batch=AsyncMock())
    return service


@pytest.mark.asyncio
async def test_a_new_film_several_ask_for_at_once_is_added_once():
    shelf, built = _Shelf(), []

    async def build(tmdb_id, _uri):
        built.append(tmdb_id)
        await asyncio.sleep(0.01)
        return SimpleNamespace(id=tmdb_id, tmdb_id=tmdb_id, is_adult=False), object(), None

    got = await asyncio.gather(*(_movies(shelf, build).ingest_movie(n) for n in (5, 5, 5, 6)))
    assert sorted(built) == [5, 6]
    assert [f.tmdb_id for f in got] == [5, 5, 5, 6]


@pytest.mark.asyncio
async def test_a_restart_gives_back_the_locks_and_closes_the_bars(monkeypatch):
    task = lambda n, status: json.dumps({"task_id": n, "status": status, "progress": 40, "step": "Processing Batch 3/9"})
    redis = Redis(**{
        "upload:processing:7": "a", "rss:syncing:8": "b", "ingest_budget:7": "12",
        "task:half": task("half", "processing"), "task:new": task("new", "pending"), "task:done": task("done", "completed"),
    })
    monkeypatch.setattr(cache_service, "get_shared_redis", lambda *_: redis)
    monkeypatch.setattr(task_store, "_task_store", None)

    await cache_service.release_interrupted_jobs()

    assert sorted(k for k in redis.values if not k.startswith("task:")) == ["ingest_budget:7"]
    assert {k: json.loads(v)["status"] for k, v in redis.values.items() if k.startswith("task:")} == {
        "task:half": "failed", "task:new": "failed", "task:done": "completed"}


@pytest.mark.asyncio
async def test_a_night_with_the_machine_off_is_made_up_for_once(monkeypatch):
    """The sync of 04:00 did not run on 2026-12-24: the machine came back at 11:26."""
    redis, refresh, after_boot = Redis(), AsyncMock(return_value={}), []
    monkeypatch.setattr(cache_service, "get_shared_redis", lambda *_: redis)
    monkeypatch.setattr("scripts.maintenance_orchestrator.phase_popular_refresh", refresh)
    monkeypatch.setattr(scheduler, "scheduler", SimpleNamespace(
        start=lambda: None, add_job=lambda job, trigger, **_k: after_boot.append(job) if hasattr(trigger, "run_date") else None))

    for _boot in range(3):
        after_boot.clear()
        scheduler.start_scheduler()
        assert after_boot == [scheduler.run_trending_update, scheduler.run_rss_auto_sync]
        await after_boot[0]()
    assert refresh.await_count == 1
    assert 11 * 3600 < redis.ttl["job:update_popular"] < 24 * 3600, "short enough for the next night to run"
