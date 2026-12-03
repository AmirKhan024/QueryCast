# Stage 2: Predictor — Report

**Dates:** 2026-12-03 → 2026-12-03
**Status:** complete

## Goal
Predict a query's latency in milliseconds from its plain `EXPLAIN` plan (never executing it),
with a range, and show on honest splits that this beats the optimizer's own estimate converted
to milliseconds.

## Summary
The model passes the promotion gate on every split, and the improvement is significant: the
95% intervals of the model/baseline ratio lie entirely below 1. Two limits remain, both
documented below:
- **Plans that hide data-dependent work.** One `LIMIT` anti-join has the same plan and cost
  whether it takes 2 s or 25 s.
- **The strictest split's tail.** On new data size + new templates, p99 is 83×.

Headline: train on 200 generated templates, test on the 41 hand-written ones (3,936 rows, no
template seen in training).

| | Converted optimizer cost (baseline) | QueryCast model |
|---|---|---|
| Median q-error [95% CI] | 1.42× [1.32, 1.57] | **1.23× [1.19, 1.28]** |
| p90 q-error [95% CI] | 4.22× [3.18, 6.80] | **2.05× [1.80, 2.50]** |
| p99 q-error | 20.3× | **5.9×** |
| Within 2× of actual | 72.2% | **89.3%** |
| Slow-query (≥ 100 ms) precision / recall | 0.854 / 0.917 | **0.916 / 0.955** |
| Verdict (fast/medium/slow) accuracy | 0.901 | **0.960** |

## What was built
- **Features** (`src/querycast/predictor/features.py`, `FEATURE_VERSION` 2): 108 numbers from a
  plain `EXPLAIN (FORMAT JSON)` plan.
  - Root costs and row estimates; tree size and depth; joins, semi- and anti-joins, subplans.
  - Per-operator count, own cost and rows; estimated sort and hash bytes; parallel workers.
  - Planned JIT (functions, inlining, optimisation); the largest node cost; the `LIMIT`
    discount.
  - Only whitelisted plan keys are read, so execution data can't leak in. This is tested on
    hand-made plans and on live Postgres: plain and `ANALYZE` plans of the same query give
    identical features.
- **Baseline** (`model.py` `CostBaseline`): `log(ms) = a + b·log(1 + cost)`, fit on training
  rows only.
- **Model** (`model.py` `GbmModel`): LightGBM on log(latency).
  - It is a *residual* model: it starts from the baseline and learns a correction.
  - Hyperparameters were fixed a priori; training is deterministic (seeded, single
    configuration).
  - An ablation, `gbm_cost_only`, gets the same 4 root-cost numbers as the baseline.
- **90% range:** `[pred / k, pred × k]`. `k` is the 90th percentile of out-of-fold q-error on
  templates the model hadn't seen.
- **Artifacts:** `model.txt` (LightGBM text) and `meta.json` (dataset, commit, features, baseline,
  interval, eval summary, SHA-256 of the model file). No pickle.
  - Loading refuses a model with a wrong format or feature version, unknown or duplicated
    features, a bad hash, or invalid coefficients.
- **Evaluation harness** (`evaluate.py`, `metrics.py`):
  - five split types (below);
  - q-error p50/p90/p95/p99/max, MAPE, median APE, Spearman, verdict accuracy, slow-query P/R/F1;
  - 95% bootstrap intervals that resample templates, and a paired bootstrap for model/baseline;
  - censored rows are left out of q-error and counted as slow.
- **Promotion gate:** on the headline split, the model must beat the baseline at p50 and p90,
  with the paired 95% CI entirely below 1. Only then does `champion.json` point to it.
- **CLI** `querycast-model evaluate | train <dataset|latest>`. It refuses partial datasets unless
  `--allow-incomplete` is given.
- **Docker:** `libgomp1` added so LightGBM loads in the API image. Verified by import in the
  built image; Trivy is clean.

