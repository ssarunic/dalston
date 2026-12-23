"""FastAPI Gateway application entry point."""

import os
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

import dalston.logging
import dalston.metrics
import dalston.telemetry
from dalston.common.redis import (
    LocalRedisProvider,
    get_redis,
    reset_provider,
    set_provider,
)
from dalston.common.s3 import ensure_bucket_exists
from dalston.config import Settings, get_settings
from dalston.db.session import DEFAULT_TENANT_ID, async_session, engine, init_db
from dalston.gateway.api.auth import router as auth_router
from dalston.gateway.api.console import router as console_router
from dalston.gateway.api.v1 import router as v1_router
from dalston.gateway.dependencies import set_autoscale_overrides_mirror
from dalston.gateway.middleware import setup_exception_handlers
from dalston.gateway.middleware.correlation import CorrelationIdMiddleware
from dalston.gateway.middleware.metrics import MetricsMiddleware
from dalston.gateway.middleware.security_error_handler import (
    SecurityErrorHandlerMiddleware,
)
from dalston.gateway.services.auth import AuthService, Scope
from dalston.gateway.services.autoscale_overrides_mirror import (
    AutoscaleOverridesMirror,
)
from dalston.orchestrator.session_coordinator import SessionCoordinator

# Configure structured logging
dalston.logging.configure("gateway")
logger = structlog.get_logger()

# Configure distributed tracing (M19)
dalston.telemetry.configure_tracing("dalston-gateway")

# Configure Prometheus metrics (M20)
dalston.metrics.configure_metrics("gateway")
# Gateway also hosts session router, so initialize those metrics too
dalston.metrics.init_session_router_metrics()

# Global session coordinator instance (initialized in lifespan).
session_router: SessionCoordinator | None = None

# M95: Postgres->Redis mirror for autoscale settings overrides
# (initialized in lifespan, distributed mode only).
autoscale_overrides_mirror: AutoscaleOverridesMirror | None = None


def _should_eager_init_db(settings: Settings) -> bool:
    """Decide whether to initialize DB eagerly at startup.

    Lite mode with transient-by-default retention and security disabled can run
    fully in-memory for POST /audio/transcriptions requests, so eager DB init is
    skipped to avoid creating local state. DB remains available via lazy init on
    first DB-backed request.
    """
    return not (
        settings.runtime_mode == "lite"
        and settings.retention_default_days == 0
        and settings.security_mode == "none"
    )


