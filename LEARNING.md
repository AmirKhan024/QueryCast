# LEARNING.md — concepts behind QueryCast

One section per stage, in plain language. Goal: be able to explain every part in an interview.

---

## Stage 0: Foundation

### Docker and Docker Compose
- A **Docker image** is a packaged filesystem plus a start command. A **container** is a running image.
- `docker-compose.yml` describes several containers that work together: here `db` (Postgres) and
  `api` (FastAPI). `docker compose up -d --build --wait` builds the images, starts them in the
  background, and waits until their **healthchecks** pass.
- **Healthchecks:** `db` uses `pg_isready`; `api` calls its own `/health`. `api` has
  `depends_on: condition: service_healthy`, so it only starts once Postgres is ready.
- **Volumes:** `pgdata` keeps the database files when the container is recreated.
  `docker compose down -v` deletes them (fresh start).
- **Ports bound to `127.0.0.1`:** the database and API are reachable from this machine only, not
  from the network. Safer by default.

### PostgreSQL extensions we rely on
- **pg_stat_statements:** records statistics for every query the database runs (calls, total time,
  mean time, rows). This is how QueryCast later learns a database's *real* workload. It must be
  loaded at server start (`shared_preload_libraries`), which is why it is in the compose `command`.
- **HypoPG:** creates *hypothetical* indexes that exist only in your session's memory. The planner
  considers them in `EXPLAIN`, so we can ask "would Postgres use this index?" without the time and
  disk cost of building it. Building and measuring for real happens later in a sandbox.
- **EXPLAIN vs EXPLAIN ANALYZE:** `EXPLAIN` shows the plan and *estimated* cost without running the
  query (safe). `EXPLAIN ANALYZE` actually runs it to measure real time (unsafe on production;
  a `DELETE` would really delete).

### The read-only role: defense in depth
QueryCast will accept SQL typed by users, so we assume it may be hostile. Several independent layers
protect the database, so one mistake doesn't break everything:
1. **Privileges:** `querycast_reader` only has `SELECT`. Even if every other layer fails, it cannot
   write. (Test: `test_writes_blocked_even_if_read_only_mode_is_switched_off`.)
2. **Read-only transactions** by default (`default_transaction_read_only = on`). A user *can* switch
   this off in their session, which is exactly why layer 1 matters.
3. **Statement timeout:** anything running longer than the limit is cancelled.
4. **Not a superuser**, and no dangerous extensions installed (e.g. `COPY ... TO PROGRAM` fails).
5. Later stages add **SQL parsing** before anything reaches the database.

**Least privilege:** the API container only gets the reader's password, never the admin's.

### Configuration and secrets
- `pydantic-settings` reads settings from environment variables (and `.env` locally).
- Passwords and the API key are `SecretStr`, so they print as `**********` in logs and errors.
- `.env` is in `.gitignore` and `.dockerignore`: never committed, never baked into an image.
- Connection details are kept as separate parts (host, port, user, password) instead of a URL, so
  special characters in passwords need no escaping.
- The Groq key's variable is named `COFFEE` (project convention).

### FastAPI: liveness vs readiness
- `/health` (**liveness**): "is the process alive?" It checks nothing else, so it's always cheap.
  If it fails, restart the container.
- `/ready` (**readiness**): "can I serve requests?" It checks the database. If it fails, don't send
  traffic here, but don't restart either: the database might just be starting.
- On failure `/ready` returns HTTP 503 and logs only the error *type*, because connection error
  messages can contain hostnames or credentials.

### The API image
- **Multi-stage build:** stage 1 installs dependencies with `uv`; stage 2 copies only the finished
  virtual environment into a clean image. Smaller image, fewer tools for an attacker.
- Runs as a **non-root user** (`uid 10001`).
- `apt-get upgrade` picks up OS security fixes newer than the base image. Trivy found a HIGH
  vulnerability in `libzstd1` before this was added.

### Testing layers
| Layer | Folder | Needs Docker? | Example |
|---|---|---|---|
| Unit | `tests/unit/` | No | Secrets don't leak into `repr`; `/ready` returns 503 when the DB is down |
| Integration | `tests/integration/` | Yes | Extensions installed; HypoPG changes the plan from Seq Scan to an index scan |
| Security | `evals/security/` | Yes | Reader can't INSERT/DROP/CREATE/COPY TO PROGRAM; timeout cancels `pg_sleep` |

