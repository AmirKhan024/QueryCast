"""HTTP API: endpoints, error format, security headers, limits. Fake database, small real model."""

import pytest
from fastapi.testclient import TestClient

from querycast import __version__
from querycast.api import main
from querycast.api.examples import EXAMPLES, workload_queries
from querycast.service.guard import UnsafeSQL, check_sql
from querycast.service.predict import BENCH_TABLES, PredictionService
from tests.unit.service_fakes import FakeExplainer, tiny_predictor


@pytest.fixture(scope="module")
def predictor():
    return tiny_predictor()


@pytest.fixture
def fake(predictor):
    return FakeExplainer()


@pytest.fixture
def client(monkeypatch, fake, predictor):
    service = PredictionService(fake, predictor)
    monkeypatch.setattr(main, "service_factory", lambda _settings: (service, lambda: None))
    with TestClient(main.app) as c:
        yield c


def test_health_needs_no_dependencies():
    r = TestClient(main.app).get("/health")  # no lifespan: nothing else is started
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__}


def test_ready_when_database_model_and_data_are_there(client):
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "database": "ok", "model": "loaded", "data": "ok"}


def test_ready_returns_503_without_leaking_details(client, fake):
    fake.error = ConnectionError("password=hunter2 host=secret-host")
    r = client.get("/ready")
    assert r.status_code == 503
    assert "hunter2" not in r.text and "secret-host" not in r.text


def test_not_ready_without_a_model(monkeypatch, fake):
    service = PredictionService(fake, None)
    monkeypatch.setattr(main, "service_factory", lambda _s: (service, lambda: None))
    with TestClient(main.app) as c:
        r = c.get("/ready")
    assert r.status_code == 503 and r.json()["model"] == "missing"


def test_not_ready_without_benchmark_data(monkeypatch, predictor):
    service = PredictionService(FakeExplainer(schemas=[]), predictor)
    monkeypatch.setattr(main, "service_factory", lambda _s: (service, lambda: None))
    with TestClient(main.app) as c:
        assert c.get("/ready").json()["data"] == "missing"


def test_predict_ok(client):
    r = client.post("/api/predict", json={"sql": "SELECT count(*) FROM call_records", "scale": "l"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["low_ms"] < body["predicted_ms"] < body["high_ms"]
    assert body["model_id"] == "gbm_test"
    assert r.headers["cache-control"] == "no-store"


def test_refused_sql_gets_a_clear_error_and_never_reaches_the_db(client, fake):
    r = client.post("/api/predict", json={"sql": "DROP TABLE subscribers"})
    assert r.status_code == 422
    assert r.json() == {
        "error": {"code": "not_select", "message": "only SELECT is allowed (found DROP)"}
    }
    assert fake.calls == []


def test_validation_errors_do_not_echo_the_input(client):
    r = client.post("/api/predict", json={"sql": "x" * 30_000})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_request"
    assert "xxxx" not in r.text
    assert client.post("/api/predict", json={"scale": "l"}).status_code == 422


def test_oversized_bodies_are_refused_before_parsing(client):
    r = client.post(
        "/api/predict",
        content=b'{"sql": "' + b"a" * 70_000 + b'"}',
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 413


def test_rate_limit(monkeypatch, fake, predictor):
    service = PredictionService(fake, predictor)
    monkeypatch.setattr(main, "service_factory", lambda _s: (service, lambda: None))
    with TestClient(main.app) as c:
        c.app.state.limiter = main.RateLimiter(per_minute=3)
        codes = [
            c.post("/api/predict", json={"sql": "SELECT 1 FROM plans"}).status_code
            for _ in range(5)
        ]
    assert codes == [200, 200, 200, 429, 429]


def test_rate_limiter_refills_and_stays_bounded():
    rl = main.RateLimiter(per_minute=60, max_clients=2)
    assert rl.allow("a", now=0.0)
    for _ in range(59):
        rl.allow("a", now=0.0)
    assert not rl.allow("a", now=0.0)
    assert rl.allow("a", now=1.0)  # one token per second comes back
    rl.allow("b", now=1.0)
    rl.allow("c", now=1.0)
    assert len(rl.buckets) == 2 and "a" not in rl.buckets


def test_security_headers_on_every_response(client):
    for path in ("/", "/health", "/api/info", "/static/app.js"):
        r = client.get(path)
        assert r.status_code == 200, path
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp
        assert r.headers["x-content-type-options"] == "nosniff"


def test_ui_uses_no_inline_scripts_or_html_injection(client):
    page = client.get("/").text
    assert "<script>" not in page and "onclick" not in page
    js = client.get("/static/app.js").text
    assert "innerHTML" not in js and "eval(" not in js


def test_info_and_examples(client):
    info = client.get("/api/info").json()
    assert info["model_id"] == "gbm_test" and info["scales"] == ["xs", "l"]
    assert info["plans_match_reference"] is True
    assert info["reference_server"].startswith("test box")
    examples = client.get("/api/examples").json()
    assert examples == EXAMPLES


def test_examples_are_accepted_by_the_guard_except_the_refusal_demo():
    for ex in EXAMPLES:
        if ex["title"].startswith("Refused"):
            with pytest.raises(UnsafeSQL):
                check_sql(ex["sql"], "bench_l", BENCH_TABLES)
        elif ex["title"].startswith("Workload"):
            parts = workload_queries(ex["sql"])
            assert len(parts) == 3
            for q in parts:
                check_sql(q, "bench_l", BENCH_TABLES)
            with pytest.raises(UnsafeSQL):  # as one text it's several statements: Predict refuses
                check_sql(ex["sql"], "bench_l", BENCH_TABLES)
        else:
            check_sql(ex["sql"], "bench_l", BENCH_TABLES)


def test_docs_page_is_disabled(client):
    assert client.get("/docs").status_code == 404


def test_chunked_bodies_are_limited_while_streaming(client):
    """No Content-Length header: the size must be counted as the body arrives."""

    def chunks():
        for _ in range(20):
            yield b"x" * 8192

    r = client.post("/api/predict", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "too_large"
    assert "content-security-policy" in r.headers


def test_ready_reuses_a_recent_database_check(client, fake):
    """Hammering /ready must not tie up the connection pool."""
    before = fake.schema_calls
    for _ in range(20):
        assert client.get("/ready").status_code == 200
    assert fake.schema_calls - before <= 1


def test_rate_limit_key_groups_ipv6_by_64():
    a = main.client_key("2001:db8:1:2:aaaa::1")
    b = main.client_key("2001:db8:1:2:bbbb::2")
    assert a == b == "2001:db8:1:2::/64"
    assert main.client_key("203.0.113.7") == "203.0.113.7"
    assert main.client_key("testclient") == "testclient"
