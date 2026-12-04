"""/api/advise: request validation, availability, its own rate limit (fake advisor, no database)."""

import pytest
from fastapi.testclient import TestClient

from querycast.api import main
from querycast.service.predict import PredictionService, ServiceError
from tests.unit.service_fakes import FakeExplainer, tiny_predictor

Q = {"sql": "SELECT count(*) FROM call_records WHERE started_at > '2026-07-01'"}


class FakeAdvisor:
    explainer = None

    def __init__(self, error: ServiceError | None = None):
        self.calls: list[tuple] = []
        self.error = error

    def advise(self, queries, scale, schemas, inserts, max_indexes, explain):
        self.calls.append((queries, scale, schemas, inserts, max_indexes, explain))
        if self.error:
            raise self.error
        return {"status": "predicted", "recommended": []}


@pytest.fixture(scope="module")
def predictor():
    return tiny_predictor()


def _client(monkeypatch, predictor, advisor, advise_limit=100):
    service = PredictionService(FakeExplainer(), predictor)
    monkeypatch.setattr(main, "service_factory", lambda _s: (service, lambda: None))
    monkeypatch.setattr(main, "advisor_factory", lambda _s, _svc: (advisor, lambda: None))
    monkeypatch.setenv("QC_ADVISE_RATE_LIMIT_PER_MIN", str(advise_limit))
    main.get_settings.cache_clear()
    return TestClient(main.app)


@pytest.fixture(autouse=True)
def _fresh_settings():
    yield
    main.get_settings.cache_clear()


def test_advise_passes_the_request_through(monkeypatch, predictor):
    advisor = FakeAdvisor()
    with _client(monkeypatch, predictor, advisor) as c:
        r = c.post(
            "/api/advise",
            json={
                "queries": [Q, {**Q, "per_hour": 60}],
                "scale": "s",
                "inserts_per_hour": {"call_records": 2400},
                "max_indexes": 2,
            },
        )
        assert r.status_code == 200 and r.json()["status"] == "predicted"
        queries, scale, schemas, inserts, k, explain = advisor.calls[0]
        assert queries == [(Q["sql"], 1.0), (Q["sql"], 60.0)]
        assert (scale, inserts, k, explain) == ("s", {"call_records": 2400.0}, 2, True)
        assert c.get("/api/info").json()["advisor"] is True


def test_advisor_disabled_is_503(monkeypatch, predictor):
    with _client(monkeypatch, predictor, None) as c:
        r = c.post("/api/advise", json={"queries": [Q]})
        assert r.status_code == 503 and r.json()["error"]["code"] == "advisor_unavailable"
        assert c.get("/api/info").json()["advisor"] is False


@pytest.mark.parametrize(
    "body",
    [
        {"queries": []},
        {"queries": [Q] * 11},
        {"queries": [{**Q, "per_hour": 0}]},
        {"queries": [{**Q, "per_hour": 1e9}]},
        {"queries": [{"sql": ""}]},
        {"queries": [{"sql": "x" * 20_001}]},
        {"queries": [Q], "max_indexes": 6},
        {"queries": [Q], "inserts_per_hour": {"call_records": -1}},
        {"queries": [Q], "inserts_per_hour": {f"t{i}": 1 for i in range(11)}},
        {"queries": "SELECT 1"},
    ],
)
def test_invalid_requests_are_422_and_never_reach_the_advisor(monkeypatch, predictor, body):
    advisor = FakeAdvisor()
    with _client(monkeypatch, predictor, advisor) as c:
        r = c.post("/api/advise", json=body)
    assert r.status_code == 422, r.text
    assert advisor.calls == []
    assert "xxxxxxxxxx" not in r.text  # the input is not echoed back


def test_service_errors_keep_their_status(monkeypatch, predictor):
    advisor = FakeAdvisor(ServiceError(422, "too_complex", "advice took over 15 s"))
    with _client(monkeypatch, predictor, advisor) as c:
        r = c.post("/api/advise", json={"queries": [Q]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "too_complex"


def test_advise_has_its_own_stricter_rate_limit(monkeypatch, predictor):
    with _client(monkeypatch, predictor, FakeAdvisor(), advise_limit=2) as c:
        codes = [c.post("/api/advise", json={"queries": [Q]}).status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        # predictions are limited separately and still allowed
        assert c.post("/api/predict", json={"sql": Q["sql"], "scale": "l"}).status_code == 200
