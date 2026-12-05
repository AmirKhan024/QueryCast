"""HTTP API and web UI.

/health        liveness: the process is up (no dependencies checked, so it stays cheap)
/ready         readiness: database reachable AND a model loaded, so traffic can be sent here
/api/info      model and data facts the UI shows
/api/examples  example queries
/api/predict   POST {sql, scale} -> predicted latency, range, verdict, risks, plan
/api/advise    POST {queries, scale, ...} -> recommended indexes (predicted), explanation
/metrics       Prometheus metrics (the proxy blocks it; Prometheus scrapes it inside Docker)
/              the web UI (static files, no framework)
"""

import ipaddress
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from querycast import __version__
from querycast.advisor.explain import Explainer
from querycast.api import metrics
from querycast.api.examples import EXAMPLES
from querycast.config import Settings, get_settings
from querycast.data import spec as S
from querycast.predictor.model import load_champion
from querycast.service.advise import MAX_INDEXES, MAX_QUERIES, AdviceService, AdvisorPool
from querycast.service.guard import MAX_SQL_CHARS
from querycast.service.predict import PostgresExplainer, PredictionService, ServiceError

logger = logging.getLogger("querycast.api")
STATIC = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024
READY_CACHE_S = 5.0  # /ready hits the database; repeated calls within this reuse the answer

# Strict browser policy: only our own scripts/styles, no inline code, no framing.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class RateLimiter:
    """Token bucket per client IP, in memory (one API process). Bounded: oldest clients drop.

    Enough for a single-instance demo; a shared store (Redis) is needed with several instances.
    """

    def __init__(self, per_minute: int, max_clients: int = 10_000):
        self.capacity = float(max(per_minute, 1))
        self.refill_per_s = self.capacity / 60.0
        self.max_clients = max_clients
        self.buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self.lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            tokens, last = self.buckets.pop(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.refill_per_s)
            allowed = tokens >= 1.0
            self.buckets[key] = (tokens - 1.0 if allowed else tokens, now)
            while len(self.buckets) > self.max_clients:
                self.buckets.popitem(last=False)
            return allowed


def client_key(host: str) -> str:
    """Rate-limit key: the IPv4 address, or the IPv6 /64 network (one home/server gets a whole
    /64, so per-address limits would be trivial to dodge)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class BodySizeLimit:
    """Counts request body bytes as they arrive and stops at the limit.

    Checking the Content-Length header alone is not enough: a chunked upload has none, and the
    whole body would be read into memory before validation (confirmed with a 200 KB request).
    """

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        received = 0

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise HTTPException(413, f"request body over {self.max_bytes} bytes")
            return message

        await self.app(scope, limited, send)


def build_service(settings: Settings) -> tuple[PredictionService, Callable[[], None]]:
    """The real service: a pooled read-only connection and the champion model."""
    explainer = PostgresExplainer(settings)
    explainer.open()
    try:
        predictor = load_champion(Path(settings.models_dir))
    except Exception as exc:  # serve /health and report not-ready instead of crashing
        logger.error("no model loaded: %s", type(exc).__name__)
        predictor = None
    return PredictionService(explainer, predictor), explainer.close


def build_advisor(
    settings: Settings, service: PredictionService
) -> tuple[AdviceService | None, Callable[[], None]]:
    """The index advisor, if this deployment has the advisor role's password configured."""
    if settings.db_advisor_password is None:
        logger.info("advisor disabled: QC_ADVISOR_PASSWORD is not set")
        return None, lambda: None
    pool = AdvisorPool(settings)
    explainer = Explainer(settings.llm_api_key, settings.llm_model)
    advisor = AdviceService(
        pool.connection, service.predictor, explainer, settings.explain_timeout_ms
    )
    return advisor, pool.close


# Swapped out by tests.
service_factory: Callable[[Settings], tuple[PredictionService, Callable[[], None]]]
service_factory = build_service
advisor_factory: Callable[
    [Settings, PredictionService], tuple[AdviceService | None, Callable[[], None]]
]
advisor_factory = build_advisor


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    service, close = service_factory(settings)
    advisor, close_advisor = advisor_factory(settings, service)
    app.state.service = service
    metrics.model_loaded(service.info().get("model_id"))
    app.state.advisor = advisor
    app.state.limiter = RateLimiter(settings.rate_limit_per_min)
    app.state.advise_limiter = RateLimiter(settings.advise_rate_limit_per_min)
    app.state.schemas = []
    app.state.schemas_at = 0.0
    try:
        yield
    finally:
        close_advisor()
        close()


app = FastAPI(
    title="QueryCast",
    version=__version__,
    lifespan=lifespan,
    docs_url=None,  # the Swagger page loads scripts from a CDN, which our CSP forbids
    redoc_url=None,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.add_middleware(BodySizeLimit, max_bytes=MAX_BODY_BYTES)


@app.middleware("http")
async def guard_requests(request: Request, call_next):
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
        response = _error(413, "too_large", f"request body over {MAX_BODY_BYTES} bytes")
    else:
        response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# added last, so it is the outermost layer and also times the requests refused above
app.middleware("http")(metrics.track)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status_code)


