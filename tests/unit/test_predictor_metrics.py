"""Prediction metrics and the template-level bootstrap."""

import numpy as np
import pytest

from querycast.predictor import metrics as M


def test_q_error_is_symmetric_and_at_least_one():
    q = M.q_error(np.array([2.0, 1.0, 5.0]), np.array([1.0, 2.0, 5.0]))
    assert q.tolist() == [2.0, 2.0, 1.0]


def test_verdict_thresholds():
    v = M.verdict(np.array([0.5, 9.99, 10.0, 99.9, 100.0, 5000.0]))
    assert v.tolist() == ["fast", "fast", "medium", "medium", "slow", "slow"]


def test_regression_metrics_values():
    actual = np.array([1.0, 10.0, 100.0, 1000.0])
    pred = np.array([2.0, 10.0, 50.0, 1000.0])
    r = M.regression_metrics(pred, actual)
    assert r["rows"] == 4
    assert r["q_error"]["max"] == 2.0 and r["q_error"]["p50"] == 1.5
    assert r["within_2x"] == 1.0
    assert r["mape"] == pytest.approx((1.0 + 0 + 0.5 + 0) / 4, abs=1e-3)
    assert r["spearman"] == 1.0
    assert r["verdict_accuracy"] == 0.75  # 50 ms predicted "medium" for a 100 ms "slow" query


def test_slow_metrics_counts_and_empty_cases():
    pred = np.array([150.0, 50.0, 200.0, 10.0])
    actual_slow = np.array([True, True, False, False])
    s = M.slow_metrics(pred, actual_slow)
    assert (s["precision"], s["recall"], s["f1"]) == (0.5, 0.5, 0.5)
    none = M.slow_metrics(np.array([1.0]), np.array([False]))
    assert none["precision"] is None and none["recall"] is None and none["f1"] is None


def test_interval_factor_reaches_target_coverage():
    rng = np.random.default_rng(1)
    actual = np.exp(rng.normal(0, 2, 2000))
    pred = actual * np.exp(rng.normal(0, 0.5, 2000))
    k = M.interval_factor(pred, actual)
    assert k > 1
    assert M.interval_coverage(pred, actual, k) == pytest.approx(0.9, abs=0.01)


def test_bootstrap_resamples_groups_not_rows():
    # Group A: errors of 1, group B: errors of 3. Row-weighted mean = 2 (equal sizes).
    values = np.array([1.0] * 50 + [3.0] * 50)
    groups = np.array(["a"] * 50 + ["b"] * 50)
    r = M.bootstrap(lambda idx: float(values[idx].mean()), groups, n_boot=500, seed=3)
    assert r["point"] == 2.0 and r["groups"] == 2
    lo, hi = r["ci95"]
    # With only 2 groups the interval must be wide (all-A or all-B resamples are likely).
    assert lo == 1.0 and hi == 3.0


def test_bootstrap_is_deterministic_and_contains_point():
    rng = np.random.default_rng(0)
    errors = np.exp(np.abs(rng.normal(0, 1, 600)))
    groups = np.repeat(np.arange(60), 10)
    a = M.bootstrap(lambda idx: float(np.median(errors[idx])), groups, n_boot=200, seed=5)
    b = M.bootstrap(lambda idx: float(np.median(errors[idx])), groups, n_boot=200, seed=5)
    assert a == b
    assert a["ci95"][0] <= a["point"] <= a["ci95"][1]


def test_bootstrap_single_group_has_no_interval():
    r = M.bootstrap(lambda idx: 1.0, np.array(["a", "a"]), n_boot=100)
    assert r["ci95"] is None


def test_paired_ratio_below_one_when_first_is_better():
    actual = np.array([1.0, 2.0, 4.0, 8.0])
    good, bad = actual * 1.1, actual * 3.0
    stat = M.paired_ratio(good, bad, actual, 0.5)
    assert stat(np.arange(4)) == pytest.approx(1.1 / 3.0)