- `pytest -m "not integration"` runs only the fast unit tests.
- Locally, integration tests **skip** if the database is down. In CI, `QC_REQUIRE_DB=1` turns that
  into a **failure**, so CI can never pass by accidentally skipping everything.

### CI pipeline (GitHub Actions)
Runs on every push and pull request. Three jobs:
1. **Lint + unit tests:** `ruff` (style, bugs, and `S` security rules from bandit) and fast tests.
2. **Integration + security tests:** starts the real containers, smoke-tests the API with `curl`,
   runs the full suite, prints container logs if anything fails.
3. **Security scans:**
   - **gitleaks:** searches the whole git history for committed secrets.
   - **pip-audit:** checks Python dependencies against known-vulnerability databases.
   - **Trivy:** scans the built Docker image (OS packages + Python packages); fails on HIGH/CRITICAL
     issues that have a fix available.
- CI passwords are random per run and masked in logs.
- Scanners run as Docker images instead of third-party GitHub Actions: fewer outside actions with
  access to the repo (supply-chain safety).

### Small but real lessons
- **`localhost` vs `127.0.0.1` on Windows:** `localhost` tried IPv6 first, but the port was only
  bound on IPv4, so every connection waited for a fallback. The test suite took 152 s; with
  `127.0.0.1` it took 2.6 s.
- **Line endings:** `.gitattributes` forces LF. A shell script with Windows CRLF endings fails
  inside a Linux container with confusing errors.
- **Lockfile (`uv.lock`):** pins exact versions of every dependency, so CI, Docker and your laptop
  install the same thing (`--frozen` refuses to change it).

---

## Stage 1: Data

Goal: a **labelled dataset**, where each row is one SQL query with (a) what Postgres *plans* to do
and (b) how long it *actually* took. Stage 2 trains a model to predict (b) from (a).

### The telecom schema (7 tables)
```
plans ── subscribers ── devices
             │   └──────── data_sessions ── cell_towers
             ├── call_records (CDRs) ─────── cell_towers
             └── recharges
```
- **Dimension tables** (small, describe things): `plans`, `cell_towers`, `subscribers`, `devices`.
- **Fact/event tables** (big, record what happened): `call_records`, `data_sessions` (like
  AAA/RADIUS accounting), `recharges` (prepaid top-ups, like an online charging system).
- **Primary key**: unique row id. **Foreign key**: a column that must point at an existing row in
  another table (`call_records.subscriber_id` → `subscribers`). **Unique constraint**: no duplicates
  (`msisdn`, `imei`).

### Why synthetic data has to be *realistic*
A latency model learns from how the optimizer copes with the data. Uniform random data is easy for
the optimizer and teaches nothing. So the generator adds what real telecom data has:
- **Skew:** activity per subscriber is *log-normal*: most people are light users, a few are very
  heavy. The top 10% of subscribers make well over 30% of calls (a test checks this).
- **Time patterns:** evening peak, quieter nights and weekends, slow growth.
- **Correlation:** people mostly use towers in their home region. The optimizer assumes columns are
  independent, so correlated columns are where its row estimates go wrong. That's exactly the
  error QueryCast should learn to correct.
- **Physical order:** event rows are stored in time order, like an append-only CDR table. Postgres
  tracks this ("correlation" in `pg_stats`), and it changes whether an index scan is cheap.

### Determinism: same seed → same data
- Every random number comes from `numpy.random.default_rng([seed, table_code, day, ...])`. Each
  table and each day gets its own independent random stream.
- So the output doesn't depend on generation order or chunk size (tested: 7,000-row chunks give
  identical data to 1,000,000-row chunks), and an integration test md5-hashes every table
  generated twice.
- Why it matters: anyone can rebuild the exact dataset, and a bug can be reproduced.
- Caveat: `ANALYZE` *samples* rows randomly, so planner statistics (and occasionally plans) can
  differ slightly between two loads of identical data.

### Loading fast: COPY, then constraints
- `COPY ... FROM STDIN` streams CSV into Postgres, which is far faster than millions of `INSERT`s.
- Keys and foreign keys are added **after** loading. Building an index once over sorted data beats
  updating it per row. Adding foreign keys last makes Postgres **validate every reference**, so a
  generator bug can't sneak in orphan rows.
- `VACUUM (ANALYZE)` then collects planner statistics (row counts, value distributions) and sets
  the *visibility map*, which allows index-only scans.

