import logging
import logging.config
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from opentelemetry import trace


from src.routes import (
    postgres_routes,
    project_routes,
    message_routes,
    websocket,
    conversation_routes,
)
from src.routes.basemap_routes import basemap_router
from src.routes.layer_router import layer_router
from src.routes import answer_rating_routes, client_health_routes, drone_card_routes
from src.routes import example_finder_routes
from src.routes import field_tap_routes
from src.routes import tower_routes
from src.routes.attribute_table import attribute_table_router
from src.routes.rwanda_routes import rwanda_router
from src.routes.worldcover_router import worldcover_router
from src.routes.cog_tile_router import cog_tile_router
from src.routes.partner_routes import router as partner_router
from src.routes.profile_routes import router as profile_router
from src.routes import access_request_routes, auth_routes, companies_routes
from src.services import workos_auth
from src.dependencies.workos_session import WorkOSSessionMiddleware
from src.dependencies.db_pool import close_all_pools
from src.dependencies.rate_limiter import limiter, rate_limit_exceeded_handler
from src.services.posthog_analytics import (
    capture_backend_event,
    elapsed_ms,
    route_template,
)
from slowapi.errors import RateLimitExceeded
# from fastapi_mcp import FastApiMCP


# ---------------------------------------------------------------------------
# OpenTelemetry initialization (must happen before any tracer usage)
# ---------------------------------------------------------------------------

def _init_opentelemetry():
    """Initialize OpenTelemetry SDK with OTLP exporter.

    Only activates when OTEL_EXPORTER_OTLP_ENDPOINT is set.
    On the server it points at Tempo (http://tempo:4318, monitoring/tempo.yml): one trace per request (see
    TraceRequestMiddleware), with the database queries (asyncpg) and outside calls (httpx, requests) inside it.
    Uses environment variables for configuration:
      - OTEL_EXPORTER_OTLP_ENDPOINT: e.g. https://otel.example.com:4318
      - OTEL_EXPORTER_OTLP_HEADERS: e.g. x-api-key=abc123
      - OTEL_SERVICE_NAME: defaults to "ingabe"
    """
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return

    try:
        from opentelemetry import trace
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        resource = Resource.create({
            "service.name": os.environ.get("OTEL_SERVICE_NAME", "ingabe"),
            "service.version": "0.0.1",
        })

        provider = TracerProvider(resource=resource)

        headers_str = os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "")
        headers = {}
        if headers_str:
            for pair in headers_str.split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    headers[k.strip()] = v.strip()

        exporter = OTLPSpanExporter(
            endpoint=f"{endpoint.rstrip('/')}/v1/traces",
            headers=headers,
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)

        # Every database query and every call to an outside service becomes a step inside the request's trace.
        from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.requests import RequestsInstrumentor

        # Query values are not recorded (asyncpg's default); URLs lose their query string (keys travel there).
        AsyncPGInstrumentor().instrument()
        HTTPXClientInstrumentor().instrument(
            request_hook=lambda span, request: _url_without_query(span, request.url),
            async_request_hook=_httpx_async_request_hook,
        )
        RequestsInstrumentor().instrument(request_hook=lambda span, request: _url_without_query(span, request.url))

        logging.getLogger("src").info(
            "OpenTelemetry initialized → %s (service=%s)",
            endpoint,
            os.environ.get("OTEL_SERVICE_NAME", "ingabe"),
        )
    except ImportError as e:
        logging.getLogger("src").warning("OpenTelemetry SDK packages not installed: %s", e)
    except Exception as e:
        logging.getLogger("src").warning("OpenTelemetry init failed: %s", e)


async def _httpx_async_request_hook(span, request) -> None:
    _url_without_query(span, request.url)


# Initialize before any module imports trace.get_tracer()
_init_opentelemetry()


