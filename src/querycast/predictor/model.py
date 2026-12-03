"""The two predictors compared in Stage 2, and how a trained model is saved and loaded.

- `CostBaseline`: the optimizer's own estimate converted to milliseconds. Postgres cost is in
  abstract units, so we fit `log(ms) = a + b * log(1 + cost)` on the training rows. This is the
  fair baseline: "what you'd get from EXPLAIN alone, calibrated to this machine".
- `GbmModel`: LightGBM regression on `log(ms)` from the plan features. Training on the log
  makes the squared-error loss care about *ratios* (q-error), not absolute milliseconds, so a
  2 ms query predicted as 4 ms counts as much as a 2 s query predicted as 4 s.

Artifacts are plain text (LightGBM's model format) plus JSON. No pickle: loading a pickled file
can run arbitrary code.
"""

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np

from querycast.predictor.features import FEATURE_NAMES, FEATURE_VERSION

MODEL_FORMAT = "querycast-gbm-1"
MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Fixed a priori; never tuned on test data. Deterministic for reproducible results.
GBM_PARAMS: dict[str, Any] = {
    "objective": "regression",
    "learning_rate": 0.05,
    "num_leaves": 31,
    "min_data_in_leaf": 20,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l2": 1.0,
    "seed": 42,
    "deterministic": True,
    "force_col_wise": True,
    "num_threads": 4,
    "verbosity": -1,
}
NUM_ROUNDS = 500


@dataclass
class CostBaseline:
    """log(ms) = intercept + slope * log(1 + optimizer total cost), fit by least squares."""

    intercept: float = 0.0
    slope: float = 1.0

    def fit(self, total_cost: np.ndarray, ms: np.ndarray) -> "CostBaseline":
        x, y = np.log1p(total_cost), np.log(ms)
        if np.ptp(x) == 0:  # a single distinct cost: only the level can be fit
            self.slope, self.intercept = 0.0, float(np.mean(y))
        else:
            self.slope, self.intercept = (float(v) for v in np.polyfit(x, y, 1))
        return self

    def predict(self, total_cost: np.ndarray) -> np.ndarray:
        return np.exp(self.intercept + self.slope * np.log1p(total_cost))

    def to_dict(self) -> dict[str, float]:
        return {"intercept": self.intercept, "slope": self.slope}


@dataclass
class GbmModel:
    """Gradient-boosted trees on log(latency). `feature_names` selects the columns used."""

    feature_names: tuple[str, ...] = FEATURE_NAMES
    params: dict[str, Any] = field(default_factory=lambda: dict(GBM_PARAMS))
    num_rounds: int = NUM_ROUNDS
    booster: lgb.Booster | None = None

    def _cols(self, x: np.ndarray) -> np.ndarray:
        if x.shape[1] != len(FEATURE_NAMES):
            raise ValueError(f"expected {len(FEATURE_NAMES)} feature columns, got {x.shape[1]}")
        idx = [FEATURE_NAMES.index(n) for n in self.feature_names]
        return x[:, idx]

    def fit(self, x: np.ndarray, ms: np.ndarray) -> "GbmModel":
        data = lgb.Dataset(
            self._cols(x),
            label=np.log(ms),
            feature_name=list(self.feature_names),
            free_raw_data=True,
        )
        self.booster = lgb.train(self.params, data, num_boost_round=self.num_rounds)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        if self.booster is None:
            raise RuntimeError("model is not trained")
        return np.exp(self.booster.predict(self._cols(x)))

    def importance(self) -> dict[str, float]:
        """Total split gain per feature (how much each feature reduced the loss)."""
        if self.booster is None:
            return {}
        gains = self.booster.feature_importance(importance_type="gain")
        return dict(
            sorted(
                ((n, round(float(g), 2)) for n, g in zip(self.feature_names, gains, strict=True)),
                key=lambda kv: -kv[1],
            )
        )


@dataclass
class TrainedPredictor:
    """What the service loads: the model, its calibration, and how it was produced."""

    model: GbmModel
    baseline: CostBaseline
    interval_factor: float  # 90% range: [pred / factor, pred * factor]
    meta: dict[str, Any]

    def predict_ms(self, explains: list[dict[str, Any]]) -> list[dict[str, float]]:
        from querycast.predictor.features import feature_matrix

        x = feature_matrix(explains)
        preds = self.model.predict(x)
        return [
            {
                "predicted_ms": float(p),
                "low_ms": float(p / self.interval_factor),
                "high_ms": float(p * self.interval_factor),
            }
            for p in preds
        ]


def check_model_id(model_id: str) -> str:
    if not MODEL_ID_PATTERN.fullmatch(model_id):
        raise ValueError(f"invalid model id: {model_id!r}")
    return model_id


def save(predictor: TrainedPredictor, root: Path, model_id: str) -> Path:
    out = root / check_model_id(model_id)
    out.mkdir(parents=True, exist_ok=False)
    if predictor.model.booster is None:
        raise RuntimeError("model is not trained")
    (out / "model.txt").write_text(predictor.model.booster.model_to_string(), encoding="utf-8")
    meta = {
        **predictor.meta,
        "format": MODEL_FORMAT,
        "model_id": model_id,
        "feature_version": FEATURE_VERSION,
        "feature_names": list(predictor.model.feature_names),
        "params": predictor.model.params,
        "num_rounds": predictor.model.num_rounds,
        "baseline": predictor.baseline.to_dict(),
        "interval_factor": predictor.interval_factor,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return out


def load(root: Path, model_id: str) -> TrainedPredictor:
    """Load a saved model, refusing anything that doesn't match this code's feature definition."""
    path = root / check_model_id(model_id)
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    if meta.get("format") != MODEL_FORMAT:
        raise ValueError(f"unsupported model format: {meta.get('format')!r}")
    if meta.get("feature_version") != FEATURE_VERSION:
        raise ValueError(
            f"model features v{meta.get('feature_version')} != code features v{FEATURE_VERSION}"
        )
    names = tuple(meta["feature_names"])
    if not set(names) <= set(FEATURE_NAMES):
        raise ValueError("model uses features this code doesn't produce")
    factor = float(meta["interval_factor"])
    if not (math.isfinite(factor) and factor >= 1.0):
        raise ValueError("invalid interval_factor")
    booster = lgb.Booster(model_str=(path / "model.txt").read_text(encoding="utf-8"))
    if tuple(booster.feature_name()) != names:
        raise ValueError("model file and metadata disagree on features")
    model = GbmModel(
        feature_names=names,
        params=meta["params"],
        num_rounds=meta["num_rounds"],
        booster=booster,
    )
    baseline = CostBaseline(**meta["baseline"])
    return TrainedPredictor(model, baseline, factor, meta)
