"""Hermetic tests for F14 group_discoverable opt-out (SEC-GROUP Option A)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import Request

from models.schemas import TokenResponse, UserPreferencesRequest, UserResponse
from routers import rss as rss_router
from routers import users as users_router
from services.rss_service import RSSService


def test_user_schemas_include_group_discoverable_default_true():
    from datetime import datetime, timezone

    req = UserPreferencesRequest(group_discoverable=False)
    assert req.group_discoverable is False

    resp = UserResponse(
        id=1,
        username="alice",
        country_code="ES",
        created_at=datetime.now(timezone.utc),
    )
    assert resp.group_discoverable is True


@pytest.mark.asyncio
async def test_update_preferences_toggles_group_discoverable(monkeypatch):
    user = SimpleNamespace(
        id=42,
        username="tester",
        letterboxd_username=None,
        country_code="ES",
        include_shorts=False,
        min_vbs=None,
        rss_auto_sync=True,
        group_discoverable=True,
    )
    db = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(users_router, "get_user_or_404", AsyncMock(return_value=user))
    monkeypatch.setattr(
        users_router,
        "_serialize_user",
        AsyncMock(
            side_effect=lambda _d, u: {
                "id": u.id,
                "username": u.username,
                "country_code": u.country_code,
                "created_at": "2026-01-01T00:00:00Z",
                "has_data": False,
                "letterboxd_username": u.letterboxd_username,
                "include_shorts": u.include_shorts,
                "min_vbs": u.min_vbs,
                "streaming_providers": [],
                "rss_auto_sync": u.rss_auto_sync,
                "group_discoverable": u.group_discoverable,
            }
        ),
    )
    import services.cache_service as cache_service

    inv_mock = AsyncMock()
    monkeypatch.setattr(cache_service, "invalidate_user_cache", inv_mock)
    monkeypatch.setattr(users_router.limiter, "enabled", False)

    tok = TokenResponse(token="x", user_id=42, username="tester")
    req = Request({
        "type": "http",
        "method": "PATCH",
        "path": "/api/users/me/preferences",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    })

    resp_off = await users_router.update_preferences(
        UserPreferencesRequest(group_discoverable=False), req, tok, db
    )
    assert resp_off["group_discoverable"] is False
    assert user.group_discoverable is False
    assert inv_mock.await_count == 1

    resp_on = await users_router.update_preferences(
        UserPreferencesRequest(group_discoverable=True), req, tok, db
    )
    assert resp_on["group_discoverable"] is True
    assert user.group_discoverable is True
    assert inv_mock.await_count == 2


def test_discoverable_filter_sql_clauses():
    from sqlalchemy.dialects import postgresql

    sql_none = str(
        RSSService._discoverable_filter(None).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "group_discoverable IS true" in sql_none
    assert "users.id =" not in sql_none

    sql_self = str(
        RSSService._discoverable_filter(99).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "group_discoverable IS true" in sql_self
    assert "users.id = 99" in sql_self


@pytest.mark.asyncio
async def test_group_vibe_passes_requester_and_filters_opt_out_users(monkeypatch):
    from sqlalchemy.dialects import postgresql

    captured_sqls = []
    captured_kwargs = {}

    class FakeResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class FakeDB:
        async def execute(self, stmt):
            captured_sqls.append(
                str(
                    stmt.compile(
                        dialect=postgresql.dialect(),
                        compile_kwargs={"literal_binds": False},
                    )
                )
            )
            return FakeResult()

    fake_rss = MagicMock()

    async def fake_hybrid(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return []

    fake_rss.get_group_recommendations_hybrid = fake_hybrid
    fake_rss.aclose = AsyncMock()
    monkeypatch.setattr(rss_router, "RSSService", lambda *a, **kw: fake_rss)
    monkeypatch.setattr(rss_router.limiter, "enabled", False)

    payload = rss_router.GroupVibeRequest(usernames=["alice", "private_bob"])
    req = Request({
        "type": "http",
        "method": "POST",
        "path": "/api/rss/group/vibe",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    })
    tok = TokenResponse(token="t", user_id=7, username="alice")

    res = await rss_router.get_group_recommendations(
        payload=payload,
        request=req,
        db=FakeDB(),
        tmdb=MagicMock(),
        qdrant=MagicMock(),
        current_user=tok,
    )
    assert res["recommendations"] == []
    assert captured_kwargs["requester_user_id"] == 7
    assert len(captured_sqls) == 1
    assert "group_discoverable IS true" in captured_sqls[0]
    assert "users.id =" in captured_sqls[0]
