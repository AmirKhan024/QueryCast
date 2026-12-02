# QueryCast — Source of Truth (v1)

> **What this document is:** the shared reference for *what* we are building and *why*.
> It sets direction, not law. Any tech choice, config or feature here can change during
> development if we find something better. When we change something significant, record it
> in the Decision Log in `STATUS.md`, and when enough has changed, write `source_of_truth_v2.md`.

**Repo:** https://github.com/AmirKhan024/QueryCast
**Started:** 2026-12-02

---

## 1. One-line summary

QueryCast predicts how long a SQL query will take **before it runs**, recommends indexes that
make it faster, and **proves** each recommendation by measuring the speedup in a sandbox.

## 2. The problem

- A SQL query can take milliseconds or minutes, and you usually only find out after running it.
- On production, one bad query can lock tables or overload the database. Running it "to see" is risky.
- The optimizer's own estimate (EXPLAIN cost) is in abstract units and is often inaccurate.
- Developers often don't know which index to add, and an index that speeds up one read query can
  slow down writes for everyone.

## 3. Who uses it

- **Developers**: check a query before merging it.
- **DevOps / SI Ops engineers**: gate deployments in CI and monitor query health.
- **Application support / DBAs**: triage slow-query logs during incidents.

## 4. Core capabilities (the product)

1. **Latency prediction:** given a query, use its EXPLAIN plan (never execution) to predict runtime
   in milliseconds with an uncertainty range, plus a fast / medium / slow verdict.
2. **Index advisor:** propose candidate indexes, screen them cheaply (hypothetical indexes), and
   verify the best ones by measuring before/after in a disposable sandbox database. Scoring is
   workload-aware: read gains are weighed against write overhead and storage.
3. **Plain-language explanation:** an LLM explains the plan and recommendation. It explains; it
   does not decide. Decisions come from the model and from measurement.
4. **Learns from the real workload:** a collector reads workload statistics from a connected
   database (read-only), so the model fits *that* database rather than only a benchmark.
5. **Feedback loop:** compare predictions with observed latencies, track drift, and retrain.
6. **Integrations:** web UI, REST API, CLI, a GitHub Action that comments on pull requests, and a
   slow-query-log triage mode.

## 5. Guiding principles

- **Safe by default:** the product only runs read-only, plan-only operations (EXPLAIN) against a
  target database. Anything that executes queries or creates indexes happens in a sandbox we own.
- **Measured, not claimed:** every number we report (accuracy, speedup) comes from a reproducible
  script whose output is saved. No invented metrics.
- **Fair baseline:** compare against the optimizer's estimate *after* converting it to
  milliseconds, not raw cost units.
- **Honest evaluation:** test on query templates and data sizes the model has not seen.
- **Deployed, not local:** every stage should end in something that runs outside a laptop.
- **Understandable:** the builder must be able to explain every component in an interview.

## 6. Architecture (high level)

```
 Interfaces:  Web UI · CLI · GitHub Action · REST API
                         │
                    API service
                    │        │
              job queue    metadata store (predictions, actuals, models)
                    │
               workers ── predictor (ML model)
                       ── index advisor (hypothetical-index screening)
                       ── verifier (disposable sandbox database)
                       ── LLM explainer
                         │
              collector (read-only) ── target database
```

## 7. Default tech stack (all swappable)

| Area | Starting choice | Notes / alternatives |
|---|---|---|
| Language | Python 3.12, `uv` for env/deps | — |
| Database | PostgreSQL (recent stable) | + `pg_stat_statements`, `HypoPG`. MySQL adapter is a later option. |
| Demo data | Synthetic telecom-style schema (subscribers, sessions, call-detail records) at several scales | TPC-H / TPC-DS can be added for extra evaluation |
| API | FastAPI + Pydantic | — |
| Background jobs | Redis + a Python worker library | RQ / Arq / Celery, decide when needed |
| ML | pandas or polars, scikit-learn, XGBoost / LightGBM | Quantile or conformal methods for uncertainty; plan-tree neural net is a stretch goal |
| Experiment tracking | Simple model registry (files + DB table) | MLflow if useful |
| LLM | Groq API (key in env var `COFFEE`) | Model configurable via env; provider can be swapped |
| Web UI | Lightweight (server-rendered + HTMX, or a small React app) | Decide when we build the UI |
| Observability | Structured logs, Prometheus metrics, Grafana dashboard | OpenTelemetry optional |
| Testing / quality | pytest, testcontainers, ruff | mypy optional |
| Packaging | Docker + Docker Compose | Helm chart is a stretch goal |
| CI/CD | GitHub Actions, images on GHCR | — |
| Hosting | AWS (free tier + $100 credit) | See §9 |

## 8. Build stages

Each stage ends with something working, tested, and recorded in `STATUS.md`. Order and scope can change.

