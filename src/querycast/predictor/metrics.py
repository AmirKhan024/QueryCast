"""Evaluation metrics for latency predictions, with confidence intervals over templates.

- q-error = max(pred/actual, actual/pred). 1 is perfect, 2 means "off by 2x either way". It is
  the standard metric for cardinality and cost estimation because it treats over- and
  under-estimates the same and doesn't let large queries dominate.
- MAPE = mean(|pred - actual| / actual). Reported because people know it, but it punishes
  over-prediction without bound and barely punishes under-prediction, so q-error is the headline.
- Spearman: does the predictor rank queries in the right order?
- Slow-query precision / recall: treated as a classifier "is this query >= SLOW_MS?". Censored
  rows (timed out) are truly slow, so they count here even though they have no exact label.

Rows of the same template are correlated, so confidence intervals resample *templates* (with
replacement), not rows. A paired bootstrap uses the same resample for two predictors, which gives
an interval for "how much better is A than B" rather than two overlapping intervals.
"""

from collections.abc import Callable
from typing import Any

import numpy as np
from scipy.stats import spearmanr

FAST_MS = 10.0
SLOW_MS = 100.0  # verdicts: fast < 10 ms <= medium < 100 ms <= slow
INTERVAL_COVERAGE = 0.9


def q_error(pred: np.ndarray, actual: np.ndarray) -> np.ndarray:
    pred, actual = np.asarray(pred, dtype=float), np.asarray(actual, dtype=float)
    return np.maximum(pred / actual, actual / pred)


def verdict(ms: np.ndarray) -> np.ndarray:
    ms = np.asarray(ms, dtype=float)
    return np.where(ms < FAST_MS, "fast", np.where(ms < SLOW_MS, "medium", "slow"))


def _r(v: float | None, digits: int = 3) -> float | None:
    return None if v is None or not np.isfinite(v) else round(float(v), digits)


def regression_metrics(pred: np.ndarray, actual: np.ndarray) -> dict[str, Any]:
    q = q_error(pred, actual)
    rho = spearmanr(pred, actual).statistic if len(q) > 2 else None
    return {
        "rows": len(q),
        "q_error": {
            "p50": _r(np.quantile(q, 0.5)),
            "p90": _r(np.quantile(q, 0.9)),
            "p95": _r(np.quantile(q, 0.95)),
            "p99": _r(np.quantile(q, 0.99)),
            "max": _r(q.max()),
            "mean": _r(q.mean()),
        },
        "within_2x": _r(np.mean(q <= 2.0)),
        "mape": _r(np.mean(np.abs(pred - actual) / actual)),
        "median_ape": _r(np.median(np.abs(pred - actual) / actual)),
        "spearman": _r(rho),
        "verdict_accuracy": _r(np.mean(verdict(pred) == verdict(actual))),
    }


def slow_metrics(pred: np.ndarray, actual_slow: np.ndarray) -> dict[str, Any]:
    """Precision / recall of `pred >= SLOW_MS` against the true slow flag."""
    pred_slow = np.asarray(pred) >= SLOW_MS
    actual_slow = np.asarray(actual_slow, dtype=bool)
    tp = int(np.sum(pred_slow & actual_slow))
    fp = int(np.sum(pred_slow & ~actual_slow))
    fn = int(np.sum(~pred_slow & actual_slow))
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and precision + recall
        else None
    )
    return {
        "threshold_ms": SLOW_MS,
        "actual_slow": int(actual_slow.sum()),
        "predicted_slow": int(pred_slow.sum()),
        "precision": _r(precision),
        "recall": _r(recall),
        "f1": _r(f1),
    }


def interval_coverage(pred: np.ndarray, actual: np.ndarray, factor: float) -> float | None:
    if not len(pred):
        return None
    return _r(np.mean((actual >= pred / factor) & (actual <= pred * factor)))


def interval_factor(pred: np.ndarray, actual: np.ndarray, coverage: float = INTERVAL_COVERAGE):
    """Smallest k such that `coverage` of held-out rows fall within [pred/k, pred*k].

    Computed from out-of-fold predictions (templates the model didn't see), so the range reflects
    the error on new query shapes, not the training fit.
    """
    return float(np.quantile(q_error(pred, actual), coverage))


def _groups(groups: np.ndarray) -> list[np.ndarray]:
    _, inverse = np.unique(groups, return_inverse=True)
    order = np.argsort(inverse, kind="stable")
    counts = np.bincount(inverse)
    return np.split(order, np.cumsum(counts)[:-1])


def bootstrap(
    stat: Callable[[np.ndarray], float],
    groups: np.ndarray,
    n_boot: int = 1000,
    seed: int = 0,
) -> dict[str, Any]:
    """95% percentile interval of `stat(row_indices)` when resampling whole groups."""
    members = _groups(np.asarray(groups))
    point = stat(np.concatenate(members))
    if len(members) < 2 or n_boot <= 0:
        return {"point": _r(point), "ci95": None, "groups": len(members)}
    rng = np.random.default_rng(seed)
    values = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, len(members), size=len(members))
        values[b] = stat(np.concatenate([members[i] for i in pick]))
    lo, hi = np.quantile(values, [0.025, 0.975])
    return {"point": _r(point), "ci95": [_r(lo), _r(hi)], "groups": len(members)}


def q_quantile(pred: np.ndarray, actual: np.ndarray, q: float) -> Callable[[np.ndarray], float]:
    errors = q_error(pred, actual)
    return lambda idx: float(np.quantile(errors[idx], q))


def paired_ratio(
    pred_a: np.ndarray, pred_b: np.ndarray, actual: np.ndarray, q: float
) -> Callable[[np.ndarray], float]:
    """q-error quantile of A divided by that of B on the same rows (< 1: A is better)."""
    ea, eb = q_error(pred_a, actual), q_error(pred_b, actual)
    return lambda idx: float(np.quantile(ea[idx], q) / np.quantile(eb[idx], q))
