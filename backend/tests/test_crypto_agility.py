"""Hermetic tests for crypto-agility and key rotation (2026-12-03).

Locks in three properties so algorithm migrations (e.g. Clerk RS256 -> ES256/EdDSA
or future PQC signatures) and secret rotations cannot silently fail or open an
algorithm-confusion vector:

  1. `validate_jwt_algorithms` rejects `none` and all symmetric `HS*` names.
  2. `_resolve_clerk_public_key` resolves RSA, EC, and OKP/EdDSA JWKs via
     `jwt.PyJWK` instead of hardcoding `RSAAlgorithm`, while refusing `kty="oct"`.
  3. `build_anon_serializer` signs new cookies with HMAC-SHA256 using the
     primary key while continuing to verify legacy SHA-1 and retired fallback keys.
"""
import json
import os
import sys
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from itsdangerous import BadSignature, URLSafeTimedSerializer

sys.path.append(os.getcwd())

import dependencies as deps
from config import validate_jwt_algorithms


@pytest.fixture
def _reset_jwks_state():
    deps._jwks_cache = {"keys": []}
    deps._jwks_fetched_at = 0.0
    deps._jwks_last_refresh_attempt = 0.0
    yield deps
    deps._jwks_cache = {"keys": []}
    deps._jwks_fetched_at = 0.0
    deps._jwks_last_refresh_attempt = 0.0


# ---------------------------------------------------------------------------
# 1. JWT algorithm allowlist validation (anti algorithm-confusion)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("algs", [
    ["RS256"],
    ["RS256", "ES256", "EdDSA"],
    [" PS256 ", "ES384"],
])
def test_validate_jwt_algorithms_accepts_asymmetric(algs):
    cleaned = validate_jwt_algorithms(algs)
    assert cleaned == [a.strip() for a in algs]


@pytest.mark.parametrize("bad_algs", [
    [],
    [""],
    ["none"],
    ["None"],
    ["RS256", "none"],
    ["HS256"],
    ["RS256", "HS384"],
    ["HS512"],
])
def test_validate_jwt_algorithms_rejects_none_and_hmac(bad_algs):
    with pytest.raises(ValueError):
        validate_jwt_algorithms(bad_algs)


# ---------------------------------------------------------------------------
# 2. Key-type-agnostic Clerk JWKS resolution (RSA, EC, EdDSA; rejects `oct`)
# ---------------------------------------------------------------------------

def _make_key_material(kind: str):
    if kind == "RS256":
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    elif kind == "ES256":
        priv = ec.generate_private_key(ec.SECP256R1())
        jwk_dict = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(priv.public_key()))
    elif kind == "EdDSA":
        priv = ed25519.Ed25519PrivateKey.generate()
        jwk_dict = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(priv.public_key()))
    else:
        raise ValueError(kind)
    jwk_dict["kid"] = f"kid-{kind}"
    return priv, jwk_dict


@pytest.mark.asyncio
@pytest.mark.parametrize("alg", ["RS256", "ES256", "EdDSA"])
async def test_resolve_clerk_public_key_supports_rsa_ec_eddsa(_reset_jwks_state, alg):
    priv, jwk_dict = _make_key_material(alg)
    token = jwt.encode({"sub": "user_123"}, priv, algorithm=alg, headers={"kid": jwk_dict["kid"]})

    fake_fetch = AsyncMock(return_value={"keys": [jwk_dict]})
    with patch.object(_reset_jwks_state, "_fetch_clerk_jwks", fake_fetch):
        resolved_key = await _reset_jwks_state._resolve_clerk_public_key(token)

    assert resolved_key is not None
    decoded = jwt.decode(
        token,
        resolved_key,
        algorithms=["RS256", "ES256", "EdDSA"],
        options={"verify_aud": False},
    )
    assert decoded["sub"] == "user_123"


@pytest.mark.asyncio
async def test_resolve_clerk_public_key_rejects_symmetric_oct_jwk(_reset_jwks_state):
    oct_jwk = {"kty": "oct", "kid": "sym-kid", "k": "c2VjcmV0"}
    token = jwt.encode({"sub": "attacker"}, "secret", algorithm="HS256", headers={"kid": "sym-kid"})

    fake_fetch = AsyncMock(return_value={"keys": [oct_jwk]})
    with patch.object(_reset_jwks_state, "_fetch_clerk_jwks", fake_fetch):
        resolved_key = await _reset_jwks_state._resolve_clerk_public_key(token)

    assert resolved_key is None


def test_algorithm_confusion_none_and_hs256_rejected_with_public_key():
    priv, jwk_dict = _make_key_material("RS256")
    pub_key = deps._jwk_to_public_key(jwk_dict)
    allowed = validate_jwt_algorithms(["RS256", "ES256", "EdDSA"])

    # Unsigned `alg: none` token must fail verification.
    none_token = jwt.encode({"sub": "victim"}, None, algorithm="none", headers={"kid": jwk_dict["kid"]})
    with pytest.raises(jwt.PyJWTError):
        jwt.decode(none_token, pub_key, algorithms=allowed, options={"verify_aud": False})

    # Symmetric `HS256` token signed with arbitrary bytes must fail under asymmetric allowlist.
    hs_token = jwt.encode({"sub": "victim"}, "public-key-confusion", algorithm="HS256", headers={"kid": jwk_dict["kid"]})
    with pytest.raises(jwt.PyJWTError):
        jwt.decode(hs_token, pub_key, algorithms=allowed, options={"verify_aud": False})


# ---------------------------------------------------------------------------
# 3. Anonymous session cookie (vb_anon_session) rotation & SHA-256 upgrade
# ---------------------------------------------------------------------------

def test_anon_session_rotates_without_invalidating_legacy_sha1_cookies():
    oldest_secret = "oldest-secret-32-chars-minimum-0001"
    old_secret = "old-secret-32-chars-minimum-000002"
    new_secret = "new-secret-32-chars-minimum-000003"

    # Legacy cookie signed with old default HMAC-SHA1 and an old key.
    legacy_sha1_signer = URLSafeTimedSerializer(old_secret, salt="vb_anon_session")
    legacy_cookie = legacy_sha1_signer.dumps({"uid": 42})

    oldest_sha1_signer = URLSafeTimedSerializer(oldest_secret, salt="vb_anon_session")
    oldest_cookie = oldest_sha1_signer.dumps({"uid": 7})

    rotated = deps.build_anon_serializer(new_secret, [oldest_secret, old_secret])

    assert rotated.loads(legacy_cookie, max_age=3600) == {"uid": 42}
    assert rotated.loads(oldest_cookie, max_age=3600) == {"uid": 7}

    # New cookies MUST be signed with primary (last) key and SHA-256.
    new_cookie = rotated.dumps({"uid": 99})
    sha256_primary_only = deps.build_anon_serializer(new_secret)
    assert sha256_primary_only.loads(new_cookie, max_age=3600) == {"uid": 99}

    # Default SHA-1-only serializer must NOT verify the new SHA-256 cookie.
    sha1_only = URLSafeTimedSerializer(new_secret, salt="vb_anon_session")
    with pytest.raises(BadSignature):
        sha1_only.loads(new_cookie, max_age=3600)

    # Unknown secret is rejected.
    rogue = URLSafeTimedSerializer("unknown-secret-32-chars-minimum-999", salt="vb_anon_session")
    with pytest.raises(BadSignature):
        rotated.loads(rogue.dumps({"uid": 1}), max_age=3600)
