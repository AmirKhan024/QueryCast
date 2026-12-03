# QueryCast — Status

_Last updated: 2026-12-03_

## Current stage

**Stage 3: Service + first deploy** (next, not started)

## Completed stages

| Stage | Report |
|---|---|
| 0. Foundation | [reports/stage-0-foundation.md](reports/stage-0-foundation.md) |
| 1. Data | [reports/stage-1-data.md](reports/stage-1-data.md) |
| 1b. Generated templates | [reports/stage-1b-generated-templates.md](reports/stage-1b-generated-templates.md) |
| 2. Predictor | [reports/stage-2-predictor.md](reports/stage-2-predictor.md) |

## Where Stages 1–2 left things

- Data: `bench_xs/s/m/l` schemas in the local Postgres volume (~6 GB). Rebuild with
  `uv run querycast-data generate --scales xs,s,m,l` (~4 min).
- **Canonical dataset: `data/datasets/20261203T063507Z/`** (13,392 rows = 41 hand-written + 200
  generated templates; 4 censored timeouts; git-ignored; summary + manifest in
  `reports/stage-1b-results/`). Rebuild with
  `uv run querycast-data collect --scales xs,s,m,l --generated 200 --per-generated 4` (~1 h 48 min).
  Don't mix labels across runs (they drift ~10–30%). Don't run other DB work during a collect,
  and don't start a collect right after `generate`.
- **Champion model: `artifacts/models/gbm_20261203T084924Z`** (git-ignored; `champion.json`
  points to it). Rebuild bit-identically with
  `uv run querycast-model train data/datasets/20261203T063507Z` (~25 s). Results in
  `reports/stage-2-results/`. Headline (train generated → test hand-written): median q-error
  1.23× vs baseline 1.42×, p90 2.05× vs 4.22×.
- **Leakage rule (still applies):** features only from plain-EXPLAIN plans; the extractor reads
  a key whitelist. Never use `actual_rows`, buffers, `jit_functions`, `runs_ms`,
  `analyze_plan_json`.

## Next up (Stage 3): start here in the next session

**Start of next session:** the user approved starting Stage 3. Do **part 1 locally first**
(service, SQL guard, UI, tests; no AWS cost), then part 2 on AWS.
- AWS access: CLI profile `querycast` (Sydney `ap-southeast-2`, role `AccountFullAccessRole`,
  short-lived). If commands fail with expired credentials, ask the user to run
  `aws login --profile querycast --region ap-southeast-2` in their own PowerShell window.
- The account is empty (only the default security group). The likely server is `m7i-flex.large`
  (8 GB, Free-plan eligible). Check the price and credit usage and get approval before creating
  anything.
- Record every AWS action in `docs/aws-setup-log.md` (what, why, command, output, where to see
  it in the console).

- [ ] Plan the stage first (multi-file): API shape, SQL validation, UI choice (HTMX vs React),
      AWS layout and cost; show the cost before creating anything
- [ ] SQL input guard (untrusted SQL): parse with a real parser (e.g. sqlglot or pglast), allow a
      single read-only SELECT; every attack idea → `evals/security/`
- [ ] `/predict`: plain `EXPLAIN (FORMAT JSON)` as the read-only role with statement timeout →
      features → champion model → `{predicted_ms, low_ms, high_ms, verdict}`; refuse to serve
      if the model's `hardware_id` doesn't match (or warn)
- [ ] Risk flag for plans the model can't judge (large `log_limit_discount`, unseen operators):
      widen the range / say so (see Stage 2 known issues)
- [ ] Simple UI; container (image already loads LightGBM); load test (k6/Locust)
- [ ] AWS: Budget alerts first; EC2 + Docker Compose + HTTPS; re-collect the dataset and retrain
      on the instance (labels are hardware-specific)
- [ ] Tests, Stage 3 report, LEARNING.md section

## Blockers / needs the human

- AWS: budget created by the user (2026-12-03). Root MFA still to do (user postponed it).
- AWS account facts (checked 2026-12-03): new AWS "projects" console on the **Free plan**: $120
  credits, 183 days left (ends ~2027-06-04 unless upgraded). The user signs in through the
  project login as role `AccountFullAccessRole` (not root), so no IAM user is needed. The console
  is locked to Sydney (ap-southeast-2) on the Free plan, so we use Sydney.
- Don't rent the server until the service is built and tested locally (saves credit and plan days).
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
| 2026-12-03 | The user does the AWS console/server work themselves, guided step by step; no AWS keys for Claude | Learning value for interviews; fewer credentials to secure (supersedes the CLI-keys plan) |
| 2026-12-03 | Claude operates AWS via the CLI with short-lived credentials from the user's own login (never pasted in chat); every action recorded step by step in `docs/aws-setup-log.md` | User's request (supersedes the row above): Free plan limits make guided clicking awkward; the log keeps the learning value |
| 2026-12-03 | AWS region Sydney (ap-southeast-2), not Mumbai | Free plan can't change region; ~150 ms extra latency from India is fine for a demo |

## Open questions

- Web UI approach (HTMX vs small React app): decide in Stage 3.
- Job queue library: decide in Stage 4.
- LLM judge for DeepEval (Groq model vs other): decide in Stage 4.
