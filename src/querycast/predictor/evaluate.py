"""The Stage 2 evaluation harness: honest splits, three predictors, metrics with intervals.

Splits (every one keeps test *templates* or test *data sizes* out of training):
- `generated_to_handwritten` (headline): train on the 200 generated templates, test on the 41
  hand-written ones. Realistic queries whose shapes the model never saw.
- `grouped_kfold`: 5 folds over all templates; each template is tested exactly once by a model
  that never saw it. Uses every template for testing.
- `heldout_scale`: train on the smaller scales, test on the largest. Templates are shared, so
  this isolates "does it extrapolate to more data?".
- `heldout_scale_and_templates`: both at once (the strictest).
- `leave_one_family_out`: hold out a whole hand-written family; generated shapes stay in training.

Predictors: `baseline` (optimizer cost converted to ms), `gbm_cost_only` (the same information as
the baseline, but non-linear), `gbm` (all plan features). The gap between the last two shows what
the plan structure adds beyond the optimizer's cost.

Rows that timed out (censored, latency > timeout) have no exact label: they are left out of
training and of q-error, but count as truly slow in slow-query precision / recall.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl

from querycast.predictor import metrics as M
from querycast.predictor.features import (
    COST_ONLY_FEATURES,
    FEATURE_VERSION,
    feature_matrix,
)
from querycast.predictor.model import GBM_PARAMS, NUM_ROUNDS, CostBaseline, GbmModel

PREDICTORS = ("baseline", "gbm_cost_only", "gbm")
HEADLINE = "generated_to_handwritten"
DEFAULT_FOLDS = 5
DEFAULT_BOOT = 1000


@dataclass
class Prepared:
    """A dataset ready for modelling: one entry per row with a plan (errors dropped)."""

    frame: pl.DataFrame
    x: np.ndarray
    ms: np.ndarray  # label; NaN for censored rows
    ok: np.ndarray  # has an exact label
    slow: np.ndarray  # truly slow (label >= SLOW_MS, or censored)
    cost: np.ndarray
    templates: np.ndarray
    source: np.ndarray
    family: np.ndarray
    scale: np.ndarray
    meta: dict[str, Any]


def prepare(df: pl.DataFrame) -> Prepared:
    usable = df.filter(
        pl.col("status").is_in(["ok", "timeout"]) & pl.col("plan_json").is_not_null()
    )
    explains = [json.loads(s) for s in usable["plan_json"].to_list()]
    ok = (usable["status"] == "ok").to_numpy()
    ms = usable["median_ms"].fill_null(np.nan).to_numpy().astype(float)
    ms[~ok] = np.nan
    slow = np.where(ok, np.nan_to_num(ms) >= M.SLOW_MS, True)
    meta = {
        "run_id": df["run_id"][0] if df.height else None,
        "dataset_version": df["dataset_version"][0] if df.height else None,
        "hardware_id": df["hardware_id"][0] if df.height else None,
        "rows": df.height,
        "rows_used": usable.height,
        "rows_ok": int(ok.sum()),
        "rows_censored": int((~ok).sum()),
        # Errors, and timeouts of the plain EXPLAIN itself: no plan, so nothing to predict from.
        "rows_dropped_no_plan": df.height - usable.height,
        "templates": usable["template_id"].n_unique(),
        "scales": sorted(usable["scale"].unique().to_list()),
    }
    return Prepared(
        frame=usable.select("template_id", "source", "family", "scale", "index_config"),
        x=feature_matrix(explains),
        ms=ms,
        ok=ok,
        slow=slow.astype(bool),
        cost=usable["est_total_cost"].to_numpy().astype(float),
        templates=usable["template_id"].to_numpy(),
        source=usable["source"].to_numpy(),
        family=usable["family"].to_numpy(),
        scale=usable["scale"].to_numpy(),
        meta=meta,
    )


# --------------------------------------------------------------------------- splits

Fold = tuple[np.ndarray, np.ndarray]  # (train mask, test mask)


@dataclass
class Split:
    name: str
    description: str
    folds: list[Fold]


def grouped_folds(templates: np.ndarray, k: int, seed: int) -> list[np.ndarray]:
    """Assign whole templates to k folds (shuffled, round-robin). Returns a test mask per fold."""
    unique = np.unique(templates)
    rng = np.random.default_rng(seed)
    order = rng.permutation(unique)
    k = min(k, len(unique))
    fold_of = {t: i % k for i, t in enumerate(order)}
    assignment = np.array([fold_of[t] for t in templates])
    return [assignment == i for i in range(k)]


def largest_scale(scales: np.ndarray) -> str | None:
    from querycast.data.spec import SCALES

    present = [s for s in SCALES if s in set(scales)]  # SCALES is ordered small -> large
    return present[-1] if len(present) > 1 else None


def make_splits(p: Prepared, k: int = DEFAULT_FOLDS, seed: int = 0) -> list[Split]:
    splits: list[Split] = []
    gen, hand = p.source == "generated", p.source == "handwritten"
    if gen.any() and hand.any():
        splits.append(
            Split(
                HEADLINE,
                "train on generated templates, test on the hand-written ones",
                [(gen, hand)],
            )
        )
    folds = grouped_folds(p.templates, k, seed)
    if len(folds) >= 2:
        splits.append(
            Split(
                "grouped_kfold",
                f"{len(folds)}-fold cross-validation grouped by template (all templates)",
                [(~f, f) for f in folds],
            )
        )
    big = largest_scale(p.scale)
    if big is not None:
        is_big = p.scale == big
        splits.append(
            Split(
                "heldout_scale",
                f"train on smaller scales, test on scale {big} (templates shared)",
                [(~is_big, is_big)],
            )
        )
        if len(folds) >= 2:
            splits.append(
                Split(
                    "heldout_scale_and_templates",
                    f"grouped folds, and only scales below {big} in training / {big} in test",
                    [(~f & ~is_big, f & is_big) for f in folds],
                )
            )
    families = sorted(set(p.family[hand]))
    if len(families) >= 2:
        splits.append(
            Split(
                "leave_one_family_out",
                "hold out one hand-written family at a time (generated shapes stay in training)",
                [(p.family != fam, p.family == fam) for fam in families],
            )
        )
    return splits


# --------------------------------------------------------------------------- fitting


def _fit_predict(p: Prepared, train: np.ndarray, test: np.ndarray) -> dict[str, np.ndarray]:
    """Train each predictor on train ∩ labelled rows; predict every test row."""
    tr = train & p.ok
    if tr.sum() < 10:
        raise ValueError(f"too few labelled training rows ({int(tr.sum())})")
    baseline = CostBaseline().fit(p.cost[tr], p.ms[tr])
    cost_only = GbmModel(feature_names=COST_ONLY_FEATURES).fit(p.x[tr], p.ms[tr])
    full = GbmModel().fit(p.x[tr], p.ms[tr])
    return {
        "baseline": baseline.predict(p.cost[test]),
        "gbm_cost_only": cost_only.predict(p.x[test]),
        "gbm": full.predict(p.x[test]),
    }


def run_split(p: Prepared, split: Split) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Pool out-of-sample predictions across the split's folds. Returns (test mask, predictions)."""
    test_all = np.zeros(len(p.ms), dtype=bool)
    preds = {name: np.full(len(p.ms), np.nan) for name in PREDICTORS}
    for train, test in split.folds:
        if not test.any():
            continue
        if (train & test).any():
            raise AssertionError(f"{split.name}: train and test overlap")  # leakage guard
        fold_preds = _fit_predict(p, train, test)
        for name in PREDICTORS:
            preds[name][test] = fold_preds[name]
        test_all |= test
    return test_all, preds