def _configure_app_logging():
    """Configure application logging AFTER uvicorn has set up its own logging.

    Uvicorn's configure_logging() clears root logger handlers during startup,
    so any logging.basicConfig() or root handler setup done at module scope
    gets wiped. This function must be called from the lifespan event which
    runs after uvicorn is fully initialised.

    We use logging.config.dictConfig to forcefully set up our loggers,
    overriding whatever uvicorn left behind.
    """
    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_format = os.environ.get("LOG_FORMAT", "json")  # "json" or "text"

    if log_format == "json":
        formatter_config = {
            "()": "src.logging_json.JsonFormatter",
        }
    else:
        formatter_config = {
            "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
        }

    handlers: dict = {
        "stderr": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
            "formatter": "standard",
        },
    }
    # LOG_DIR: also keep the app's own log in a file there (rotated, 10 x 20 MB), so a deploy that replaces the
    # container does not take the last turns' logs with it (Docker's logs go with the container).
    log_dir = os.environ.get("LOG_DIR", "").strip()
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": os.path.join(log_dir, "app.log"),
            "maxBytes": 20 * 1024 * 1024,
            "backupCount": 10,
            "formatter": "standard",
        }
    names = list(handlers)
    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "standard": formatter_config,
        },
        "handlers": handlers,
        "loggers": {
            "src": {
                "handlers": names,
                "level": log_level_name,
                "propagate": False,
            },
            "uvicorn.access": {
                "handlers": names,
                "level": "INFO",
                "propagate": False,
            },
        },
        "root": {
            "handlers": names,
            "level": log_level_name,
        },
    })

    # Force stderr to be unbuffered so Docker sees log lines immediately
    sys.stderr = os.fdopen(sys.stderr.fileno(), "w", buffering=1, closefd=False)

    # dictConfig can disable pre-existing loggers even with
    # disable_existing_loggers=False.  Force-enable all src.* and mundi.*
    # loggers that were created during module import (before lifespan ran).
    # mundi.* covers loggers named outside the src.* tree, whose
    # caplog-asserting tests otherwise see empty records once any test in the
    # same pytest invocation triggers lifespan.
    for name, lgr in logging.Logger.manager.loggerDict.items():
        if isinstance(lgr, logging.Logger) and (
            name.startswith("src") or name.startswith("mundi")
        ):
            lgr.disabled = False

    src_logger = logging.getLogger("src")
    src_logger.info("Application logging configured (level=%s)", log_level_name)


