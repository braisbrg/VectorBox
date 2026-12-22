"""What a stranger can send before anybody checks who they are (found 2026-12-22).

FastAPI reads the whole body before it runs the session dependency, so a 60 MB POST with no
session was read in full. On `/api/search/try` it took 7.0 s and the validation handler wrote
the body into the log. An id past int32 answered 500, as if the server were at fault.
"""
import logging

import httpx
import pytest
from sqlalchemy.exc import DataError

import main
from config import get_db
from limiter import limiter


def _client():
    transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost")


@pytest.mark.asyncio
@pytest.mark.parametrize("path,content_type,limit", [
    ("/api/search/try", "application/json", main._MAX_JSON_BODY),
    ("/api/upload/export", "multipart/form-data; boundary=B", main._MAX_UPLOAD_BODY),
])
async def test_an_oversized_body_is_cut_while_it_arrives(path, content_type, limit):
    chunk = b"a" * (256 * 1024)
    sent = 0

    async def body():
        nonlocal sent
        yield b'--B\r\nContent-Disposition: form-data; name="file"; filename="a.zip"\r\n\r\n'
        for _ in range(4 * limit // len(chunk)):
            sent += len(chunk)
            yield chunk

    async with _client() as client:
        response = await client.post(path, content=body(), headers={"Content-Type": content_type})
    assert response.status_code == 413
    assert sent <= limit + len(chunk)


@pytest.mark.asyncio
async def test_the_log_never_carries_what_the_caller_sent(caplog):
    with caplog.at_level(logging.WARNING):
        async with _client() as client:
            response = await client.post("/api/search/try", json={"query": "private words " * 60})
    assert response.status_code == 422
    assert "body.query" in caplog.text
    assert "private words" not in caplog.text


@pytest.mark.asyncio
async def test_a_value_postgres_cannot_hold_is_a_422(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)  # it counts in Redis, which CI does not have

    class OutOfRange:
        async def execute(self, *_args, **_kwargs):
            raise DataError("SELECT", {}, ValueError("value out of int32 range"))

    async def out_of_range_db():
        yield OutOfRange()

    main.app.dependency_overrides[get_db] = out_of_range_db
    try:
        async with _client() as client:
            response = await client.get("/api/movies/99999999999999")
    finally:
        main.app.dependency_overrides.pop(get_db)
    assert response.status_code == 422