# --------------------------------------------------------------------------- scoring


def _score(
    p: Prepared, test: np.ndarray, preds: dict[str, np.ndarray], n_boot: int, seed: int
) -> dict[str, Any]:
    lab = test & p.ok
    groups = p.templates[lab]
    actual = p.ms[lab]
    out: dict[str, Any] = {
        "test_rows": int(test.sum()),
        "test_rows_labelled": int(lab.sum()),
        "test_templates": len(np.unique(p.templates[test])),
        "predictors": {},
    }
    if not lab.any():
        return out
    for name in PREDICTORS:
        pr = preds[name][lab]
        res = M.regression_metrics(pr, actual)
        res["q_error_p50_ci"] = M.bootstrap(M.q_quantile(pr, actual, 0.5), groups, n_boot, seed)
        res["q_error_p90_ci"] = M.bootstrap(M.q_quantile(pr, actual, 0.9), groups, n_boot, seed)
        res["slow"] = M.slow_metrics(preds[name][test], p.slow[test])
        out["predictors"][name] = res
    gbm, base = preds["gbm"][lab], preds["baseline"][lab]
    out["gbm_over_baseline"] = {
        f"q_error_{q}_ratio": M.bootstrap(
            M.paired_ratio(gbm, base, actual, v), groups, n_boot, seed
        )
        for q, v in (("p50", 0.5), ("p90", 0.9))
    }
    per_scale = {}
    for scale in sorted(set(p.scale[lab])):
        s = p.scale[lab] == scale
        per_scale[scale] = {
            name: {
                "rows": int(s.sum()),
                "q_error_p50": M._r(np.quantile(M.q_error(preds[name][lab][s], actual[s]), 0.5)),
                "q_error_p90": M._r(np.quantile(M.q_error(preds[name][lab][s], actual[s]), 0.9)),
            }
            for name in PREDICTORS
        }
    out["per_scale"] = per_scale
    return out


