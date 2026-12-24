"""
CineMatch AI - FastAPI Backend (Refactored to VectorBox)
"""
import asyncio
from config import APP_VERSION, IS_PRODUCTION
import logging
import os
import httpx
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import DataError

# Observability
from telemetry import setup_telemetry
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor

from routers import upload, recommendations, users, search, rss, auth, tasks, movies, onboarding, directors
from routers.similar import router as similar_router
from services.cache_service import release_interrupted_jobs
from services.qdrant_service import QdrantService
from services.upload_pipeline import MAX_FILE_SIZE
from models.schemas import HealthResponse, RootResponse
from database import engine
from dependencies import close_services, get_qdrant_service
from scheduler import start_scheduler

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
# Silence noisy libraries
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

from limiter import limiter


from redis import asyncio as aioredis

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events"""
    # Startup
    logger.info("Initializing VectorBox Backend...")

    # Observability: Initialize OTel tracer before anything else
    setup_telemetry()
    SQLAlchemyInstrumentor().instrument()
    RedisInstrumentor().instrument()

    # Initialize global HTTP client
    app.state.http_client = httpx.AsyncClient(
        timeout=15.0,
        limits=httpx.Limits(max_keepalive_connections=50, max_connections=100)
    )

    # Check DB Connection
    try:
        async with engine.begin() as conn:
            # We don't auto-create tables anymore to let Alembic handle migrations
            # If you want auto-creation back, uncomment:
            # await conn.run_sync(Base.metadata.create_all)
            pass
        logger.info("Database connection established.")
    except Exception as e:
        logger.error(f"Database connection failed: {e}")

    # Warm embeddings, lexical vocabulary, and LLM client off the request path.
    try:
        from services.embedding_service import warmup as warm_embeddings
        await asyncio.get_running_loop().run_in_executor(None, warm_embeddings)
        logger.info("Embedding model warm.")
    except Exception as e:
        logger.error(f"Embedding model warmup failed: {e}")

    try:
        from config import AsyncSessionLocal
        from services.lexical_channel import load_vocabulary
        from services.nlp_search import get_llm_client
        from services.phrase_lexicon import load_known
        async with AsyncSessionLocal() as _db:
            await load_vocabulary(_db)
            await load_known(_db)
        await asyncio.get_running_loop().run_in_executor(None, get_llm_client)
        logger.info("Lexical vocabulary and LLM client warm.")
    except Exception as e:
        logger.error(f"Secondary warmup failed: {e}")
        
    # Initialize Redis — store as singleton on app.state so all request handlers
    # share the connection pool rather than creating new clients per request.
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
    redis = aioredis.from_url(redis_url, encoding="utf8", decode_responses=True)
    app.state.redis = redis
    _p = urlparse(redis_url)
    if _p.hostname:
        _host = f"[{_p.hostname}]" if ":" in _p.hostname else _p.hostname
        _redis_log = f"{_p.scheme}://{_host}:{_p.port}" if _p.port is not None else f"{_p.scheme}://{_host}"
    else:
        _redis_log = _p.scheme
    logger.info(f"Redis singleton initialized at {_redis_log}")
    
    # Initialize Qdrant collection using shared singleton (closed in close_services).
    qdrant = await get_qdrant_service()
    await qdrant.init_collection()
    
    await release_interrupted_jobs()

    # Start Scheduler
    start_scheduler()
    
    logger.info("VectorBox Backend initialized.")
    yield
    
    # Shutdown
    logger.info("Shutting down VectorBox Backend...")
    if hasattr(app.state, 'http_client'):
        await app.state.http_client.aclose()
    if hasattr(app.state, 'redis'):
        r = app.state.redis
        await (r.aclose() if hasattr(r, "aclose") else r.close())
        logger.info("Redis singleton closed.")
    await close_services()


app = FastAPI(
    title="VectorBox",
    description="Advanced movie recommendation system with semantic search",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None if IS_PRODUCTION else "/api/docs",  # Restrict docs to /api path
    redoc_url=None if IS_PRODUCTION else "/api/redoc",
    openapi_url=None if IS_PRODUCTION else "/api/openapi.json"
)

# Observability: Auto-instrument all FastAPI routes (adds HTTP spans to every request)
FastAPIInstrumentor().instrument_app(app)

# Security: Rate limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Security: Trusted Host Middleware (prevent host header attacks)
# Dev default is permissive; production MUST set TRUSTED_HOSTS explicitly.
_default_hosts = "*" if not IS_PRODUCTION else ""
allowed_hosts_str = os.getenv("TRUSTED_HOSTS", _default_hosts)
allowed_hosts = [h.strip() for h in allowed_hosts_str.split(",") if h.strip()]
logger.info(f"Trusted hosts: {allowed_hosts}")

if IS_PRODUCTION and (not allowed_hosts or '*' in allowed_hosts):
    raise RuntimeError(
        "TRUSTED_HOSTS must be set to an explicit allowlist in production "
        "(no '*'); host-header attacks are otherwise unblocked."
    )

if allowed_hosts and '*' not in allowed_hosts:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts
    )

# Security: CORS with dynamic configuration for Hybrid Deployment
# Supports multiple origins for Vercel + Local development
allowed_origins_str = os.getenv("ALLOWED_ORIGINS", "http://localhost:3000")
allowed_origins = [o.strip() for o in allowed_origins_str.split(",") if o.strip()]
logger.info(f"CORS allowed origins: {allowed_origins}")

# Security (SEC-2): with allow_credentials=True a wildcard origin lets any site
# make credentialed cross-origin calls. Refuse to boot in production with an
# empty or wildcard allowlist — symmetric to the TRUSTED_HOSTS guard above.
if IS_PRODUCTION and (not allowed_origins or "*" in allowed_origins):
    raise RuntimeError(
        "ALLOWED_ORIGINS must be an explicit allowlist in production (no '*'); "
        "with allow_credentials=True a wildcard exposes credentialed CORS."
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
    max_age=600,  # Cache preflight for 10 minutes
)
app.add_middleware(GZipMiddleware, minimum_size=1000)


# Security: Global exception handlers
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Handle validation errors securely."""
    # Never the input: it is whatever the caller sent, reviews and searches included.
    summary = [(".".join(map(str, e["loc"])), e["type"]) for e in exc.errors()]
    logger.warning(f"Validation error from {request.client.host}: {summary}")
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "detail": "Invalid request data",
            "errors": [
                {
                    "field": ".".join(str(loc) for loc in err["loc"]),
                    "message": err["msg"]
                }
                for err in exc.errors()
            ]
        }
    )


