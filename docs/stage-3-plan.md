# Stage 3 plan: service + first deploy

Part 1 runs locally and costs nothing. Part 2 is the AWS deploy; its cost is shown and approved
before anything is created.

## Part 1: local service

### Request flow (`POST /api/predict`)

```
SQL text ──► guard (pglast = PostgreSQL 18's own parser)
               single SELECT · only benchmark tables · allowlisted functions · size limits
          ──► EXPLAIN (FORMAT JSON), never ANALYZE
               read-only role · READ ONLY transaction · statement_timeout · rolled back
          ──► features (Stage 2 extractor) ──► champion model
          ──► risk flags ──► {predicted_ms, low_ms, high_ms, verdict, risks, plan, baseline_ms}
```

### Pieces

| Piece | File | Notes |
|---|---|---|
| SQL guard | `src/querycast/service/guard.py` | AST walk: one statement, `SelectStmt` only (also inside CTEs), no `SELECT INTO` / `FOR UPDATE`, tables must belong to the benchmark schema (CTE names allowed), function **allowlist**, no `reg*` casts, 20,000-character limit, node-count limit. |
| Explain + predict | `src/querycast/service/predict.py` | psycopg connection pool (also caps concurrency). `SET TRANSACTION READ ONLY`, `SET LOCAL search_path / statement_timeout / TimeZone`, then rollback. The final `EXPLAIN …` text is parsed again and must be exactly one plain EXPLAIN. |
| Risk flags | `src/querycast/predictor/risk.py` | `limit_optimism` (LIMIT discount ≥ 2: measured out-of-fold p90 6–8× vs 2.2× overall, so the range is widened to the factor measured on those rows), `unseen_operator`, `beyond_training_cost`. Stored in the model metadata at training time. |
| Reference server | `predictor/model.py` metadata, `workload/fingerprint.py` | The model records the server it was measured on (`reference_server`); predictions mean latency there. The API compares the serving database's planner settings and major version (`plans_match_reference`): warn, don't refuse. (Replaced the first idea, a `QC_HARDWARE_ID` setting, once Option A made serving and measuring different boxes.) |
| API | `src/querycast/api/main.py` | `/api/predict`, `/api/info`, `/api/examples`, `/health`, `/ready` (DB **and** model). Security headers (strict CSP), body-size limit, per-IP rate limit, SQL never logged (only a hash). |
| UI | `src/querycast/api/static/` | One static page + plain JavaScript (no framework, no build step, no CDN). All output via `textContent` (no HTML injection). |
| Container | `docker-compose.yml` | Mounts `artifacts/models` read-only into the API, which connects as its own least-privilege role `querycast_api`. A `tools` profile runs generate/collect/train in the same image. |
| Production | `docker-compose.prod.yml`, `deploy/Caddyfile` | Caddy HTTPS is the only way in; proxy-headers; memory/pids caps. |
| Load test | `evals/load/` | k6 (run as a Docker image), results saved to `reports/stage-3-results/`. |

### Tests
- `evals/security/test_sql_guard.py`: every attack idea (stacked statements, DML/DDL in CTEs,
  `SELECT INTO`, `FOR UPDATE`, `pg_sleep`, `dblink`, `pg_read_file`, `query_to_xml`, catalog
  tables, comment tricks, `EXPLAIN ANALYZE` smuggling, huge inputs, NUL bytes…).
- All 241 benchmark templates must pass the guard (no false positives on real queries).
- Integration: the attack list against the live API; psycopg refuses stacked statements on its
  own (extended protocol), checked as a separate layer.
- Unit tests for risk flags, the predict pipeline (fake DB), the API (fake service).

## Part 2: AWS (after part 1 is green)
Hosting shape (user's choice, option A): **measure big, serve small** on one instance.
1. Price + credit estimate for the instance, disk and public IP: **ask before creating**.
2. Launch `m7i-flex.large` (Sydney), Elastic IP, security group 80/443 only, SSM for access (no
   SSH port). Docker, clone the repo, generate `.env` secrets on the server.
3. Generate data, collect and train there with the `tools` service (base compose file, no memory
   caps); `--reference-label "AWS m7i-flex.large"`.
4. Stop, change the type to `t3.small` (standard credits), start. Same disk, so plans match the
   reference server. Bring up the prod overlay with `QC_DOMAIN=<ip>.sslip.io`.
5. Smoke test, load test against the live URL, Stage 3 report, LEARNING.md section.