def _per_family(p: Prepared, test: np.ndarray, preds: dict[str, np.ndarray]) -> dict[str, Any]:
    lab = test & p.ok
    result = {}
    for fam in sorted(set(p.family[lab])):
        f = lab & (p.family == fam)
        result[fam] = {
            name: {
                "rows": int(f.sum()),
                "q_error_p50": M._r(np.quantile(M.q_error(preds[name][f], p.ms[f]), 0.5)),
                "q_error_p90": M._r(np.quantile(M.q_error(preds[name][f], p.ms[f]), 0.9)),
            }
            for name in PREDICTORS
        }
    return result


def headline_interval(p: Prepared, k: int, seed: int) -> dict[str, Any] | None:
    """Calibrate the 90% range on the headline training set only, then check it on the test set.

    The factor comes from grouped out-of-fold predictions over the generated templates (so it
    reflects error on unseen shapes); the hand-written test rows are never used to set it.
    """
    gen, hand = p.source == "generated", p.source == "handwritten"
    if not (gen.any() and hand.any()):
        return None
    inner = grouped_folds(p.templates[gen], k, seed)
    if len(inner) < 2:
        return None
    gen_idx = np.flatnonzero(gen)
    oof = np.full(len(p.ms), np.nan)
    for f in inner:
        test = np.zeros(len(p.ms), dtype=bool)
        test[gen_idx[f]] = True
        train = gen & ~test
        oof[test] = GbmModel().fit(p.x[train & p.ok], p.ms[train & p.ok]).predict(p.x[test])
    cal = gen & p.ok
    factor = M.interval_factor(oof[cal], p.ms[cal])
    final = GbmModel().fit(p.x[gen & p.ok], p.ms[gen & p.ok])
    lab = hand & p.ok
    return {
        "target_coverage": M.INTERVAL_COVERAGE,
        "factor": round(factor, 3),
        # Over labelled rows only: censored rows have no exact latency to check against.
        "test_coverage_labelled": M.interval_coverage(final.predict(p.x[lab]), p.ms[lab], factor),
        "test_rows_censored": int((hand & ~p.ok).sum()),
    }


def gate(results: dict[str, Any]) -> dict[str, Any]:
    """Promotion rule: on the headline split the model must beat the converted baseline on both
    median and p90 q-error, with the 95% interval of the paired ratio entirely below 1."""
    head = results["splits"].get(HEADLINE)
    if not head or "gbm_over_baseline" not in head:
        return {"passed": False, "reason": "headline split unavailable"}
    reasons, passed = [], True
    for key, r in head["gbm_over_baseline"].items():
        ci = r["ci95"]
        ok = ci is not None and ci[1] < 1.0
        passed &= ok
        reasons.append(f"{key} {r['point']} CI {ci}: {'ok' if ok else 'not clearly better'}")
    return {"passed": passed, "reason": "; ".join(reasons)}


