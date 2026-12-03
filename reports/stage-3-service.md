# Stage 3: Service + first deploy — Report

**Dates:** 2026-12-03 → 2026-12-03
**Status:** complete

**Live demo:** https://16-179-62-229.sslip.io

## Goal
Turn the Stage 2 predictor into a public web service that accepts SQL from strangers safely, and
deploy it on AWS cheaply enough to stay up through the job search.

## What was built
- **SQL guard** `src/querycast/service/guard.py`: pglast (PostgreSQL 18's own parser), one
  `SELECT` only, benchmark tables only, function and type allowlists, size and node limits.
- **Prediction service** `src/querycast/service/predict.py`: plain `EXPLAIN` (never `ANALYZE`)
  as a least-privilege role, in a rolled-back READ ONLY transaction with timeouts, through a
  binary cursor (one statement per call), with a plan relation check afterwards.
- **Risk flags** `src/querycast/predictor/risk.py`, calibrated from out-of-fold errors at training.
- **Reference server**: the model records the server it was measured on; the API checks that the
  serving database plans the same way (`plans_match_reference`).
- **API + UI** `src/querycast/api/`: `/api/predict`, `/api/info`, `/api/examples`, `/health`,
  `/ready`; strict CSP and security headers, streaming 64 KB body limit, per-IP token bucket;
  static page with plain JavaScript (`textContent` only).
- **Database role** `querycast_api` (`docker/postgres/initdb/30-api-role.sh`): SELECT on benchmark
  data only, `CONNECTION LIMIT 10`, short timeouts.
- **Production** `docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/ec2-bootstrap.sh`: Caddy
  HTTPS as the only way in, memory/pids caps, first-boot script that generates secrets on the
  server.
- **Load and latency tests** `evals/load/predict.js` (k6), `evals/load/server_latency.py`.
- **AWS** (Sydney), every step in `docs/aws-setup-log.md`: one EC2 instance, measured as
  `m7i-flex.large`, then resized to `t3.small`; Elastic IP; security group 80/443; SSM access (no
  SSH); encrypted 30 GB gp3 disk.

## How to run it
```
# local
docker compose up -d --build --wait            # http://127.0.0.1:8000/
# production stack (on the server, or locally with QC_DOMAIN=localhost)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build --wait
# on a server without Python: data, measurement, training inside the image
docker compose --profile tools run --rm tools querycast-data generate --scales xs,s,m,l
docker compose --profile tools run -d --name qc-collect tools \
    querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4
docker compose --profile tools run --rm tools \
    querycast-model train data/datasets/<run_id> --reference-label "AWS m7i-flex.large"
```

## Evaluation and test results
| Check | Result | Command / source |
|---|---|---|
| All tests (unit, integration, security, predictor evals) | 393 passed | `uv run pytest` |
| CI on GitHub (lint, unit, integration + security on real Postgres, gitleaks, pip-audit, Trivy, prod-config validation, end-to-end predict + refusal) | all 3 jobs passed | run 47111649399 |
| Server measurement run (m7i-flex.large) | 13,392 rows (13,384 ok, 8 timeouts kept as censored), 241 templates, 4 h 5 min | `reports/stage-3-results/aws-dataset-manifest.json`, `aws-dataset-summary.json` |
| Model trained on the server's data: headline split (train generated → test hand-written, 3,935 rows) | q-error p50 **1.23** [1.18, 1.28] vs baseline 1.50; p90 **2.21** [1.86, 2.64] vs baseline 5.29 | `reports/stage-3-results/aws-eval.md` |
| Promotion gate | PASSED: p50 ratio 0.815 [0.748, 0.87], p90 ratio 0.418 [0.29, 0.614] | same |
| 90% range | factor 2.71×, coverage 93.9% on labelled test rows | same |
| LIMIT-optimism risk calibration | 780 out-of-fold rows, range factor 7.20× | `aws-model-meta.json` |
| Plans on the resized `t3.small` match the reference server | `plans_match_reference: true`, no setting mismatches | `GET /api/info` |
| Live refusals | `DROP TABLE plans` → 422, `SELECT pg_sleep(60)` → 422 | curl, see `docs/aws-setup-log.md` |
| Live load test (k6 from the dev laptop in India → Sydney, 20 users, 90 s, rate limit raised for the test) | 2,379 predictions, **0 failures**; median 398 ms, p95 440 ms, p99 684 ms | `reports/stage-3-results/load-live-t3small-from-laptop.json` |
| Where that time goes | server (through Caddy + TLS, keep-alive): median **5.8 ms**, max 8.0 ms; one network round trip laptop → Sydney: median **402 ms** | `reports/stage-3-results/live-latency-breakdown.json` |
| Local load test (laptop, no network) | 24,960 predictions, 0 failures, ~305 req/s, p95 73 ms | `reports/stage-3-results/load-local-laptop.json` |
| Production overlay, locally | spoofed `X-Forwarded-For` per request: 30 × 200 then 429s; > 64 KB → 413; API port closed | STATUS.md, LEARNING.md |

The live k6 test's own threshold (p95 < 250 ms) **failed**. It was written for the local test;
from India, one round trip to Sydney alone is ~400 ms, so the threshold can't hold over this
network. The server's share is ~6 ms.

Laptop vs. server model (same code, same templates, different hardware): headline p50 1.23 on
both; p90 2.05 (laptop) vs 2.21 (server); the baseline is weaker on the server (p90 5.29 vs 4.22).

## Decisions and deviations from the source of truth
- **Hosting option A, one instance resized** (user's choice): measure on a steady
  `m7i-flex.large`, serve 24/7 from a `t3.small`. Predictions are defined as "latency on the
  reference server"; the plan is what must match, and the same disk guarantees it.
- **`QC_HARDWARE_ID` replaced** by `reference_server` metadata + a planner-settings check.
- **Separate DB role for the public API**, rather than reusing the collection reader role.
- **Caddy + sslip.io** for HTTPS instead of a paid domain or a load balancer (an AWS ALB would
  cost ~$20/month on its own).
- **SSM instead of SSH**: no inbound admin port.
- **`OMP_NUM_THREADS=2`** for the API (LightGBM crashed under `pids_limit` with 24 threads).

## Known issues / limitations
- Latency for users far from Sydney is dominated by the network (Free plan is locked to Sydney).
- One instance: no redundancy; a restart means a minute of downtime. Fine for a demo.
- The rate limiter lives in process memory (one uvicorn worker); several instances would need a
  shared store (Stage 5).
- `t3.small` runs on standard CPU credits: a sustained CPU burst would be throttled to the
  20% baseline instead of costing extra.
- The dataset manifest made inside the container has no git commit (no git in the image); the
  server was on commit `fbf789e` (recorded in `docs/aws-setup-log.md`).
- Cost: ~$28/month always on; the $120 credit lasts ~4 months.

## Next
- Stage 4 (per the source of truth): index advisor with measured verification, LLM explanations.
- Revisit the live k6 threshold: assert on server-side time, or run k6 from inside AWS.
