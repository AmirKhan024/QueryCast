"""The prediction pipeline and risk flags, with a fake database and a small real model."""

import numpy as np
import pytest

from querycast.predictor import risk
from querycast.predictor.features import plan_features
from querycast.predictor.model import TrainedPredictor
from querycast.service.predict import PredictionService, ServiceError, check_plan, compact_plan
from tests.unit.service_fakes import FakeExplainer, limit_doc, plan_doc, scan, tiny_predictor

SQL = "SELECT count(*) FROM call_records"


@pytest.fixture(scope="module")
def predictor():
    return tiny_predictor()


def service(predictor, doc=None, checked=True):
    svc = PredictionService(FakeExplainer(doc), predictor)
    if checked:
        svc.check_server()
    return svc


def test_prediction_shape_and_range(predictor):
    svc = service(predictor)
    r = svc.predict(SQL, "l", ["bench_l"])
    assert r["low_ms"] < r["predicted_ms"] < r["high_ms"]
    assert r["high_ms"] / r["predicted_ms"] == pytest.approx(2.0, rel=2e-3)
    assert r["verdict"] in {"fast", "medium", "slow"}
    assert r["risks"] == []
    assert r["tables"] == ["call_records"]
    assert r["plan"]["node"] == "Seq Scan" and r["plan"]["relation"] == "call_records"
    assert r["plans_match_reference"] is True
    assert r["reference_server"].startswith("test box")


def test_only_plain_explain_is_sent_and_in_the_right_schema(predictor):
    svc = service(predictor)
    svc.predict(SQL, "l", ["bench_l"])
    text, schema = svc.explainer.calls[0]
    assert text == "EXPLAIN (VERBOSE, FORMAT JSON) " + SQL
    assert schema == "bench_l"


def test_unsafe_sql_never_reaches_the_database(predictor):
    svc = service(predictor)
    with pytest.raises(ServiceError) as err:
        svc.predict("SELECT pg_sleep(10)", "l", ["bench_l"])
    assert err.value.status == 422 and err.value.code == "function_not_allowed"
    assert svc.explainer.calls == []


def test_unknown_or_missing_scale_is_refused(predictor):
    svc = service(predictor)
    for scale in ("xl", "m", "../etc"):
        with pytest.raises(ServiceError) as err:
            svc.predict(SQL, scale, ["bench_l"])
        assert err.value.code == "unknown_scale"


def test_no_model_means_503():
    svc = PredictionService(FakeExplainer(), None)
    with pytest.raises(ServiceError) as err:
        svc.predict(SQL, "l", ["bench_l"])
    assert err.value.status == 503


def test_other_hardware_is_fine_when_plan_settings_match(predictor):
    # The fake server has different shared_buffers and minor version: plans still match.
    svc = service(predictor)
    assert svc.plan_mismatches == [] and svc.plans_match_reference


def test_different_plan_settings_are_reported(predictor):
    svc = service(predictor, checked=False)
    svc.explainer.settings["random_page_cost"] = "1.1"
    svc.check_server()
    assert svc.plan_mismatches == ["random_page_cost = 1.1 (reference: 4)"]
    r = svc.predict(SQL, "l", ["bench_l"])
    assert r["plans_match_reference"] is False


def test_unchecked_server_or_unknown_reference_is_not_claimed_to_match(predictor):
    assert service(predictor, checked=False).plans_match_reference is False
    svc = PredictionService(
        FakeExplainer(),
        TrainedPredictor(predictor.model, predictor.baseline, 2.0, {"model_id": "old"}),
    )
    svc.check_server()
    assert not svc.plans_match_reference


def test_plan_touching_another_schema_is_refused(predictor):
    # The guard would stop this first; the plan check is the second line of defense.
    svc = service(predictor, doc=plan_doc(100.0, schema="pg_catalog"))
    with pytest.raises(ServiceError) as err:
        svc.predict(SQL, "l", ["bench_l"])
    assert err.value.code == "table_not_allowed"


def test_check_plan_refuses_function_scans_outside_the_allowlist():
    doc = {"Plan": {"Node Type": "Function Scan", "Function Name": "pg_ls_dir", "Plans": []}}
    with pytest.raises(ServiceError):
        check_plan(doc, "bench_l")
    check_plan({"Plan": {"Node Type": "Function Scan", "Function Name": "unnest"}}, "bench_l")


def test_limit_optimism_widens_the_range_with_the_measured_factor(predictor):
    r = service(predictor, doc=limit_doc()).predict(SQL + " LIMIT 10", "l", ["bench_l"])
    codes = [x["code"] for x in r["risks"]]
    assert "limit_optimism" in codes
    factor = predictor.meta["risk"]["limit_optimism"]["interval_factor"]
    assert factor > 2.0
    assert r["high_ms"] / r["predicted_ms"] == pytest.approx(factor, rel=2e-3)


def test_risk_flags_unseen_operators_and_cost_beyond_training(predictor):
    meta = predictor.meta["risk"]
    doc = {
        "Plan": {
            "Node Type": "ProjectSet",
            "Total Cost": meta["max_total_cost"] * 10,
            "Plan Rows": 1,
            "Plan Width": 4,
            "Plans": [scan("plans", 1.0)],
        }
    }
    risks, factor = risk.assess(plan_features(doc), {"ProjectSet", "Seq Scan"}, meta)
    assert {r.code for r in risks} == {"unseen_operator", "beyond_training_cost"}
    assert "ProjectSet" in next(r.message for r in risks if r.code == "unseen_operator")
    assert factor is None  # no measured error to widen with: flagged, not invented


def test_models_without_risk_calibration_say_so():
    risks, factor = risk.assess(plan_features(plan_doc(1.0)), {"Seq Scan"}, None)
    assert [r.code for r in risks] == ["risk_checks_unavailable"] and factor is None


def test_calibration_needs_enough_risky_rows():
    x = np.zeros((10, len(plan_features(plan_doc(1.0)))))
    meta = risk.calibrate(x, np.ones(10), np.ones(10), x)
    assert meta["limit_optimism"]["rows"] == 0
    assert "interval_factor" not in meta["limit_optimism"]


def test_database_errors_pass_through_as_service_errors(predictor):
    svc = service(predictor)
    svc.explainer.error = ServiceError(422, "explain_error", 'column "nope" does not exist')
    with pytest.raises(ServiceError) as err:
        svc.predict(SQL, "l", ["bench_l"])
    assert err.value.code == "explain_error"


def test_compact_plan_is_bounded():
    deep = scan("plans", 1.0)
    for _ in range(50):
        deep = {"Node Type": "Nested Loop", "Total Cost": 1.0, "Plan Rows": 1, "Plans": [deep]}
    out = compact_plan(deep, [10])
    depth = 0
    while out["children"]:
        out, depth = out["children"][0], depth + 1
    assert depth == 9
