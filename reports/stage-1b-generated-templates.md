# Stage 1b: Generated query templates — Report

**Dates:** 2026-12-03 → 2026-12-03
**Status:** complete

## Goal
Give Stage 2 enough distinct query *shapes* to evaluate honestly on held-out templates. The Stage 1
dataset had 3,936 rows but only 41 templates, and 4 of its 21 plan operators appeared in a single
template. Hold that template out and the model meets an operator it has never seen.

Results: 241 templates, and every operator except `Result` now appears in at least 7 templates.
The full run took 1 h 48 min with 4 timeouts; one shows an index making a query at least 5× slower.
The 41 hand-written queries also ran 14–23% faster than in Stage 1, so labels from different runs
can't be mixed.

## What was built
- **Query generator** (`src/querycast/workload/generated.py`): walks the foreign-key graph to build
  random but valid templates. There are 7 shapes (select, aggregate, top_n, distinct, window, exists,
  in_subquery). Each template has 0–2 joins and 1–3 filters, plus GROUP BY / HAVING / ORDER BY /
  LIMIT / DISTINCT ON / window clauses depending on the shape. Output is deterministic
  (`gen_seed` 7, `QUERYGEN_VERSION` "1"), with ids `gen_000…gen_199`, families `gen_<shape>`,
  `source="generated"` and feature tags.
- **Guard rails:**
  - at most one event table outside subqueries;
  - no correlated scalar subqueries;
  - window queries always filter time to ≤ 7 days.
- **Runner:** hand-written and generated queries are measured **in one shuffled run**. New
  columns: `source`, `tags`. `DATASET_VERSION` "2".
- **Summary:** `by_source` and `operator_templates` (how many distinct templates contain each plan
  operator, per source).
- **CLI:** `--generated N` (default 200), `--per-generated` (default 4), `--gen-seed` on
  `collect`/`build`; `templates --generated N` lists them.
- **Tests:**
  - unit `tests/unit/test_generated.py`: determinism, uniqueness, shape/feature coverage, guard
    rails, valid parameters at every scale, workload mixing;
  - integration: every generated template runs on Postgres; both sources measured together.
  - CI builds xs with 30 generated templates.

## How to run it
```
uv run querycast-data templates --generated 200           # list them
uv run querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4   # ~1 h 48 min
```

## Evaluation and test results
Numbers come from [`stage-1b-results/`](stage-1b-results/), copied from
`data/datasets/20261203T063507Z/` and produced at commit `ac0062b` by the command above. The log
is `data/logs/collect-1b-2026-12-03.log`. Comparisons with Stage 1 join this run to
`data/datasets/20261203T052542Z/` on (template, parameter set, scale, config).

