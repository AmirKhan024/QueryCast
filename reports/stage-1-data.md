# Stage 1: Data — Report

**Dates:** 2026-12-03 → 2026-12-03
**Status:** complete

## Goal
Produce, with one command, a labelled dataset: SQL queries against a realistic telecom database,
each with its `EXPLAIN` plan and optimizer cost (the model's input) and its measured runtime
(the label). Stage 2 trains the latency predictor on it.

## What was built
- **Schema** (`src/querycast/data/schema.py`): 7 tables. `plans`, `cell_towers`, `subscribers`,
  `devices`, `call_records` (CDRs), `data_sessions` (AAA-style) and `recharges`. Primary keys,
  3 unique keys and 8 foreign keys are added after loading, so Postgres validates every reference.
- **Generator** (`src/querycast/data/generator.py`, `spec.py`, `load.py`):
  - Deterministic numpy generator, seeded per table and per day.
  - Realism: log-normal heavy users, evening peaks and weekend dips, home-region tower affinity,
    5G only on a 5G phone + 5G tower, and event tables stored in time order.
  - Bulk-loaded with `COPY`, then `VACUUM ANALYZE`.
  - Four scales, each in its own schema `bench_<scale>`.
- **Workload** (`src/querycast/workload/templates.py`):
  - 41 templates in 6 families: lookup, subscriber_activity, range_filter, aggregate, top_n,
    join_subquery.
  - Parameters are sampled with a seed and rendered with `psycopg.sql.Literal`.
  - Time windows are log-uniform, from 10 minutes to 60 days.
- **Runner** (`src/querycast/workload/runner.py`):
  - Each query gets a plain `EXPLAIN` (the model input), then 5 timed runs of
    `EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SERIALIZE TEXT)` as the **read-only role**.
  - Label = median of warm runs 2..N. Timeouts are kept as censored rows, with one retry if the
    first run times out.
  - Measured under 3 index configs (`pk_only`, `fk`, `tuned`), in shuffled order, with a
    `CHECKPOINT` after each index build.
  - Records JIT use, result size and plan changes.
  - Writes Parquet + `manifest.json` (config, data metadata, hardware/settings fingerprint, git
    commit) + `summary.json`.
- **CLI** `querycast-data`: `generate`, `collect`, `build` (both), `summarize`, `templates`.
- **Tests**: unit (generator, spec, templates, runner, summary), integration (DB-enforced
  integrity, md5 determinism, index configs, every template runs), security (bench schema). CI
  builds the xs dataset end-to-end.

## How to run it
```
docker compose up -d --build --wait
uv run querycast-data build --scales xs                 # one command: data + dataset (seconds)
uv run querycast-data generate --scales xs,s,m,l        # full data (~4 min, ~6 GB)
uv run querycast-data collect --scales xs,s,m,l         # full dataset (~40 min on the laptop)
```

## Evaluation and test results
All numbers come from the files in [`stage-1-results/`](stage-1-results/) (copied from
`data/datasets/20261203T052542Z/`, produced at commit `b4125cb`, clean tree), the generation log
`data/logs/generate-2026-12-03.log`, and the test runs listed.

**Data generated** (`querycast-data generate --scales xs,s,m,l`):

| Scale | Subscribers | Call records | Data sessions | Recharges | On disk | Load time |
|---|---|---|---|---|---|---|
| xs | 2,000 | 100,000 | 50,000 | 8,000 | 21 MB | 0.98 s |
| s | 50,000 | 2,000,000 | 1,000,000 | 150,000 | 408 MB | 13.8 s |
| m | 200,000 | 8,000,000 | 4,000,000 | 600,000 | 1,626 MB | 58.3 s |
| l | 500,000 | 20,000,000 | 10,000,000 | 1,500,000 | 4,063 MB | 147.6 s |

**Dataset** (`querycast-data collect --scales xs,s,m,l`, 2,374 s):

| Check | Result |
|---|---|
| Rows | 3,936 = 41 templates × 8 parameter sets × 3 index configs × 4 scales |
| Status | 3,936 ok, 0 errors, 0 timeouts (30 s limit) |
| Distinct plan shapes | 217 |
| Latency label (all scales) | p5 0.018 ms · p50 4.08 ms · p95 445 ms · p99 909 ms · max 27,898 ms |
| Run-to-run noise | median max/min across a query's runs = 1.33; first run / warm median = 1.11 |
| Plan differs between `EXPLAIN` and execution | 0 rows |
| Rows using JIT | 612 (s 16, m 222, l 374) |
| Optimizer root row-estimate q-error | p50 1.0 · p90 6.22 · p99 50,183 |
| Spearman(cost, latency) per scale | xs 0.942 · s 0.965 · m 0.970 · l 0.968 |

Median label per index config (shows the workload is sensitive to indexing):

| Scale | pk_only | fk | tuned |
|---|---|---|---|
| xs | 1.74 ms | 0.54 ms | 0.08 ms |
| s | 45.4 ms | 8.9 ms | 0.44 ms |
| m | 136.6 ms | 44.3 ms | 1.47 ms |
| l | 323.4 ms | 62.8 ms | 4.29 ms |

**Tests** (local, 2026-12-03):

| Check | Result | Command |
|---|---|---|
| Unit | 93 passed | `uv run pytest -m "not integration"` |
| Full suite (unit + integration + security) | 146 passed in 14.6 s | `QC_REQUIRE_DB=1 uv run pytest` |
| Security cases | 42 passed | `QC_REQUIRE_DB=1 uv run pytest evals` |
| One-command build | xs dataset written | `uv run querycast-data build --scales xs --params 2 --runs 3` |
| Lint / format | clean | `uv run ruff check .` / `uv run ruff format --check .` |

**What the numbers say (checked because some looked too good):**
- **0 timeouts is real.** The slowest query is `subscriber_360` at l / pk_only: one correlated
  subquery per subscriber, each scanning 20M rows. Its runs took 26.8, 26.5 and 29.3 s (warm
  median 27.9 s), just under the 30 s timeout. Censoring is covered by unit and integration tests but wasn't triggered in this run.
- **The p99 row-estimate error of 50,183× is a real optimizer weakness, not a bug.** Every row
  with q-error > 100 is `daily_active_callers` or `hourly_call_traffic`. Postgres can't estimate
  the number of groups for `GROUP BY date_trunc(...)`; for example, it guessed 317,284 groups
  where there were 3. This is the kind of error the predictor should learn to correct.
- **The cost/latency rank correlation (~0.95) holds within the 10 ms–1 s band and per template.**
  So the optimizer *ranks* queries well, and Stage 2's converted-cost baseline will be strong on
  ordering. The test for the model is error in milliseconds (q-error), not ranking.
- First runs after an index switch can be about 40× slower than warm runs (47 ms vs 1.1 ms), which
  is why the label is the warm median.

## Decisions and deviations from the source of truth
- **Largest scale is 20M call records, not "tens of millions".** It fits 16 GB RAM / 8 GB Docker;
  bigger scales are for EC2.
- **Label includes result serialization** (`SERIALIZE TEXT`, PG 17+). Without it, `SELECT *` over
  100k rows measured 2.3 ms instead of 35 ms.
- **No forced cold cache.** Evicting the OS page cache isn't possible from inside Docker on
  Windows. Run 1 and its buffer reads are recorded instead and documented as
  "cache-state dependent".
- **JIT left at the server default (on)** to match a default Postgres, with JIT use recorded per
  row (`jit_functions`).
- **Timed runs use the read-only role**; the admin role only loads data and switches indexes.
- **New dependencies:** numpy (deterministic generation) and polars (fast CSV/Parquet).
- An independent code review found the serialization gap, the always-empty JIT field, label loss
  on timeouts, and config-order/cache confounding. All were verified on Postgres and fixed before
  the dataset run.

## Known issues / limitations
- One schema, one machine: latencies are laptop-specific (`hardware_id` `adac963bb9b6`) and will
  be re-collected on EC2 (decision of 2026-12-03).
- Churned subscribers keep some activity after `churned_at`. Latency labels don't depend on it,
  and `churned_but_active` doubles as a "revenue assurance" style check.
- Network transfer time is not in the label (server-side time only).
- Data determinism is pinned to the numpy version (SHA-256 test); a numpy upgrade may require
  bumping `GENERATOR_VERSION`.
- `ANALYZE` samples randomly, so planner statistics can differ slightly between two loads of
  identical data.
- The dataset Parquet (1.5 MB) is not in git; it is rebuilt by the commands above.

## Next
Stage 2 (Predictor):
- Plan feature extraction from `plan_json`.
- Cost→ms converted baseline.
- Gradient-boosted model.
- Evaluation with q-error, MAPE and slow-query precision/recall on held-out templates and the
  held-out scale `l`.