| Stage | Goal | Ends with |
|---|---|---|
| **0. Foundation** | Repo, docs, Docker Compose with Postgres (+ extensions), project layout, CI skeleton | `docker compose up` works; CI is green |
| **1. Data** | Telecom schema, data generator (multiple scales), query workload generator (templates), runner that records plan + measured runtime (repeated runs, cold/warm tracked) | A labelled dataset produced by one command |
| **2. Predictor** | Plan feature extraction, converted optimizer baseline, ML model, evaluation (q-error, MAPE, slow-query precision/recall, template-held-out split) | Reproducible benchmark report |
| **3. Service + first deploy** | FastAPI prediction endpoint, simple UI, containerised, deployed to AWS with HTTPS | Public live demo URL |
| **4. Index advisor** | Candidate generation, HypoPG screening, sandbox verification, workload-aware scoring, LLM explanation | Verified before/after speedups |
| **5. Production layer** | Collector, feedback loop + retraining, prediction intervals, metrics/dashboards, auth + rate limiting | Monitored, self-improving service |
| **6. Integrations** | CLI, GitHub Action PR comments, slow-log triage report | Works on a real PR |
| **7. Polish** | README, architecture diagram, results write-up, `LEARNING.md`, mock interview | Resume-ready |
| Stretch | Helm chart, MySQL adapter, plan-tree neural model | — |

## 9. Hosting and budget (AWS)

- Budget: free tier + $100 credit, which must last through the job-search period.
- Starting plan: one modest EC2 instance running Docker Compose, a reverse proxy for HTTPS, and
  persistent EBS storage. Avoid managed services that burn credit quickly.
- Set AWS Budget alerts early, stop the instance when not demoing, and keep data scales sized for
  the instance.

## 10. Success measures (targets, filled with real numbers later)

- Prediction error on unseen templates is clearly lower than the converted optimizer baseline.
- Slow-query detection has useful precision and recall.
- Recommended indexes give a measured speedup, net of write cost.
- The live demo is reachable, monitored, and deployed automatically from CI.

## 11. Known limitations (state them honestly)

- Latency depends on hardware and data size, so models are per-deployment and need retraining as data grows.
- Synthetic workloads differ from real ones; the collector and feedback loop are how we close that gap.
- Index suggestions start with single-column and composite B-tree indexes.

## 12. Evaluation, testing and security

QueryCast has several different parts, and each needs its own kind of evaluation. All suites live
in the repo, run with one command, and run in CI. Results go into the stage reports in `reports/`.

| Layer | What we check | Tools (defaults) | When it lands |
|---|---|---|---|
| **Code correctness** | Unit tests; integration tests against a real Postgres | pytest, testcontainers, coverage | Stage 0 onward |
| **ML predictor** | q-error (median / p90 / p99), MAPE, rank correlation, slow-query precision/recall; on held-out templates and held-out data scales; always against the converted optimizer baseline | Custom eval harness, saved JSON results | Stage 2 |
| **Model promotion gate** | A new model is only promoted if it beats the current one on the frozen eval set (champion vs challenger) | CI job | Stage 2 / 5 |
| **Index advisor** | Share of recommendations that actually helped, measured speedup, net workload benefit after write cost; compared with "no index" and a naive "index every filtered column" baseline | Sandbox benchmark harness | Stage 4 |
| **LLM explainer** | Faithful to the plan facts (no invented operators, numbers or indexes), relevant, clear; resists prompt injection hidden in SQL comments | DeepEval (faithfulness, hallucination, G-Eval rubric) on a golden set; judge model configurable | Stage 4 |
| **Security** | Adversarial SQL suite (multiple statements, DML/DDL, COPY, `pg_sleep`, dblink, comment tricks); read-only role enforced; auth and rate limits; secret scanning; dependency and container vulnerability scans | pytest suite, gitleaks, pip-audit, bandit/ruff security rules, Trivy | Stage 0 (scanners), Stage 3+ (API) |
| **Performance** | API p95 latency and throughput under load; resource use on the EC2 instance | k6 or Locust | Stage 3 / 5 |
| **Production (online)** | Predicted vs observed latency over time, drift alerts, error rates | Prometheus, Grafana, alert rules | Stage 5 |

**Main security risk:** QueryCast accepts SQL from users. Defense in depth: parse and allow only a
single read-only statement → `EXPLAIN` only (never `ANALYZE`) → read-only database role inside a
read-only transaction → statement timeout → no access to dangerous functions or extensions → the
sandbox is disposable and isolated from the target database.

## 13. Why not existing tools?

- `EXPLAIN ANALYZE` executes the query, which is unsafe on production.
- Plain `EXPLAIN` gives abstract cost units, not milliseconds, and no uncertainty.
- Existing index advisors mostly *estimate* benefit; QueryCast *measures* it and accounts for write overhead.