@app.exception_handler(DataError)
async def data_error_handler(request: Request, exc: DataError):
    """A value Postgres cannot hold (an id past int32, a NUL in a text) is the caller's mistake, not a 500."""
    logger.warning(f"Value out of range ({request.method} {request.url.path}): {type(exc.orig).__name__}")
    return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content={"detail": "Invalid request data"})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Fail-safe catch-all: only expose exception class/message when ENVIRONMENT=='development'."""
    is_development = os.getenv("ENVIRONMENT", "production") == "development"
    logger.error(f"Unhandled exception ({request.method} {request.url.path}): {exc}", exc_info=True)
    if not is_development:
        return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content={"detail": "Internal Server Error"})
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal Server Error", "dev_exception_class": type(exc).__name__, "dev_exception_message": str(exc)},
    )


# Health check endpoint (no rate limiting)
@app.get("/health", tags=["System"], response_model=HealthResponse)
async def health_check(qdrant: QdrantService = Depends(get_qdrant_service)) -> HealthResponse:
    """Health check for container orchestration"""
    # Deep Health Check
    health_status = {
        "status": "healthy",
        "service": "vectorbox-backend",
        "dependencies": {}
    }
    
    # 1. Postgres Check
    try:
        from config import AsyncSessionLocal
        from sqlalchemy import text
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        health_status["dependencies"]["postgres"] = "ok"
    except Exception as e:
        # Status only. /health is unauthenticated and unmetered, so str(e) here
        # handed internal hostnames, ports and DB names to anyone during an
        # outage. The full exception still goes to the server log below.
        health_status["dependencies"]["postgres"] = "down"
        health_status["status"] = "unhealthy"
        logger.error(f"Health Check Failed (Postgres): {e}")

    # 2. Redis Check — reuse the lifespan singleton instead of ad-hoc connection
    try:
        redis = getattr(app.state, 'redis', None)
        if not redis:
            from services.cache_service import get_shared_redis
            redis = get_shared_redis()
        await redis.ping()
        health_status["dependencies"]["redis"] = "ok"
    except Exception as e:
        health_status["dependencies"]["redis"] = "down"
        health_status["status"] = "unhealthy"
        logger.error(f"Health Check Failed (Redis): {e}")

    # 3. Qdrant Check
    try:
        await qdrant.client.get_collections()
        health_status["dependencies"]["qdrant"] = "ok"
    except Exception as e:
        health_status["dependencies"]["qdrant"] = "down"
        health_status["status"] = "unhealthy"
        logger.error(f"Health Check Failed (Qdrant): {e}")

    if health_status["status"] != "healthy":
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=health_status
        )
        
    return HealthResponse(**health_status)


# Security: Pure ASGI headers middleware (avoids BaseHTTPMiddleware stream/task overhead)
_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"x-xss-protection", b"1; mode=block"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (
        b"permissions-policy",
        b"camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
        b"magnetometer=(), gyroscope=(), accelerometer=()",
    ),
    (b"strict-transport-security", b"max-age=31536000; includeSubDomains; preload"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
)


class _SecurityHeadersMiddleware:
    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {k.lower() for k, _ in headers}
                for key, val in _SECURITY_HEADERS:
                    if key not in existing:
                        headers.append((key, val))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


# The ZIP cap plus its multipart envelope; every other body is a small JSON.
_MAX_UPLOAD_BODY = MAX_FILE_SIZE + 1024 * 1024
_MAX_JSON_BODY = 1024 * 1024


class _BodyLimitMiddleware:
    """Stop an oversized body while it arrives: FastAPI reads all of it before it checks the session."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = _MAX_UPLOAD_BODY if scope["path"] == "/api/upload/export" else _MAX_JSON_BODY
        received = 0

        async def _limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body") or b"")
            if received > limit:
                raise HTTPException(status_code=413, detail="Request body too large")
            return message

        await self.app(scope, _limited_receive, send)


