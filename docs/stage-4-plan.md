# Stage 4 plan: index advisor

Goal (source of truth §8): recommend indexes, **prove** them with measured before/after speedups
in a sandbox, weigh read gains against write cost and storage, and explain them in plain language.
Stage 4 is done when the advisor's recommendations have measured speedups and net workload benefit,
compared with baselines, saved by one reproducible command (§12 "Index advisor", "LLM explainer").

Three parts. A and B cost nothing new. C runs on the existing server, after a go/no-go check.

## Facts checked before planning (2026-12-04, on the server's database)

| Question | Answer | Consequence |
|---|---|---|
| HypoPG version | 1.4.5, with `hypopg_hide_index` | Screening is available everywhere we run Postgres |
| Does HypoPG work in a `READ ONLY` transaction? | Yes (create, EXPLAIN, reset) | Screening fits the product-safety rule (see decision D1) |
| Does `hypopg_hide_index` affect execution? | **No.** Plain EXPLAIN switched to a Seq Scan, but `EXPLAIN ANALYZE` still used the index | Can't be used for A/B timing. Use transactional `DROP INDEX … ROLLBACK` instead (D3) |
| Can `querycast_api` call `hypopg_*`? | **Yes** (PostgreSQL grants EXECUTE to PUBLIC by default); only the guard's allowlist stops it | Revoke from PUBLIC; grant only to an advisor role (security task S1) |
| Index config on the server | `bench_xs/s/l` = `fk`; `bench_m` = `tuned` (left over from the shuffled collection) | Pin every live schema to a known start config, shown in `/api/info` |
| HypoPG size estimate | `call_records(other_party)` at scale s: 69 MB | Storage is reported from the start |
| Server headroom (t3.small) | 1.3 GB RAM available, 13 GB disk free; data: xs 23 MB, s 461 MB | A small sandbox at scales xs/s fits (Part C) |

## How a recommendation is made

```
query (or workload: queries + frequency/hour, inserts/hour per table)
  ──► guard (Stage 3, unchanged)
  ──► 1. candidates   pglast AST + catalog: equality / range / join / ORDER BY / GROUP BY columns
                      per table → single + composite B-tree candidates (≤ 3 columns), minus
                      those an existing index already covers (same leading columns)
  ──► 2. screen       HypoPG, target DB, read-only:  EXPLAIN with vs without each hypothetical index
                      → cost ratio, "is the index used?", and predicted ms from the Stage 2 model
                      on both plans (latency, not cost units: the predictor feeds the advisor)
  ──► 3. score        net benefit/hour = Σ freq·(predicted ms saved) − inserts/hour · write cost per row
                      greedy: add the best candidate, re-screen the rest with it present, stop when
                      the marginal net benefit ≤ 0, at 5 indexes, or at the storage budget
  ──► 4. verify       sandbox (data identical to the target): build the indexes for real, measure
                      every workload query with and without, measure insert overhead, check for
                      regressions. Measured numbers replace the predictions
  ──► 5. explain      LLM gets facts only (never the user's text); output checked against the facts
```

Screening (1–3) is fast and plan-only, so the live API can run it on every request. Verification (4)
executes queries, so it only ever runs on a sandbox we own.

## Measurement method (verification)

- **Same data:** the sandbox is generated with the same generator version and seed as the target.
  It is checked by comparing the generator metadata and row counts before any measurement.
- **Reads, A/B on the same build:** build each recommended index once (record build time and real
  size). Then, for each query, run R rounds (default 5) in ABBA order. "With" is a normal run;
  "without" is `BEGIN; DROP INDEX <cand>; EXPLAIN ANALYZE …; ROLLBACK`. PostgreSQL DDL is
  transactional, so the rollback restores the index instantly with no rebuild. The drop holds an
  exclusive lock, which is fine in the sandbox (one worker). Timing uses Stage 1's
  method: `EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE TEXT)`, warm median, read-only role, timeout.
- **Speedup** = without / with, from paired per-round ratios, with a bootstrap 95% CI. **Helped** =
  median ≥ 1.2× and CI lower bound > 1.0 (thresholds fixed now, before any results). The "with"
  plan must actually use the index, otherwise the result is "not used".
- **Regressions:** with the final set in place, *every* workload query is measured. Any query that
  becomes slower (≤ 1/1.2× with CI upper bound < 1) is reported and counted against the set.
- **Writes:** per table, insert a batch of B rows (default 5,000) inside a transaction that is rolled
  back. The rows are sampled from the table with new keys and timestamps after the newest row, so key
  distribution is realistic: append-only time columns are cheap to index, random keys cost more.
  A/B uses the same `DROP INDEX … ROLLBACK` trick, then `VACUUM` the table. Write cost per row =
  (with − without) / B.
