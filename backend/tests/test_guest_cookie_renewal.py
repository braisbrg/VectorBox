"""A returning guest's cookie is re-signed on every visit (found 2026-11-22).

`/onboarding/init-session` set the signed guest cookie only when it CREATED the guest.
The signature carries its own timestamp and `verify_anon_session` checks it against
30 days, so the clock ran from the first visit: a guest still rating films on day 31
silently became a brand-new, empty guest, and signing in then found nothing to claim.
The guest copy promises "kept for 30 days", which a guest reads as since the last visit.

Executed for real; only the database session is a stub (commit is all this branch does).
"""
from types import SimpleNamespace

import pytest
from fastapi import Response
from starlette.requests import Request


@pytest.mark.asyncio
async def test_init_session_re_signs_the_cookie_of_a_returning_guest():
    import routers.onboarding as onboarding
    from config import ANON_SESSION_MAX_AGE
    from dependencies import ANON_COOKIE_NAME, verify_anon_session

    class _Db:
        async def commit(self):
            pass

    guest = SimpleNamespace(id=4242, onboarding_ratings_count=8, last_active_at=None)
    response = Response()
    out = await onboarding.init_session.__wrapped__(
        request=Request({"type": "http", "method": "POST", "path": "/", "headers": []}),
        response=response, db=_Db(), anon_user=guest, current_user=None, redis=None,
    )

    cookies = [v.decode() for k, v in response.raw_headers if k == b"set-cookie"]
    assert out == {"user_id": 4242, "is_anonymous": True, "ratings_count": 8}
    assert len(cookies) == 1 and cookies[0].startswith(f"{ANON_COOKIE_NAME}=")
    assert verify_anon_session(cookies[0].split(";")[0].split("=", 1)[1]) == 4242
    assert f"Max-Age={ANON_SESSION_MAX_AGE}" in cookies[0]
    assert guest.last_active_at is not None