def evaluate(
    df: pl.DataFrame,
    k: int = DEFAULT_FOLDS,
    n_boot: int = DEFAULT_BOOT,
    seed: int = 0,
    log: Callable[[str], None] = lambda _msg: None,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Run every split. Returns (results, grouped out-of-fold gbm predictions for calibration)."""
    p = prepare(df)
    results: dict[str, Any] = {
        "dataset": p.meta,
        "model": {
            "feature_version": FEATURE_VERSION,
            "n_features": p.x.shape[1],
            "params": GBM_PARAMS,
            "num_rounds": NUM_ROUNDS,
        },
        "settings": {
            "folds": k,
            "bootstrap": n_boot,
            "seed": seed,
            "fast_ms": M.FAST_MS,
            "slow_ms": M.SLOW_MS,
        },
        "splits": {},
    }
    oof: dict[str, np.ndarray] = {}
    for split in make_splits(p, k, seed):
        log(f"split {split.name}: {len(split.folds)} fold(s)")
        test, preds = run_split(p, split)
        scored = _score(p, test, preds, n_boot, seed)
        scored["description"] = split.description
        scored["train_rows_labelled"] = (
            int((split.folds[0][0] & p.ok).sum()) if len(split.folds) == 1 else None
        )
        if split.name == "leave_one_family_out":
            scored["per_family"] = _per_family(p, test, preds)
        if split.name == "grouped_kfold":
            lab = test & p.ok
            oof = {"pred": preds["gbm"][lab], "actual": p.ms[lab], "x": p.x[lab]}
        results["splits"][split.name] = scored
    log("interval calibration on the headline split")
    results["interval"] = headline_interval(p, k, seed)
    results["gate"] = gate(results)
    return results, oof


# --------------------------------------------------------------------------- reporting


def _fmt_ci(r: dict[str, Any]) -> str:
    ci = r.get("ci95")
    return f"{r['point']} [{ci[0]}, {ci[1]}]" if ci else f"{r['point']}"


def to_markdown(results: dict[str, Any]) -> str:
    d = results["dataset"]
    lines = [
        f"Dataset `{d['run_id']}`: {d['rows_ok']} labelled rows, {d['rows_censored']} censored, "
        f"{d['templates']} templates. q-error intervals: 95% bootstrap over templates.",
        "",
        "| Split | Predictor | Test rows | q-error p50 [95% CI] | q-error p90 [95% CI] | p99 "
        "| within 2x | Spearman | slow P / R |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, s in results["splits"].items():
        for pred, r in s.get("predictors", {}).items():
            slow = r["slow"]
            lines.append(
                f"| {name} | {pred} | {r['rows']} | {_fmt_ci(r['q_error_p50_ci'])} | "
                f"{_fmt_ci(r['q_error_p90_ci'])} | {r['q_error']['p99']} | {r['within_2x']} | "
                f"{r['spearman']} | {slow['precision']} / {slow['recall']} |"
            )
    lines += ["", "gbm / baseline q-error ratio (< 1 = model better), paired bootstrap:", ""]
    for name, s in results["splits"].items():
        if "gbm_over_baseline" in s:
            parts = ", ".join(f"{k} {_fmt_ci(v)}" for k, v in s["gbm_over_baseline"].items())
            lines.append(f"- {name}: {parts}")
    if results.get("interval"):
        i = results["interval"]
        lines += [
            "",
            f"90% range (headline): factor {i['factor']}, coverage on labelled test rows "
            f"{i['test_coverage_labelled']} ({i['test_rows_censored']} censored test rows)",
        ]
    lines += [
        "",
        f"Gate: {'PASSED' if results['gate']['passed'] else 'FAILED'}: {results['gate']['reason']}",
    ]
    return "\n".join(lines) + "\n"