def _background_workers_enabled() -> bool:
    return os.environ.get("MUNDI_BACKGROUND_WORKERS_ENABLED", "1").strip().lower() \
        not in {"0", "false", "no", "off"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: configure logging on startup, close pools on shutdown.

    Migrations are run externally via ``alembic upgrade head`` before uvicorn
    starts (see docker-compose.yml command) to avoid deadlocks between Alembic's
    synchronous engine, logging reconfiguration, and uvicorn's async lifespan.
    """
    _configure_app_logging()

    import asyncio

    async def _warm_workos():
        try:
            await asyncio.to_thread(workos_auth.warm_up)
        except Exception:
            logging.getLogger("src.services.workos_auth").exception("WorkOS is misconfigured: sign-in will fail")

    workos_warm_task = asyncio.create_task(_warm_workos())

    # Start brain hook processor as a background task (processes upload hooks)
    import asyncio

    async def _brain_hook_loop():
        """Process pending brain hooks every 30 seconds."""
        await asyncio.sleep(10)  # Wait for app to fully start
        while True:
            try:
                from src.services.brain_hook_processor import run_hook_processor_once
                result = await run_hook_processor_once(limit=10)
                if result["processed"] or result["failed"]:
                    logging.getLogger("src.services.brain_hook_processor").info(
                        "Hook processor batch: %s", result
                    )
            except Exception:
                logging.getLogger("src.services.brain_hook_processor").debug(
                    "Hook processor cycle skipped (tables may not exist yet)"
                )
            await asyncio.sleep(30)

    async def _guest_expiry_loop():
        """Take project guests whose time ran out off their project (src/services/project_people.py)."""
        from src.database.pool import async_conn
        from src.services import project_people

        await asyncio.sleep(15)
        while True:
            try:
                async with async_conn("project_guests.expire") as conn:  # no user: it changes others' projects
                    ended = await project_people.end_expired_guests(conn)
                if ended:
                    logging.getLogger("src.services.project_people").info("Ended %d guest(s) whose time ran out", ended)
            except Exception:  # noqa: BLE001 - the loop must survive; the next cycle tries again
                logging.getLogger("src.services.project_people").warning("Guest expiry cycle failed", exc_info=True)
            await asyncio.sleep(project_people.GUEST_SWEEP_SECONDS)

    async def _access_request_loop():
        """Turn refused sign-ups and waitlist entries in WorkOS' log into access requests (src/services/access_requests.py)."""
        from src.database.pool import async_conn
        from src.services import access_requests

        await asyncio.sleep(30)
        while True:
            try:
                async with async_conn("access_requests.read_workos_log") as conn:  # no user: nobody is signed in
                    found = await access_requests.read_workos_log(conn)
                if found:
                    logging.getLogger("src.services.access_requests").info("Access requests from WorkOS' log: %d", found)
            except Exception:  # noqa: BLE001 - the loop must survive; the next cycle reads from the same place
                logging.getLogger("src.services.access_requests").warning("Reading WorkOS' log failed", exc_info=True)
            await asyncio.sleep(access_requests.POLL_SECONDS)

    workers_enabled = _background_workers_enabled()
    hook_task = asyncio.create_task(_brain_hook_loop()) if workers_enabled else None
    # Guests' time limits are enforced here, so this runs in every app process (it is idempotent).
    guest_task = asyncio.create_task(_guest_expiry_loop())
    # One process reads WorkOS' log, so a request is pushed once.
    access_task = asyncio.create_task(_access_request_loop()) if workers_enabled and workos_auth.enabled() else None
    # Component self-tests (src/dependencies/component_checks.py): one worker runs them, chosen by a Redis lock.
    checks_task = None
    if workers_enabled and os.environ.get("COMPONENT_CHECKS", "1").strip().lower() not in {"0", "false", "no", "off"}:
        from src.dependencies import component_checks
        checks_task = asyncio.create_task(component_checks.runner_loop())

    # Start the per-source ingestion scheduler (APScheduler, in-process).
    # Failure to start is logged but non-fatal — app continues to serve
    # even if brain_sources rows are missing or misconfigured.
    if workers_enabled:
        try:
            from src.services.brain_ingestion.scheduler import (
                start_ingestion_scheduler,
            )
            await start_ingestion_scheduler()
        except Exception:
            logging.getLogger("src.services.brain_ingestion.scheduler").exception(
                "ingestion_scheduler_failed_to_start"
            )

    yield

    workos_warm_task.cancel()
    guest_task.cancel()
    if access_task is not None:
        access_task.cancel()
    if checks_task is not None:
        checks_task.cancel()
    if hook_task is not None:
        hook_task.cancel()
        with suppress(asyncio.CancelledError):
            await hook_task
    if workers_enabled:
        try:
            from src.services.brain_ingestion.scheduler import (
                shutdown_ingestion_scheduler,
            )
            await shutdown_ingestion_scheduler()
        except Exception:
            logging.getLogger("src.services.brain_ingestion.scheduler").exception(
                "ingestion_scheduler_shutdown_failed"
            )
    # Cleanup: close all connection pools and shared clients
    await close_all_pools()
    from src.dependencies.redis_client import close_async_redis
    await close_async_redis()
    from src.utils import close_s3_clients
    await close_s3_clients()


app = FastAPI(
    title="Ingabe",
    description="Open source, AI-native web GIS for Rwanda agriculture",
    version="0.0.1",
    # Don't show OpenAPI spec, docs, redoc
    openapi_url=None,
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Rate limiting (slowapi)
# ---------------------------------------------------------------------------

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Security middleware
# ---------------------------------------------------------------------------

# CORS — restrict to known origin (falls back to permissive for local dev)
_allowed_origin = os.environ.get("WEBSITE_DOMAIN", "http://localhost:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[_allowed_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add HSTS, CSP, and other security headers to every response."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        response: Response = await call_next(request)
        # HSTS — 2 years, includeSubDomains. Preload-eligible (longer max-age
        # also lets us submit to hstspreload.org later without re-bumping).
        # Single source of truth: nginx must NOT also add this header — the
        # browser would honor the first value and silently discard the second,
        # so we centralize header management here.
        response.headers["Strict-Transport-Security"] = (
            "max-age=63072000; includeSubDomains"
        )
        # Prevent MIME-type sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Clickjacking protection (skip if endpoint already set its own)
        if "X-Frame-Options" not in response.headers:
            response.headers["X-Frame-Options"] = "DENY"
        # Basic CSP — allow self and known external tile/API sources
        # Skip if endpoint already set a custom CSP (e.g. embed route)
        if "Content-Security-Policy" in response.headers:
            return response
        # CloudFlare Web Insights beacon — Cloudflare's free analytics
        # script. Loads from static.cloudflareinsights.com, beacons to
        # cloudflareinsights.com. Both must be in the CSP or the beacon
        # silently fails with a CSP violation in the browser console.
        s3_connect_src = " ".join(
            endpoint
            for endpoint in (
                os.environ.get("S3_ENDPOINT_URL", ""),
                os.environ.get("S3_PUBLIC_ENDPOINT_URL", ""),
            )
            if endpoint
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: https://*.posthog.com https://*.i.posthog.com https://static.cloudflareinsights.com; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob: https://*.arcgisonline.com https://tile.openstreetmap.org https://basemaps.cartocdn.com https://*.basemaps.cartocdn.com https://tiles.openfreemap.org https://workoscdn.com; "
            f"connect-src 'self' https://*.arcgisonline.com https://tile.openstreetmap.org https://basemaps.cartocdn.com https://*.basemaps.cartocdn.com https://tiles.openfreemap.org https://demotiles.maplibre.org https://isdasoil.s3.amazonaws.com https://*.r2.cloudflarestorage.com {s3_connect_src} https://*.posthog.com https://*.i.posthog.com https://cloudflareinsights.com ws: wss:; "
            "font-src 'self' https://demotiles.maplibre.org https://tiles.openfreemap.org; "
            "worker-src 'self' blob:; "
            "frame-ancestors 'none'"
        )
        return response


app.add_middleware(SecurityHeadersMiddleware)


# ---------------------------------------------------------------------------
# Request ID + Metrics middleware
# ---------------------------------------------------------------------------

# In-memory request metrics (per-worker, aggregated at /metrics)
_request_count = 0
_request_errors = 0
_request_latency_sum = 0.0
_request_latency_count = 0
_active_requests = 0
_UNCOUNTED_PATHS = frozenset({"/metrics", "/health", "/healthz", "/ready", "/api/health"})


class RequestIdMetricsMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID for distributed tracing and collect request metrics."""

    async def dispatch(self, request: Request, call_next) -> Response:
        global _request_count, _request_errors, _request_latency_sum, _request_latency_count, _active_requests

        # Generate or propagate request ID
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4())[:8])
        request.state.request_id = request_id

        # Prometheus's own scrapes and health probes are not traffic: counted, they hide a real error rate.
        counted = request.url.path not in _UNCOUNTED_PATHS
        _active_requests += 1
        if counted:
            _request_count += 1
        start = time.monotonic()
        status_code: int | None = None
        try:
            response: Response = await call_next(request)
            status_code = response.status_code
            if response.status_code >= 500 and counted:
                _request_errors += 1
            response.headers["X-Request-ID"] = request_id
            return response
        except Exception as exc:
            if counted:
                _request_errors += 1
            capture_backend_event(
                "backend_http_exception",
                properties={
                    "method": request.method,
                    "path_template": route_template(request),
                    "duration_ms": elapsed_ms(start),
                    "error_type": type(exc).__name__,
                    "request_id": request_id,
                },
            )
            raise
        finally:
            elapsed = time.monotonic() - start
            if counted:
                _request_latency_sum += elapsed
                _request_latency_count += 1
            _active_requests -= 1
            duration_ms = int(elapsed * 1000)
            slow_threshold_ms = int(os.environ.get("POSTHOG_SLOW_REQUEST_MS", "3000"))
            if status_code is not None and request.url.path.startswith("/api/"):
                if status_code >= 500:
                    capture_backend_event(
                        "backend_http_error",
                        properties={
                            "method": request.method,
                            "path_template": route_template(request),
                            "status_code": status_code,
                            "duration_ms": duration_ms,
                            "request_id": request_id,
                        },
                    )
                elif duration_ms >= slow_threshold_ms:
                    capture_backend_event(
                        "backend_http_slow_request",
                        properties={
                            "method": request.method,
                            "path_template": route_template(request),
                            "status_code": status_code,
                            "duration_ms": duration_ms,
                            "request_id": request_id,
                        },
                    )


app.add_middleware(RequestIdMetricsMiddleware)


# ---------------------------------------------------------------------------
# Cache-Control middleware (CDN & browser caching)
# ---------------------------------------------------------------------------

def _keeping_restricted(cache_control: str | None) -> bool:
    """Whether a route said its reply must not be kept (no-cache, no-store) or kept only by the viewer (private)."""
    directives = {part.split("=", 1)[0].strip().lower() for part in (cache_control or "").split(",")}
    return not directives.isdisjoint({"no-cache", "no-store", "private"})


class CacheControlMiddleware(BaseHTTPMiddleware):
    """Set Cache-Control headers for static assets, tiles, and API responses.

    The one owner of how long a tile may be kept, and by whom: whatever Cache-Control a tile route sets is replaced,
    unless it says the reply must not be kept (``no-cache`` / ``no-store``: a stand-in while the real tile cannot be
    made) or that only the viewer may keep it at an address otherwise public (``private``: a COG tile drawn from one
    of our own layers), which is left as the route said.
    """

    # Immutable hashed assets (Vite adds content hash to filenames)
    _IMMUTABLE_PREFIXES = ("/assets/", "/api/basemaps/terrain/")  # elevation tiles never change
    # Tile responses: the viewer's browser keeps them 5 min; a CDN keeps only tiles of public data (below)
    _TILE_SUFFIXES = (".mvt", ".pmtiles", ".pbf", ".png", ".webp")
    # Tiles of public data, which anyone may fetch without signing in, so a CDN (Cloudflare) may keep them and hand
    # them to anyone; a COG tile drawn from one of our own layers is sent private by its route. Every other tile needs
    # the viewer's sign-in (a layer's tiles, a map's picture): a CDN keeping one would hand it to the next request for
    # the same address, signed in or not.
    _PUBLIC_TILE_PREFIXES = ("/api/basemaps/", "/api/worldcover/", "/api/cog-tiles/")
    # A project's picture for link previews (/api/projects/{project_id}/social.webp), public by design
    _LINK_PREVIEW = ("/api/projects/", "/social.webp")
    # Favicons / static images — moderate cache
    _STATIC_FILES = ("/favicon-light.svg", "/favicon-dark.svg")

    @classmethod
    def _public_tile(cls, path: str) -> bool:
        """A tile of public data: anyone may fetch it without signing in."""
        start, end = cls._LINK_PREVIEW
        link_preview = path.startswith(start) and path.endswith(end) and path.count("/") == 4
        return link_preview or path.startswith(cls._PUBLIC_TILE_PREFIXES)

    async def dispatch(self, request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        path = request.url.path

        # Don't cache error responses, and say so: with no Cache-Control, Cloudflare keeps a 404 at an address that looks
        # like a file (a tile's .png) for 3 minutes, and the "not found" answered to someone who may not see a layer
        # would reach the layer's owner in place of its tile.
        if response.status_code >= 400:
            response.headers.setdefault("Cache-Control", "no-store")
            return response

        # Vite hashed assets — immutable, long cache
        if any(path.startswith(p) for p in self._IMMUTABLE_PREFIXES):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response

        # Tile responses — browser caches 5min; the CDN 1h, only tiles of public data
        if any(path.endswith(s) for s in self._TILE_SUFFIXES):
            if not _keeping_restricted(response.headers.get("Cache-Control")):
                response.headers["Cache-Control"] = (
                    "public, max-age=300, s-maxage=3600" if self._public_tile(path) else "private, max-age=300"
                )
            return response

        # Static files — CDN caches 1d, browser caches 1h
        if path in self._STATIC_FILES:
            response.headers["Cache-Control"] = "public, max-age=3600, s-maxage=86400"
            return response

        # API responses — no cache by default
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        # The SPA's index.html: revalidate every time, so a deploy is picked up
        # on the next load (without this, browsers kept the previous build).
        elif response.headers.get("content-type", "").startswith("text/html"):
            response.headers.setdefault("Cache-Control", "no-cache")

        return response


app.add_middleware(CacheControlMiddleware)
# Verifies the WorkOS session cookie for everything below (no-op unless AUTH_PROVIDER=workos)
app.add_middleware(WorkOSSessionMiddleware)

# Prometheus's scrape of /metrics every 15 s is not traffic; traced, it would bury the requests people make.
_UNTRACED_PATHS = frozenset({"/metrics"})
_http_tracer = trace.get_tracer("ingabe.http")


def _route_template(scope) -> str | None:
    """The matched route with its router prefix ("/api/maps/{map_id}/tree"). scope["route"].path alone lacks the
    prefix include_router adds ("/{map_id}/tree"), which would merge different routes; FastAPI keeps the full one on
    its route context. Pinned by src/test_request_tracing.py."""
    context = (scope.get("fastapi") or {}).get("effective_route_context")
    return getattr(context, "path", None) or getattr(scope.get("route"), "path", None)


def _url_without_query(span, url) -> None:
    """Outside calls are traced without their query string: some carry keys there."""
    if span is not None and span.is_recording():
        clean = str(url).split("?", 1)[0]
        span.set_attribute("http.url", clean)
        span.set_attribute("url.full", clean)


class TraceRequestMiddleware(BaseHTTPMiddleware):
    """One trace per request (exported to Tempo when OTEL_EXPORTER_OTLP_ENDPOINT is set; a no-op otherwise).

    The span is named after the route template ("GET /api/maps/{map_id}/tree"), never the raw path, so Tempo's
    per-route numbers (traces_spanmetrics_*, the Routes panels and alarms) stay one series per route. Paths no
    route matched (the app's pages and static files) are "GET other"."""

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.url.path in _UNTRACED_PATHS:
            return await call_next(request)
        with _http_tracer.start_as_current_span(f"{request.method} other", kind=trace.SpanKind.SERVER) as span:
            span.set_attribute("http.request.method", request.method)
            span.set_attribute("url.path", request.url.path[:200])
            try:
                response: Response = await call_next(request)
            except Exception as exc:
                span.set_status(trace.Status(trace.StatusCode.ERROR, type(exc).__name__))
                span.record_exception(exc)
                raise
            finally:
                template = _route_template(request.scope)
                if template:
                    span.update_name(f"{request.method} {template}")
                    span.set_attribute("http.route", str(template))
            span.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 500:
                span.set_status(trace.Status(trace.StatusCode.ERROR, f"HTTP {response.status_code}"))
            return response


# Outermost: the trace covers everything below, the session check included.
app.add_middleware(TraceRequestMiddleware)


# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------

@app.get("/healthz")
async def healthz():
    """Simple liveness probe — always returns 200.

    Used by Render's healthCheckPath so deploys aren't blocked by
    dependency failures during startup.  Use /health for detailed status.
    """
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.get("/ready")
async def readiness():
    """Readiness probe — returns 200 only when critical dependencies are up."""
    try:
        from src.structures import async_read_conn
        async with async_read_conn("readiness") as conn:
            await conn.fetchval("SELECT 1")
        return JSONResponse(status_code=200, content={"ready": True})
    except Exception as e:
        return JSONResponse(status_code=503, content={"ready": False, "error": str(e)})


# Headers the public front ends add (Cloudflare tunnel, Tailscale serve, nginx). Prometheus scrapes app:8000 on the
# Docker network without them; a request carrying one came from outside and must not read the metrics.
_PROXY_HEADERS = ("x-forwarded-for", "cf-connecting-ip", "x-real-ip", "forwarded")


@app.get("/internal/component-checks")
async def component_check_results(request: Request):
    """The latest result of every component self-test, with its detail. Internal only, like /metrics."""
    from src.dependencies import component_checks

    if any(h in request.headers for h in _PROXY_HEADERS):
        return Response(status_code=404)
    return JSONResponse(await component_checks.results())


@app.get("/internal/sage-turns")
async def sage_turn_summary(request: Request, days: int = 7):
    """What Sage did over the last days: per tool, per rule, and the latest turns (src/services/sage_turn_log.py).
    Internal only, like /metrics: the Ingabe Health page's snapshot reads it on the server."""
    from src.services import sage_answer_ratings, sage_turn_log

    if any(h in request.headers for h in _PROXY_HEADERS):
        return Response(status_code=404)
    days = max(1, min(days, sage_turn_log.RETENTION_DAYS))
    summary = await sage_turn_log.recent_summary(days)
    summary["ratings"] = await sage_answer_ratings.recent(days)
    return JSONResponse(summary, headers={"Cache-Control": "no-store"})


@app.get("/metrics")
async def metrics(request: Request):
    """Lightweight metrics endpoint for monitoring (Prometheus-compatible text format). Internal only."""
    from src.database.pool import _async_connection_pool, _async_read_pool
    from src.dependencies import health_metrics

    if any(h in request.headers for h in _PROXY_HEADERS):
        return Response(status_code=404)

    lines = []
    # Request metrics
    lines.append("# HELP http_requests_total Total HTTP requests")
    lines.append("# TYPE http_requests_total counter")
    lines.append(f"http_requests_total {_request_count}")
    lines.append("# HELP http_request_errors_total Total HTTP 5xx errors")
    lines.append("# TYPE http_request_errors_total counter")
    lines.append(f"http_request_errors_total {_request_errors}")
    lines.append("# HELP http_requests_active Currently active requests")
    lines.append("# TYPE http_requests_active gauge")
    lines.append(f"http_requests_active {_active_requests}")

    if _request_latency_count > 0:
        avg_latency = _request_latency_sum / _request_latency_count
        lines.append("# HELP http_request_duration_seconds_avg Average request duration")
        lines.append("# TYPE http_request_duration_seconds_avg gauge")
        lines.append(f"http_request_duration_seconds_avg {avg_latency:.4f}")

    # Database pool metrics
    if _async_connection_pool:
        lines.append("# HELP db_pool_size Current write pool size")
        lines.append("# TYPE db_pool_size gauge")
        lines.append(f"db_pool_size {_async_connection_pool.get_size()}")
        lines.append(f"db_pool_free {_async_connection_pool.get_idle_size()}")
        lines.append(f"db_pool_max {_async_connection_pool.get_max_size()}")
    if _async_read_pool:
        lines.append(f"db_read_pool_size {_async_read_pool.get_size()}")
        lines.append(f"db_read_pool_free {_async_read_pool.get_idle_size()}")

    lines += await health_metrics.metric_lines()
    from src.dependencies import component_checks
    lines += await component_checks.metric_lines()

    body = "\n".join(lines) + "\n"
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get("/health")
@app.get("/api/health")
async def health_check():
    """Detailed health check (PostgreSQL, Redis).

    Always returns 200 so monitoring tools can read the body.
    The "status" field is "healthy" or "degraded".
    """
    import asyncio

    async def _check_postgres() -> str:
        try:
            from src.structures import async_read_conn
            async with async_read_conn("health_check") as conn:
                await conn.fetchval("SELECT 1")
            return "ok"
        except Exception as e:
            return f"error: {e}"

    async def _check_redis() -> str:
        try:
            from src.dependencies.redis_client import get_async_redis_for_ping
            redis_client = await get_async_redis_for_ping()
            await redis_client.ping()
            await redis_client.aclose()
            return "ok"
        except Exception as e:
            return f"error: {e}"

    pg, redis_r = await asyncio.gather(_check_postgres(), _check_redis())
    checks = {"postgres": pg, "redis": redis_r}

    pg_ok = pg == "ok"
    all_ok = all(v == "ok" for v in checks.values())
    # If Postgres is down, the app can't serve requests — return 503 so
    # load balancers route traffic to healthy instances
    status_code = 200 if pg_ok else 503
    return JSONResponse(
        status_code=status_code,
        content={"status": "healthy" if all_ok else "degraded", "checks": checks},
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

app.include_router(
    postgres_routes.router,
    prefix="/api/maps",
    tags=["Maps"],
)
app.include_router(
    message_routes.router,
    prefix="/api/maps",
    tags=["Messages"],
)
app.include_router(
    websocket.router,
    prefix="/api/maps",
    tags=["WebSocket"],
)
app.include_router(
    answer_rating_routes.router,
    prefix="/api/maps",
    tags=["Maps"],
)
app.include_router(
    client_health_routes.router,
    prefix="/api",
    tags=["Health"],
)
app.include_router(
    layer_router,
    prefix="/api",
    tags=["Layers"],
)
app.include_router(
    drone_card_routes.router,
    prefix="/api",
    tags=["Drone cards"],
)
app.include_router(
    example_finder_routes.router,
    prefix="/api",
    tags=["Example finder"],
)
app.include_router(
    field_tap_routes.router,
    prefix="/api",
    tags=["Field outlines from taps"],
)
app.include_router(
    tower_routes.router,
    prefix="/api",
    tags=["Towers"],
)
app.include_router(
    attribute_table_router,
    prefix="/api",
    tags=["Attribute Tables"],
)
app.include_router(
    project_routes.project_router,
    prefix="/api/projects",
    tags=["Maps"],
)
app.include_router(
    basemap_router,
    prefix="/api/basemaps",
    tags=["Basemaps"],
)
app.include_router(
    conversation_routes.router,
    prefix="/api",
    tags=["Conversations"],
)
app.include_router(
    rwanda_router,
    prefix="/api",
    tags=["Rwanda"],
)
app.include_router(
    worldcover_router,
    tags=["WorldCover"],
)
app.include_router(auth_routes.pages, tags=["Auth"])
app.include_router(auth_routes.api, prefix="/api/auth", tags=["Auth"])
app.include_router(companies_routes.router, prefix="/api/admin/companies", tags=["Companies"])
app.include_router(access_request_routes.router, prefix="/api/access-requests", tags=["Access requests"])
app.include_router(
    profile_router,
    prefix="/api/user",
)
app.include_router(
    partner_router,
    prefix="/api/partner",
    tags=["Partner"],
)
app.include_router(
    cog_tile_router,
    tags=["COG Tiles"],
)


# TODO: this isn't useful right now. But we should work on it in the future
# mcp = FastApiMCP(
#     app,
#     name="Ingabe MCP",
#     description="GIS as an MCP",
#     exclude_operations=[
#         "upload_layer_to_map",
#         "view_layer_as_geojson",
#         "view_layer_as_pmtiles",
#         "view_layer_as_cog_tif",
#         "remove_layer_from_map",
#         "view_map_html",
#         "get_map_stylejson",
#         "describe_layer",
#     ],
# )
# mcp.mount()


app.mount("/assets", StaticFiles(directory="frontendts/dist/assets"), name="spa-assets")


@app.get("/favicon-light.svg")
async def get_favicon_light_svg():
    return FileResponse("frontendts/dist/favicon-light.svg")


@app.get("/favicon-dark.svg")
async def get_favicon_dark_svg():
    return FileResponse("frontendts/dist/favicon-dark.svg")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Catch-all for unhandled exceptions — log traceback, return JSON for /api/."""
    import traceback
    request_id = getattr(request.state, "request_id", "unknown")
    logging.getLogger("src").error(
        "Unhandled %s on %s %s [req=%s]: %s\n%s",
        type(exc).__name__, request.method, request.url.path, request_id,
        exc, traceback.format_exc(),
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": request_id},
    )


@app.exception_handler(StarletteHTTPException)
async def spa_server(request: Request, exc: StarletteHTTPException):
    # Don't handle API 404s - let them bubble up as real 404s.
    #
    # /internal/ has no routes since the Hermes callback was removed (2026-10-12);
    # it stays here so a stray call gets a JSON 404, not the SPA index.html.
    if (
        request.url.path.startswith("/api/")
        or request.url.path.startswith("/internal/")
        or request.url.path.startswith("/supertokens/")
        or request.url.path.startswith("/auth/")
        or request.url.path.startswith("/mcp")
    ):
        # Return standard JSON status response for API/internal/MCP routes.
        # Preserve structured detail (dict/list) instead of stringifying.
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    # For all other routes, return the SPA's index.html
    return FileResponse("frontendts/dist/index.html")
