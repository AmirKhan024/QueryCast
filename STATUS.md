# QueryCast — Status

_Last updated: 2026-12-03_

## Current stage

**Stage 2: Predictor** (next, not started)

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |
| 1. Data | [reports/stage-1-data.md](reports/stage-1-data.md) |
| 1b. Generated templates | [reports/stage-1b-generated-templates.md](reports/stage-1b-generated-templates.md) |

## Where Stage 1/1b left things

- Data: `bench_xs/s/m/l` schemas in the local Postgres volume (~6 GB). Rebuild with
  `uv run querycast-data generate --scales xs,s,m,l` (~4 min).
- **Canonical dataset: `data/datasets/20261203T063507Z/`** (13,392 rows = 41 hand-written + 200
  generated templates; 4 censored timeouts; git-ignored; summary + manifest in
  `reports/stage-1b-results/`). Rebuild with
  `uv run querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4` (~1 h 48 min).
  The Stage 1 run `20261203T052542Z` is superseded: don't mix labels across runs (they drift ~10–30%).
- Don't run other DB work during a collect, and don't start a collect right after `generate`:
  both disturb the timings.

## Next up (Stage 2): start here in the next session

- [ ] Plan feature extraction from `plan_json` (node types/counts, costs, est. rows/width, depth,
      tables/indexes touched, parallel workers, JIT flag from the plan's cost)
- **Leakage rule:** model features come only from `plan_json` / `sql_text` (what plain EXPLAIN
  gives in production). Never use `actual_rows`, buffer counts, `jit_functions`, `runs_ms`,
  `analyze_plan_json`: they exist only after execution.
- [ ] Baseline: optimizer cost converted to ms (fit on train only), the fair comparison
- [ ] Model: gradient boosting on log(latency); uncertainty later (quantile/conformal)
- [ ] Evaluation harness in `evals/predictor/`: q-error p50/p90/p99, MAPE, Spearman,
      slow-query precision/recall. Splits:
      - **headline:** train on generated templates → test on the 41 hand-written ones;
      - grouped k-fold over all 241 templates (group = template_id);
      - held-out scale `l`; leave-one-family-out as a stress test;
      - bootstrap 95% CIs by resampling templates, not rows
- [ ] Censored rows (4 in the dataset, label > 30 s): keep them in slow-query recall (they are
      slow) and leave them out of q-error, or use a censored loss; decide and log it
- [ ] Tests, Stage 2 report, LEARNING.md section

## Blockers / needs the human

- AWS: set a Budget alert (e.g. $10 / $50 / $90) before creating any resources. Needed by Stage 3.
- The Groq key was shared in chat; consider rotating it at console.groq.com and updating `.env`.
- ~~Install `gh`~~ Done 2026-12-02: gh 2.106.0, logged in as AmirKhan024, CI logs readable.
  (In a fresh shell, refresh PATH if `gh` isn't found.)

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-02 | PostgreSQL first; MySQL adapter later | Better tooling (HypoPG, pg_stat_statements, JSON plans) |
| 2026-12-02 | Groq for the LLM explainer, key env var `COFFEE` | User's choice |
| 2026-12-02 | Host on AWS (free tier + $100 credit) | User already has the account and credit |
| 2026-12-02 | Synthetic telecom-style demo schema | Realistic workload; relevant to target employer |
| 2026-12-02 | PostgreSQL 18 | Latest stable; HypoPG available |
| 2026-12-02 | Security scanners run as Docker images in CI | Fewer third-party actions (supply-chain risk) |
| 2026-12-02 | Kept `httpx` despite Starlette suggesting another package | Unverified package; revisit later |
| 2026-12-02 | Stage reports in `reports/`; evaluation + security strategy in source of truth §12 | User request: trackable progress, production-grade evaluation |
| 2026-12-03 | Re-run data collection and retrain **on the EC2 instance** in Stage 3 | Latency depends on hardware; a laptop-trained model is wrong on EC2 (per-deployment model) |
| 2026-12-03 | AWS access: dedicated IAM user/role (not root); user runs `aws configure` themselves; CI deploys via GitHub OIDC (no stored AWS keys); region ap-south-1; show cost before creating anything | Keys never pass through chat; production-grade credential handling; protect the $100 credit |

| 2026-12-03 | Stage 1 data scales xs/s/m/l, largest 20M CDRs | Fits 16 GB laptop / 8 GB Docker; bigger runs belong on EC2 |
| 2026-12-03 | numpy + polars for generation; COPY loading; keys/FKs after load | Deterministic, fast; Postgres validates every reference |
| 2026-12-03 | Label = warm median (runs 2..N) of EXPLAIN ANALYZE with TIMING OFF + SERIALIZE TEXT | Robust to cold-run spikes; includes result formatting (2.3 ms vs 35 ms for a 100k-row SELECT) |
| 2026-12-03 | Timed runs as the read-only role; timeouts kept as censored rows | A buggy template can't write; no survivorship bias |
| 2026-12-03 | JIT left on (server default), recorded per row | Match default Postgres; model can see the JIT cliff |
| 2026-12-03 | No forced cold cache; record first run + buffer reads | OS cache eviction not possible from Docker on Windows |
| 2026-12-03 | Independent reviewer agent before the big dataset run | Found 5 real measurement issues; all fixed first |
| 2026-12-03 | Stage 1b: 200 generated templates from the FK graph; 41 hand-written kept as the realistic test set | Effective sample size was 41 templates; 4 operators appeared in only 1 template |
| 2026-12-03 | Generator guard rails: ≤1 event table outside subqueries, no correlated scalar subqueries, window queries ≤7-day time filter | Keeps queries realistic and the run under 2 h |
| 2026-12-03 | Both sources measured in one shuffled run; run `20261203T063507Z` is canonical | Measured 10–30% drift between runs on the same laptop; drift must not line up with source |
| 2026-12-03 | 4 parameter sets per generated template (8 for hand-written) | More shapes matter more than more parameters per shape |

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
- LLM judge for DeepEval (Groq model vs other): decide in Stage 4.
