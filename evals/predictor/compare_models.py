"""Why LightGBM? A measured comparison of model families on the predictor's honest splits.

Every model gets the same 108 plan features, the same target (log of the measured latency) and
the same splits as the Stage 2 evaluation:
  - headline: train on the 200 generated templates, test on the 41 hand-written ones;
  - grouped 5-fold: every template tested once by a model that never saw it.
Censored rows (timeouts) are left out of training and of q-error, as in Stage 2.

Models (settings fixed before looking at results, none tuned on the test rows):
  cost_line        the optimizer's cost converted to ms: log(ms) = a + b*log(1+cost)
  linear           ridge regression on all 108 standardised features
  random_forest    500 deep trees on bootstrap samples, averaged (LightGBM's rf mode)
  gbm_plain        gradient-boosted trees (the same family as XGBoost), learning from zero
  gbm_residual     ours: the same boosting, starting from the cost line and learning a correction

    uv run python evals/predictor/compare_models.py data/datasets/20261203T063507Z
"""

import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl

from querycast.predictor.evaluate import make_splits, prepare
from querycast.predictor.metrics import q_error
from querycast.predictor.model import GBM_PARAMS, NUM_ROUNDS, CostBaseline, GbmModel

OUT = Path("reports/stage-2-results")
LOG_MIN, LOG_MAX = np.log(1e-3), np.log(1e7)  # keep a wild linear prediction finite

RF_PARAMS = {
    **GBM_PARAMS,
    "boosting": "rf",
    "num_leaves": 255,
    "min_data_in_leaf": 5,
    "bagging_fraction": 0.632,
    "bagging_freq": 1,
    "feature_fraction": 0.8,
    "lambda_l2": 0.0,
}


class Ridge:
    def __init__(self, alpha: float = 1.0):
        self.alpha = alpha

    def fit(self, x: np.ndarray, ms: np.ndarray) -> "Ridge":
        self.mu = x.mean(axis=0)
        self.sd = x.std(axis=0)
        self.sd[self.sd == 0] = 1.0
        z = (x - self.mu) / self.sd
        y = np.log(ms)
        self.b0 = y.mean()
        a = z.T @ z + self.alpha * np.eye(z.shape[1])
        self.w = np.linalg.solve(a, z.T @ (y - self.b0))
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        z = (x - self.mu) / self.sd
        return np.exp(np.clip(self.b0 + z @ self.w, LOG_MIN, LOG_MAX))


class Forest:
    def fit(self, x: np.ndarray, ms: np.ndarray) -> "Forest":
        self.booster = lgb.train(RF_PARAMS, lgb.Dataset(x, label=np.log(ms)), NUM_ROUNDS)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return np.exp(self.booster.predict(x))


MODELS = ("cost_line", "linear", "random_forest", "gbm_plain", "gbm_residual")


def fit_predict(name: str, p, tr: np.ndarray, te: np.ndarray) -> np.ndarray:
    x, ms = p.x, p.ms
    if name == "cost_line":
        return CostBaseline().fit(p.cost[tr], ms[tr]).predict(p.cost[te])
    if name == "linear":
        return Ridge().fit(x[tr], ms[tr]).predict(x[te])
    if name == "random_forest":
        return Forest().fit(x[tr], ms[tr]).predict(x[te])
    if name == "gbm_plain":
        return GbmModel(residual=False).fit(x[tr], ms[tr]).predict(x[te])
    if name == "gbm_residual":
        return GbmModel().fit(x[tr], ms[tr]).predict(x[te])
    raise ValueError(name)


def summary(pred: np.ndarray, actual: np.ndarray) -> dict:
    q = q_error(pred, actual)
    return {
        "rows": int(len(q)),
        "median_q": round(float(np.median(q)), 3),
        "p90_q": round(float(np.quantile(q, 0.9)), 3),
        "p99_q": round(float(np.quantile(q, 0.99)), 2),
        "max_q": round(float(q.max()), 1),
        "within_2x": round(float(np.mean(q <= 2)), 4),
    }


def main(dataset: str) -> Path:
    run = Path(dataset)
    p = prepare(pl.read_parquet(run / "workload.parquet"))
    splits = {s.name: s for s in make_splits(p)}
    out: dict = {
        "dataset": run.name,
        "rows_used": p.meta["rows_used"],
        "templates": p.meta["templates"],
        "note": "same features, target and splits for every model; settings fixed a priori",
        "splits": {},
    }
    for split_name in ("generated_to_handwritten", "grouped_kfold"):
        split = splits[split_name]
        res = {}
        for name in MODELS:
            started = time.perf_counter()
            preds = np.full(len(p.ms), np.nan)
            test_all = np.zeros(len(p.ms), dtype=bool)
            for train, test in split.folds:
                tr = train & p.ok
                preds[test] = fit_predict(name, p, tr, test)
                test_all |= test
            mask = test_all & p.ok
            res[name] = {**summary(preds[mask], p.ms[mask]),
                         "seconds": round(time.perf_counter() - started, 1)}  # fmt: skip
            print(split_name, name, res[name], flush=True)
        out["splits"][split_name] = res
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = OUT / f"model-comparison-{run.name}-{stamp}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(path)
    return path


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/datasets/20261203T063507Z")
