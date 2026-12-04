"""The prediction service against real Postgres: real plans, the full pipeline, pooling."""

import dataclasses
from pathlib import Path

import pytest

from querycast.api.examples import EXAMPLES, workload_queries
from querycast.data import spec as S
from querycast.predictor.features import plan_features
from querycast.service.guard import check_sql, explain_sql
from querycast.service.predict import BENCH_TABLES, PostgresExplainer, PredictionService
from querycast.workload.generated import generate_templates
from querycast.workload.runner import EXPLAIN_PLAN, _reader
from querycast.workload.templates import TEMPLATES, WorkloadContext, build_queries
from tests.unit.service_fakes import tiny_predictor

pytestmark = pytest.mark.integration


@pytest.fixture
def test_scale(monkeypatch, bench_schema):
    """Expose the throwaway test schema (bench_pytest) as a scale named 'pytest'."""
    name = bench_schema.removeprefix("bench_")
    scales = {**S.SCALES, name: dataclasses.replace(S.SCALES["xs"], name=name)}
    monkeypatch.setattr(S, "SCALES", scales)
    return name


@pytest.fixture
def explainer(settings):
    e = PostgresExplainer(settings)
    e.open()
    yield e
    e.close()


def test_available_schemas_lists_only_complete_benchmark_schemas(explainer, test_scale):
    schemas = explainer.available_schemas()
    assert "bench_pytest" in schemas
    assert all(s.startswith("bench_") for s in schemas)


def test_examples_predict_on_real_plans(explainer, test_scale):
    svc = PredictionService(explainer, tiny_predictor())
    schemas = explainer.available_schemas()
    for ex in EXAMPLES:
        if ex["title"].startswith("Refused"):
            continue
        for sql in workload_queries(ex["sql"]):
            r = svc.predict(sql, test_scale, schemas)
            assert r["predicted_ms"] > 0 and r["plan"]["node"], ex["title"]


def test_verbose_plans_give_the_same_features_as_plain_plans(settings, bench_schema):
    """The service asks for VERBOSE (to see each relation's schema); training used plain plans."""
    conn = _reader(settings, bench_schema, 10_000)
    try:
        ctx = WorkloadContext(S.SCALES["xs"], 42)
        queries = build_queries(ctx, 1, templates=TEMPLATES + generate_templates(60))
        for q in queries:
            checked = check_sql(q.sql, bench_schema, BENCH_TABLES)
            plain = conn.execute(EXPLAIN_PLAN + q.sql).fetchone()[0][0]
            verbose = conn.execute(explain_sql(checked)).fetchone()[0][0]
            assert plan_features(plain) == plan_features(verbose), q.template_id
    finally:
        conn.close()


def test_user_errors_come_back_as_422_with_only_the_primary_message(explainer, test_scale):
    svc = PredictionService(explainer, tiny_predictor())
    from querycast.service.predict import ServiceError

    with pytest.raises(ServiceError) as err:
        svc.predict("SELECT nope FROM plans", test_scale, explainer.available_schemas())
    assert err.value.status == 422 and err.value.code == "explain_error"
    assert err.value.message == 'column "nope" does not exist'


def test_requests_leave_no_session_state_behind(explainer, test_scale):
    svc = PredictionService(explainer, tiny_predictor())
    svc.predict("SELECT count(*) FROM plans", test_scale, explainer.available_schemas())
    with explainer.pool.connection() as conn:
        search_path = conn.execute("SHOW search_path").fetchone()[0]
        timeout = conn.execute("SHOW statement_timeout").fetchone()[0]
        conn.rollback()
    assert "bench_" not in search_path
    assert timeout != "2s"  # SET LOCAL ended with the transaction


def test_champion_loads_if_present():
    """Locally (and on the server) the trained champion must load and match this code."""
    root = Path("artifacts/models")
    if not (root / "champion.json").is_file():
        pytest.skip("no trained champion here")
    from querycast.predictor.model import load_champion

    assert load_champion(root).meta["risk"]["version"] == "1"