### Scales and why each lives in its own schema
`bench_xs` (100k calls, for CI) · `bench_s` (2M) · `bench_m` (8M) · `bench_l` (20M). Separate
schemas keep the same table names at every size. Stage 2 can then test on a size the model never
trained on: data size is a second axis of "unseen", next to unseen templates.

### The workload: 41 templates in 6 families
- A **template** is a query shape with placeholders, e.g. "calls of subscriber {sid} between {t0}
  and {t1}". Parameters change selectivity (1 row vs 100,000 rows) and so the plan and runtime.
- Families: lookup, subscriber_activity, range_filter, aggregate, top_n, join_subquery.
- Time windows are **log-uniform** (10 minutes ... 60 days), so small and huge ranges are equally
  common on a log scale. Latency spans orders of magnitude, so this is the scale that matters.
- **Why split by template later:** if the same template appears in train and test with different
  parameters, the model can memorise "this shape takes ~X ms". That's **leakage**, and the test
  score would look better than real life. Holding out whole templates tests generalisation.
- Parameters are rendered into SQL with `psycopg.sql.Literal` (proper quoting, e.g. `O'Brien` →
  `'O''Brien'`), never with string formatting. A test feeds in an injection-shaped string.

### Index configurations
The same queries are measured under three index setups:
`pk_only` (keys only) → `fk` (every foreign key column indexed) → `tuned` (composite
`(subscriber_id, started_at)`-style indexes). Plans and latency change with indexing, so the model
sees many plan shapes. Stage 4 (index advisor) can also use these before/after pairs.
Managed indexes are named `qcx_*`, so switching configs never drops anything else.

### How a query is measured (the runner)
1. `EXPLAIN (FORMAT JSON)`: plan tree + optimizer cost. **This is the model's input**, because
   in production QueryCast never executes the user's query.
2. `EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SERIALIZE TEXT, FORMAT JSON)`, repeated (default 5×):
   Postgres really runs the query and reports `Execution Time`, rows and buffer counts.
   - `TIMING OFF`: per-node clocks add overhead (many `clock_gettime` calls). We only need the
     total, which is still measured.
   - `SERIALIZE TEXT` (Postgres 17+): plain `EXPLAIN ANALYZE` throws result rows away without
     converting them to text, so queries returning many rows looked far too fast. Measured on
     `SELECT *` over 100k rows: **2.3 ms without SERIALIZE vs 35 ms with it**. So the label is
     "server execution + result formatting"; only network transfer is excluded.
   - `BUFFERS`: pages found in Postgres's shared buffers (`shared hit`) vs requested from the OS
     (`shared read`). Careful: a "read" may still come from the OS page cache in RAM, so run 1 is
     **not a true cold-cache run**. It reflects whatever ran before.
3. **Label = median of runs 2..N** ("warm"). Run 1 is kept separately (`first_ms`,
   `shared_read_first`). The median ignores one-off spikes, which the mean doesn't.
4. If run 1 is slower than 5 s, only 3 runs are done (keeps big scales affordable).
5. **Timeouts** (default 30 s) are **censored** rows: `censored = true`,
   `label_lower_bound_ms = 30000`, `timeout_at_run` says which run hit it. We know the query
   takes *at least* 30 s but not how long. Dropping them would teach the model that nothing is
   ever slow (survivorship bias). A first-run timeout gets **one retry**, so a cold cache alone
   doesn't decide whether a query gets a label.
6. **JIT:** for expensive queries Postgres compiles parts of the plan to machine code (LLVM). That
   costs tens of ms per execution and appears suddenly above a cost threshold. With
   `TIMING OFF`, Postgres doesn't report JIT time, but it does report how many functions it
   compiled, stored as `jit_functions`, so the model can see the cliff.
7. `plan_changed` / `n_distinct_plans`: whether any executed run used a different plan from
   plain `EXPLAIN` (or from another run).
8. **Order effects:** building indexes warms the cache and leaves dirty pages behind. So the
   index-config order is shuffled per scale (`config_position` records it), a `CHECKPOINT`
   flushes the dirty pages before measuring, and queries are shuffled within each config.

**Found by an independent code review** (a fresh reviewer agent, not the author): the
serialization gap, JIT timing always being empty, timeouts silently losing labels, and config
order mixing with cache state. Each claim was verified on the real database before changing code.