@app.exception_handler(ServiceError)
async def service_error(_request: Request, exc: ServiceError) -> JSONResponse:
    metrics.error(exc.code)
    return _error(exc.status, exc.code, exc.message)


@app.exception_handler(StarletteHTTPException)
async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    codes = {404: "not_found", 405: "method_not_allowed", 413: "too_large"}
    return _error(exc.status_code, codes.get(exc.status_code, "http_error"), str(exc.detail))


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # The default handler echoes the input back; a short reason is enough.
    metrics.error("invalid_request")
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
    return _error(422, "invalid_request", f"{where}: {first.get('msg', 'invalid')}".strip(": "))


def _service(request: Request) -> PredictionService:
    return request.app.state.service


def _schemas(request: Request, refresh: bool = False) -> list[str]:
    state = request.app.state
    stale = time.monotonic() - state.schemas_at > READY_CACHE_S
    if not state.schemas or (refresh and stale):
        service = _service(request)
        state.schemas = service.explainer.available_schemas()
        state.schemas_at = time.monotonic()
        if service.plan_mismatches is None:
            service.check_server()
    return state.schemas


def _scales(schemas: list[str]) -> list[str]:
    return [n for n in S.SCALES if S.SCALES[n].schema in schemas]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/ready")
def ready(request: Request, response: Response) -> dict[str, str]:
    try:
        schemas = _schemas(request, refresh=True)
    except Exception as exc:  # report not-ready instead of crashing
        # Log only the error type: messages can contain connection details.
        logger.warning("readiness check failed: %s", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "unreachable"}
    model_ok = _service(request).predictor is not None
    if not (model_ok and schemas):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if model_ok and schemas else "unavailable",
        "database": "ok",
        "model": "loaded" if model_ok else "missing",
        "data": "ok" if schemas else "missing",
    }


@app.get("/api/info")
def info(request: Request) -> dict[str, Any]:
    try:
        scales = _scales(_schemas(request))
    except Exception:
        scales = []
    advisor = request.app.state.advisor
    return {
        **_service(request).info(),
        "scales": scales,
        "version": __version__,
        "advisor": advisor is not None,
        "llm_explanations": bool(advisor and advisor.explainer and advisor.explainer.enabled),
    }


@app.get("/api/examples")
def examples() -> list[dict[str, str]]:
    return EXAMPLES


class PredictRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARS)
    scale: str = Field(default="l", max_length=8)


@app.post("/api/predict")
def predict(body: PredictRequest, request: Request) -> dict[str, Any]:
    client = request.client.host if request.client else "unknown"
    if not request.app.state.limiter.allow(client_key(client)):
        raise ServiceError(429, "rate_limited", "too many requests; wait a minute")
    try:
        schemas = _schemas(request)
    except Exception:
        raise ServiceError(503, "database_unavailable", "database unavailable") from None
    result = _service(request).predict(body.sql, body.scale, schemas)
    metrics.prediction(result)
    return result


class AdviseQuery(BaseModel):
    sql: str = Field(min_length=1, max_length=MAX_SQL_CHARS)
    per_hour: float = Field(default=1.0, gt=0, le=1_000_000)


class AdviseRequest(BaseModel):
    queries: list[AdviseQuery] = Field(min_length=1, max_length=MAX_QUERIES)
    scale: str = Field(default="l", max_length=8)
    inserts_per_hour: dict[str, float] = Field(default_factory=dict, max_length=10)
    max_indexes: int = Field(default=3, ge=1, le=MAX_INDEXES)
    explain: bool = True


@app.post("/api/advise")
def advise(body: AdviseRequest, request: Request) -> dict[str, Any]:
    client = request.client.host if request.client else "unknown"
    if not request.app.state.advise_limiter.allow(client_key(client)):
        raise ServiceError(429, "rate_limited", "too many advice requests; wait a minute")
    advisor: AdviceService | None = request.app.state.advisor
    if advisor is None:
        raise ServiceError(503, "advisor_unavailable", "the index advisor is not enabled here")
    if any(not 0 <= v <= 10_000_000 for v in body.inserts_per_hour.values()):
        raise ServiceError(422, "invalid_request", "inserts_per_hour: 0 to 10,000,000 per table")
    try:
        schemas = _schemas(request)
    except Exception:
        raise ServiceError(503, "database_unavailable", "database unavailable") from None
    result = advisor.advise(
        [(q.sql, q.per_hour) for q in body.queries],
        body.scale,
        schemas,
        body.inserts_per_hour,
        body.max_indexes,
        body.explain,
    )
    metrics.explanation(result)
    return result


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> Response:
    return metrics.render()


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
