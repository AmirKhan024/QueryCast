"""Risk flags: say when a prediction deserves less trust than the usual 90% range suggests.

Calibrated at training time from the grouped out-of-fold predictions (templates the model had not
seen) and stored in the model metadata, so every number shown to a user is measured:

- `limit_optimism`: the planner expects a LIMIT to stop early (it costs the Limit at a small
  fraction of its input). Whether it really stops early depends on where matching rows sit in
  the data, which a plan can't show. Rows with `log_limit_discount >= 2` (the planner expects to
  read under ~1/7 of the input) had an out-of-fold p90 q-error of 6-8x vs 2.2x for the rest, so
  these predictions get the wider range measured on exactly those rows.
- `unseen_operator`: the plan uses a node type that never appeared in training.
- `beyond_training_cost`: the optimizer cost is above anything in training; the model then
  leans on the cost baseline (trees can't extrapolate).

The last two have no measured error to widen the range with, so they are flagged and explained,
and the range is marked as not covering them.
"""

from dataclasses import dataclass
from typing import Any

import numpy as np

from querycast.predictor import metrics as M
from querycast.predictor.features import FEATURE_NAMES, NODE_TYPES, OTHER, _slug

RISK_VERSION = "1"
LIMIT_DISCOUNT_RISK = 2.0  # log units: Limit cost below 1/e^2 (~1/7.4) of its input's
MIN_CALIBRATION_ROWS = 50  # fewer risky rows than this: too few to measure a range from

_LD = FEATURE_NAMES.index("log_limit_discount")
_COST = FEATURE_NAMES.index("root_log_total_cost")


@dataclass(frozen=True)
class Risk:
    code: str
    message: str


def _operator_slug(node_type: str) -> str:
    return _slug(node_type) if node_type in NODE_TYPES else OTHER


def calibrate(
    x_oof: np.ndarray, pred_oof: np.ndarray, actual_oof: np.ndarray, x_train: np.ndarray
) -> dict[str, Any]:
    """Risk metadata for a model trained on `x_train`, from out-of-fold predictions."""
    risky = x_oof[:, _LD] >= LIMIT_DISCOUNT_RISK
    limit: dict[str, Any] = {"threshold": LIMIT_DISCOUNT_RISK, "rows": int(risky.sum())}
    if risky.sum() >= MIN_CALIBRATION_ROWS:
        q = M.q_error(pred_oof[risky], actual_oof[risky])
        limit["interval_factor"] = M.interval_factor(pred_oof[risky], actual_oof[risky])
        limit["q_error_p50"] = round(float(np.median(q)), 3)
    seen = sorted(
        s
        for s in (*(_slug(n) for n in NODE_TYPES), OTHER)
        if x_train[:, FEATURE_NAMES.index(f"cnt_{s}")].max() > 0
    )
    return {
        "version": RISK_VERSION,
        "limit_optimism": limit,
        "seen_operators": seen,
        "max_total_cost": float(np.expm1(x_train[:, _COST].max())),
    }


def assess(
    features: dict[str, float], node_types: set[str], meta: dict[str, Any] | None
) -> tuple[list[Risk], float | None]:
    """(risk flags, widened interval factor or None) for one plan."""
    if not meta or meta.get("version") != RISK_VERSION:
        return [Risk("risk_checks_unavailable", "this model has no risk calibration")], None
    risks: list[Risk] = []
    factor = None
    limit = meta["limit_optimism"]
    if features["log_limit_discount"] >= limit["threshold"]:
        factor = limit.get("interval_factor")
        risks.append(
            Risk(
                "limit_optimism",
                "The plan expects LIMIT to stop early. How early depends on where matching rows "
                "sit in the data, which a plan can't show; plans like this had larger errors "
                "in testing, so the range is wider.",
            )
        )
    seen = set(meta["seen_operators"])
    unseen = sorted(n for n in node_types if _operator_slug(n) not in seen)
    if unseen:
        risks.append(
            Risk(
                "unseen_operator",
                f"The plan uses operators never seen in training ({', '.join(unseen)}); "
                "the range doesn't account for this.",
            )
        )
    cost = float(np.expm1(features["root_log_total_cost"]))
    if cost > meta["max_total_cost"]:
        risks.append(
            Risk(
                "beyond_training_cost",
                f"The optimizer cost ({cost:,.0f}) is above anything in training "
                f"({meta['max_total_cost']:,.0f}); the prediction leans on the cost-based "
                "estimate and the range doesn't account for this.",
            )
        )
    return risks, factor