**Why the read-only role runs the timed queries:** even if a template had a bug and contained a
`DELETE`, it would fail (a security test proves it). Executing queries at all is only acceptable
because `bench_*` is our own benchmark database. The product itself will only ever run `EXPLAIN`.

### Dataset format
- **Parquet**: a columnar, compressed, typed file format (pandas/polars read it directly). One row
  per (scale, index config, query): SQL text, parameters, plan JSON, costs, runs, label, buffers.
- **manifest.json** next to it records the config, row counts, generated-data metadata (seed, row
  counts), and a **hardware fingerprint**: CPU, RAM, Postgres version and planner settings, git
  commit. Latency depends on all of these, so a dataset without them can't be interpreted.
  `hardware_id` (a hash) lets Stage 2/3 tell laptop data from EC2 data.

### Interview-style questions to be ready for
- *Why not just use EXPLAIN's cost as the prediction?* Cost is in abstract units, calibrated for
  generic hardware, and built on row estimates that are wrong under skew and correlation. Stage 2
  converts cost to ms as a fair baseline and tries to beat it.
- *Is your benchmark realistic?* Synthetic, but with skew, correlation, time patterns and physical
  ordering. Limitation: it's one schema and one machine. The collector (Stage 5) closes that gap.
- *How do you know the labels are trustworthy?* Repeated runs, warm median, measured cache state,
  fixed seed, recorded hardware and settings, and shuffled order.

---

## Stage 1b: More query shapes (generated templates)

### The problem: rows are not independent samples
The first dataset had 3,936 rows, but they weren't 3,936 independent examples:
- 41 templates × 8 parameter sets, re-sampled per scale → **1,260 distinct SQL queries**;
- each measured under 3 index configs.

The model is judged on **query shapes it has never seen** (held-out templates). So the number that
limits how well we can measure generalisation is the **number of templates (41)**, not the rows.
This is the *effective sample size*: rows from the same template are correlated, so they count
for less.

A concrete check showed the risk. Of 21 plan operators, **4 appeared in only one template**
(`WindowAgg`, `Unique`, `Incremental Sort`, and the `Result` node of the correlated-subquery
plan). Hold that template out and the model meets an operator it has never seen. It fails, and
we can't tell whether the model or the data is to blame.

### The fix: generate query shapes from the schema
`src/querycast/workload/generated.py` builds random but valid queries by walking the
**foreign-key graph** (`call_records → subscribers → plans`, `data_sessions → devices`, ...):
1. Pick a shape: select, aggregate, top_n, distinct, window, exists, or in_subquery.
2. Pick a starting table and join 0–2 neighbours along foreign keys.
3. Add 1–3 filters on real columns: `=`, `<>`, `IN`, ranges, `BETWEEN`, time windows, id lists,
   `LIKE` prefixes. Parameters are sampled per scale, just like the hand-written templates.
4. Add GROUP BY / HAVING / ORDER BY / LIMIT / DISTINCT ON / window clauses depending on the shape.

This is how learned cost-model research builds training workloads: random queries over a schema
give the model many different combinations of operators, sizes and selectivities.

**Guard rails** (why each exists):
- *At most one event table per query.* `call_records JOIN data_sessions` through a shared
  subscriber multiplies rows (1,000 calls × 500 sessions = 500,000 rows per subscriber). That's
  unrealistic and would make the collection take days.
- *No correlated scalar subqueries over event tables.* Postgres can't rewrite them into joins,
  so they run once per outer row. They would mostly time out, and `subscriber_360` already
  covers the pattern.
- *Window queries filter time to ≤ 7 days.* Sorting 13M rows per query adds nothing new.

### Why hand-written and generated queries are measured in the same run
If generated queries were measured on a different day, any drift (other programs running, cache
state, a Docker update) would line up exactly with "generated vs hand-written". The
"train on generated, test on hand-written" evaluation would then partly measure the drift. One
shuffled run gives both sets identical conditions.

### How Stage 2 will evaluate
- **Grouped k-fold over all templates.** Every template is in the test fold exactly once, so no
  template is wasted on a fixed small test set.
- **Train on generated only, test on the 41 hand-written templates.** This is the honest headline:
  realistic queries written by a person, none of whose shapes were in training.
- **Held-out scale (`l`).** Does it extrapolate to more data?
- **Confidence intervals by bootstrapping templates** (resample templates, not rows, because rows
  of one template are correlated). With dozens of groups, a single number without an interval
  overstates how sure we are.