## How to run it
```
uv run querycast-model train data/datasets/20261203T063507Z     # evaluate + train + gate (~25 s)
uv run querycast-model evaluate data/datasets/20261203T063507Z  # evaluation only
```
Outputs: `artifacts/models/<id>/{model.txt, meta.json, eval.json, eval.md}` and
`artifacts/models/champion.json`.

## Evaluation and test results
Source: [`stage-2-results/eval.json`](stage-2-results/eval.json) and
[`eval.md`](stage-2-results/eval.md), from `querycast-model train data/datasets/20261203T063507Z`
at clean commit `e6611e9`. Model `gbm_20261203T084924Z`; retraining gives a bit-identical model
(same SHA-256). The dataset has 13,388 labelled rows, 4 censored and 241 templates.

| Split (test set) | Baseline p50 / p90 / p99 | Model p50 [CI] / p90 [CI] / p99 | Model/baseline p50 ratio [CI] |
|---|---|---|---|
| **generated → hand-written** (3,936) | 1.42 / 4.22 / 20.3 | 1.23 [1.19, 1.28] / 2.05 [1.80, 2.50] / 5.9 | 0.867 [0.795, 0.928] |
| grouped 5-fold, all templates (13,388) | 1.54 / 5.72 / 108 | 1.24 [1.22, 1.26] / 2.40 [2.16, 2.68] / 31.9 | 0.808 [0.774, 0.842] |
| held-out scale `l` (3,344) | 1.61 / 7.09 / 267 | 1.25 [1.22, 1.28] / 2.36 [2.15, 2.74] / 16.4 | 0.776 [0.740, 0.819] |
| held-out scale `l` + templates (3,344) | 1.61 / 7.10 / 263 | 1.33 [1.31, 1.37] / 3.17 [2.64, 3.78] / 82.7 | 0.828 [0.786, 0.878] |
| leave one hand-written family out (3,936) | 1.42 / 4.30 / 19.8 | 1.21 [1.17, 1.27] / 1.98 [1.74, 2.37] / 4.9 | 0.854 [0.792, 0.912] |

The p90 ratio is between 0.33 and 0.49 on every split, all with CIs below 1.

- **Ablation:** `gbm_cost_only` (same information as the baseline) has a headline median of 1.49,
  no better than the baseline's 1.42. The gain comes from the plan structure, not from a more
  flexible curve.
- **Per scale (headline):** model p50 is xs 1.21, s 1.23, m 1.23, l 1.25. It is stable as the
  data grows 200×.
- **Per family (leave one out):** model p50 ranges from 1.14 (lookup) to 1.30
  (subscriber_activity). The baseline's p90 on subscriber_activity is 15.8.
- **90% range:** `k` = 2.60 when calibrated on generated templates; on the hand-written test
  rows it covered **93.9%** of labelled rows. The saved model's `k`, from 5-fold over all
  templates, is 2.40.

**Tests** (local, 2026-12-03):

| Check | Result | Command |
|---|---|---|
| Full suite (unit + integration + security + eval harness) | 225 passed in 26.6 s | `QC_REQUIRE_DB=1 uv run pytest` |
| Evaluation + security suites | 74 passed | `QC_REQUIRE_DB=1 uv run pytest evals` |
| CI smoke (xs build → train) | runs; gate correctly *refuses* to promote on tiny xs data | see `.github/workflows/ci.yml` |
| Dependency audit | no known vulnerabilities | `uvx pip-audit` (as in CI) |
| API image | LightGBM imports; Trivy HIGH/CRITICAL: none | `docker build` + Trivy (as in CI) |
| Lint / format | clean | `uv run ruff check .` / `uv run ruff format --check .` |

## What was checked because the results looked good
- **No memorisation of plan shapes.**
  - On hand-written rows whose exact plan structure never appears in the generated set
    (2,151 rows, 33 templates), the model's median q-error is 1.216×.
  - On rows whose structure does appear, it is 1.215×.
- **Shuffled labels collapse the model.** Its median q-error goes to 15.8×, close to predicting
  the training median (17.8×).
