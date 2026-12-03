"""The predictor on real Postgres plans: features come from plain EXPLAIN only (leakage check),
and a model trained on real plans can be saved, loaded and used on a fresh plan."""

import json

import polars as pl
import pytest

from querycast.data.spec import SCALES
from querycast.predictor.evaluate import prepare
from querycast.predictor.features import plan_features
from querycast.predictor.model import CostBaseline, GbmModel, TrainedPredictor, load, save
from querycast.workload.runner import EXPLAIN_PLAN, EXPLAIN_RUN, _reader, plan_shape
from querycast.workload.templates import TEMPLATES, WorkloadContext, build_queries

pytestmark = pytest.mark.integration


@pytest.fixture
def bench_reader(settings, bench_schema):
    conn = _reader(settings, bench_schema, 10_000)
    yield conn
    conn.close()


def _explain(conn, prefix: str, query: str) -> dict:
    return conn.execute(prefix + query).fetchone()[0][0]


def test_plain_and_analyze_plans_give_identical_features(bench_reader):
    """If a feature read any execution field, the ANALYZE plan would give a different value."""
    queries = build_queries(WorkloadContext(SCALES["xs"], 42), 1)
    compared = 0
    for q in queries:
        plain = _explain(bench_reader, EXPLAIN_PLAN, q.sql)
        analyzed = _explain(bench_reader, EXPLAIN_RUN, q.sql)
        assert "Actual Rows" in json.dumps(analyzed) and "Actual Rows" not in json.dumps(plain)
        if plan_shape(plain["Plan"]) != plan_shape(analyzed["Plan"]):
            continue  # a re-plan between the two calls; nothing to compare
        assert plan_features(plain) == plan_features(analyzed), q.template_id
        compared += 1
    assert compared >= len(TEMPLATES) - 2


def test_train_save_load_predict_on_a_real_plan(bench_reader, tmp_path):
    rows = []
    for q in build_queries(WorkloadContext(SCALES["xs"], 42), 2):
        plan = _explain(bench_reader, EXPLAIN_PLAN, q.sql)
        # Synthetic label (cost-proportional) is enough to exercise the pipeline end to end.
        rows.append(
            {
                "run_id": "live",
                "dataset_version": "2",
                "hardware_id": "test",
                "template_id": q.template_id,
                "source": q.source,
                "family": q.family,
                "scale": "xs",
                "index_config": "pk_only",
                "status": "ok",
                "plan_json": json.dumps(plan),
                "median_ms": plan["Plan"]["Total Cost"] / 100 + 0.01,
                "est_total_cost": plan["Plan"]["Total Cost"],
            }
        )
    p = prepare(pl.DataFrame(rows))
    model = GbmModel(num_rounds=50).fit(p.x, p.ms)
    save(TrainedPredictor(model, CostBaseline().fit(p.cost, p.ms), 2.0, {}), tmp_path, "live")
    loaded = load(tmp_path, "live")
    fresh = _explain(bench_reader, EXPLAIN_PLAN, "SELECT count(*) FROM call_records")
    [pred] = loaded.predict_ms([fresh])
    assert 0 < pred["low_ms"] < pred["predicted_ms"] < pred["high_ms"]