### What the full run showed (measured, run `20261203T063507Z`)
- **Coverage worked.** 241 templates and 1,379 distinct plan shapes (Stage 1: 217). Every operator
  except the trivial `Result` node now appears in ≥ 7 templates; `WindowAgg` went from 1 to 16.
- **An index made a query slower.** `gen_192` finished in at most 5.9 s with no indexes, but timed
  out (> 30 s) once a `subscriber_id` index existed. The planner thought a nested loop over the
  index was cheaper (estimated cost 1.53M vs 2.01M) and was wrong. That is why QueryCast must
  *measure* an index before recommending it, not trust the optimizer's cost.
- **The same query, measured twice, drifts.** The 3,936 hand-written rows had the same SQL and
  (almost always) the same plans as in Stage 1, yet ran 14–23% faster (median ratio 0.86;
  rank order preserved, Spearman 0.99). Queries served from cache drifted only ~8%. Scan-heavy
  queries measured right after data generation drifted most, so leftover background disk
  activity is the likely cause. Lessons:
  - never mix labels from two runs;
  - let the machine settle before measuring;
  - treat ~10–30% as the noise floor when comparing models across runs.

### Interview angle
*"How did you make sure your test set was meaningful?"* We noticed the effective sample size
was 41 templates, not 3,936 rows. We measured that 4 operators appeared in only one template.
We added 200 generated query shapes to cover operators many times, kept the 41 realistic ones as
the final test, and report bootstrap intervals over templates.

## Stage 2: The predictor

### The task in one sentence
Given only the plan from plain `EXPLAIN` (the query is never run), predict how many milliseconds
the query will take, give a range, and say fast / medium / slow.

### Why not just use the optimizer's cost?
`EXPLAIN` already gives a "Total Cost". But cost is in **abstract units**, built from settings
like `seq_page_cost = 1` and `random_page_cost = 4`, not milliseconds. It also inherits the
optimizer's mistakes: bad row estimates, `LIMIT` optimism, JIT compile time it doesn't count.
So we compare against the **fair baseline**: cost *converted* to milliseconds by a straight line
in log space, `log(ms) = a + b·log(1 + cost)`, fit on the training data. Beating raw cost units
would prove nothing; beating the calibrated cost shows the model adds information.

### Features: turning a plan tree into numbers (`predictor/features.py`)
A plan is a tree, but gradient boosting needs a fixed-length row of numbers. We flatten it into
108 features:
- **Root numbers:** the optimizer's total and startup cost, estimated rows and row width. Costs
  and counts span many orders of magnitude, so we use `log1p`.
- **Shape:** node count, depth, joins, semi- and anti-joins, subplans, filters, parallel workers.
- **Per operator** (Seq Scan, Index Scan, Hash Join, Sort, ...): count, estimated rows and
  **own cost**. Postgres costs are cumulative, so a node's own cost is its total minus its
  children's totals.
- **Memory pressure:** estimated sort bytes and hash bytes (rows × width). If they exceed
  `work_mem`, the operation spills to disk and gets much slower.
- **JIT:** plain `EXPLAIN` in PG 18 reports *planned* JIT compilation (number of functions, and
  whether it will inline and optimise). Compiling costs tens to hundreds of ms, which the cost
  model ignores.
- **LIMIT discount:** how much a `Limit` node shrinks its input's cost. Postgres assumes a LIMIT
  can stop early, so a `LIMIT 10` over a 2,000,000-cost join can be costed at 14. When that
  assumption fails, the query runs for seconds. A huge discount is a warning sign.

**The leakage rule in code.** The extractor can read only whitelisted keys (`_PLAN_KEYS`). If
someone wrote `node["Actual Rows"]`, it would raise an error. The tests feed the same plan with
and without execution data (`Actual Rows`, buffers, timings) and require identical features. On
live Postgres, they compare plain vs `EXPLAIN ANALYZE` plans of every hand-written template.

### The model: gradient-boosted trees on log(latency) (`predictor/model.py`)
- **Gradient boosting** builds hundreds of small decision trees, each correcting the remaining
  error of the ones before. LightGBM is a fast, widely used implementation. It handles mixed
  feature scales without normalisation, captures interactions (a sort is cheap *unless* it
  spills), and is explainable through feature importance.
- **Why predict log(ms)?** Latencies range from 0.01 ms to 25,000 ms. On raw milliseconds the
  squared error would be dominated by a few slow queries. On the log scale, "2× too high" costs
  the same for a 1 ms and a 1 s query, which is exactly what q-error measures.
