# Stage 5: Real-workload collector — Report

**Dates:** 2026-12-05 → 2026-12-06
**Status:** complete (local; deploy pending approval)

## Goal
Give index advice from what a database actually runs, read from `pg_stat_statements`, instead of
a workload typed in by hand. Nothing collected is ever executed. Then measure how much of the
advisor's value survives when this is all it knows.

## What was built
- `src/querycast/advisor/collect.py`, `querycast-advisor collect`: reads pg_stat_statements as
  the reader role (`pg_read_all_stats`, already granted). It keeps top-level statements of the
  current database, merges them by text and ranks them by total time. Each one passes the SQL
  guard, where `$n` placeholders are allowed on this path only (`$1..$100`). It is planned with
  `EXPLAIN (GENERIC_PLAN)` as the advisor role, and the existing advisor (HypoPG + latency model
  + greedy selection) chooses indexes. Calls per hour come from `pg_stat_statements_info.stats_reset`,
  and insert rates from `pg_stat_user_tables` when the database statistics were ever reset.
  Output: a printed table and a JSON report.
- `src/querycast/advisor/simulate.py`, `querycast-advisor simulate`: application traffic for the
  collector to find. It runs a workload as the read-only role, `per_hour × hours` times, shuffled,
  on a sandbox-flagged database only.
- `src/querycast/advisor/collect_eval.py`, `querycast-advisor collect-eval [--repeats N]`: the
  measured evaluation below.
- Guard and screener: `check_sql(..., allow_params=True)`, `verify_explain` (re-parse of the exact
  text sent), and `Screener(generic=True)`, which uses the simple protocol (see Decisions).
  `AdviceService.advise_workload` is now shared by the API and the collector, and
  `max_candidates` can be set (API 30, CLI and evaluation 200).
- Tests: `tests/unit/test_collect.py` (12), `tests/integration/test_collect_live.py` (3:
  end-to-end advice, generic plans see hypothetical indexes, a second statement is refused),
  `tests/integration/test_collect_eval_live.py`, and `evals/security/test_collected_sql.py`
  (25: hostile statements an attacker could get recorded, and the EXPLAIN wrapper check).

## How to run it
```
uv run querycast-advisor simulate --scale s --reset          # sandbox only: one compressed hour
uv run querycast-advisor collect --scale s --hours 1         # read-only advice
uv run querycast-advisor collect-eval --scale s --source generated --generated 60 --repeats 3
uv run querycast-advisor collect-eval --scale s --source generated --generated 60 --gen-seed 778 --repeats 3
```

## Evaluation and test results

Setup: `bench_s` (2M call records), start config `fk`, 60 generated templates × up to 3
parameter sets, the Stage 4 scenario frequencies, one simulated hour, top 20 statements,
at most 5 indexes, writes left out (the simulator only reads). The model is the local champion
`gbm_20261203T125326Z`. It was trained on the default-seed generated templates, so it has seen
the development templates but not seed 778. Each method's index set is built in the sandbox and
measured A/B on the *literal* workload with the true frequencies. The "full" advisor gets the
literal queries, their true frequencies and custom plans (the Stage 4 way); the collector gets
only pg_stat_statements.

**Final test: seed 778, templates no model or setting was tuned on, 3 runs**
([summary](stage-5-results/collect-eval-summary-generated-s-fk-seed778-20261206T081026Z.json))