| Check | Stage 1 | Stage 1b |
|---|---|---|
| Rows | 3,936 | **13,392** (3,936 hand-written + 9,456 generated) |
| Templates | 41 | **241** (41 + 200) |
| Distinct plan shapes | 217 | **1,379** |
| Status | 3,936 ok | 13,388 ok, **4 timeouts** (censored, all generated, all at `l`) |
| Collection time | 2,374 s | 6,492 s |
| Plan differs between `EXPLAIN` and execution | 0 | 0 |
| Rows using JIT | 612 | 1,844 |
| Latency label | p50 4.08 ms · p99 909 ms | p50 4.00 ms · p95 355 ms · p99 1,028 ms · max 25,163 ms |
| Run-to-run noise (median max/min of a query's runs) | 1.33 | 1.15 |
| Spearman(cost, latency) per scale | 0.94–0.97 | xs 0.902 · s 0.935 · m 0.931 · l 0.938 |

The generated and hand-written queries have similar latency distributions (p50 4.24 vs 3.61 ms,
p95 363 vs 346 ms). The generated set is not "easier" or "harder" overall.

**Operator coverage (distinct templates containing each operator).** This was the goal. Every
operator except the trivial `Result` node is now in ≥ 7 templates:

| Operator | Hand-written only (41 templates) | All 241 templates |
|---|---|---|
| WindowAgg | 1 | 16 |
| Unique | 1 | 18 |
| Incremental Sort | 1 | 13 |
| Memoize | 0 | 30 |
| BitmapAnd | 0 | 7 |
| Merge Join | 6 | 38 |
| Nested Loop | 9 | 143 |
| Hash Join | 13 | 144 |
| Result | 1 | 1 (only `subscriber_360`; acceptable, it does no work) |

**Tests** (local, 2026-12-03, after the run):

| Check | Result | Command |
|---|---|---|
| Unit | 106 passed | `uv run pytest -m "not integration"` |
| Full suite | 161 passed in 15.6 s | `QC_REQUIRE_DB=1 uv run pytest` |
| Security cases | 42 passed | `QC_REQUIRE_DB=1 uv run pytest evals` |
| One-command build (CI step) | xs dataset written | `uv run querycast-data build --scales xs --params 2 --runs 3 --generated 30 --per-generated 2` |
| Lint / format | clean | `uv run ruff check .` / `uv run ruff format --check .` |

### What the numbers say (two things checked because they looked odd)

**1. An index made a query at least 5× slower.**
- **What happened:** `gen_192` (DISTINCT ON over `data_sessions JOIN cell_towers`) timed out under
  `fk` and `tuned`, but took at most 5.9 s with no indexes (`pk_only`).
- **Why:** for the parameter set with a wide `duration_s` range, the planner chose a
  `Nested Loop` + `Incremental Sort` over the new `subscriber_id` index. Its estimated cost was
  lower (1.53M vs 2.01M for the hash-join plan), but it ran for more than 30 s.
- **The other timeouts are similar:** `gen_004` timed out at `l/fk` while its other parameter sets
  took up to 11.9 s; `gen_003` timed out at `l/tuned`.
- **What it means:** this is the case QueryCast exists for. A plausible index can make a query
  much slower, which is why index recommendations must be **verified by measurement**. It also
  gives Stage 2 real censored rows to handle.

**2. The same 3,936 hand-written queries ran faster than in Stage 1.**
- **What matched:** SQL texts are identical (3,936/3,936), plan shapes are the same in 3,926/3,936,
  and the server settings in the fingerprints are identical (only the git commit differs).
- **What differed:** labels were lower in this run. The median new/old ratio is 0.86 (0.77 for
  queries ≥ 1 ms), and the rank order is preserved (Spearman 0.990).
- **Where the drift is:**
  - Queries served entirely from shared buffers in both runs: ratio 0.92, a small CPU-side shift.
  - Scan-heavy configs measured early in the Stage 1 run: much larger, e.g. `s/pk_only` 0.68 and
    `m/fk` 0.64. The Stage 1 run started 3 minutes after 6 GB of data generation finished.
  - Configs measured last in Stage 1: they agree (`l/fk` 1.00, `l/tuned` 1.12).
- **Most likely cause:** background disk activity left over from data generation slowed the
  early part of Stage 1. Not proven.
- **What follows:**
  - This run (`20261203T063507Z`) becomes the canonical dataset.
  - Labels from different runs are **not interchangeable**: train and test always come from one
    run.
  - A future collect should not start right after `generate`.
  - Run-to-run differences of ~10–30% set a floor on how precisely any model can be judged
    across runs.

## Decisions and deviations
- **Keep 41 hand-written templates as the realistic test set; generated templates add training
  variety.** Stage 2's headline evaluation is "train on generated → test on hand-written". It also
  reports grouped k-fold over all 241 templates, held-out scale `l`, and bootstrap CIs over
  templates.
- **Both sources measured in one shuffled run**, so measurement drift (finding 2 shows it is real)
  can't line up with the source.
- **4 parameter sets per generated template (vs 8 hand-written):** more shapes matter more than
  more parameters per shape, and this kept the run under 2 h.
- **Guard rails** keep every generated query realistic and finishing in seconds (see LEARNING.md).

## Known issues / limitations
- Generated queries are random combinations, not real user intent. That is why the hand-written
  set stays the headline test.
- `Result` still appears in only one template.
- The canonical run was re-measured on the laptop; Stage 3 re-collects on EC2.
- The 4 censored rows are lower bounds (> 30 s), not labels.

## Next
Stage 2 (Predictor): feature extraction from `plan_json`, cost→ms baseline, gradient boosting,
and the evaluation harness with the splits above. Censored rows are handled explicitly.
