# QueryCast — Status

_Last updated: 2026-12-02_

## Current stage

**Stage 1: Data** (next, not started)

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |

## Next up (Stage 1)

- [ ] Telecom-style schema (subscribers, plans, sessions, call-detail records, …)
- [ ] Data generator with several scales (small for CI, larger for benchmarks), sized for the AWS instance
- [ ] Query workload generator: parameterised templates (joins, filters, aggregations, sorts)
- [ ] Runner: EXPLAIN plan + measured runtime (repeated runs, cold/warm tracked), saved as a dataset
- [ ] Stage 1 tests, report and LEARNING.md section

## Blockers / needs the human

- AWS: set a Budget alert (e.g. $10 / $50 / $90) before creating any resources. Needed by Stage 3.
- The Groq key was shared in chat; consider rotating it at console.groq.com and updating `.env`.
- Optional: install `gh` (`winget install GitHub.cli`) so Claude can read CI logs directly
  (GitHub only serves job logs to logged-in users).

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

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
- LLM judge for DeepEval (Groq model vs other): decide in Stage 4.
