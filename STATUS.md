# QueryCast — Status

_Last updated: 2026-12-06_

## Current stage

**Stage 5, Real-workload collector: complete 2026-12-06** (report:
[reports/stage-5-collector.md](reports/stage-5-collector.md)); pushed (`0429f08`, CI green; the
deploy job skipped because the server is stopped). **README overhaul done 2026-12-06** (13
hand-drawn diagrams and charts, 6 screenshots, measured "why LightGBM" comparison); committed
locally, push waits for the user's OK.

**Stage 4, Index advisor: Part A complete (final measured test + LLM eval done); Part B deployed
live 2026-12-04 (predicted advice, template explanations until `COFFEE` is on the server);
regression guard evaluated (removes slowdowns, costs 4–46 points of saving: reported as a strict
option, not the default).** Report: [reports/stage-4-advisor.md](reports/stage-4-advisor.md).
Plan: [docs/stage-4-plan.md](docs/stage-4-plan.md) (Part A core + offline evaluation, Part B live
advice, Part C live sandbox verification after a go/no-go check). User approved the plan 2026-12-04.
2026-12-04: the user approved the push and said "do whatever you think is best for landing a job,
you are the brain"; pushed and deployed (AWS log Step 17).

## Now: finishing features for the resume (2026-12-05 →)

User's plan: finish the project, then study it. Chosen for resume value (the rest is skipped):
(1) automatic deployment, (2) monitoring (Prometheus + Grafana + alerts), (3) real-workload
collector from `pg_stat_statements`; PR-comment bot only if time remains.

- [x] Code: CI `deploy` job (after all jobs pass on main; GitHub OIDC, no stored keys),
      `deploy/server-deploy.sh` (fast-forward only, readiness check, rollback),
      `deploy/ci-deploy.sh` (skips cleanly if the server is stopped), IAM policy files,
      Groq key transfer through SSM Parameter Store. Tests: `tests/unit/test_deploy_scripts.py`.
