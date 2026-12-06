# QueryCast

[![CI](https://github.com/AmirKhan024/QueryCast/actions/workflows/ci.yml/badge.svg)](https://github.com/AmirKhan024/QueryCast/actions/workflows/ci.yml)

**Predict how long a PostgreSQL query will take before it runs, and get the few indexes that
save a workload the most time — with the savings proven by measurement, not promised.**

> **Live demo:** https://16-179-62-229.sslip.io — paste a `SELECT` against the telecom demo
> database, get a predicted latency with a range, then click *Recommend indexes*.
> **Live monitoring:** https://16-179-62-229.sslip.io/grafana/ (public, read-only Grafana).
> (Hosted on a single AWS t3.small in Sydney; it may be stopped outside demo hours to save cost.)

## What it does

1. **Latency prediction.** Reads only the `EXPLAIN` plan (the query is never executed) and
   predicts its run time with a gradient-boosted model trained on 13,388 queries whose run time
   was measured (5 runs each) on databases of 100K to 20M call records.
2. **Index advice.** Proposes candidate indexes from the plans, tries them as *hypothetical*
   indexes (HypoPG) without building anything, and picks the set with the best total saving
   for the workload's query frequencies, minus the extra work every insert pays.
3. **Proof.** Offline, every recommended set is built in a sandbox and measured against the
   same queries with and without it (interleaved A/B rounds, bootstrap confidence intervals),
   next to two baselines.
4. **Plain-language explanations** from an LLM (Groq), checked fact by fact against the
   measured numbers before they are shown; if a check fails, a template explanation is used.
5. **Advice from the real workload.** `querycast-advisor collect` reads `pg_stat_statements`
   (what the database actually ran, how often, how long), plans the top statements by total time
   with `EXPLAIN (GENERIC_PLAN)` (their values are gone), and recommends indexes. Collected SQL
   is treated as hostile and never executed.

## Results (all measured; each links to the saved output)

| What | Result | Source |
|---|---|---|
| Prediction accuracy on query templates the model never saw | median error factor **1.23×** vs **1.42×** for PostgreSQL's own cost estimate; 90th percentile **2.05×** vs 4.22× | [stage-2 report](reports/stage-2-predictor.md) |
| Same, model retrained on the cloud server's measurements | median **1.23×** vs 1.50×; 90th percentile **2.21×** vs 5.29× | [stage-3 report](reports/stage-3-service.md) |
| Index advisor vs a hand-made "expert" index set (123 unseen hand-written queries; databases with 2M and 8M call records) | **69.0% / 75.7%** less read time with **5** indexes, vs 60.3% / 67.4% with 10 expert indexes using 2.0× / 3.4× the disk | [stage-4 report](reports/stage-4-advisor.md) |
| Every advisor index measured on its own | **precision 1.0** (each one helped and paid for its write cost) | same |
| LLM explanations passing the fact checker | **96.9%** (on bundles the checker was not tuned on); the rest fall back to a template | same |
| Index advice from `pg_stat_statements` alone, vs advice given the real queries (60 unseen generated templates, 3 runs) | **25.6%** less read time with 3 indexes / 63 MB, vs 30.1% with 5 / 199 MB: **0.85×** of the full-information result; calls recovered exactly for 60/60 templates | [stage-5 report](reports/stage-5-collector.md) |
| API on the server (through HTTPS proxy) | median **5.8 ms** per prediction; load test 2,379 requests, **0 failures** | [stage-3 report](reports/stage-3-service.md) |

"Error factor" (q-error) = max(predicted/actual, actual/predicted): 1.23× means the typical
prediction is within 23% of the measured time.

**What doesn't work yet (also measured):** the advisor's index sets made some queries slower
— one became 66× slower — because PostgreSQL's planner picks those plans and the model follows
the planner. A regression guard (ban an index that measurably slows a query it serves, then
re-select) removes those slowdowns on fresh test workloads (e.g. 222 → 1.4 ms lost per run) but
costs 4–46 points of read-time cut, because a ban removes an index for every query it helps.
So it is reported as a strict alternative, not the default; see the [stage-4 report](reports/stage-4-advisor.md#regression-guard-strict-option).
The workload collector chooses well but **over-promises**: it predicted an 87% read-time cut where
25.6% was measured, because a generic plan assumes each `$n` range matches very few rows. Its
output says so ([stage-5 report](reports/stage-5-collector.md)).

## How it works

```mermaid
flowchart LR
    U[User SQL] --> G[SQL guard<br/>parse with pglast:<br/>one read-only SELECT,<br/>no unsafe functions]
    G -->|EXPLAIN only,<br/>read-only role| PG[(PostgreSQL 18<br/>telecom schema)]
    PG --> F[Plan features] --> M[LightGBM model<br/>+ 90% range]
    M --> R[Predicted latency]
    G --> C[Candidate indexes<br/>from plan filters/joins]
    C -->|hypothetical indexes,<br/>rolled-back READ ONLY txn| H[HypoPG what-if plans]
    H --> M
    M --> S[Greedy selection:<br/>Σ freq × ms saved − write cost]
    S --> A[Advice + DDL]
    A --> L[LLM explanation<br/>→ fact checker<br/>→ or template]
    S -.offline.-> SB[(Sandbox: build, A/B measure,<br/>leave-one-out, write overhead)]
```

## Safety: user SQL is treated as hostile

- Parsed with PostgreSQL's own parser (`pglast`), never regex-matched: exactly one statement,
  `SELECT` only, function allow-list (no `pg_sleep`, no file or HypoPG functions), size limits.
- The service runs `EXPLAIN` without `ANALYZE`, so user queries are planned, never executed.
- Separate least-privilege database roles: the API role can only `SELECT` benchmark tables; only
  the advisor role may call HypoPG (revoked from `PUBLIC`), inside a `READ ONLY` transaction
  that is always rolled back; statement and lock timeouts on both.
- Rate limits per IP, request size cap, HTTPS only, the API port not exposed.
- Every attack thought of is a test in [`evals/security/`](evals/security/): 107 hostile
  statements for the guard alone (stacked statements, `COPY TO PROGRAM`, `EXPLAIN ANALYZE`
  smuggling, settings changes, HypoPG abuse, …), plus role-privilege tests and
  prompt injection through SQL comments and literals, which must never reach the LLM prompt.

## Engineering

- **Honest evaluation:** train/test split by query template and by data scale; numbers come
  from scripts whose outputs are committed. When a result looked too good it was investigated:
  e.g. the advisor's first evaluation used a model that had trained on the test queries, so the
  final test uses a hold-out model (predicted gain then differed from measured by −21% to +38%,
  instead of 3%).
- **Tests:** 629 (unit, integration on real Postgres, security, evaluation harnesses), run in CI
  with gitleaks (secrets), pip-audit (dependencies) and Trivy (container image).
- **Monitoring:** Prometheus scrapes the API (requests, latency per route, refused SQL, LLM vs
  template explanations), the server, PostgreSQL and an outside HTTPS check; 9 alert rules
  (unit-tested with `promtool` in CI) email through Alertmanager → AWS SNS; a public read-only
  Grafana dashboard.
- **Deploy:** every push to `main` that passes tests and scans is deployed automatically
  (GitHub Actions → AWS with short-lived OIDC credentials, no stored keys; readiness check and
  automatic rollback). Docker Compose on AWS EC2 behind Caddy (automatic HTTPS), managed through SSM
  (no SSH port open), every step and its cost logged in [docs/aws-setup-log.md](docs/aws-setup-log.md).
- **Stack:** Python 3.12, FastAPI, psycopg 3, PostgreSQL 18 + HypoPG, LightGBM, polars, pglast,
  Docker, Caddy, AWS EC2/SSM, GitHub Actions, k6, Groq.

## Quick start (local)

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
cp .env.example .env                         # then fill in the passwords
docker compose up -d --build --wait          # PostgreSQL 18 + HypoPG, and the API
uv sync
uv run querycast-data build --scales xs      # small telecom database + labelled dataset
uv run querycast-model train latest          # evaluate, then promote if it beats the baseline
uv run pytest                                # unit + integration + security tests
# then open http://127.0.0.1:8000/ in a browser
```

All commands (larger scales, advisor evaluation, LLM evaluation, load test, production stack):
[CLAUDE.md → Commands](CLAUDE.md#commands).

## Docs

- [STATUS.md](STATUS.md): progress and the decision log (every design change, with its reason)
- [reports/](reports/): one report per stage, with the commands that produced each number
- [LEARNING.md](LEARNING.md): the concepts behind the code, in plain language
- [source_of_truth_v1.md](source_of_truth_v1.md): the original design
- [docs/aws-setup-log.md](docs/aws-setup-log.md): the cloud deployment, step by step