async def _ensure_admin_key_exists() -> None:
    """Create an admin API key if none exist.

    This provides a seamless first-run experience by auto-creating
    an admin key and printing it to the console.
    """

    settings = get_settings()
    if settings.runtime_mode == "lite" and settings.security_mode == "none":
        # Local, auth-free server: there is nothing to protect with a key.
        logger.info("skip_admin_key_bootstrap_lite_mode")
        return

    try:
        redis = await get_redis()
        async with async_session() as db:
            auth_service = AuthService(db, redis)

            # Check if any keys exist
            if await auth_service.has_any_api_keys():
                logger.info("API keys already exist, skipping auto-bootstrap")
                return

            # If DALSTON_API_KEY is set, seed that exact key so .env stays valid
            # even after DB recreation.
            seed_key = os.environ.get("DALSTON_API_KEY")
            if seed_key:
                raw_key, api_key = await auth_service.create_api_key(
                    name="Seeded Admin Key",
                    tenant_id=DEFAULT_TENANT_ID,
                    scopes=[Scope.ADMIN],
                    rate_limit=None,
                    raw_key=seed_key,
                )
                logger.info(
                    "Admin API key seeded from DALSTON_API_KEY environment variable"
                )
            else:
                # Create admin key
                raw_key, api_key = await auth_service.create_api_key(
                    name="Auto-generated Admin Key",
                    tenant_id=DEFAULT_TENANT_ID,
                    scopes=[Scope.ADMIN],
                    rate_limit=None,
                )

                # Print key prominently
                logger.info("")
                logger.info("=" * 70)
                logger.info("FIRST RUN: Admin API key auto-generated")
                logger.info("=" * 70)
                logger.info("")
                logger.info("API Key: %s", raw_key)
                logger.info("")
                logger.info(
                    "IMPORTANT: Store this key securely! It will not be shown again."
                )
                logger.info("")
                logger.info("Set as environment variable:")
                logger.info('  export DALSTON_API_KEY="%s"', raw_key)
                logger.info("")
                logger.info("Or use with curl:")
                logger.info('  curl -H "Authorization: Bearer %s" ...', raw_key)
                logger.info("")
                logger.info("=" * 70)

    except Exception as e:
        logger.error("Could not auto-bootstrap admin key: %s", e)
        raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager.

    Startup:
    - Initialize database tables
    - Ensure default tenant exists
    - Ensure S3 bucket exists
    - Start Session Router (for real-time transcription)

    Shutdown:
    - Stop Session Router
    - Close Redis connections
    - Dispose database engine
    """
    global session_router

    logger.info("Starting Dalston Gateway...")

    settings = get_settings()

    # Initialize Redis provider only in distributed mode
    if settings.runtime_mode == "distributed":
        redis_provider = LocalRedisProvider(settings)
        set_provider(redis_provider)
        app.state.redis_provider = redis_provider
        logger.info("Redis provider initialized")
    else:
        logger.info("lite_mode_startup", mode=settings.runtime_mode)

    # Initialize database
    if _should_eager_init_db(settings):
        logger.info("Initializing database...")
        await init_db()
    else:
        logger.info("skip_eager_database_init_ephemeral_lite_mode")

    # Seed model registry from YAML files
    if settings.runtime_mode == "distributed":
        logger.info("Seeding model registry from YAMLs...")
        try:
            from dalston.db.session import async_session
            from dalston.gateway.services.model_registry import ModelRegistryService

            async with async_session() as db:
                service = ModelRegistryService()
                result = await service.seed_from_yamls(db)
                logger.info(
                    "model_registry_seeded",
                    created=result["created"],
                    updated=result["updated"],
                    preserved=result["preserved"],
                )
        except FileNotFoundError:
            # Models directory doesn't exist - skip seeding (e.g., in tests)
            logger.warning("models_directory_not_found", msg="Skipping model seeding")
        except Exception as e:
            logger.error("model_seeding_failed", error=str(e))
            raise

    # Reset any models stuck in 'downloading' from a prior interrupted gateway
    if settings.runtime_mode == "distributed":
        try:
            from dalston.db.session import async_session

            async with async_session() as db:
                from sqlalchemy import update

                from dalston.db.models import ModelRegistryModel

                result = await db.execute(
                    update(ModelRegistryModel)
                    .where(ModelRegistryModel.status == "downloading")
                    .values(
                        status="not_downloaded",
                        downloaded_bytes=None,
                        expected_total_bytes=None,
                        progress_updated_at=None,
                    )
                )
                if result.rowcount:
                    await db.commit()
                    logger.warning(
                        "reset_stale_downloads",
                        count=result.rowcount,
                        msg="Models stuck in 'downloading' reset to 'not_downloaded'",
                    )
        except Exception as e:
            logger.error("reset_stale_downloads_failed", error=str(e))

    if settings.runtime_mode == "distributed":
        # Ensure S3 bucket exists
        logger.info("Ensuring S3 bucket exists...")
        try:
            await ensure_bucket_exists()
        except Exception as e:
            logger.error("S3 bucket check failed: %s", e)
            raise

        # Start session coordinator for real-time transcription.
        logger.info("Starting SessionCoordinator...")
        session_router = SessionCoordinator(redis_url=settings.redis_url)
        await session_router.start()

        # M95: keep the autoscale overrides hash converged with Postgres.
        global autoscale_overrides_mirror
        autoscale_overrides_mirror = AutoscaleOverridesMirror(
            redis=await get_redis(), session_factory=async_session
        )
        await autoscale_overrides_mirror.start()
        set_autoscale_overrides_mirror(autoscale_overrides_mirror)

    # Auto-bootstrap admin key if no keys exist
    await _ensure_admin_key_exists()

    logger.info("Dalston Gateway started successfully")

    yield

    # Shutdown
    logger.info("Shutting down Dalston Gateway...")

    # Stop session coordinator
    if session_router:
        await session_router.stop()

    # Stop autoscale overrides mirror
    if autoscale_overrides_mirror:
        await autoscale_overrides_mirror.stop()
        set_autoscale_overrides_mirror(None)

    # Close Redis provider
    if settings.runtime_mode == "distributed":
        await reset_provider()
    await engine.dispose()
    dalston.telemetry.shutdown_tracing()
    logger.info("Dalston Gateway shutdown complete")


# Create FastAPI application
app = FastAPI(
    title="Dalston",
    description="Modular, self-hosted audio transcription server",
    version=dalston.__version__,
    lifespan=lifespan,
)

# Add OpenTelemetry auto-instrumentation (M19)
if dalston.telemetry.is_tracing_enabled():
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app)
    except ImportError:
        logger.warning("opentelemetry-instrumentation-fastapi not installed, skipping")

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Configure appropriately for production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add correlation ID middleware (generates request_id for every request)
app.add_middleware(CorrelationIdMiddleware)

# Add metrics middleware (M20) - records request counts and latencies
if dalston.metrics.is_metrics_enabled():
    app.add_middleware(MetricsMiddleware)

# Add security error handler middleware (M45)
# Converts domain security exceptions to HTTP responses
app.add_middleware(SecurityErrorHandlerMiddleware)

# Setup exception handlers
setup_exception_handlers(app)

# Mount API routes
app.include_router(v1_router)
app.include_router(auth_router)
app.include_router(console_router)


@app.get("/health", tags=["system"])
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy"}


@app.get("/metrics", tags=["system"], include_in_schema=False)
async def metrics_endpoint():
    """Prometheus metrics endpoint."""
    if not dalston.metrics.is_metrics_enabled():
        return Response(content="Metrics disabled", status_code=404)

    from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", tags=["system"])
async def root():
    """Root endpoint with API info."""
    return {
        "name": "Dalston",
        "version": dalston.__version__,
        "docs": "/docs",
    }


# Web Console static file serving
# Look for web build in multiple locations (development vs Docker)
# __file__ = dalston/gateway/main.py -> .parent.parent.parent = project root
_console_paths = [
    Path(__file__).parent.parent.parent / "web" / "dist",  # Development: repo/web/dist
    Path("/app/web/dist"),  # Docker: /app/web/dist
]
_console_dir: Path | None = None
for p in _console_paths:
    if p.exists() and (p / "index.html").exists():
        _console_dir = p
        break

if _console_dir:
    logger.info("Serving web console from: %s", _console_dir)

    # Mount static assets (js, css, etc.) at /console/assets
    if (_console_dir / "assets").exists():
        app.mount(
            "/console/assets",
            StaticFiles(directory=_console_dir / "assets"),
            name="console-assets",
        )

    # Capture in local variable for type narrowing in closure
    console_dir = _console_dir

    # index.html must be revalidated on every load. It is the only unhashed
    # entry point: it names the content-hashed bundle the browser then loads.
    # Without an explicit Cache-Control, browsers fall back to heuristic
    # freshness (~10% of the response's age), so a days-old index.html is
    # treated as fresh for hours — the browser keeps serving the previous
    # bundle from cache after a deploy and never learns a new one exists.
    _NO_CACHE = "no-cache, must-revalidate"

    # Serve index.html for all /console routes (SPA fallback)
    @app.get("/console/{path:path}", include_in_schema=False)
    @app.get("/console", include_in_schema=False)
    async def serve_console(path: str = ""):
        """Serve the web console SPA."""
        # Try to serve static file first (for vite.svg, etc.)
        # Use resolve() and is_relative_to() to prevent path traversal attacks
        if path:
            static_file = (console_dir / path).resolve()
            if static_file.is_relative_to(console_dir) and static_file.is_file():
                # Unhashed siblings (vite.svg, favicons) get the same treatment:
                # their names are stable, so a stale copy would also persist.
                return FileResponse(static_file, headers={"Cache-Control": _NO_CACHE})
        # Otherwise serve index.html for SPA routing
        return FileResponse(
            console_dir / "index.html", headers={"Cache-Control": _NO_CACHE}
        )
else:
    logger.warning("Web console not found. Run 'npm run build' in web/ directory.")
