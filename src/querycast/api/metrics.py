"""Prometheus metrics for the API (scraped at /metrics on the internal network only).

Every label value comes from a fixed set we control (route templates, our error codes, verdicts),
never from user input, so a client can't create unbounded series.
"""

import re
import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from starlette.requests import Request
from starlette.responses import Response

REQUESTS = Counter(
    "querycast_http_requests_total", "HTTP requests by route and status.", ["route", "status"]
)
LATENCY = Histogram(
    "querycast_http_request_duration_seconds",
    "Time to answer an HTTP request, by route.",
    ["route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
ERRORS = Counter(
    "querycast_errors_total",
    "Requests answered with one of our error codes (refused SQL, unknown scale, busy, ...).",
    ["code"],
)
PREDICTIONS = Counter("querycast_predictions_total", "Latency predictions by verdict.", ["verdict"])
EXPLANATIONS = Counter(
    "querycast_explanations_total",
    "Index-advice explanations by source (llm/template) and reason; cache hits not counted.",
    ["source", "reason"],
)
MODEL = Gauge("querycast_model_info", "The loaded latency model (value 1).", ["model_id"])

_CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_VERDICTS = {"fast", "medium", "slow"}

# Series exist from the start at 0. Otherwise the first request creates a series whose first
# sample is already 1, and rate()/increase() can't see that request (dashboards show 0 or NaN).
_ROUTES = ("/api/predict", "/api/advise", "/api/info", "/api/examples", "/ready", "/health")
_KNOWN_CODES = (
    "not_select", "multiple_statements", "function_not_allowed", "table_not_allowed",
    "type_not_allowed", "syntax_error", "too_long", "too_complex", "invalid_request",
    "rate_limited", "explain_error", "unknown_scale", "busy", "database_unavailable",
)  # fmt: skip
for _route in _ROUTES:
    LATENCY.labels(_route)
    REQUESTS.labels(_route, "200")
for _code in _KNOWN_CODES:
    ERRORS.labels(_code)
for _verdict in _VERDICTS:
    PREDICTIONS.labels(_verdict)
for _source, _reason in (
    ("llm", "ok"),
    ("template", "failed_check"),
    ("template", "llm_error"),
    ("template", "no_api_key"),
):
    EXPLANATIONS.labels(_source, _reason)


def route_of(request: Request) -> str:
    """The matched route template ("/api/predict"), not the raw path: bounded label values."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


async def track(request: Request, call_next) -> Response:
    started = time.perf_counter()
    status = "500"
    try:
        response = await call_next(request)
        status = str(response.status_code)
        return response
    finally:
        route = route_of(request)
        REQUESTS.labels(route, status).inc()
        LATENCY.labels(route).observe(time.perf_counter() - started)


def error(code: str) -> None:
    ERRORS.labels(code if _CODE.match(code) else "other").inc()


def prediction(result: dict) -> None:
    verdict = result.get("verdict")
    PREDICTIONS.labels(verdict if verdict in _VERDICTS else "other").inc()


def explanation(result: dict) -> None:
    e = result.get("explanation")
    if not isinstance(e, dict) or e.get("cached"):
        return
    source = e.get("source") if e.get("source") in ("llm", "template") else "other"
    reason = e.get("reason") or "ok"
    EXPLANATIONS.labels(source, reason if _CODE.match(reason) else "other").inc()


def model_loaded(model_id: str | None) -> None:
    MODEL.clear()
    if model_id and _CODE.match(model_id.lower()):
        MODEL.labels(model_id).set(1)


def render() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