- [x] AWS setup (AWS log Step 19): OIDC provider, role `querycast-github-deploy` (trusts only
      the `production` environment, by GitHub's immutable owner/repo ids), instance permission for
      `/querycast/COFFEE`; GitHub `production` environment (branch `main` only) +
      `AWS_DEPLOY_ROLE_ARN`. First automatic deploys: `ca41ddb`, `6d87e68` (both ready, no rollback).
- [x] Groq key on the server (from SSM Parameter Store; printed nowhere). LLM explanations live.
      Found live: the fact checker split "4 790 000" (thin spaces) into numbers not in the facts;
      fixed (6d87e68). The 96.9% LLM-eval figure was measured before this fix and not re-run.
- [x] **Monitoring** (2026-12-05, AWS log Step 20): `/metrics` in the API (label values only from
      fixed sets), Prometheus 3.16 + Alertmanager 0.35 (→ SNS email, instance role) + Grafana 13.3
      (public, anonymous Viewer, at `/grafana/`) + node, postgres and blackbox exporters, all
      memory-capped, prod overlay only. 9 alert rules with promtool tests in CI. Live: all 6
      targets up, outside HTTPS probe ok, certificate 88 days, disk 26% free, 870 MB free.
      Fixes found while deploying: init script `exit` (CI), Caddy not reloading its file (deploy
      now recreates services whose config changed), Grafana needing ~300 MB (cap 384m).
- [x] Email alerts: subscription confirmed by the user; test alert 15:40Z → Alertmanager `notifications_total{integration="sns"} 1`, 0 failed. Server stopped again.
- [x] **Real-workload collector (Stage 5), done 2026-12-06 (local; not pushed yet).** Report:
      [reports/stage-5-collector.md](reports/stage-5-collector.md); plan:
      [docs/stage-5-collector-plan.md](docs/stage-5-collector-plan.md). `querycast-advisor collect`
      (pg_stat_statements → guard with `$n` on this path only → `EXPLAIN (GENERIC_PLAN)` over the
      simple protocol, re-parsed → existing advisor), `simulate` (sandbox only), `collect-eval
      --repeats N`. **Final test, seed 778, 3 runs:** 60/60 templates' calls recovered exactly;
      collector −25.6% read time (3 indexes, 63 MB) vs full-information advisor −30.1% (5, 199 MB),
      ratio 0.85 (0.82–0.88). **Caveat:** predicted −87% against measured −25.6% (generic plans
      assume tiny range selectivity); the output says so. Dev (default seed): −47.7% vs −55.3%,
      ratio 0.86. Tests: 629 passed, ruff clean.
- [x] Pushed Stage 5 (2026-12-06, user's OK "push only"): CI green, deploy skipped (server stopped).
- [x] **README overhaul (2026-12-06, local commit).** Modelled on the user's reimbursement project:
      architecture overview, ER diagram, one diagram per stage, the honest-splits diagram, CI/CD +
      AWS + monitoring, and 4 charts drawn from saved results (`assets/diagrams/`, source in
      `assets/diagrams/src/`, rough.js + Kalam, rendered with Playwright); 6 UI screenshots of the
      local stack (`assets/screenshots/take_screenshots.py`); a "why this, not that" table.
      **Model comparison** (`evals/predictor/compare_models.py`, saved
      `reports/stage-2-results/model-comparison-20261203T063507Z-20261206T093802Z.json`), headline
      split p90 / p99: cost line 4.22 / 20.3, ridge 2.94 / 11.8, random forest 2.05 / 6.9, plain
      boosting 2.09 / 7.6, residual boosting (ours) 2.05 / 5.9; tree models tie on the median
      (1.20-1.23); grouped 5-fold p90 plain 2.33 vs ours 2.40 (noise). Tests: 632 passed.
- [x] **Pushed and deployed** (2026-12-06, user's OK; AWS log Step 21): `ff2b70f` live, then the
      README screenshots were retaken from the live site plus the Grafana dashboard, and the server
      was stopped again. The collector is CLI-only; on the server it runs in the `tools` container
      with both `-f` files.
- [ ] Then: the user's study time and a mock interview. The PR-comment bot is optional.

## Stage 4 progress

- [x] **A1 spike** (`reports/stage-4-results/spike_ab.py` → `spike-ab-bench_s-laptop.json`, bench_s,
      laptop): `BEGIN; DROP INDEX; …; ROLLBACK` works as A/B on one build. The "without" arm still
      runs as `querycast_reader` in a READ ONLY transaction (`SET LOCAL ROLE` after the admin's
      drop; a write was refused), and the index is valid after the rollback. Read speedup for a 6 h
      `started_at` window: median 556× (500–640×) over 5 ABBA rounds (first run: 526×), stable.
      Rolled-back 5,000-row insert batches: random-key index (`other_party`) ≈ 4 µs/row (two runs:
      4.4, 3.95), append-only `started_at` ≈ 1 µs/row but within noise (single rounds up to 11 µs).
      Builds 0.6 s / 2.9 s. **Consequences for the verifier:** 9 write rounds, bootstrap CI,
      "below detection limit" when the CI includes 0; `VACUUM (INDEX_CLEANUP ON)` between rounds
      (plain VACUUM took 0.01 s, so it skipped index cleanup); sample batch rows with BERNOULLI,
      not SYSTEM (whole pages). Start configs are set by the harness (`apply_index_config`); the
      live server's schemas get pinned in Part B.
- [x] **A2 catalog + candidates** (`src/querycast/advisor/catalog.py`, `candidates.py`). Candidates
      come from the EXPLAIN (VERBOSE) plan, not the SQL text: aliases/CTEs/subqueries are already
      resolved there. Condition strings parsed with pglast; every column checked against the
      catalog; `(InitPlan 1).col1`-style output becomes a parameter. LIKE 'prefix%' gets a
      `text_pattern_ops` candidate (database collation is `en_US.utf8`, so a plain B-tree can't
      serve it). On the 41 hand-written plans (bench_s, `fk`): 46 workload candidates, and every
      index of the hand-made `tuned` config that `fk` lacks is among them. All 241 real plans
      (hand-written + 200 generated) parse with nothing unreadable (integration test).
      Tests: `tests/unit/test_advisor_candidates.py` (34), `tests/integration/test_advisor_catalog.py`.
- [x] **A3 screening + advisor role** (`src/querycast/advisor/screen.py`,
      `docker/postgres/initdb/40-advisor-role.sh`). New role `querycast_advisor` (SELECT on
      benchmark schemas, read-only, timeouts, 5 connections, password `QC_ADVISOR_PASSWORD`,
      optional: without it the role isn't created and advice is disabled). EXECUTE on every
      HypoPG function revoked from PUBLIC (closes the gap found while planning); a Stage 0 test
      that expected the reader role to use HypoPG now asserts the opposite. `Screener`: one
      READ ONLY rolled-back transaction, savepoint per HypoPG call, `hypopg_reset()` on entry/exit
      and as the pool's reset hook (hypothetical indexes belong to the session, so a rollback
      doesn't remove them), plan relations checked, Stage 2 model predicts ms on hypothetical
      plans. Tests: `tests/integration/test_advisor_screen.py`, `evals/security/test_advisor_role.py`
      (only the advisor may execute HypoPG, API role refused by the database itself, no leak
      across pooled connections, cleanup after errors), 6 HypoPG attacks added to the guard suite.
      Full suite: 450 passed. **The server needs the role + password in Part B.**
- [x] **A4 scoring** (`src/querycast/advisor/score.py`): net benefit = Σ freq·(ms saved) −
      inserts/h · write ms/row; greedy by marginal net benefit (re-plans only queries reading the
      candidate's table), thresholds max(absolute, 1% of current read time), storage budget,
      max 5 indexes, ties → smaller index, then pruning of indexes made redundant. Latency is a
      function argument (predicted ms now, measured ms in verification). 9 unit tests on a fake
      database with hand-checkable numbers. Smoke run (60 *generated* queries, bench_s, champion
      model, no writes): 89 candidates, 7,242 EXPLAINs in 36 s; picks `data_sessions(started_at)`,
      `call_records(started_at)`, `recharges(channel, recharged_at)`; predicted read time
      2,499 → 1,900 ms/h, 86 MB. Hand-written templates not looked at (final test set, D8).
- [x] **A5 verifier** (`src/querycast/advisor/verify.py`): builds real `qca_*` indexes, A/B per
      query by transactional `DROP INDEX … ROLLBACK` in ABBA rounds (query runs as the reader role,
      READ ONLY), fewer rounds for slow queries, timeouts recorded as censored; per-index
      leave-one-out on the queries that used it; insert overhead from rolled-back batches of
      BERNOULLI-sampled rows (new keys, later timestamps, unique text columns suffixed),
      `VACUUM (INDEX_CLEANUP ON)` per round. Refuses a database not flagged `qc.sandbox = on`, and
      any index without the `qca_` prefix. **Found by a test:** a 20 µs query unrelated to the index
      was rated "1.4× faster" (3 rounds of noise). Checked the method for bias first (15 rounds:
      13.5 µs plain vs 14.0 µs after a DROP INDEX in the same transaction: none), then added an
      absolute floor (≥ 0.05 ms saved). Tests: 9 unit + 9 integration, stable over 3 repeats.
- [x] **A6 evaluation harness** (`src/querycast/advisor/evaluate.py`, `querycast-advisor evaluate`):
      workload = templates × 3 parameter sets with scenario frequencies per family; write
      profiles read_only / data_rate (rows ÷ hours of history, measured from the data) /
      heavy_100x; methods naive (single column on every filtered/joined column), expert (`tuned`
      minus the start config), advisor screened + verified per profile; every set built for real
      and measured A/B. **Dev run** (60 *generated* templates × 3, bench_s, `fk`, champion model;
      `reports/stage-4-results/advisor-eval-generated-s-fk-20261204T062621Z.json`, 875 s):
      advisor 5 indexes / 93.8 MB, read time −53.3%, 84 queries helped, 3 regressed, precision
      1.0; naive 30 / 241 MB / −55.3% (6 regressed); expert 10 / 281 MB / −45.4%. Predicted vs
      measured read gain 47,306 vs 46,066 ms/h, Spearman 0.89 on per-query speedups. The 3
      regressions are BitmapAnd plans (planner ANDs the new index with an existing one; 0.05–0.14
      ms lost on already-fast queries). Write cost never changed a choice: measured insert
      overhead 0.4–2 µs/row, so even heavy_100x (92,593 rows/h into call_records) is ~65 ms/h
      against ~46,000 ms/h saved; break-even rates 0.36–14.7 M inserts/h. HypoPG overestimates
      sizes, badly for low-cardinality leading columns (35.5 vs 8.1 MB: no B-tree deduplication
      in its estimate). **Caveat found:** these screening numbers are optimistic because the
      champion was trained on all rows, generated templates included → added hold-out training
      (next bullet).
- [x] **Hold-out model for the final runs:** `querycast-model train <dataset> --train-source
      generated --no-promote` → `gbm_20261204T064532Z` (9,452 generated rows, champion unchanged),
      used with `querycast-advisor evaluate --model`. The final runs screen hand-written queries
      with a model that never saw them (same split as the Stage 2 headline).
- [x] **A7 LLM explainer** (`src/querycast/advisor/explain.py`): facts = catalog-checked labels
      and DDL, whitelisted plan node types, our numbers (3 significant figures); never user SQL.
      Checker: numbers within the rounding they're written with, names/indexes/operators must be
      in the facts (longest node name matched first, so "Bitmap Index Scan" isn't read as
      "Index Scan"), no SQL except the given DDL; NFKC + dash/× normalisation (gpt-oss writes
      U+2011, U+202F). Template fallback on no key / timeout / API error / failed check; errors
      not cached. Model `openai/gpt-oss-20b` (reasoning low, reasoning text excluded); judge
      `qwen/qwen3.8-27b`. Live smoke: both test answers accepted, every number quoted from the
      facts. Tests: 35 unit (fake transport, injection, key never logged), security
      `evals/security/test_llm_prompt.py` (payloads in comments, literals, aliases, CTE names
      reach EXPLAIN output but not the prompt). Live eval harness `querycast-advisor
      explain-eval` (golden set from measured results; rubric judge also grades rejected answers
      and the template).
- [x] **B1 `/api/advise` + UI panel** (`src/querycast/service/advise.py`): up to 10 guarded
      queries → advisor-role screening → greedy (≤ 30 candidates, ≤ 5 indexes, 15 s budget) →
      checked explanation; every number labelled *predicted*. Own pool (reset hook), own rate
      limit (`QC_ADVISE_RATE_LIMIT_PER_MIN`, 6), 503 unless `QC_ADVISOR_PASSWORD` is set. Tests:
      14 API unit, 7 integration. Full suite 548 passed.
- [x] **Final test, hand-written templates (one-time), hold-out model** — report
      [reports/stage-4-advisor.md](reports/stage-4-advisor.md), tables
      `reports/stage-4-results/advisor-summary.md`. Read-time cut / indexes / MB / net ms/h:
      s: advisor 69.0% / 5 / 139 / 16,050 vs naive 62.1% / 18 / 159 / 14,309 vs expert 60.3% /
      10 / 281 / 13,652; m: advisor 75.7% / 5 / 321 / 85,679 vs naive 72.6% / 18 / 605 / 78,951
      vs expert 67.4% / 10 / 1,095 / 72,959. Precision 1.0. Screening Spearman 0.91 (s) / 0.96
      (m); predicted gain +38% (s) / −21% (m) off measured. **Weak spot: regressions** — 4 (s)
      and 8 (m) queries slower, some large (`latest_sessions_on_cell` 66× at s; at m the
      `daily_active_callers` BitmapAnd regression is shared with the expert set). Not tuned on
      the test set; regression-aware verification is the next improvement (develop on generated).
- [x] `/api/advise` write costs = measured per-table calibration from the final runs (max of s, m).
- [x] **Live LLM eval:** v1 (49 hand-written bundles) checker accepted 91.8%, judge
      faithfulness 4.73/5; found a misleading template plan-change line, curly-quote false
      rejections and "% faster" wording → fixed; v2 on an unseen golden set (32 generated
      bundles) accepted 96.9%, template flagged 1/32 (was 18/49). Residual: answers can pass
      the checker with wrong reasoning (4/31 misstate the plan change). Report section
      "LLM explainer".
- [x] **B2 deploy** (AWS log Step 17): pushed, `QC_ADVISOR_PASSWORD` generated on the server,
      advisor role created (HypoPG: advisor yes, API/reader no), all bench schemas on `fk`
      (`bench_m` was `tuned`; new `querycast-data indexes` command). Live `/api/advise`: 3
      queries in 1.5 s from India, 0.14 s screening on the server; HypoPG call → 422. Mistake:
      a `tools` run without the prod overlay recreated the db without its memory cap (~1 min of
      `/ready` unavailable); fixed, documented.
- [x] **Regression guard** (`advisor_guarded:*` in `evaluate.py`): ban an index whose own
      leave-one-out run shows a query it serves ≥ 1 ms slower per run (significant by the
      `regressed` rule), re-run greedy without it, re-measure, ≤ 3 rounds. Runs: dev generated m;
      clean test = generated seed 777 (60 templates no model has seen) at s and m; second look at
      hand-written s and m (labelled as such: the hand-written set motivated the rule).
      v2 runs done (leave-one-out evidence only). Dev m showed a gap (gen_037#2 −9.8 ms, its plan
      used one index, but that index's own A/B was not significant), so v3 (06e143c) also blames a
      set-level regression on the only set index its plan uses. v3 test results (read cut / ms
      lost per run, advisor → guarded): seed-777 s 80.5% / 2.4 → 76.2% / 0.1; seed-777 m 83.7% /
      221.8 → 67.6% / 1.4; hand-written s 67.7% / 45.5 → 32.7% / 0.8; m 73.7% / 576 → 28.0% / 0.
      Tables: `reports/stage-4-results/guard-summary.md`. 557 tests pass.
- [x] Live-demo fix (8add7a3): advice explanations name the workload query (Q3, not a per-index
      Q1), "1 workload query", "4,790,000 inserts per hour"; redeployed 17:08Z, 563 tests pass.
- [ ] `COFFEE` on the server (the user adds it via Session Manager, AWS log Step 17) · C go/no-go

**Live demo: https://16-179-62-229.sslip.io** (EC2 `t3.small`, Sydney, ~$28/month).

**Running again since 2026-12-04 05:31 UTC** (~$0.04/h). The first restart after the resize needed no
manual step: `/ready` was up ~23 s after `start-instances` (AWS log Step 16). Stop it with Step 15
when not demoing.

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |
| 1. Data | [reports/stage-1-data.md](reports/stage-1-data.md) |
| 1b. Generated templates | [reports/stage-1b-generated-templates.md](reports/stage-1b-generated-templates.md) |
| 2. Predictor | [reports/stage-2-predictor.md](reports/stage-2-predictor.md) |
| 3. Service + first deploy | [reports/stage-3-service.md](reports/stage-3-service.md) |

## The live server (Stage 3)

- EC2 `i-06532610c18901528` (`t3.small`, standard credits), Elastic IP `16.179.62.229`, code in
  `/opt/querycast` (git clone of the public repo), secrets in `/opt/querycast/.env` (root only,
  generated on the server). Every AWS action and the resource/cost list:
  [docs/aws-setup-log.md](docs/aws-setup-log.md).
- Access: no SSH. `aws ssm send-command ... --document-name AWS-RunShellScript` with the CLI
  profile `querycast` (short-lived login; if expired, the user runs
  `aws login --profile querycast --region ap-southeast-2` in their own PowerShell window).
  In Git Bash set `MSYS_NO_PATHCONV=1` for AWS commands containing `/paths`.
- Runs the prod overlay: `docker compose -f docker-compose.yml -f docker-compose.prod.yml ...`.
- **Server dataset `data/datasets/20261203T131532Z`** (measured on `m7i-flex.large`; 13,392
  rows, 8 censored) and **champion `gbm_20261203T172340Z`** live only on the server. Results:
  `reports/stage-3-results/aws-*`. Headline: p50 1.23× vs baseline 1.50×, p90 2.21× vs 5.29×.
- To deploy new code: `git pull` on the server, then the prod overlay `up -d --build --wait`.
  Re-measuring needs the `m7i-flex.large` again (stop → change type → start), or the model's
  reference server no longer matches the hardware.

## Where Stages 1–2 left things

- Data: `bench_xs/s/m/l` schemas in the local Postgres volume (~6 GB). Rebuild with
  `uv run querycast-data generate --scales xs,s,m,l` (~4 min).
- **Canonical dataset: `data/datasets/20261203T063507Z/`** (13,392 rows = 41 hand-written + 200
  generated templates; 4 censored timeouts; git-ignored; summary + manifest in
  `reports/stage-1b-results/`). Rebuild with
  `uv run querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4` (~1 h 48 min).
  Don't mix labels across runs (they drift ~10–30%). Don't run other DB work during a collect,
  and don't start a collect right after `generate`.
- **Champion model (laptop): `artifacts/models/gbm_20261203T125326Z`** (git-ignored;
  `champion.json` points to it). Same trees as Stage 2's `gbm_20261203T084924Z` (identical
  SHA-256), retrained in Stage 3 only to add the risk calibration and `reference_server` to its
  metadata. Rebuild bit-identically with
  `uv run querycast-model train data/datasets/20261203T063507Z` (~25 s). Results in
  `reports/stage-2-results/`. Headline (train generated → test hand-written): median q-error
  1.23× vs baseline 1.42×, p90 2.05× vs 4.22×.
- **Leakage rule (still applies):** features only from plain-EXPLAIN plans; the extractor reads
  a key whitelist. Never use `actual_rows`, buffers, `jit_functions`, `runs_ms`,
  `analyze_plan_json`.

## Stage 3 progress

Plan: [docs/stage-3-plan.md](docs/stage-3-plan.md).

**Part 1 (local) done:**
- [x] SQL guard `src/querycast/service/guard.py` (pglast = PostgreSQL 18's parser; one SELECT,
      benchmark tables only, function allowlist). `evals/security/test_sql_guard.py`: 90+
      attacks refused, ~1,000 benchmark queries accepted.
- [x] `/api/predict` `src/querycast/service/predict.py`: plain EXPLAIN as the read-only role in a
      rolled-back READ ONLY transaction, timeout, binary cursor (one statement per call), plan
      relation check. `evals/security/test_explain_layers.py` proves each DB layer with the
      guard bypassed.
- [x] Risk flags `src/querycast/predictor/risk.py`, calibrated at training time.
- [x] Reference server: the model's metadata records the server it was measured on
      (`reference_server`, from the dataset manifest; `--reference-label`). Predictions mean
      "latency on that server". The API compares the serving database's planner settings and
      major version with it (`plans_match_reference`); a mismatch is shown as a warning.
      `querycast-data fingerprint [--full]` prints the current server's fingerprint.
- [x] Least-privilege API role `querycast_api` (`docker/postgres/initdb/30-api-role.sh`):
      SELECT on benchmark schemas only, no statistics access, `CONNECTION LIMIT 10`, read-only,
      `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`.
      `evals/security/test_api_role.py`. The API container gets only this role's password.
- [x] Production overlay `docker-compose.prod.yml` + `deploy/Caddyfile`: Caddy HTTPS (only
      way in; API host port removed), 64 KB proxy body cap, HSTS, uvicorn `--proxy-headers`,
      memory/pids limits. Run locally with `QC_DOMAIN=localhost`: 30 requests then 429 even
      with a different fake `X-Forwarded-For` per request; >64 KB → 413; port 8000 closed.
      Found and fixed: LightGBM's OpenMP started one thread per CPU and crashed under
      `pids_limit` → API uses `OMP_NUM_THREADS=2`. CI validates the overlay and Caddyfile.
- [x] `tools` compose service: generate/collect/train inside the API image on a server
      without Python (admin + reader creds; only on databases we own).
- [x] UI (`src/querycast/api/static/`), security headers, rate limit, body limit, `/ready`.
- [x] k6 load test (laptop, final code): 24,960 predictions, 0 failures, ~305 req/s, p95 73 ms
      (`reports/stage-3-results/load-local-laptop.json`).
- [x] CI: end-to-end predict + refusal check after the training step (green on GitHub).
- [x] Independent security review: findings re-tested live, then fixed + tested (type
      allowlist incl. a `_regrole` catalog probe, `char(n)`/`bit`/`replace` amplification while
      planning, chunked-body limit, surrogate crash, `/ready` cache, IPv6 /64 rate keys).

**Part 2 (AWS) done** (hosting option A, chosen by the user; details in the AWS log):
- [x] User approved the resources/cost and the push; CI green on GitHub (run 47111649399)
- [x] IAM role (SSM only), security group 80/443, `m7i-flex.large` + Elastic IP, bootstrap
      script `deploy/ec2-bootstrap.sh` (Docker, clone, secrets generated on the server)
- [x] Generate (5.5 min), collect (4 h 5 min, 13,392 rows), train → gate PASSED, champion
      `gbm_20261203T172340Z`
- [x] Stop → `t3.small` (standard credits) → start; `plans_match_reference: true`
- [x] HTTPS live (Let's Encrypt via Caddy, sslip.io); refusals work live
- [x] Live load test: 2,379 predictions, 0 failures, p95 440 ms from India; server's own time
      median 5.8 ms; laptop→Sydney round trip median 402 ms
- [x] Stage 3 report, LEARNING.md section

## Blockers / needs the human

- **Git history was rewritten on 2026-12-06** (commit-message trailers removed, the local working-guide file dropped from
  history). The server's deploy script is fast-forward only, so at the next server start re-sync once
  over SSM: `cd /opt/querycast && git fetch -q origin main && git reset --hard origin/main`, then
  `bash deploy/server-deploy.sh <full sha>`. Local clones elsewhere need the same reset. A backup of the
  old history is in `Documents/querycast-backup-before-rewrite.bundle` (outside the repo).

- **Found while planning Stage 4 (fix in Part A task 3):** `querycast_api` can EXECUTE `hypopg_*`
  (PostgreSQL's default PUBLIC grant). Not exploitable today because the guard's function allowlist
  refuses them, but one defense layer is missing. Also, `bench_m` on the server is in the `tuned`
  index config while xs/s/l are `fk` (left over from the shuffled collection); pin them in Part B.

- AWS: budget created by the user (2026-12-03). Root MFA still to do (user postponed it).
- AWS account facts (checked 2026-12-03): new AWS "projects" console on the **Free plan**: $120
  credits, 183 days left (ends ~2027-06-04 unless upgraded). The user signs in through the
  project login as role `AccountFullAccessRole` (not root), so no IAM user is needed. The console
  is locked to Sydney (ap-southeast-2) on the Free plan, so we use Sydney.
- The server costs ~$28/month while running; the $120 credit lasts ~4 months (until ~early
  April 2027), and the Free plan itself ends ~2027-06-04. Stopping the instance cuts it to ~$9/month.
- Not yet done (source of truth §10): deploy automatically from CI, and monitoring (Stage 5).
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
| 2026-12-03 | LightGBM (native API) on log(latency); fixed hyperparameters; no scikit-learn | Standard, fast, text model format; log target matches q-error; no test-set tuning |
| 2026-12-03 | Baseline = log-log fit of optimizer cost to ms on training rows | The fair comparison (source of truth §5) |
| 2026-12-03 | Residual model: trees learn a correction on top of the cost baseline (v2) | Trees can't extrapolate: a 22 s query unlike training data was predicted at 140 ms; worst hand-written miss 158× → 40× |
| 2026-12-03 | Features v2 add max node cost and LIMIT discount; v1 results kept in reports | LIMIT optimism (cost 14, 25 s); changes after error analysis reported openly |
| 2026-12-03 | Censored rows: out of training and q-error, counted as slow in slow-query metrics | No exact label, but certainly slow |
| 2026-12-03 | Slow = ≥ 100 ms (fast < 10 ms ≤ medium < 100 ms ≤ slow) | 17% of rows are slow; at 1 s only 1% (too few for P/R) |
| 2026-12-03 | 90% range = global factor from grouped out-of-fold q-error | Simple and honest (93.9% coverage on hand-written); per-query ranges later |
| 2026-12-03 | Gate: beat the converted baseline on the headline split, paired 95% CI below 1 at p50 and p90 | Champion-vs-challenger needs a frozen eval set (Stage 5) |
| 2026-12-03 | Model artifacts: LightGBM text + JSON with SHA-256, no pickle | Pickle can run code on load; tampering detected |
| 2026-12-03 | `libgomp1` in the API image | LightGBM needs OpenMP on Linux (import failed without it) |
| 2026-12-03 | The user does the AWS console/server work themselves, guided step by step; no shared AWS keys | Learning value for interviews; fewer credentials to secure (supersedes the CLI-keys plan) |
| 2026-12-03 | AWS is operated via the CLI with short-lived credentials from the user's own login (never pasted in chat); every action recorded step by step in `docs/aws-setup-log.md` | User's request (supersedes the row above): Free plan limits make guided clicking awkward; the log keeps the learning value |
| 2026-12-03 | AWS region Sydney (ap-southeast-2), not Mumbai | Free plan can't change region; ~150 ms extra latency from India is fine for a demo |
| 2026-12-03 | SQL guard uses pglast (libpg_query, PostgreSQL 18 grammar), not sqlglot or regex | Same parser as the server: no parser-differential bypasses; installs on Windows |
| 2026-12-03 | Function **allowlist** (~90 common functions), not a denylist | Unknown = refused; denylists miss things (e.g. `repeat()` allocates 1 GB while the planner folds constants) |
| 2026-12-03 | Tables: only the benchmark schema's; any `pg_*` name refused | `pg_catalog` is always on the search path, so unqualified `pg_authid` would resolve |
| 2026-12-03 | EXPLAIN uses VERBOSE, and the plan's relations are checked against the schema | Authoritative "what did it touch" after the fact; VERBOSE gives identical features (tested) |
| 2026-12-03 | EXPLAIN runs through a binary cursor | A default psycopg cursor without parameters uses the simple protocol and runs `SELECT 1; SELECT 2` (found by a test) |
| 2026-12-03 | LIMIT-optimism risk at `log_limit_discount >= 2`; range widened to the factor measured on those rows (7.05×, 778 out-of-fold rows) | Out-of-fold p90 q-error 6–8× above the threshold vs 2.2× overall; widen with a measured number, never an invented one |
| 2026-12-03 | Unseen operators / cost beyond training: flagged, range not widened | No measured error for these; say so instead of inventing a factor |
| 2026-12-03 | Hardware mismatch warns instead of refusing | A fresh server must work before its own model is trained; the UI says the numbers are indicative |
| 2026-12-03 | UI: static page + plain JavaScript (no HTMX/React, no CDN) | One endpoint; no build step; strict CSP `script-src 'self'`; `textContent` only, so no XSS |
| 2026-12-03 | In-memory per-IP token bucket (30/min) | Enough for one instance; Redis-backed limits and auth are Stage 5 |
| 2026-12-03 | `/ready` = database + model + benchmark data | A server without a model can't serve predictions; CI points the API at its smoke model explicitly (xs can't pass the gate) |
| 2026-12-03 | Load testing with k6 as a Docker image | No Python dependency; runs on the compose network; same command on EC2 |
| 2026-12-03 | Review findings reproduced live before fixing; casts use a type allowlist, `char`/`varchar` ≤ 1,000, no `bit`, no `replace` | The reviewer had no shell; all 6 testable findings were real (e.g. `_regrole` leaked role existence; `char(10485760)` allocates 10 MB while planning) |
| 2026-12-03 | Request size counted while streaming (ASGI middleware), not only via Content-Length | A chunked 200 KB body was read in full before |
| 2026-12-03 | Hosting: Option A (user's choice), as one instance resized `m7i-flex.large` → `t3.small` | Stable CPU for labels, cheap serving; same disk keeps data/statistics identical, so plans match |
| 2026-12-03 | Predictions are defined as "latency on the reference server"; `QC_HARDWARE_ID` dropped for `reference_server` metadata + planner-settings comparison | The serving box is deliberately not the measuring box; what must match is the plan, which depends on data, statistics and planner settings, not CPU |
| 2026-12-03 | Separate `querycast_api` DB role for the public API | Least privilege: the reader role keeps `pg_read_all_stats` for collection; the internet-facing role gets only SELECT on benchmark data, a connection cap and short timeouts |
| 2026-12-03 | HTTPS via Caddy in compose (sslip.io name, DuckDNS fallback); uvicorn trusts `X-Forwarded-For` from any address because the API has no host port | Free automatic certificates; Caddy overwrites the header, so the rate limit sees real IPs (tested with spoofed headers) |
| 2026-12-03 | Server: Ubuntu 24.04 LTS, Docker from Docker's apt repo, SSM instead of SSH, IMDSv2, encrypted disk, 2 GB swap | No inbound admin port; Compose ≥ 2.24 needed for `!reset`; swap lets the 2 GB box slow down instead of killing processes |
| 2026-12-03 | Live k6 threshold (p95 < 250 ms) left failing and reported, not loosened | From India one round trip to Sydney is ~400 ms; the server's share (~6 ms) is measured separately |
| 2026-12-03 | `OMP_NUM_THREADS=2` for the API container | One-row predictions don't benefit from 24 threads; under `pids_limit` LightGBM crashed the API (found by running the prod overlay locally) |
| 2026-12-04 | HypoPG screening is allowed against a target (plan-only): dedicated `querycast_advisor` role, READ ONLY transaction, `hypopg_reset()` on every pool checkout/return | Changes nothing on disk; checked that it works in a READ ONLY transaction; real indexes and timed runs stay in the sandbox |
| 2026-12-04 | Revoke EXECUTE on `hypopg_*` from PUBLIC | Found that the internet-facing role could call them; pooled connections would let one user's hypothetical index skew another's prediction |
| 2026-12-04 | Stage 2 predictor scores hypothetical plans (ms, not cost units); its error there is measured | Links the two halves of the product; no assumed accuracy |
| 2026-12-04 | A/B timing by transactional `DROP INDEX … ROLLBACK` on one build, ABBA rounds, bootstrap CI; "helped" = ≥ 1.2× with CI lower bound > 1 | Tested `hypopg_hide_index`: hides the index from EXPLAIN but not from EXPLAIN ANALYZE, so it can't be used for timing |
| 2026-12-04 | Write cost = measured per-row insert overhead (rolled-back batch of sampled rows) × scenario insert rate; storage is a budget, not a price | Measured, not estimated; no honest ms-per-MB exchange rate |
| 2026-12-04 | The LLM sees only catalog-checked facts, never user text; every answer checked against the facts, template fallback | Removes the prompt-injection path instead of filtering it; "explains, doesn't decide" |
| 2026-12-04 | Job queue: Postgres table with `SKIP LOCKED`, not Redis | One worker on a 2 GB box; durable; one fewer service. Redis/RQ when several workers are needed |
| 2026-12-04 | Sandbox = separate Postgres container regenerated from the same seed, on a network the API isn't on | Identical data without copying; isolation from the target and from the internet-facing service |
| 2026-12-04 | Advisor thresholds tuned on generated templates; hand-written templates are the one-time final test; `tuned` config is the expert baseline | Same no-leakage rule as Stage 2 |
| 2026-12-04 | The local dev database is flagged as a sandbox (`ALTER DATABASE querycast SET qc.sandbox = 'on'`) for the offline evaluation; the live server's database never is | It's ours, holds only generated data, and is where Stage 1 measured; the flag stops the verifier being pointed at a target by mistake |
| 2026-12-04 | "Helped"/"regressed" also need ≥ 0.05 ms saved/lost per execution (median), besides ≥ 1.2× and the CI | A test showed microsecond noise passing the ratio rules on a 20 µs query; the method itself showed no bias. Fixed before any evaluation results |
| 2026-12-04 | Final advisor runs screen with a hold-out model trained on generated templates only (`--train-source generated --no-promote`) | The champion trains on all rows, so it has seen the hand-written queries; the dev run's 3% predicted-vs-measured gap was partly that |
| 2026-12-04 | LLM eval uses our own rubric judge (different Groq model), not DeepEval | The deterministic checker does the faithfulness work; DeepEval would add a large dependency tree for a 1-call rubric |
| 2026-12-04 | Explainer `openai/gpt-oss-20b` (reasoning low), judge `qwen/qwen3.8-27b` (reasoning off) | Chosen from Groq's current list by test calls; judge differs from the explainer (no self-grading) |
| 2026-12-04 | `/api/advise` returns predictions only (HypoPG + latency model), labelled as such; measured verification stays offline | A target database is never written to; live sandbox verification is Part C's go/no-go |
| 2026-12-04 | Regression guard threshold: a significant regression of ≥ 1 ms per run bans an index (configurable `--guard-min-loss-ms`) | A policy choice, not fitted: dev regressions are all ≤ 0.15 ms (a strict rule would ban the best index to save 0.14 ms on one query), the test regressions were 11.7–300 ms |
| 2026-12-04 | Clean test for generated workloads = another generator seed (777), training-pool duplicates removed | The hold-out model trained on the default-seed templates; the hand-written set is used up |
| 2026-12-04 | Guard v3: a set-level significant regression whose plan uses exactly one set index also bans that index; same-plan regressions blame nobody | Found on dev data (gen_037#2): two separate noisy A/Bs can disagree; when only one index is in the plan the set A/B is already that index's evidence. Test runs re-done with v3; v2 results kept as a record |
| 2026-12-04 | Default advice stays the verified set; the guarded set is reported as a strict "no measured slowdowns" option | Measured: the guard removes slowdowns but costs 4–46 points of read-time cut (bans are per index and global). Not tuned further on the test sets (leakage); next idea (query-level reporting) needs dev data + a new fresh seed |
| 2026-12-05 | Deploy over SSM from GitHub Actions with OIDC, only from the `production` environment | No SSH port and no stored AWS keys. SSM shell commands run as root, so the role trusts only that environment |
| 2026-12-05 | Groq key reaches the server through SSM Parameter Store (SecureString), read by the instance role | The key never passes through chat, a command line, SSM command history or GitHub |
| 2026-12-05 | Self-hosted Prometheus + Grafana + Alertmanager on the same t3.small, alerts by SNS email | Free (CloudWatch charges per metric/dashboard), standard tools; SNS email uses the instance role (no SMTP password) |
| 2026-12-05 | Grafana dashboard public and read-only (anonymous Viewer) | The user chose public so recruiters can see it; metrics hold no secrets, Prometheus has query limits |
| 2026-12-05 | Grafana 13.3 kept at 384 MB instead of downgrading to save memory | Security updates matter more than ~100 MB; 870 MB stays free, and a low-memory alert exists |
| 2026-12-05 | Skip drift/retraining, live sandbox (Part C), user login, slow-log report | No real traffic to back them; they add little to the resume and more to defend |
| 2026-12-04 | Server tools runs use both compose files | A base-file-only `run` recreated the db container without the prod caps |
| 2026-12-04 | The checker allows half a unit of the last written digit ("11 ms" for 11.2) and 0.6% relative | Faithful rounding shouldn't fail; invented numbers still do (tests) |
| 2026-12-05 | Collector plans `$n` text with `EXPLAIN (GENERIC_PLAN)` | No parameter values in pg_stat_statements; PostgreSQL's own method; filling values from pg_stats would need guessed range widths |
| 2026-12-05 | Generic EXPLAIN over the simple protocol, text re-parsed to prove one statement | Extended protocol needs a value per `$n` and then plans with it (NULL LIMIT removed the Limit node) |
| 2026-12-05 | Collector is CLI-only (no public API) | pg_stat_statements holds every user's SQL text |
| 2026-12-05 | Workload simulator for local/eval traffic (sandbox only) | No application traffic exists locally or on the server |
| 2026-12-05 | Collector evals reported as repeated runs + baseline-relative ratio | One run drifted 1.87x between the two sets' baselines; top-N cut moves with timing noise |
| 2026-12-05 | `max_candidates` configurable: API 30, CLI/eval 200 | The cap silently dropped the index the collector needed (found on dev seed) |
| 2026-12-06 | "Why LightGBM" answered by a measured comparison (cost line, ridge, random forest, plain and residual boosting) with settings fixed a priori; residual boosting kept | Tree models tie on the median; ours has the smallest p99 on unseen templates and extrapolates via the cost line; nothing was tuned on the test rows |
| 2026-12-06 | README diagrams drawn as code (rough.js + Kalam, Playwright render), same style and colours as the user's reimbursement project; chart numbers copied from saved result files | Reproducible, editable, readable; every chart names its source file |
| 2026-12-06 | Diagram toolkit's `node_modules` and fonts git-ignored (re-fetched by the commands in its README) | Keeps the repo small; the fonts are OFL and one `curl` away |
| 2026-12-06 | History rewritten with git-filter-repo: co-author trailers removed from all 72 commits, the local working-guide file purged and now git-ignored; commands table moved to `docs/commands.md`; force-pushed | The owner wants the commit history and contributor list to show only their own name |

## Open questions

- ~~Job queue library~~ Decided 2026-12-04: Postgres table + `SKIP LOCKED` (see decision log).
- ~~LLM judge~~ Decided 2026-12-04: a different, larger Groq model than the explainer; DeepEval only
  if it passes pip-audit in a separate dependency group.
- Part C (live sandbox verification on the t3.small): go/no-go after measuring memory and run time.
