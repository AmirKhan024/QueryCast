# QueryCast — Status

_Last updated: 2026-12-03_

## Current stage

**Stage 2: Predictor** (next, not started)

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |
| 1. Data | [reports/stage-1-data.md](reports/stage-1-data.md) |

## Where Stage 1 left things

- Data: `bench_xs/s/m/l` schemas in the local Postgres volume (~6 GB). Rebuild with
  `uv run querycast-data generate --scales xs,s,m,l` (~4 min).
- Dataset: `data/datasets/20261203T052542Z/` (3,936 rows, git-ignored; summary + manifest copied
  to `reports/stage-1-results/`). Rebuild with `uv run querycast-data collect --scales xs,s,m,l`
  (~40 min). Don't run other DB work during a collect: it disturbs the timings.

## Next up (Stage 2): start here in the next session

- [ ] Plan feature extraction from `plan_json` (node types/counts, costs, est. rows/width, depth,
      tables/indexes touched, parallel workers, JIT flag from the plan's cost)
- **Leakage rule:** model features come only from `plan_json` / `sql_text` (what plain EXPLAIN
  gives in production). Never use `actual_rows`, buffer counts, `jit_functions`, `runs_ms`,
  `analyze_plan_json`: they exist only after execution.
- [ ] Baseline: optimizer cost converted to ms (fit on train only), the fair comparison
- [ ] Model: gradient boosting on log(latency); uncertainty later (quantile/conformal)
- [ ] Evaluation harness in `evals/predictor/`: q-error p50/p90/p99, MAPE, Spearman,
      slow-query precision/recall; splits = held-out templates (grouped CV) and held-out scale `l`
- [ ] Decide how to use censored rows (none in the current dataset, but the code must handle them)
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

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
- LLM judge for DeepEval (Groq model vs other): decide in Stage 4.