| Check | Result (mean; range over 3 runs) |
|---|---|
| Traffic recovered | 7,752 executions, 175 queries, 60 templates → **60/60 templates' calls exact** in every run; 58/60 templates = one entry (two had a parameter variant that normalises differently); no entry mixes two templates |
| Guard on collected text | 65 statements; 3 refused (2 not a SELECT, 1 a function outside the allow-list; the simulator's `SET`s and the reset call are recorded too); the top 20 cover **97.4–97.6%** of total time |
| Measured read-time cut, collector | **25.6%** (25.2–26.2) with **3 indexes, 63.4 MB**; 81–83 queries helped, 1 regressed |
| Measured read-time cut, full-information advisor | **30.1%** (29.7–30.7) with 5 indexes, 198.7 MB; 72 helped, 0–1 regressed |
| Collector ÷ full (each against its own baseline) | **0.85** (0.82–0.88); share of the full saving in ms/h 0.84 (0.82–0.87) |
| Same indexes chosen | 2 of 6 distinct (`call_records(started_at)`, `data_sessions(started_at)`) |
| Baseline consistency (the two sets' measured "before") | spread 1.005–1.011 |
| Prediction on generic plans vs measured mean (q-error, 20 statements) | median **1.47**, p90 5.7, max 32; within 2×: 70% |
| Same statements, predictions on their real (custom) plans | median 1.61, p90 4.6, max 10; within 2×: 65% |
| **Predicted vs measured saving, collector** | predicted read time 126,100 → 16,730 ms/h (**−87%**); measured **−25.6%** |

**Development: default seed, 3 runs**
([summary](stage-5-results/collect-eval-summary-generated-s-fk-seed7-20261206T072719Z.json)):
collector −47.7% (47.1–48.4) with 5 indexes / 71.6 MB, against full −55.3% (53.1–56.6) with 5 / 93.4 MB;
ratio 0.86 (0.84–0.91); 60/60 templates exact; generic-plan q-error median 1.3–1.9 but p90
49–75 (custom plans: p90 4.9–6.3); predicted −72% against measured −47.7%. Before the
candidate-limit fix ([dev-cap30/](stage-5-results/dev-cap30/)): collector −40.0% with 2 indexes,
against full −49.1%, ratio 0.81.

Tests: `uv run pytest` → **629 passed** (2026-12-06); `uv run ruff check .` clean.

### What the numbers say
1. **Collection is exact.** Normalisation folds every parameter variant of a query into one row,
   and `queryid` ties each row back to its template.
2. **The choice of indexes holds up.** With only pg_stat_statements, the collector keeps about
   85% of the full-information advisor's measured cut, using a third of the disk on the final
   test.
3. **The predicted milliseconds do not.** A generic plan assumes about 0.5% of rows match a
   `col >= $1 AND col < $2` range (and a one-element list for `ANY(ARRAY[$1 /*, ... */])`), so
   range indexes look like near-total wins. The median prediction is fine; the tail and the
   predicted *saving* are badly optimistic. The CLI output and the report's `note` say so.

## Decisions and deviations
- **Generic plans** for `$n` (PostgreSQL's method for prepared statements). We rejected filling
  values from `pg_stats` (every range would need a guessed width) and sampling literals from logs
  (needs log access).
- **Simple protocol for generic EXPLAIN.** The extended protocol wants a value per `$n` and plans
  with it: a NULL `LIMIT $4` removed the Limit node, so that is no longer the generic plan. The
  simple protocol accepts several statements, so the exact text is re-parsed (`verify_explain`)
  and must be one EXPLAIN of one SELECT with only the expected options.
- **CLI only, no public API:** pg_stat_statements holds every user's SQL text.
- **Simulator** instead of real traffic: neither the laptop nor the server has an application in
  front of its database.
- **Repeated runs and a baseline-relative ratio.** In the first development run the two sets'
  measured baselines drifted 1.87× apart, and the top-20 cut moved between identical runs.
  One run on a laptop is not a result.
- **Candidate limit** (found on the development seed): the API's 30-candidate limit, ranked by how
  many queries share a candidate, dropped `recharges(recharged_at)`, which served one top query.
  It is now `max_candidates`: 30 for the API (its 15 s budget), 200 for the CLI and the evaluation
  (both arms).

## Known issues / limitations
- Predicted savings from generic plans are optimistic (above); measure in a sandbox before
  trusting the milliseconds.
- pg_stat_statements does not record the schema: `--scale` names it, and the same text run in two
  schemas is merged.
- Insert rates are unknown unless the database statistics were reset (`pg_stat_reset`); the
  report says so, and `--inserts-per-hour` overrides them.
- The evaluation leaves writes out and uses one scale (`s`); the Stage 4 write-cost results still
  apply to the selection step.
- The top-N cut is by measured total time, so it can move with timing noise near the cutoff.

## Next
- Deploy (CLI available on the server through the `tools` container); final polish of README and
  LEARNING; the user's study time and a mock interview.