app.add_middleware(_BodyLimitMiddleware)
app.add_middleware(_SecurityHeadersMiddleware)

# Include routers
app.include_router(upload.router, prefix="/api/upload", tags=["Upload"])
app.include_router(recommendations.router, prefix="/api/recommendations", tags=["Recommendations"])
app.include_router(users.router, prefix="/api/users", tags=["Users"])
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(search.router, prefix="/api/search", tags=["Search"])
app.include_router(similar_router, prefix="/api/recommendations", tags=["Recommendations"])
app.include_router(rss.router, prefix="/api/rss", tags=["RSS"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["Tasks"])
app.include_router(movies.router, prefix="/api/movies", tags=["Movies"])
app.include_router(directors.router, prefix="/api/directors", tags=["Directors"])
app.include_router(onboarding.router, prefix="/api/onboarding", tags=["Onboarding"])

@app.get("/api/health", tags=["System"], include_in_schema=False)
async def api_health_alias(qdrant: QdrantService = Depends(get_qdrant_service)):
    """Delegate /api/health to the real deep dependency check."""
    return await health_check(qdrant=qdrant)


@app.get("/", tags=["System"], response_model=RootResponse)
async def root() -> RootResponse:
    """API root endpoint"""
    return RootResponse(
        message="VectorBox API",
        version=APP_VERSION,
        docs="/api/docs"
    )
