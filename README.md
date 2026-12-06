# QueryCast

[![CI](https://github.com/AmirKhan024/QueryCast/actions/workflows/ci.yml/badge.svg)](https://github.com/AmirKhan024/QueryCast/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![PostgreSQL 18](https://img.shields.io/badge/PostgreSQL-18%20%2B%20HypoPG-336791)
![LightGBM](https://img.shields.io/badge/model-LightGBM-9cf)
![AWS](https://img.shields.io/badge/deployed-AWS%20EC2-orange)

**QueryCast predicts how long a PostgreSQL query will take *before it runs*, and recommends
the few indexes that save a workload the most time. The savings are proven by measurement,
not just promised.**

> **Live demo:** https://16-179-62-229.sslip.io. Paste a `SELECT` against the telecom demo
> database and get a predicted run time with a range. Then click *Recommend indexes*.
> **Live monitoring:** https://16-179-62-229.sslip.io/grafana/ (public, read-only Grafana).
> The demo runs on one small AWS server in Sydney, which is stopped outside demo hours to save
> money. If the link does not answer, the [screenshots](#see-it-in-action) show the same app.

---

## Contents

1. [What it is](#what-it-is)
2. [The whole system in one picture](#the-whole-system-in-one-picture)
3. [Highlights (all measured)](#highlights-all-measured)
4. [See it in action](#see-it-in-action)
5. [How a request works, step by step](#how-a-request-works-step-by-step)
6. [The database](#the-database)
7. [Stage by stage](#stage-by-stage): [0](#stage-0-foundation) · [1](#stage-1-the-ground-truth) · [2](#stage-2-the-latency-model) · [3](#stage-3-a-safe-public-service) · [4](#stage-4-the-index-advisor) · [5](#stage-5-advice-from-the-real-workload) · [shipping](#shipping-it-cicd-aws-and-monitoring)
8. [Why LightGBM, and not another model?](#why-lightgbm-and-not-another-model)
9. [How it was evaluated](#how-it-was-evaluated)
10. [Why this, not that: every design choice](#why-this-not-that-every-design-choice)
11. [What does not work (also measured)](#what-does-not-work-also-measured)
12. [Tech stack](#tech-stack) · [Repository layout](#repository-layout) · [Run it locally](#run-it-locally) · [Docs](#docs)

---

## What it is

A database answers questions (queries). Some take a millisecond, some take a minute. Two
questions matter to anyone running one:

1. **"How slow will this query be?"** You usually find out only by running it, which on a
   production database can be expensive or risky.
2. **"Which indexes should I add?"** An index can make a query 100× faster. But each index
   costs disk space, slows every insert, and can even make some queries *slower*.

QueryCast answers both questions **without running your query**:

- It asks PostgreSQL for its **plan**, a tree of steps such as "scan this table, then join,
  then sort". It never asks PostgreSQL to execute anything.
- A machine-learning model trained on **13,388 queries that were actually timed** turns that
  plan into a predicted time in milliseconds, with a range.
- For index advice, it tries candidate indexes as **hypothetical** ones (they exist only on
  paper, via the HypoPG extension). It predicts every query's new time and picks the few
  indexes with the biggest total saving, after subtracting what they cost every insert.
- Then, **offline in a sandbox copy of the database**, it builds those indexes for real and
  times the queries with and without them. It compares the result with an expert's choice
  and with a rule of thumb. That is how we know the advice works, instead of hoping it does.

It is built in stages, and each stage ended working, tested and written up in
[`reports/`](reports/).

## The whole system in one picture

![QueryCast architecture](assets/diagrams/overview.png)

Colours mean the same thing in every diagram below:
- **pink** is the learned model;
- **yellow** is an LLM writing text;
- **blue** is plain code that checks and decides;
- **green** is people, screens and servers;
- **lilac** is data, the database and measurements.

## Highlights (all measured)

Every number below comes from a script whose output file is saved in the repo, and each row
links to it.

| What | Result | Source |
|---|---|---|
| Prediction error on query templates the model never saw | typical error **1.23×**, against **1.42×** for PostgreSQL's own estimate; 90th percentile **2.05×** against 4.22× | [stage-2 report](reports/stage-2-predictor.md) |
| Same test, model retrained on the cloud server's own timings | **1.23×** against 1.50×; 90th percentile **2.21×** against 5.29× | [stage-3 report](reports/stage-3-service.md) |
| Index advice vs a hand-made expert index set (123 unseen hand-written queries; tables of 2M and 8M call records) | **69.0% / 75.7%** less read time with **5** indexes, against 60.3% / 67.4% with the expert's 10 indexes, which use 2.0× / 3.4× the disk | [stage-4 report](reports/stage-4-advisor.md) |
| Every recommended index measured on its own | **precision 1.0**: each one helped and paid for its write cost | same |
| LLM explanations passing the fact checker | **96.9%** (31 of 32, on a golden set the checker's fixes were not made on); the rest fall back to a template | same |
| Advice from `pg_stat_statements` alone vs advice given the real queries (60 unseen templates, 3 runs) | **25.6%** less read time with 3 indexes / 63 MB, against 30.1% with 5 / 199 MB: **0.85×** the full-information result. Call counts recovered exactly for 60 of 60 templates | [stage-5 report](reports/stage-5-collector.md) |
| API on the server, through HTTPS | median **5.8 ms** per prediction; a load test of 2,379 requests had **0 failures** | [stage-3 report](reports/stage-3-service.md) |
| Tests | **632** (unit, integration on a real PostgreSQL, security, evaluation harnesses), run in CI with secret, dependency and image scans | `uv run pytest` |

**Error factor (q-error)** = max(predicted ÷ actual, actual ÷ predicted). 1.23× means the
typical prediction is within 23% of the measured time, whether it is too high or too low.

## See it in action

Screenshots of the **live server** on AWS, taken 2026-12-06. Every number is a real output of
the deployed model, which was trained on the measuring server (AWS `m7i-flex.large`). They are
made by [`assets/screenshots/take_screenshots.py`](assets/screenshots/take_screenshots.py).

<table>
<tr>
<td width="50%"><img src="assets/screenshots/01-home.png" alt="Home page"><br><b>1. The page.</b> Pick an example or paste a <code>SELECT</code>, and choose a data size (100K to 20M call records).</td>
<td width="50%"><img src="assets/screenshots/02-fast-query.png" alt="Fast query"><br><b>2. A fast query.</b> The last 100 calls of one subscriber out of 20M: <b>0.06 ms</b> (range 0.03 to 0.15 ms). PostgreSQL's own cost, converted to time, would say 1.0 ms.</td>
</tr>
<tr>
<td><img src="assets/screenshots/03-slow-query.png" alt="Slow query"><br><b>3. A slow query.</b> Counting daily active callers over 20M calls: <b>2.0 s, SLOW</b>, range 809 ms to 4.8 s. Nothing was executed to get this.</td>
<td><img src="assets/screenshots/04-risky-plan.png" alt="Risky plan warning"><br><b>4. A risk warning.</b> A plan that relies on <code>LIMIT</code> stopping early. Such plans had larger errors in testing, so the range shown is the one measured on exactly those plans.</td>
</tr>
<tr>
<td><img src="assets/screenshots/05-index-advice.png" alt="Index advice"><br><b>5. Index advice.</b> Three queries → 2 indexes, with DDL, size, the insert rate above which each stops paying, and an LLM explanation that a checker verified number by number.</td>
<td><img src="assets/screenshots/06-refused.png" alt="Refused query"><br><b>6. Hostile SQL is refused.</b> A <code>DELETE</code> hidden in a CTE is caught by PostgreSQL's own parser before anything reaches the database.</td>
</tr>
</table>

**7. The live monitoring dashboard** ([open it](https://16-179-62-229.sslip.io/grafana/), public and
read-only). Shown here: the HTTPS check, firing alerts, request rate, 5xx share, prediction p95
and certificate lifetime; then traffic and latency per route; refused SQL by reason and
predictions by verdict; and server and PostgreSQL health. The traffic in this picture is a few
minutes of demo requests sent right after a deploy.

![Grafana dashboard](assets/screenshots/07-grafana.png)

## How a request works, step by step

![Stage 3: one request, layer by layer](assets/diagrams/stage3-request.png)

**Predict** (`POST /api/predict`):

1. The browser sends the SQL over HTTPS to **Caddy**. Caddy refuses bodies over 64 KB, and it
   is the only way in: the API's port is not exposed.
2. **FastAPI** applies a per-IP rate limit (30 predictions a minute, 6 advice requests).
3. The **SQL guard** parses the text with `pglast`, which is PostgreSQL's own parser compiled
   into Python, not a regex. It must be exactly one statement and a `SELECT`. It may only touch
   the benchmark tables and use functions on an allow-list (no `pg_sleep`, no file access, no
   `pg_*` tables). Anything else gets a `422` with the reason.
4. PostgreSQL runs `EXPLAIN (VERBOSE, FORMAT JSON)`, **never `ANALYZE`**, so the query is
   planned, not executed. This happens as the `querycast_api` role, which may only `SELECT`
   benchmark tables, with statement and lock timeouts, inside a `READ ONLY` transaction that
   is always rolled back.
5. The plan becomes **108 numbers** (features). The **model** turns them into milliseconds, a
   90% range, risk notes, and the cost-only estimate for comparison.

**Advise** (`POST /api/advise`) repeats steps 1-3 for up to 10 queries, then:

6. It switches to a second role, `querycast_advisor`, the only role allowed to call HypoPG.
   HypoPG's functions are revoked from everyone else.
7. It proposes candidate indexes from the plans and creates each one hypothetically. It
   re-plans every query and scores it with the same model, then picks indexes greedily. All
   of this runs in a 15-second budget with at most 30 candidates.
8. An LLM (Groq) writes the explanation from **facts only**: numbers, index names and plan
   operators, never the user's SQL text. Code then checks every number, name and operator in
   the answer against those facts. If any check fails, a template explanation is shown instead.

## The database

![The benchmark database](assets/diagrams/database.png)

The demo data imitates a mobile operator, which is relevant to the telecom companies this
project was built for. It is synthetic, generated by a seeded program (same seed, same rows),
so anyone can rebuild it exactly.

| Size (schema) | Subscribers | Call records | Data sessions | Recharges | On disk |
|---|---|---|---|---|---|
| xs (`bench_xs`) | 2,000 | 100,000 | 50,000 | 8,000 | 21 MB |
| s (`bench_s`) | 50,000 | 2,000,000 | 1,000,000 | 150,000 | 408 MB |
| m (`bench_m`) | 200,000 | 8,000,000 | 4,000,000 | 600,000 | 1,626 MB |
| l (`bench_l`) | 500,000 | 20,000,000 | 10,000,000 | 1,500,000 | 4,063 MB |

- **Event tables** (`call_records`, `data_sessions`, `recharges`) hold millions of rows, so
  slow queries come from these.
- **Reference tables** (`plans`, `cell_towers`, `devices`) are small.
- **Keys:** primary keys, 3 unique keys (`plans.name`, `subscribers.msisdn`, `devices.imei`)
  and 8 foreign keys. The foreign keys are added *after* bulk loading, so PostgreSQL checks
  every reference and a generator bug can't leave orphan rows.
- **Three index setups** are measured at each size:
  - `pk_only`: keys only;
  - `fk`: plus an index on every foreign key;
  - `tuned`: plus a hand-made set, which later serves as the "expert" baseline.

  The same query can be 100× faster or slower depending on these.
---

## Stage by stage

| Stage | What it added | Report |
|---|---|---|
| 0 | Foundation: Docker Compose, PostgreSQL 18 + HypoPG, FastAPI skeleton, CI with secret, dependency and image scans | [stage-0](reports/stage-0-foundation.md) |
| 1 | Ground truth: telecom data at 4 sizes, 241 query templates, 13,392 timed runs | [stage-1](reports/stage-1-data.md), [1b](reports/stage-1b-generated-templates.md) |
| 2 | The latency model and its honest evaluation | [stage-2](reports/stage-2-predictor.md) |
| 3 | A safe public service: SQL guard, roles, web page, HTTPS on AWS, load test | [stage-3](reports/stage-3-service.md) |
| 4 | Index advisor: HypoPG + model + greedy choice; sandbox A/B proof; checked LLM explanations | [stage-4](reports/stage-4-advisor.md) |
| 5 | Advice from the real workload (`pg_stat_statements`) | [stage-5](reports/stage-5-collector.md) |
| + | Auto-deploy, monitoring and alerts | [aws-setup-log](docs/aws-setup-log.md) |

### Stage 0: Foundation

The skeleton everything else stands on:
- `docker compose up` starts PostgreSQL 18 with HypoPG, `pg_stat_statements` and the API.
- `uv` manages Python 3.12.
- From the first commit, CI runs lint, tests, **gitleaks** (secrets), **pip-audit**
  (vulnerable dependencies) and **Trivy** (the container image).
- The only secret, the Groq API key, lives in `.env`, which git ignores. On the server it
  lives in AWS SSM Parameter Store.

### Stage 1: The ground truth

![Stage 1: building the ground truth](assets/diagrams/stage1-data.png)

A model is only as good as its labels, so the labels were built first and then frozen. Every
query was **really run** on databases we own:
- **Runs:** 5 runs each, under `EXPLAIN ANALYZE` as a read-only role, with a 30 s timeout.
- **Label:** the median of the warm runs 2-5. Run 1 only warms the cache, and first runs
  after an index change were up to 40× slower.
- **Timeouts:** kept as "at least 30 s" (*censored*), not dropped, so the slowest queries
  don't silently vanish.

| Check | Result |
|---|---|
| Rows | 13,392 = 13,388 timed + 4 timeouts |
| Templates | 41 hand-written (realistic, 6 families) + 200 generated (cover operators the hand-written set lacked) |
| Distinct plan shapes | 1,379 |
| Plan at `EXPLAIN` time ≠ plan actually executed | **0 rows** (the model can trust that the plan it sees is the one that ran) |
| Run-to-run noise | median max/min of a query's runs: 1.15× |
| PostgreSQL's own row-count estimates | median exact, but p99 off by 50,183×: the weakness the model has to learn around |

**Something odd, and investigated rather than ignored.**
- **What we saw:** in one run, an index made `gen_192` at least 5× slower. It timed out with
  the index, but took 5.9 s without it.
- **Why:** the planner picked a plan that looked cheaper on paper.
- **What it means:** this is exactly why index advice has to be measured, and it became the
  reason for Stage 4's sandbox proof.

### Stage 2: The latency model

![Stage 2: the latency model](assets/diagrams/stage2-predictor.png)

- **Input: 108 numbers taken from the plan.**
  - 27 describe the whole plan: total cost, estimated rows, depth, number of joins, parallel
    workers, JIT, how strongly a `LIMIT` is expected to cut the work, and so on.
  - 81 come from 27 operator kinds (Seq Scan, Hash Join, Sort, Memoize, ...), with count,
    cost and rows for each.
- **Target:** log(milliseconds). A log is used because times range from 0.02 ms to 25 s, and
  because q-error is a ratio, so a log turns it into a plain difference.
- **Model: a residual LightGBM.**
  - First, a one-line fit converts PostgreSQL's cost estimate into ms:
    `log(ms) = a + b·log(1+cost)`.
  - Then 500 gradient-boosted trees learn the *correction* to that line.
  - Why it is built this way is explained [below](#why-lightgbm-and-not-another-model).
- **90% range:** prediction ÷ k to prediction × k. k (2.40) is measured from errors on
  templates the model had not seen. On the hand-written test set the range covered 93.9% of
  queries.
- **Risk notes:** some plans get a wider range or a warning.
  - Plans relying on a `LIMIT` that stops early had 6-8× errors at p90, against 2.2× overall,
    so they get the wider range measured on exactly those rows.
  - A plan with an operator never seen in training is flagged.
- **Promotion gate:** a new model replaces the current champion only if it beats the cost line
  on both median and 90th-percentile error, with the 95% bootstrap interval of the ratio
  entirely below 1. The model file is saved as LightGBM text plus a SHA-256 checksum, not as
  a pickle, because loading a pickle can run code.

![Prediction error per split](assets/diagrams/chart-qerror.png)

**Checked because it looked good:**
- **Shuffled labels:** trained on shuffled labels, the model collapses to 15.8× error, so it
  learns real signal.
- **No memorised plan shapes:** hand-written queries whose plan shape never appears in
  training score the same (1.216×) as those whose shape does (1.215×).
- **No leakage, confirmed by review:** a separate reviewer agent found none.

### Stage 3: A safe public service

The request path is in the [diagram above](#how-a-request-works-step-by-step).

**Why the server trains its own model.** Run time depends on hardware, so a model trained on
a laptop is wrong for a cloud server.
- **Re-measured on AWS:** the whole dataset was re-measured on an AWS `m7i-flex.large`
  (13,392 runs, 4 h 5 min) and the model retrained there.
- **Served from a cheaper box:** the instance was then resized to a cheap `t3.small` for
  serving.
- **Why that is safe:** plans depend on data, statistics and planner settings, not on the
  CPU. The API checks that its planner settings match the measuring server's.

**Measured on the server:**
- **Accuracy:** the server-trained model's typical error is **1.23×**, against 1.50× for the
  cost line.
- **Speed:** a prediction takes **5.8 ms** behind HTTPS.
- **Load:** a 90-second load test from India to Sydney (20 virtual users) ran 2,379 requests
  with 0 failures.
- **Where the time goes:** of the ~400 ms a user in India waits, about 6 ms is the server.
  The rest is the network round trip.

### Stage 4: The index advisor

![Stage 4: the index advisor](assets/diagrams/stage4-advisor.png)

- **Candidates** come from the plans: columns used in `Filter`, `Index Cond`, join keys and
  sort keys, up to 3 columns each. Indexes that already exist are skipped.
- **What-if:** each candidate is created with HypoPG, which costs no disk and builds nothing.
  The queries are re-planned and the model predicts the new times.
- **Greedy selection** adds the index with the biggest net gain:
  - gain = Σ (calls per hour × ms saved) minus (inserts per hour × measured µs per row);
  - each candidate is re-planned together with the indexes already chosen;
  - it stops when the best gain falls below 1% of the workload's read time or the index
    limit is reached.
- **Offline proof, sandbox only.** A database counts as a sandbox only if it carries the flag
  `qc.sandbox=on`, so the verifier refuses any other target.
  1. Build the chosen indexes for real.
  2. Time every query with and without them, in interleaved A/B rounds, with bootstrap 95%
     intervals.
  3. Test each index alone (leave one out).
  4. Measure its real insert overhead.
  5. Compare with two baselines: the **expert** set (the hand-made `tuned` setup from Stage 1,
     written before the advisor existed) and a **rule of thumb** (an index on every filtered
     or joined column).
- **The final test used hand-written queries that nothing had been tuned on.** It also used a
  hold-out model that had never seen them. With the normal champion the predicted and
  measured gains agreed to within 3%, which looked too good. With the hold-out model they
  differed by −21% to +38%, which is the honest number.

![Advisor vs expert vs rule of thumb](assets/diagrams/chart-advisor.png)

**The LLM explainer, built so that it cannot lie quietly:**
- **Input:** it receives only a bundle of measured facts (index, queries helped,
  before/after times, plan operators removed and added, write cost). It never sees user text,
  which removes the prompt-injection path instead of trying to filter it.
- **Checker:** a deterministic checker extracts every number, identifier, index name, plan
  operator and SQL fragment from the answer and requires each one to be in the facts.
  Rounding is allowed; inventions are not.
- **Results:** 96.9% of answers passed on a golden set the checker's fixes were not made on.
- **Judge:** a different LLM grades faithfulness (4.55 / 5), so the explainer never grades
  itself.
- **What the checker can't catch:** wrong *reasoning* with correct numbers. The UI therefore
  says "checked against the facts", not "correct".

### Stage 5: Advice from the real workload

![Stage 5: the collector](assets/diagrams/stage5-collector.png)

**What it does.** Real databases already record what they run. `pg_stat_statements` stores
every statement in *normalised* form (`WHERE id = $1`), with its call count and total time.
`querycast-advisor collect`:
1. Reads those statistics as a role with `pg_read_all_stats`.
2. Ranks statements by total time and keeps the top 20.
3. Turns call counts into hourly rates using the time since the statistics were last reset.
4. Gives everything to the same advisor.

**The problem: the values are gone.** `$1` could match one row or a million. QueryCast plans
these statements the way PostgreSQL plans prepared statements: `EXPLAIN (GENERIC_PLAN)`
(PostgreSQL 16+). Two security details follow:
- **The guard** accepts `$1...$100` placeholders on this path only.
- **The exact text** sent to the server is re-parsed and must be one `EXPLAIN` of one
  `SELECT`. This check is needed because generic plans need PostgreSQL's *simple* protocol,
  which would otherwise accept several statements.

![Collector result](assets/diagrams/chart-collector.png)

**How it was tested.** A simulator replayed one hour of traffic. Then the collector, which
knows only `pg_stat_statements`, competed with an advisor that was given the real SQL and the
true rates. Both index sets were built in the sandbox and timed on the real queries.

**Result:**
- **Choice of indexes:** the collector kept 85% of the full advisor's saving, with a third of
  the disk.
- **Predicted milliseconds:** 87% predicted against 25.6% measured. A generic plan assumes
  each `$n` range matches about 0.5% of rows, so the output says so and asks for a sandbox
  test.
- **Access:** it is a CLI only, because `pg_stat_statements` holds every user's SQL text.

### Shipping it: CI/CD, AWS and monitoring

![CI/CD, AWS and monitoring](assets/diagrams/deploy.png)

- **Deploys:** every push to `main` that passes all CI jobs is deployed automatically. GitHub
  gets a short-lived AWS role through **OIDC** (no stored keys), then runs
  `server-deploy.sh` over **SSM**, so no SSH port is open. The script waits for `/ready` and
  rolls back if the new version isn't healthy.
- **Monitoring:**
  - **Prometheus** collects the API's metrics (requests, latency per route, refused SQL, LLM
    vs template explanations), plus metrics for the server and PostgreSQL and an outside
    HTTPS check.
  - **Grafana** shows them on a [public read-only dashboard](https://16-179-62-229.sslip.io/grafana/).
  - **Alerts:** 9 rules, unit-tested with `promtool` in CI, email through Alertmanager →
    AWS SNS.
- **Cost:** about $28 a month while running and about $9 while stopped. Every AWS step, with
  its command and cost, is in [docs/aws-setup-log.md](docs/aws-setup-log.md).

---

## Why LightGBM, and not another model?

The short answer: **it was measured.**
[`evals/predictor/compare_models.py`](evals/predictor/compare_models.py) trained five model
families under the same conditions:
- the same 108 features;
- the same target;
- the same honest splits;
- settings fixed before looking at any result.

![Model comparison](assets/diagrams/chart-models.png)

| Model | Median | p90 | p99 | Within 2× | 5-fold train time |
|---|---|---|---|---|---|
| Cost line only (PostgreSQL's estimate → ms) | 1.42× | 4.22× | 20.3× | 72% | 0.0 s |
| Linear regression (ridge, 108 features) | 1.40× | 2.94× | 11.8× | 80% | 0.7 s |
| Random forest (500 trees) | 1.21× | 2.05× | 6.9× | 89% | 25.2 s |
| Gradient-boosted trees, from zero | 1.20× | 2.09× | 7.6× | 89% | 4.5 s |
| **Gradient-boosted trees on the cost line (used)** | 1.23× | 2.05× | **5.9×** | 89% | 5.2 s |

*Headline split: trained on the 200 generated templates, tested on the 41 hand-written
ones (3,936 queries).* [Saved output](reports/stage-2-results/model-comparison-20261203T063507Z-20261206T093802Z.json).

**What the numbers say:**
- **Trees beat lines clearly.** Query time is not a sum of independent effects. A `LIMIT`
  saves time only if matching rows come early, and a hash join is cheap until it no longer
  fits in memory. A linear model can only add effects up, and it is 1.4-2× worse at p90.
- **The three tree models tie on the typical case.** Their medians are 1.20-1.23×. On the
  grouped 5-fold split, plain boosting is slightly ahead (p90 2.33 against 2.40). Differences
  this small are noise, and claiming otherwise would be dishonest.
- **The residual form wins where it matters most: the worst cases.**
  - It has the lowest p99 (5.9× against 6.9-7.6×).
  - Trees can't predict beyond the slowest time they saw in training. During development, a
    22-second query unlike anything in training was predicted at 140 ms.
  - Starting from the cost line, which grows with the plan's cost, fixed that. The worst
    hand-written miss went from 158× to 40×, and on the held-out largest size the p90 is
    2.36× against the cost line's 7.09×.
- **Practical reasons:**
  - It is about 5× faster to train than the forest.
  - The model file is small and in text format (no pickle).
  - Predicting one query takes a few milliseconds on a 2-vCPU server.
  - LightGBM handles skewed numeric features without scaling.

**Not tried, and why:**
- **XGBoost / CatBoost:** these are the same family as LightGBM (gradient-boosted trees), with
  no reason to expect a different result on 108 numeric features.
- **Neural networks** (including plan-tree models from research such as tree-convolution
  networks): they need far more than 13K rows from 241 templates to beat trees, and they cost
  more to serve and to explain. With a much larger, real workload log, they would be the next
  thing to try.

## How it was evaluated

![Honest evaluation splits](assets/diagrams/splits.png)

The rule behind every number in this README: **test on what the model never saw**.
- **Splits by template:** rows are split by *query template*, never by row. Otherwise the same
  query with different parameter values would appear on both sides, and the score would
  measure memory, not skill.
- **Splits by size:** a test on the largest data size (`l`) checks whether the model
  extrapolates to more data.
- **Leave one family out:** checks a new *kind* of query.
- **Results come from scripts:** each has a saved output file, and each surprise was
  investigated before being reported.

| Question | How it was tested | Result | Where |
|---|---|---|---|
| Is the model better than PostgreSQL's own estimate? | 5 splits, paired bootstrap over templates | p90 error 0.33-0.49 of the baseline's on every split, 95% CI below 1 | [eval.md](reports/stage-2-results/eval.md) |
| Does the 90% range hold? | coverage on unseen hand-written queries | 93.9% | [stage-2](reports/stage-2-predictor.md) |
| Is it learning, or memorising? | shuffled labels; unseen vs seen plan shapes | 15.8× when shuffled; 1.216× vs 1.215× | [stage-2](reports/stage-2-predictor.md) |
| Does it work on the server's hardware? | full re-measure on AWS, retrain, same test | 1.23× vs 1.50× | [stage-3](reports/stage-3-service.md) |
| Do the advised indexes really help? | built in a sandbox, A/B timed, vs expert and rule of thumb | 69.0% / 75.7% read-time cut with 5 indexes | [stage-4](reports/stage-4-advisor.md) |
| Does every advised index earn its place? | leave-one-out, insert overhead measured | precision 1.0 | [stage-4](reports/stage-4-advisor.md) |
| Are LLM explanations faithful? | deterministic fact checker + a different LLM as judge | 96.9% pass; judge 4.55 / 5 | [stage-4](reports/stage-4-advisor.md) |
| Does advice survive with only `pg_stat_statements`? | simulated hour, both arms built and timed | 0.85× of full information; predicted saving optimistic | [stage-5](reports/stage-5-collector.md) |
| Is it safe against hostile SQL? | 107 hostile statements, role-privilege tests, prompt injection in SQL comments | all refused or harmless | [`evals/security/`](evals/security/) |
| Does it hold under load? | k6, 20 users, 90 s, against the live server | 2,379 requests, 0 failures | [stage-3](reports/stage-3-service.md) |

**Test sets are used once.** The hand-written templates were the final test for the
predictor and then for the advisor. Generated seed 777 was a later advisor test, and seed 778
was the collector's. Any future change has to be tested on a new seed.

## Why this, not that: every design choice

| Question | Answer |
|---|---|
| Why `EXPLAIN` and not `EXPLAIN ANALYZE`? | `ANALYZE` executes the query. On someone else's database that could take minutes, lock rows, or worse. Prediction must be free and safe, so QueryCast only plans. |
| Why predict from the plan and not the SQL text? | The planner has already resolved views, CTEs, aliases and statistics. Two very different texts can share a plan, and one text can get very different plans at different data sizes. |
| Why not just trust PostgreSQL's cost estimate? | Cost is in abstract units, not ms, and its row estimates can be off by 50,000× (e.g. on `GROUP BY date_trunc(...)`). As a converted baseline, its 90th-percentile error is 4.22×, against the model's 2.05×. |
| Why q-error as the metric? | Over- and under-predicting by 2× are equally bad, and a 10 ms error matters on a 1 ms query but not on a 10 s one. q-error is a ratio, so it treats both directions and every size the same way. It is also the standard metric in query-latency research. |
| Why the median of *warm* runs? | First runs after an index change were up to 40× slower (cold cache). The warm median is stable; run-to-run noise is 1.15×. |
| Why keep timeouts as censored rows? | Dropping them would remove the slowest queries, which matter most (survivorship bias). |
| Why generated templates as well as hand-written ones? | 41 templates is a small sample, and 4 operators appeared in only one of them. 200 generated templates raised the number of distinct plan shapes from 217 to 1,379. The hand-written set stayed as the realistic test set. |
| Why HypoPG? | It creates indexes that exist only in the planner's eyes: instant, free and invisible to other sessions. That lets the advisor try hundreds of candidates without building anything. |
| Why greedy selection, not an exact optimiser? | Indexes interact: two indexes can serve the same query. Greedy selection re-plans each candidate *with* the ones already chosen, so it sees those interactions, and it is fast enough for a 15 s request. An exact search over all subsets of 30+ candidates is not. |
| Why prove advice in a sandbox? | Because predictions can be wrong, and an index can make a query slower (Stage 1 saw one). Only measurement settles it, and only on a database we own. |
| Why an LLM at all, and why a fact checker? | Index trade-offs are hard to read as tables; a short written explanation helps. But an LLM can invent numbers, so it gets only facts, never user text, and every number it writes is checked. The LLM explains; it never decides. |
| Why Groq? | Fast, free-tier access to open models (`openai/gpt-oss-20b` explains, `qwen/qwen3.8-27b` judges), chosen by test calls. |
| Why `pglast` instead of regex or `sqlglot`? | It is PostgreSQL's own parser, so the guard and the server can't disagree about what a statement means. A different parser could be fooled by SQL that PostgreSQL reads differently. |
| Why a function allow-list, not a deny-list? | Unknown means refused. Deny-lists miss things: `repeat()` can allocate 1 GB while the planner folds constants. |
| Why separate database roles? | Least privilege. The public API role can only `SELECT` benchmark tables. Only the advisor role may call HypoPG, because pooled connections would otherwise let one user's hypothetical index skew another user's prediction. Collection uses a third role, and monitoring a fourth. |
| Why generic plans for `pg_stat_statements`? | The values are gone, and `GENERIC_PLAN` is PostgreSQL's own method for planning without them. Filling in values from statistics would need a guessed width for every range. |
| Why PostgreSQL (not MySQL), and why version 18? | Better tooling for this job: JSON plans, HypoPG, `pg_stat_statements`, and `GENERIC_PLAN` (16+). 18 was the latest stable release. |
| Why FastAPI + plain JavaScript (no React)? | One page, one endpoint: no build step and no CDN, so a strict `script-src 'self'` policy can be used. Text is set with `textContent` only, which prevents XSS. |
| Why one EC2 server with Docker Compose, not Kubernetes or serverless? | One user-facing service and a $100 credit. Compose on a `t3.small` costs about $28 a month. Kubernetes would cost more than the whole app, and a 2-vCPU box keeps the hardware close to the measuring server. |
| Why Caddy? | Automatic free HTTPS certificates with a short config, and it sets the real client IP that the rate limiter uses. |
| Why SSM and OIDC? | No SSH port to attack and no long-lived AWS keys to leak. Deploys use a role that only the `production` GitHub environment can assume. |
| Why self-hosted Prometheus + Grafana, not CloudWatch? | Free, standard tools; CloudWatch charges per metric and per dashboard. |
| Why LightGBM text files, not pickle? | Loading a pickle can run code. A text model with a SHA-256 check can't, and tampering is detected. |

## What does not work (also measured)

- **Some advised indexes make individual queries slower.**
  - **How many:** 4 queries at 2M rows and 8 at 8M; one became 66× slower. The overall
    saving is still the largest, but the slowdowns are real.
  - **Why:** PostgreSQL's planner picks those plans, and the model follows the planner.
  - **The guard option:** a stricter "guard" (ban an index that measurably slows a query it
    serves, then choose again) removes them, but costs 4-46 points of read-time saving,
    because a ban removes the index for every query it helps. So it is offered as a strict
    option, not the default ([details](reports/stage-4-advisor.md#regression-guard-strict-option)).
- **The collector's predicted milliseconds are optimistic.** It predicted an 87% cut where
  25.6% was measured. It chooses well but over-promises, and its output says so.
- **Synthetic data.** The data is realistic in shape but not real traffic. Predictions are
  "time on the reference server" for this schema. A new database needs its own measured runs
  before the model can be trusted there.
- **Insert rates** are unknown unless the database statistics were reset (`pg_stat_reset`);
  the collector report says when that is the case.

## Tech stack

| Layer | Tools |
|---|---|
| Database | PostgreSQL 18, HypoPG, `pg_stat_statements` |
| Data and ML | Python 3.12, numpy, polars, LightGBM (native API), pglast |
| Service | FastAPI, psycopg 3 (connection pools), uvicorn, plain HTML/CSS/JS |
| LLM | Groq API (`openai/gpt-oss-20b` explains, `qwen/qwen3.8-27b` judges) |
| Infra | Docker Compose, Caddy, AWS EC2 + SSM + SNS + Parameter Store |
| CI/CD | GitHub Actions, OIDC, ruff, pytest, gitleaks, pip-audit, Trivy, promtool |
| Monitoring | Prometheus, Grafana, Alertmanager, node / postgres / blackbox exporters |
| Testing | pytest (unit, integration on real Postgres, security), k6 load tests |
| Diagrams | rough.js + the Kalam font, rendered with Playwright ([source](assets/diagrams/src/)) |

## Repository layout

```
src/querycast/
  data/          telecom schema, seeded generator, bulk loader
  workload/      41 hand-written + generated templates, the timing runner, fingerprints
  predictor/     108 plan features, residual LightGBM, evaluation splits, risk flags
  service/       SQL guard (pglast), predict and advise services
  advisor/       candidates, HypoPG screening, greedy selection, sandbox A/B verifier,
                 LLM explainer + fact checker, pg_stat_statements collector, simulator
  api/           FastAPI app, metrics, the web page (static/)
  cli_*.py       querycast-data, querycast-model, querycast-advisor
tests/           unit/ and integration/ (real PostgreSQL)
evals/           security/ (hostile SQL, roles, prompt injection), predictor/, load/ (k6)
reports/         one report per stage + the saved result files behind every number
deploy/          Caddyfile, server deploy/rollback, AWS bootstrap, monitoring config + alert tests
docker/          PostgreSQL image (HypoPG) and role scripts
assets/          diagrams (PNG + source) and screenshots
docs/            stage plans and the AWS setup log
```

## Run it locally

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
cp .env.example .env                         # then fill in the passwords (and COFFEE for the LLM, optional)
docker compose up -d --build --wait          # PostgreSQL 18 + HypoPG, and the API
uv sync
uv run querycast-data build --scales xs      # small telecom database + labelled dataset
uv run querycast-model train latest          # evaluate, then promote if it beats the baseline
uv run pytest                                # unit + integration + security tests
# then open http://127.0.0.1:8000/
```

The xs data is small, so the gate may refuse to promote a model trained on it; that is the
gate working. The full dataset (`--scales xs,s,m,l --generated 200`) takes about 2 hours.

Other things to run:

```bash
uv run python evals/predictor/compare_models.py data/datasets/<run_id>   # the "why LightGBM" table
uv run querycast-advisor collect --scale s --hours 1                    # advice from pg_stat_statements
python assets/screenshots/take_screenshots.py                           # README screenshots (Playwright)
cd assets/diagrams/src && npm install && python render.py .. 1.5        # README diagrams
```

Every command (larger scales, advisor evaluation, LLM evaluation, load tests, the production
stack) is listed in [CLAUDE.md → Commands](CLAUDE.md#commands).

## Docs

- [reports/](reports/): one report per stage, with the command behind every number
- [LEARNING.md](LEARNING.md): the concepts behind the code, with interview questions
- [STATUS.md](STATUS.md): progress and the decision log (every design change and its reason)
- [source_of_truth_v1.md](source_of_truth_v1.md): the original design
- [docs/aws-setup-log.md](docs/aws-setup-log.md): the cloud deployment, step by step, with costs
- [evals/README.md](evals/README.md): the evaluation and security suites
