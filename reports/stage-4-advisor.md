# Stage 4: Index advisor — Report

**Dates:** 2026-12-04 → (in progress)
**Status:** Part A (advisor core + offline measured evaluation + checked LLM explainer) and the
regression guard evaluation complete; Part B (`/api/advise` + UI) **deployed** to the live demo
(AWS log Step 17); LLM explanations on the server wait for `COFFEE` there; Part C (live sandbox
verification) not started.

## Goal
Recommend the few indexes that save a workload the most total time, prove the saving by
measurement against baselines, account for write cost, and explain each recommendation in plain
language without letting the LLM invent anything.

## What was built
- `src/querycast/advisor/catalog.py`, `candidates.py`: candidate indexes from `EXPLAIN (VERBOSE)`
  plans (pglast-parsed conditions, catalog-checked columns, B-tree column order,
  `text_pattern_ops` for prefix LIKE), minus those an existing index already answers.
- `advisor/screen.py` + `docker/postgres/initdb/40-advisor-role.sh`: HypoPG what-if planning in a
  READ ONLY rolled-back transaction as a dedicated `querycast_advisor` role; EXECUTE on HypoPG
  revoked from PUBLIC; `hypopg_reset()` on entry, exit and pool return.
- `advisor/score.py`: greedy selection by marginal net benefit (Σ freq × ms saved − inserts/h ×
  write ms/row), thresholds, storage budget, pruning.
- `advisor/verify.py`: real builds in a flagged sandbox, A/B per query by transactional
  `DROP INDEX … ROLLBACK` (ABBA rounds, bootstrap CI), leave-one-out per index, write overhead
  from rolled-back insert batches.
- `advisor/evaluate.py` + `querycast-advisor evaluate`: naive / expert / advisor (screened and
  verified, per write profile), every set built and measured.
- `advisor/explain.py`, `explain_eval.py` + `querycast-advisor explain-eval`: facts builder,
  Groq client, faithfulness checker, template fallback; live eval with a rubric judge.
- `service/advise.py`, `POST /api/advise`, UI panel: predicted advice for up to 10 queries.
- `querycast-model train --train-source generated --no-promote`: hold-out model for honest
  advisor evaluation.

## How to run it
```
uv run querycast-advisor sandbox --enable                       # local DB only, once
uv run querycast-model train data/datasets/20261203T063507Z --train-source generated --no-promote
uv run querycast-advisor evaluate --scale s --source handwritten --model gbm_20261204T064532Z
uv run querycast-advisor evaluate --scale m --source handwritten --model gbm_20261204T064532Z
uv run python reports/stage-4-results/summarize_advisor.py reports/stage-4-results/advisor-eval-*.json
uv run querycast-advisor explain-eval reports/stage-4-results/advisor-eval-handwritten-*.json
```

## Evaluation and test results

All numbers measured on the dev laptop (PostgreSQL 18, `fk` start config, 41 hand-written
templates × 3 parameter sets = 123 queries, scenario frequencies per query family). The advisor
screened with **hold-out model `gbm_20261204T064532Z`, trained on generated templates only**, so it
had never seen these queries. Full tables: `reports/stage-4-results/advisor-summary.md`.

### Advisor vs baselines (final test, hand-written templates)

| Scale | Method | Indexes | Storage MB | Read time cut | Queries helped / regressed | Net ms/h saved (read_only) |
|---|---|---|---|---|---|---|
| s | naive | 18 | 158.8 | 62.1% | 69 / 6 | 14,309 |
| s | expert (`tuned`) | 10 | 281.1 | 60.3% | 77 / 0 | 13,652 |
| s | **advisor** | **5** | **139.4** | **69.0%** | 70 / 4 | **16,050** |
| m | naive | 18 | 604.7 | 72.6% | 68 / 8 | 78,951 |
| m | expert (`tuned`) | 10 | 1,095.2 | 67.4% | 78 / 3 | 72,959 |
| m | **advisor** | **5** | **320.5** | **75.7%** | 63 / 8 | **85,679** |

Sources: `advisor-eval-handwritten-s-fk-20261204T064543Z.json` (394 s),
`advisor-eval-handwritten-m-fk-20261204T065219Z.json` (1,144 s). "Before" read time differs
between sets by at most 2.7% (s) and 4.6% (m) (the same baseline measured in separate runs: the
noise floor of these comparisons).

- **Best net saving at both scales, with half the indexes of the expert set and the least
  storage.** Precision 1.0: every advisor index, measured on its own, helped at least one query
  and had positive net benefit.
