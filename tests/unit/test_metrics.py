"""Prometheus metrics: what gets counted, and that user input can never become a label."""

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from querycast.api import main, metrics
from querycast.service.predict import PredictionService
from tests.unit.service_fakes import FakeExplainer, tiny_predictor


@pytest.fixture
def client(monkeypatch):
    service = PredictionService(FakeExplainer(), tiny_predictor())
    monkeypatch.setattr(main, "service_factory", lambda _settings: (service, lambda: None))
    with TestClient(main.app) as c:
        yield c


def value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_requests_are_counted_by_route_template_and_status(client):
    before = value("querycast_http_requests_total", route="/api/predict", status="200")
    r = client.post("/api/predict", json={"sql": "SELECT count(*) FROM call_records", "scale": "l"})
    assert r.status_code == 200, r.text
    assert value("querycast_http_requests_total", route="/api/predict", status="200") == before + 1
    verdict = r.json()["verdict"]
    assert value("querycast_predictions_total", verdict=verdict) >= 1
    assert value("querycast_http_request_duration_seconds_count", route="/api/predict") >= 1


def test_unknown_paths_share_one_label(client):
    before = value("querycast_http_requests_total", route="unmatched", status="404")
    for path in ("/x1", "/wp-admin/../../etc/passwd", "/" + "a" * 500):
        client.get(path)
    assert value("querycast_http_requests_total", route="unmatched", status="404") == before + 3
    body = client.get("/metrics").text
    assert "wp-admin" not in body and "a" * 100 not in body


def test_refused_sql_is_counted_by_error_code(client):
    before = value("querycast_errors_total", code="not_select")
    r = client.post("/api/predict", json={"sql": "DROP TABLE plans", "scale": "l"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_select"
    assert value("querycast_errors_total", code="not_select") == before + 1
    # the SQL text never appears in the metrics
    assert "DROP TABLE" not in client.get("/metrics").text


def test_invalid_requests_are_counted(client):
    before = value("querycast_errors_total", code="invalid_request")
    client.post("/api/predict", json={"sql": ""})
    assert value("querycast_errors_total", code="invalid_request") == before + 1


def test_explanation_sources_and_cache_hits():
    before = value("querycast_explanations_total", source="template", reason="failed_check")
    result = {"explanation": {"source": "template", "reason": "failed_check", "cached": False}}
    metrics.explanation(result)
    metrics.explanation({"explanation": {**result["explanation"], "cached": True}})  # not counted
    metrics.explanation({"explanation": {"source": "llm", "cached": False}})
    after = value("querycast_explanations_total", source="template", reason="failed_check")
    assert after == before + 1
    assert value("querycast_explanations_total", source="llm", reason="ok") >= 1


@pytest.mark.parametrize("bad", ["Robert'); DROP", "x" * 200, "UPPER", ""])
def test_codes_outside_our_format_become_other(bad):
    before = value("querycast_errors_total", code="other")
    metrics.error(bad)
    assert value("querycast_errors_total", code="other") == before + 1


def test_model_info_and_metrics_endpoint(client):
    body = client.get("/metrics")
    assert body.status_code == 200 and body.headers["content-type"].startswith("text/plain")
    assert "querycast_model_info{" in body.text
    assert "process_resident_memory_bytes" in body.text or "python_info" in body.text


def test_known_series_exist_at_zero_before_any_request():
    # without this, rate() can't see the first requests after a restart
    assert REGISTRY.get_sample_value("querycast_predictions_total", {"verdict": "slow"}) is not None
    labels = {"route": "/api/advise", "le": "+Inf"}
    assert (
        REGISTRY.get_sample_value("querycast_http_request_duration_seconds_bucket", labels)
        is not None
    )
    assert REGISTRY.get_sample_value("querycast_errors_total", {"code": "rate_limited"}) is not None
