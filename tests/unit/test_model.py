"""The converted-cost baseline, the gradient-boosted model, and model artifacts."""

import numpy as np
import pytest

from querycast.predictor.features import COST_ONLY_FEATURES, FEATURE_NAMES
from querycast.predictor.model import (
    CostBaseline,
    GbmModel,
    TrainedPredictor,
    load,
    save,
)

PLAN = {"Plan": {"Node Type": "Seq Scan", "Total Cost": 100.0, "Plan Rows": 10, "Plan Width": 8}}


def synthetic(n: int = 600, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Features whose latency depends non-linearly on two columns, with a little noise."""
    rng = np.random.default_rng(seed)
    x = np.zeros((n, len(FEATURE_NAMES)))
    cost = FEATURE_NAMES.index("root_log_total_cost")
    sort = FEATURE_NAMES.index("log_sort_bytes")
    x[:, cost] = rng.uniform(0, 15, n)
    x[:, sort] = rng.uniform(0, 20, n)
    log_ms = 0.8 * x[:, cost] - 6 + np.where(x[:, sort] > 15, 2.0, 0.0) + rng.normal(0, 0.1, n)
    return x, np.exp(log_ms)


def test_baseline_recovers_a_known_line():
    cost = np.array([10.0, 100.0, 1000.0, 10000.0])
    ms = np.exp(-3.0 + 0.9 * np.log1p(cost))
    b = CostBaseline().fit(cost, ms)
    assert b.slope == pytest.approx(0.9) and b.intercept == pytest.approx(-3.0)
    assert np.allclose(b.predict(cost), ms)


def test_baseline_with_a_single_cost_predicts_the_mean_level():
    b = CostBaseline().fit(np.array([5.0, 5.0]), np.array([1.0, 4.0]))
    assert b.slope == 0.0 and b.predict(np.array([123.0]))[0] == pytest.approx(2.0)


def test_gbm_learns_a_nonlinear_effect_and_is_deterministic():
    x, ms = synthetic()
    xt, mst = synthetic(seed=1)
    a = GbmModel().fit(x, ms).predict(xt)
    b = GbmModel().fit(x, ms).predict(xt)
    assert np.array_equal(a, b)
    q = np.maximum(a / mst, mst / a)
    assert np.median(q) < 1.2  # learned the step in log_sort_bytes too


def test_cost_only_model_uses_only_cost_columns():
    x, ms = synthetic()
    m = GbmModel(feature_names=COST_ONLY_FEATURES).fit(x, ms)
    assert m.booster.num_feature() == len(COST_ONLY_FEATURES)
    assert set(m.importance()) == set(COST_ONLY_FEATURES)


def test_wrong_feature_width_is_rejected():
    with pytest.raises(ValueError, match="feature columns"):
        GbmModel().fit(np.zeros((30, 3)), np.ones(30))
    with pytest.raises(RuntimeError, match="not trained"):
        GbmModel().predict(np.zeros((1, len(FEATURE_NAMES))))


def test_save_and_load_round_trip(tmp_path):
    x, ms = synthetic()
    model = GbmModel().fit(x, ms)
    predictor = TrainedPredictor(model, CostBaseline(-2.0, 0.8), 2.5, {"dataset": {"run_id": "r"}})
    out = save(predictor, tmp_path, "gbm_test")
    assert sorted(p.name for p in out.iterdir()) == ["meta.json", "model.txt"]  # no pickle
    loaded = load(tmp_path, "gbm_test")
    assert np.array_equal(loaded.model.predict(x), model.predict(x))
    assert loaded.interval_factor == 2.5 and loaded.baseline.slope == 0.8
    assert loaded.meta["dataset"]["run_id"] == "r"
    [p] = loaded.predict_ms([PLAN])
    assert p["low_ms"] < p["predicted_ms"] < p["high_ms"]
    assert p["high_ms"] / p["predicted_ms"] == pytest.approx(2.5)


def test_residual_model_falls_back_to_the_cost_line_outside_training_data():
    """Trees can't extrapolate; the residual model follows the baseline where data is missing."""
    rng = np.random.default_rng(2)
    cost_col = FEATURE_NAMES.index("root_log_total_cost")
    x = np.zeros((400, len(FEATURE_NAMES)))
    x[:, cost_col] = rng.uniform(0, 8, 400)  # training costs up to e^8
    ms = np.exp(0.9 * x[:, cost_col] - 5)
    far = np.zeros((1, len(FEATURE_NAMES)))
    far[0, cost_col] = 16.0  # never seen: true latency e^(14.4 - 5)
    truth = np.exp(0.9 * 16 - 5)
    residual = GbmModel().fit(x, ms).predict(far)[0]
    plain = GbmModel(residual=False).fit(x, ms).predict(far)[0]
    assert max(residual / truth, truth / residual) < 1.5
    assert truth / plain > 100  # the plain tree model is stuck at the training maximum


def test_residual_offset_is_saved_and_used(tmp_path):
    x, ms = synthetic()
    model = GbmModel().fit(x, ms)
    save(TrainedPredictor(model, CostBaseline(), 2.0, {}), tmp_path, "res")
    loaded = load(tmp_path, "res")
    assert loaded.model.residual and loaded.model.offset == model.offset
    assert np.allclose(loaded.model.predict(x), model.predict(x))