- **Execution data can't reach the features.** A live test compares plain and `ANALYZE` plans
  of every hand-written template.
- **Independent code review** (a separate agent) found no leakage. It flagged:
  - interval coverage that ignored censored rows (now labelled "labelled rows");
  - no model-file integrity check (SHA-256 added);
  - partial datasets accepted silently (now refused);
  - an uncalibrated interval fallback (now an error).
  It also said plain `EXPLAIN` has no JIT block; that is wrong for PG 18, where 1,846 plain
  plans in the dataset have one.

## Decisions and deviations
- **v1 → v2 after error analysis (reported openly).** The first run (`eval-v1-first-run.*`)
  used a plain tree model with v1 features.
  - **The `subscriber_360` miss:** its worst headline miss was 158×. A 22 s query was predicted
    at 140 ms because correlated subqueries never appear in generated templates, and trees
    can't extrapolate.
  - **The `LIMIT` misses:** some generated `LIMIT` queries had q-errors in the hundreds of
    thousands.
  - **What changed in v2:** the residual design and two `LIMIT` features. Both are general
    fixes, not tuned to the test set; hyperparameters are unchanged.
  - **v1 vs v2:**

    | | v1 | v2 |
    |---|---|---|
    | Median, every split | within CI of v2 | within CI of v1 |
    | Headline p99 | 8.0× | 5.9× |
    | Headline max | 158× | 40× |
    | Leave-one-family-out max | 134× | 22× |
    | Held-out scale+templates p99 | 32.5× | 82.7× (worse) |

  - The hand-written test set was looked at during this analysis, so the headline is no longer
    a perfectly untouched test. The grouped and held-out-scale results support the same
    conclusion.
- **Censored rows** (4, all > 30 s): excluded from training and q-error, counted as truly slow
  in slow-query metrics. A censored-regression loss is future work.
- **Slow = ≥ 100 ms; verdicts fast < 10 ms ≤ medium < 100 ms ≤ slow.** 17% of measured rows
  are slow at this threshold. At 1 s only 1% would be, too few to measure precision and recall.
- **Gate = beat the converted baseline**, not a previous champion. A fair champion/challenger
  comparison needs a frozen evaluation set kept out of training, which comes with the
  feedback loop in Stage 5.
- **New dependencies:** lightgbm 4.7.0 and scipy (Spearman). Using LightGBM's native API means
  no scikit-learn.

## Known issues / limitations
- **Plan-only prediction can't see data-dependent work.**
  - `gen_106` (`NOT EXISTS … LIMIT 10`, a merge anti-join) has the identical plan (cost 14.18)
    for two parameter sets at scale `l` that took 2,052 ms and 25,163 ms.
  - Where the first qualifying row sits in the index is not in the plan. These rows make up the
    q-error tail (max about 300,000× in grouped CV).
  - Mitigation for later stages: flag plans with a large `LIMIT` discount as high-risk and widen
    their range, rather than claim accuracy.
- **The strictest split's tail** (held-out scale + templates) has p99 83×, worse than v1's 32×.
- **Hardware-specific.** The model is trained on the laptop (`hardware_id` `adac963bb9b6`) and
  must be retrained on EC2 (Stage 3).
- **Feature-split skew.** Own-cost features split costs imperfectly for nested loops,
  correlated subplans and parallel plans (per-worker rows). The root cost is exact. This is a
  modelling simplification, noted by the review.
- **Uncertainty is one global factor** (2.4×), the same for every query. Per-query ranges
  (quantile models or conformal by plan type) are future work.

## Next
Stage 3 (Service + first deploy):
- a FastAPI `/predict` endpoint, which parses and validates untrusted SQL (single read-only
  statement), runs plain `EXPLAIN` as the read-only role with a timeout, and returns the
  prediction, range and verdict;
- a simple UI and container;
- deployment to AWS with HTTPS, then re-collecting the dataset and retraining on the EC2
  instance.