- **Screening accuracy (hold-out model):** Spearman 0.907 (s, 87 queries) and 0.962 (m, 74) between
  predicted and measured per-query speedups; total predicted read gain 22,105 vs measured 16,050
  ms/h (s, +38%) and 67,481 vs 85,679 ms/h (m, −21%). The dev run with the all-rows champion was
  within 3% (47,306 vs 46,066), which is what led to the hold-out model (see Decisions).
- **Write cost never changed a choice in this workload.** Measured overhead 0.2–2.9 µs per inserted
  row; the data's own insert rates (881–3,704 rows/h into `call_records`) cost < 10 ms/h, and even
  100× that is < 1% of the saving. Break-even insert rates per advisor index: 1.1–5.2 M rows/h (s),
  0.77–51 M rows/h (m). All three write profiles chose the same set.
- **HypoPG size estimates run high:** e.g. `call_records(call_type, duration_s)` 222 MB estimated
  vs 54 MB real at m (B-tree deduplication of a low-cardinality leading column isn't modelled).

### Regressions (the honest weak spot)
The advisor's sets slow some queries down, and some of these are large:
`latest_sessions_on_cell` became 66× slower at s (−11.7 ms per run: `ORDER BY started_at LIMIT`
walks the new `started_at` index while filtering by `cell_id`), and `daily_active_callers` lost
95–300 ms per run at m (a `BitmapAnd` with the new index). The planner chooses these plans itself,
and the latency model follows the planner, so screening rated them as gains. Net, the sets still
save the most, but the summed loss per execution of the regressed queries was 46.9 ms (advisor)
vs 0 (expert) and 41.2 (naive) at s, and 584 vs 513 and 544 ms at m. At m the expert set has the
same `daily_active_callers` regressions (93–289 ms): any index on `call_records` time ranges
triggers that `BitmapAnd`, hand-made or not. Per-query list: `advisor-summary.md`. Not fixed here: the hand-written set is the one-time
test, and changing the rule after looking at it would tune on the test (the guard below was
therefore tested on fresh generated templates first).

### Regression guard (strict option)
After verification, each index is checked for measured harm: an index is **banned** if a query it
serves is significantly slower (`regressed`: ≤ 1/1.2×, bootstrap CI below 1, ≥ 0.05 ms) by at least
**1 ms per run**, shown either by its own leave-one-out A/B or by the set's A/B when that query's
plan uses only this index. Greedy then re-selects without the banned indexes and the new set is
measured again (≤ 3 re-selections). Same-plan slowdowns are timing noise and blame no index.

The rule was built on development data (generated templates, default seed, scale m). The second
kind of evidence was added after that run showed a 9.8 ms regression the leave-one-out check
missed (two separate noisy A/Bs disagreed); unit tests use its real timings. Test results
(read_only profile; "ms lost" = summed slowdown per execution of the regressed queries whose plan
changed):

| Workload (scale) | Role | Expert: cut / ms lost | Advisor: cut / ms lost | **Advisor + guard: cut / ms lost** | Guard indexes |
|---|---|---|---|---|---|
| generated, seed 777 (s) | clean test | 68.6% / 0.5 | 80.5% / 2.4 | **76.2% / 0.1** | 5 |
| generated, seed 777 (m) | clean test | 73.2% / 233.6 | 83.7% / 221.8 | **67.6% / 1.4** | 4 |
| hand-written (s) | second look | 61.8% / 0.0 | 67.7% / 45.5 | **32.7% / 0.8** | 5 |
| hand-written (m) | second look | 64.7% / 480.0 | 73.7% / 576.0 | **28.0% / 0.0** | 3 |

Sources: `advisor-eval-generated-{s,m}-fk-20261204T125645Z/T131619Z.json`,
`advisor-eval-handwritten-{s,m}-fk-20261204T142000Z/T143658Z.json`; full tables, banned indexes
per round and the queries behind each ban: `reports/stage-4-results/guard-summary.md`.

- **It removes the regressions** (576 → 0 ms lost at hand-written m, 222 → 1.4 at seed-777 m)
  **but costs 4–46 points of read-time cut**, and in three of four runs ends below the expert set.
  The ban is per index and global: `call_records(started_at)` and `data_sessions(started_at)` save
  time on dozens of queries but slow a few, so they go; their replacements slow other queries and
  go too (up to 4 rounds of bans at m).
- **Decision: the default recommendation stays the verified set (largest measured saving); the
  guard's set is reported next to it as the strict "no measured slowdowns" option**, for workloads where one query's latency matters
  more than the total. The trade-off is now measured instead of assumed.
- **Reproducible:** the verified advisor's read-time cut in three independent runs was 69.0 / 68.3 /
  67.7% (hand-written s) and 75.7 / 74.8 / 73.7% (m); v2 (leave-one-out only) and v3 guard
  results differ by ≤ 1.1 points.
- **Noise caveat:** in the later runs the laptop measured about 2× slower (313 vs 167 s per 100 queries; likely thermal throttling), and the
  "before" read time differed between sets by up to 1.74× (hand-written m), so absolute ms/h are not
  comparable across sets within those runs. Read-time cut is: each set's with/without arms are
  interleaved in the same rounds.

### LLM explainer
Explainer `openai/gpt-oss-20b`, judge `qwen/qwen3.8-27b` (a different model, fixed rubric). Golden
set = facts bundles built from measured results (each index of each method with the queries it
helped, its write cost, the advisor's sets).

| Run | Bundles | Checker accepted | Judge faithfulness (accepted LLM) | Accepted with a judge flag | Template: faithfulness / flagged |
|---|---|---|---|---|---|
| v1, hand-written results (`llm-eval-20261204T072742Z.json`) | 49 | 45 (91.8%) | 4.73 / 5 | 12 / 45 | 4.61 / 18 of 49 |
| v2 after fixes, generated dev results (`llm-eval-20261204T073854Z.json`) | 32 | 31 (96.9%) | 4.55 / 5 | 14 / 31 | 4.97 / 1 of 32 |

- v1 found three problems on our side: the template named the *last* operator of each plan list
  as the change ("plan Hash -> Bitmap Index Scan"), which the judge rightly flagged; the checker
  rejected DDL written with curly quotes (3 of 4 rejections were faithful answers by the judge);
  the model wrote `percent_less_time` as "% faster". Fixed (facts now carry
  `operators_removed`/`operators_added`, quotes normalised, prompt defines the field), then
  checked on a golden set the fixes were not made on (v2).
- The checker stops invented numbers, names, indexes, operators and SQL, but not wrong
  reasoning: v1 had one accepted answer that reversed the trade-off ("worthwhile only if insert
  traffic is extremely high"). In v2, my reading of the 14 flagged answers: 10 only add generic
  statements the rubric allows ("is a B-tree", "uses disk space"), 4 misstate the plan change
  (e.g. "adds an Index Scan to each query"). Residual risk, stated in the UI as "checked against
  the facts", not "correct".

### Tests
| Check | Result | Command |
|---|---|---|
| All tests | 557 passed (441 not marked integration) | `uv run pytest` |
| Advisor integration | catalog (241 real plans parse), screening, verifier, evaluation harness, advise service | `uv run pytest tests/integration` |
| Security | HypoPG only for the advisor role; 6 HypoPG attacks on the guard; prompt-injection payloads reach EXPLAIN output but never the prompt; hostile SQL refused before `/api/advise` connects | `uv run pytest evals/security` |

## Decisions and deviations from the source of truth
- **Hold-out model for the final runs.** The champion trains on all rows (hand-written included);
  screening the hand-written test with it would use a model that saw the exam.
- **Own rubric judge instead of DeepEval**: the deterministic checker does the faithfulness work;
  DeepEval would add a large dependency tree for one rubric call.
- **`/api/advise` is predicted-only**, labelled as such; measured verification stays offline in a
  flagged sandbox (Part C decides whether a live sandbox fits the t3.small).
- **"Helped" needs an absolute floor (≥ 0.05 ms)** besides ratio and CI: found when noise passed
  the ratio rules on a 20 µs query.
- Full list with reasons: STATUS.md decision log (2026-12-04 rows).

## Known issues / limitations
- Regressions as above in the default mode; the strict guard removes them at a large saving cost.
- Scenario frequencies and write profiles are inputs, not observed traffic.
- One machine (laptop), one start config (`fk`); `pk_only` not run.
- `/api/advise` write costs are the measured per-table calibration, not per-index.
- The server has no `COFFEE` yet, so the live demo shows template explanations, not LLM ones.
- The guard runs offline only (it needs a sandbox); `/api/advise` is predicted-only.

## Next
- Query-level instead of index-level handling: keep a high-value index and report the queries it
  measurably slows (with the slowdown), instead of banning it for the whole workload. Develop on
  generated default-seed templates, test on another fresh seed.
- Part C go/no-go for a live sandbox.
