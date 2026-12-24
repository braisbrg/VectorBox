"""
Database configuration and session management
"""
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
import os
import sys
from dotenv import load_dotenv

load_dotenv()

# Security: Use async engine with connection pooling
DATABASE_URL = os.getenv("DATABASE_URL", "").replace("postgresql://", "postgresql+asyncpg://")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

# Keep APP_VERSION synced manually with frontend/package.json.
APP_VERSION = "3.3.0"
CLERK_JWKS_URL = os.getenv("CLERK_JWKS_URL", "")
# Pin iss to prevent cross-instance replay; verify_aud=False (Clerk omits aud).
CLERK_ISSUER = os.getenv("CLERK_ISSUER", "").strip() or (CLERK_JWKS_URL.replace("/.well-known/jwks.json", "").rstrip("/") if CLERK_JWKS_URL else "")


def validate_jwt_algorithms(raw_algs: list[str]) -> list[str]:
    """Validate asymmetric JWT verification algorithms (prevents alg=none / HS* confusion)."""
    algs = [a.strip() for a in raw_algs if a and a.strip()]
    if not algs:
        raise ValueError("CLERK_JWT_ALGORITHMS must not be empty")
    for alg in algs:
        upper = alg.upper()
        if upper == "NONE" or upper.startswith("HS"):
            raise ValueError(
                f"Unsafe JWT verification algorithm '{alg}': asymmetric JWKS verification "
                "must never allow 'none' or symmetric HS* algorithms."
            )
    return algs


CLERK_JWT_ALGORITHMS: list[str] = validate_jwt_algorithms(
    os.getenv("CLERK_JWT_ALGORITHMS", "RS256").split(",")
)

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Anonymous session signing key (httponly cookie for guest users)
_ANON_SESSION_DEFAULT = "vectorbox-anon-dev-secret"
ANON_SESSION_SECRET = (
    os.getenv("ANON_SESSION_SECRET", "").strip()
    or os.getenv("SECRET_KEY", "").strip()
    or _ANON_SESSION_DEFAULT
)
# Comma-separated retired signing keys accepted during zero-downtime key rotation
# (primary ANON_SESSION_SECRET always signs new cookies).
ANON_SESSION_SECRET_FALLBACKS: list[str] = [
    s.strip() for s in os.getenv("ANON_SESSION_SECRET_FALLBACKS", "").split(",") if s.strip()
]
# 30 days. The previous 90-day window was long enough that a stolen cookie
# survived three quarters of password-rotation hygiene, and an inactive guest
# could rack up taste data on a shared device with no expiry pressure.
ANON_SESSION_MAX_AGE = 30 * 24 * 3600  # 30 days in seconds (2_592_000)
IS_PRODUCTION = (
    os.getenv("ENVIRONMENT", "development" if "pytest" in sys.modules else "production")
    .strip()
    .lower()
    not in ("development", "test")
)

# Refuse production boot with placeholder/short cookie secrets, TESTING_MODE, or Clerk dev keys.
_WEAK_SECRETS = {_ANON_SESSION_DEFAULT, "your_secret_key_here", "change_me_in_prod", "changeme", "secret", ""}
if IS_PRODUCTION and (ANON_SESSION_SECRET.strip().lower() in _WEAK_SECRETS or len(ANON_SESSION_SECRET) < 32):
    raise RuntimeError("ANON_SESSION_SECRET (or SECRET_KEY) must be a random secret of >=32 chars in production.")
if IS_PRODUCTION and os.getenv("TESTING_MODE", "False").lower() in ("true", "1", "yes"):
    raise RuntimeError("TESTING_MODE must be False in production.")
_clerk_publishable = os.getenv("NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY", "")
_clerk_secret = os.getenv("CLERK_SECRET_KEY", "")
if IS_PRODUCTION and (_clerk_publishable.startswith("pk_test_") or _clerk_secret.startswith("sk_test_")):
    raise RuntimeError("Clerk development keys (pk_test_/sk_test_) detected in production.")

# Cache versioning — bump to auto-invalidate all section/signal Redis keys on schema changes
FEED_CACHE_VERSION = "v5"  # v5: items carry genres, directors and the seed's Spanish title (2026-12-23)

engine = create_async_engine(
    DATABASE_URL,
    echo=False,  # Disable SQL logging in production
    pool_pre_ping=True,  # Verify connections before using
    pool_size=20,
    max_overflow=40,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

Base = declarative_base()


async def get_db() -> AsyncSession:
    """Dependency for database sessions"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db():
    """Initialize database tables"""
    # v1.1: Disabled to allow Alembic to manage schema
    # async with engine.begin() as conn:
    #     await conn.run_sync(Base.metadata.create_all)
    pass