- **Storage:** `pg_relation_size` of the real index (HypoPG's estimate is kept to measure its error).

## Scoring (workload-aware)

- Workload = read queries with a frequency per hour + a **write profile** (inserts per hour per
  table). Frequencies and write rates are *scenario inputs*, not results, and are labelled as such.
  Later (Stage 5) they come from `pg_stat_statements` on a connected database.
- `net benefit (ms/hour) = Σ_q freq_q · (t_q(before) − t_q(after)) − Σ_index inserts/hour(table) · write_ms_per_row`
- Storage is a budget (optional), not converted to milliseconds: there's no honest exchange rate.
- Before verification, write cost uses a per-table calibration measured once per sandbox scale
  (1- and 2-column index), saved to a file. After verification, it uses the measured value.

## Pieces

| Piece | File | Notes |
|---|---|---|
| Catalog reader | `src/querycast/advisor/catalog.py` | Columns, existing indexes, table sizes. Read-only catalog queries only. |
| Candidates | `src/querycast/advisor/candidates.py` | AST walk (pglast, same as the guard). Aliases resolved against the FROM list; every column checked against the catalog before use. Rules: equality columns first, then one range/sort column; FK join columns; drop duplicates/covered. B-tree only (§11). |
| Screening | `src/querycast/advisor/screen.py` | Own pool and role (`querycast_advisor`). `hypopg_reset()` on checkout **and** return; a connection with leftover hypothetical indexes is discarded. Index DDL built with `psycopg.sql.Identifier` from catalog names, never from user text. Caps: ≤ 20 candidates, time budget per request. |
| Scoring | `src/querycast/advisor/score.py` | Pure functions (easy unit tests): net benefit, greedy selection, budgets. |
| Verifier | `src/querycast/advisor/verify.py` | Sandbox only. Refuses to run unless connected to a database marked as a sandbox (marker table + setting), so it can't build indexes on a target by mistake. |
| Explainer | `src/querycast/advisor/explain.py` | Facts builder, Groq client (`httpx`, OpenAI-compatible API, key `COFFEE`, model from `LLM_MODEL`), faithfulness checker, template fallback. |
| CLI | `src/querycast/cli_advisor.py` → `querycast-advisor advise / verify / calibrate / evaluate` | |
| API + UI | `/api/advise` (+ Part C: `/api/advise/verify`, `/api/jobs/{id}`), an "Index advice" panel | |

## LLM explanation (Groq, `COFFEE`)

- **The model never sees user-written text.** Its input is a facts JSON built only from catalog-
  checked table/column names, plan operator names, index DDL we generated, and our numbers
  (predicted/measured ms, speedup, write cost, size). No SQL text, comments, literals, aliases or CTE
  names. Prompt injection through the query then has no path to the model; a test proves the
  prompt contains none of the attack strings.
- **It explains, it doesn't decide:** the recommendation is fixed before the LLM is called.
- **Faithfulness check on every answer:** every number must match a fact (after rounding); every
  table/column/index name and plan operator must appear in the facts; no SQL other than the given
  DDL. On failure, timeout (8 s), missing key or Groq error, a deterministic template explanation is
  returned, marked `source: template`. Cached by facts hash. Rendered with `textContent` (no XSS).
- Model: chosen at implementation time from Groq's current model list, set via `LLM_MODEL`.

## Evaluation (§12), all from `querycast-advisor evaluate` → `reports/stage-4-results/`

Setup: local sandbox at scales s and m (l if time allows). The start config is `fk` (main) and
`pk_only` (secondary). Workload = the 41 hand-written templates (8 parameter sets each) with a
fixed frequency scenario. Write profiles: read-only, balanced, CDR-ingest-heavy.

**No leakage:** thresholds and caps are tuned on the generated templates only. The hand-written
set is used once, at the end, as in Stage 2.

| Compared | What it is |
|---|---|
| No change | The start config |
| Naive | A single-column index on every filtered or joined column |
| Expert | The `tuned` config from Stage 1 (written with knowledge of the hand-written queries, so a strong baseline) |
| Advisor, screened only | What HypoPG + the predictor would recommend, measured as-is |
| Advisor, verified | After the sandbox drops indexes that didn't help |

Metrics: measured workload time/hour and **net benefit after measured write cost** (per write
profile); recommendation precision (share verified "helped"); regressions; index count and total
size; build time; screening quality (Spearman of predicted vs measured speedup, share of screened-in
indexes that didn't help, HypoPG size error); advisor latency p50/p95. If results look too good,
investigate before reporting.

LLM explainer: a golden set of ~30 facts bundles from the hand-written run.
- Deterministic (in CI, fake LLM): faithfulness checker unit tests, no-user-text prompt test.
- Live (manual, results saved): faithfulness pass rate and fallback rate; G-Eval clarity/relevance
  and a hallucination check with **a different, larger Groq model as judge** (no self-grading).
  DeepEval only if its dependency tree passes pip-audit and stays out of the runtime image (separate
  `llm-eval` dependency group); otherwise a small G-Eval-style rubric judge of our own.

## Security tests (new attacks become cases in `evals/security/`)

- S1: `hypopg_*` not executable by `querycast_api` or PUBLIC; only `querycast_advisor`.
- User SQL calling `hypopg_create_index / hide_index / reset` refused by the guard.
- Hypothetical indexes never leak between requests (pooled connection reuse test).
- Identifier tricks (quoted names, unicode, names that look like SQL) never reach the DDL unquoted;
  unknown columns are refused.
- Candidate/time caps hold on a huge query (no resource exhaustion through screening).
- Verifier refuses a database without the sandbox marker.
- LLM: injection payloads in comments, string literals, aliases, CTE names → absent from the prompt.
  The faithfulness checker rejects invented indexes, numbers and operators.
- Part C: the API can't reach the sandbox (separate Docker network); job quotas per IP and in total;
  verification refused if the predicted latency is above the cap.

## Order of work

**Part A: core + offline evaluation (local, $0)**
1. Spike: prove `DROP INDEX … ROLLBACK` A/B and the rolled-back insert measurement on scale s; time
   them. Pin start configs.
2. Catalog + candidates (unit tests on the hand-written templates: expected candidates).
3. Screening + `querycast_advisor` role + S1 revoke (integration + security tests).
4. Scoring + greedy selection (unit tests with hand-computed examples).
5. Verifier + write calibration (integration tests at xs).
6. `evaluate` harness + baselines → dev runs on generated templates (tune), then the one final run on
   hand-written at s and m. Results saved.
7. Explainer: facts builder, checker, Groq client, fallback; golden set; live LLM eval.
   **Checkpoint: commit, STATUS update, show results.**

**Part B: live advice, screening + explanation (existing server, $0 new)**
8. `POST /api/advise` (stricter rate limit, e.g. 6/min/IP) + UI panel. Results are labelled
   "predicted, not yet verified", and link to the offline verified results for benchmark queries.
9. Deploy: pin schemas to `fk`, role changes, `COFFEE` on the server (the user puts it in the server's
   `.env`, so the key never passes through chat). **Ask before pushing.**

**Part C: live verification (existing server; go/no-go)**
10. Go only if a sandbox at xs+s fits in memory beside the live stack (target ≤ 300 MB extra, measured)
    and an s-scale verification finishes in under 2 minutes on the t3.small. Then add a `sandbox`
    Postgres container on an internal network, a `worker` service, and a job queue table
    (`SELECT … FOR UPDATE SKIP LOCKED`). Concurrency 1, quotas, predicted-latency cap.
    If no-go: live verification moves to Stage 5 with the metadata store; the demo shows the offline
    verified results.
11. Stage 4 report, LEARNING.md section, STATUS.

**AWS spend:** Parts A–C add no AWS resources. Optional: re-run the headline evaluation on the
`m7i-flex.large` measuring box (≈ $0.12/h, ~1–2 h ≈ $0.25) so the numbers match the live model's
reference server. Only with approval.

## Decisions (also in the STATUS decision log)

- **D1:** HypoPG screening counts as plan-only. It changes nothing on disk, works in a READ ONLY
  transaction (checked), and runs under a dedicated role. So it's allowed against a target; real
  indexes and timed runs happen only in the sandbox.
- **D2:** The Stage 2 predictor scores hypothetical plans (ms, not cost units). Its error on these
  plans is measured in the evaluation, not assumed.
- **D3:** A/B timing via transactional `DROP INDEX … ROLLBACK` on one build. `hypopg_hide_index`
  was tested and doesn't affect execution.
- **D4:** Write cost = measured per-row insert overhead × the scenario's insert rate. Storage is a
  budget, not a price.
- **D5:** The LLM sees only catalog-checked facts, never user text. Every answer is checked against
  the facts, with a template fallback.
- **D6:** Job queue = a Postgres table with `SKIP LOCKED` (no Redis). One worker, durable,
  one fewer service on a 2 GB box. Redis/RQ becomes worth it with several workers.
- **D7:** The sandbox is a separate Postgres container regenerated from the same seed, on a network
  the API isn't on.
- **D8:** Advisor thresholds are tuned on generated templates; the hand-written set is the final
  test only.
- **D9:** Scope: B-tree, ≤ 3 columns. No partial, expression or INCLUDE indexes yet (§11).

## Risks to watch

- HypoPG estimates can be wrong. For example, Index Only Scans assume an up-to-date visibility
  map. The evaluation measures how often this happens.
- Speedups measured on the laptop (Docker on Windows) are ratios, so they're less hardware-bound
  than raw ms, but the report says where they were measured.
- Indexes interact (one makes another redundant). That's why greedy re-screening is used and the
  final set is verified together.
- Groq free-tier rate limits during the LLM eval: run it slowly, cache answers.
