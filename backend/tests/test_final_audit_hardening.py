"""Hermetic regression tests for Phase B Wave 1 security & performance hardening."""
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.schemas import FilteredSearchRequest
from services.cache_service import consume_ingest_budget
from services.data_processor import DataProcessor, _read_csv_rows
from services.rss_service import RSSService
from services.trending_service import TrendingService
from utils.countries import normalize_country_code


def test_read_csv_rows_enforces_row_budget():
    buf = io.BytesIO(b"Name,Year\nA,2000\nB,2001\nC,2002\n")
    with pytest.raises(HTTPException) as exc:
        _read_csv_rows(buf, row_budget=2)
    assert exc.value.status_code == 400
    assert DataProcessor.MAX_CSV_ROWS == 20_000


def test_country_code_allowlist_and_filtered_search_validation():
    assert normalize_country_code("es") == "ES"
    assert normalize_country_code("zz") == "ES"
    with pytest.raises(ValueError):
        normalize_country_code("zz", strict=True)
    assert FilteredSearchRequest(country_code="fr").country_code == "FR"
    with pytest.raises(ValidationError):
        FilteredSearchRequest(country_code="12")
    with pytest.raises(ValidationError):
        FilteredSearchRequest(country_code="ZZ")


@pytest.mark.asyncio
async def test_consume_ingest_budget_tracks_limit_and_sets_ttl():
    calls = []

    class _FakeRedis:
        def __init__(self):
            self.val = 0

        async def incrby(self, key, amount):
            self.val += amount
            calls.append(("incrby", key, amount))
            return self.val

        async def expire(self, key, ttl):
            calls.append(("expire", key, ttl))

    with patch("services.cache_service.get_shared_redis", return_value=_FakeRedis()):
        assert await consume_ingest_budget(7, count=2, limit=3, ttl=3600) is True
        assert await consume_ingest_budget(7, count=2, limit=3, ttl=3600) is False
    assert ("expire", "ingest_budget:7", 3600) in calls


@pytest.mark.asyncio
async def test_trending_and_rss_services_init_clients_lazily():
    ts = TrendingService(db=MagicMock())
    assert ts._scraper is None
    assert ts._movie_service is None
    await ts.aclose()

    rs = RSSService(db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock())
    assert rs._groq_client is None
    assert rs._movie_service is None
    await rs.aclose()


@pytest.mark.asyncio
async def test_security_headers_asgi_middleware_sets_required_headers():
    from main import _SecurityHeadersMiddleware

    sent = []

    async def dummy_app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = _SecurityHeadersMiddleware(dummy_app)
    await mw({"type": "http"}, AsyncMock(), lambda msg: _append(sent, msg))

    headers = dict(sent[0]["headers"])
    assert headers[b"x-frame-options"] == b"DENY"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert headers[b"referrer-policy"] == b"strict-origin-when-cross-origin"


async def _append(target, msg):
    target.append(msg)


def test_security_audit_torch_branch_checks_verdict_and_returncode():
    import pathlib

    src = pathlib.Path("scripts/security_audit.py").read_text(encoding="utf-8")
    assert "torch_saw_verdict" in src
    assert "t.returncode != 0" in src