- **Residual over the baseline.** The model starts from the cost line's prediction (LightGBM's
  `init_score`) and learns a *correction*. Trees can't extrapolate: a tree's output is always an
  average of training examples in some leaf. In the first version, a 22 s query with a plan shape
  that never appeared in training (correlated subqueries) was predicted at 140 ms. With the
  residual design, unfamiliar plans fall back to the cost-based estimate. That worst case went
  from 158× to 5.6×.
- **Fixed hyperparameters.** Learning rate 0.05, 500 trees and 31 leaves, chosen before looking at
  results. Tuning them on the test set would make the evaluation optimistic.

### Measuring error: q-error (`predictor/metrics.py`)
`q-error = max(predicted/actual, actual/predicted)`. A value of 1 is perfect, and 2 means off by
2× in either direction. It is the standard metric in query-optimisation research because it:
- treats over- and under-estimates the same (MAPE doesn't: predicting 0 gives MAPE 100%, while
  predicting 10× too high gives 900%);
- doesn't let large queries dominate.

We report the median (typical case), p90 and p99 (the tail, where users get hurt), and also MAPE,
rank correlation, and slow-query precision/recall:
- **precision:** of the queries we called slow, how many were;
- **recall:** of the slow ones, how many we caught.

### Honest evaluation: splits and confidence intervals (`predictor/evaluate.py`)
- **Headline:** train on the 200 generated templates, test on the 41 hand-written ones.
  These are realistic queries, and none of their templates was seen in training.
- **Grouped 5-fold:** every template is tested once by a model that never saw it.
- **Held-out scale:** train on xs/s/m, test on l (does it extrapolate to 2.5× more data?).
  Combined with held-out templates, this is the strictest split.
- **Leave one family out:** remove a whole family, such as all "top_n" queries.
- **Bootstrap over templates:** to get a 95% interval, resample *templates* with replacement
  1,000 times and recompute the metric. We don't resample rows, because rows of one template
  are correlated and would make the interval falsely narrow.
- **Paired bootstrap:** the same resample is used for the model and the baseline, and we take
  the ratio. "0.867 [0.795, 0.928]" means the model's median error is 13% lower, and even the
  pessimistic end of the interval shows an improvement.
- **Censored rows** (timed out after 30 s): we don't know their exact latency, so they are left
  out of training and q-error. We do know they are slow, so they count in slow-query recall.

### Checks we ran because the results looked good
- **Memorisation?** Hand-written queries with plan structures never seen in training scored the
  same (1.216×) as ones with familiar structures (1.215×).
- **Shuffled labels:** train on randomly shuffled latencies. If the pipeline leaked the answer
  somehow, it would still look good. It collapsed to 15.8×, as it should.
- **An independent reviewer agent** read the code looking for leakage and statistical errors.
  It found none in the splits, and its other findings were fixed (see the report).

### What the model can't do (and why that's fine to say)
Same plan, same cost (14.18), two parameter values: one ran for 2 seconds and one for 25.
- **Why:** the query is `NOT EXISTS (...) LIMIT 10` as a merge anti-join. Its speed depends on
  where in the index the first matching row appears, and that is a property of the data that
  the plan doesn't contain.
- **Consequence:** no plan-only model can tell these apart. The right product behaviour is to
  flag such plans as high-risk (huge `LIMIT` discount) with a wide range, not to pretend.

### Interview questions to be ready for
- *Why not train on the raw cost?* That baseline is included. Converted cost has median 1.42×
  and p90 4.22×; the model has 1.23× and 2.05×. The ablation (a GBM on cost only) shows the gain
  comes from plan structure.
- *How do you know it generalises?* The headline test uses hand-written templates never seen in
  training. Grouped CV, a held-out data size and a held-out family give the same picture, with
  bootstrap CIs over templates.
- *What changed after you saw results, and isn't that cheating?* Two things changed, after error
  analysis: the residual design and two `LIMIT` features. Both are reported next to the
  untouched first run (`eval-v1-first-run.json`). Hyperparameters weren't touched.
- *Why is the model hardware-specific?* Milliseconds depend on CPU, disk and memory. The
  dataset records a `hardware_id`, and the model will be retrained on the EC2 instance.
- *Why no pickle?* Loading a pickle can execute arbitrary code. We save LightGBM's text format
  plus JSON, and check a SHA-256 hash on load.
