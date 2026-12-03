# QueryCast — Status

_Last updated: 2026-12-02_

## Current stage

**Stage 1: Data** (next, not started)

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |

## Next up (Stage 1): start here in the next session

**First step:** show the user the planned schema (tables + relationships) for a quick review
before generating any data.

- [ ] Telecom-style schema: subscribers, plans, devices, sessions, call-detail records (CDRs),
      recharges; realistic keys and foreign keys
- [ ] Data generator: several scales (small for CI in seconds → tens of millions of CDR rows),
      realistic skew (heavy users, peak hours), deterministic from a seed
- [ ] Query workload generator: ~30–50 parameterised templates (joins, filters, GROUP BY,
      ORDER BY/LIMIT, subqueries), many parameter values each, run with and without some indexes
- [ ] Measurement runner: EXPLAIN plan + optimizer cost, several timed runs → median, cold/warm
      cache tracked, timeout, hardware fingerprint recorded; output a versioned Parquet dataset
- [ ] Tests (schema integrity, same seed → same data, runner timeout), Stage 1 report,
      LEARNING.md section

Stages 1–2 run on the laptop only. No AWS needed until Stage 3.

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

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
- LLM judge for DeepEval (Groq model vs other): decide in Stage 4.
