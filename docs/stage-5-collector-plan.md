# Stage 5 plan: real-workload collector (pg_stat_statements → index advice)

_2026-12-05. The user delegated the design ("you are the brain"); decisions are logged in STATUS._

## Why

So far the advisor has been given its workload by hand: queries plus how often each one runs. A real
database already records that in `pg_stat_statements` (calls, total time, mean time per query).
The collector reads it, so advice comes from what the database actually runs. Nothing collected is
ever executed.

## What pg_stat_statements gives us, and what it doesn't

| Gives | Doesn't |
|---|---|
| normalised text: `WHERE started_at >= $2` | the real parameter values |
| calls, total and mean execution time, rows | which schema the query ran in (same text in `bench_s` and `bench_m`) |
| `stats_reset` → calls per hour | insert rates (those come from `pg_stat_user_tables`) |
| `queryid` (also shown by `EXPLAIN VERBOSE`) | |

## Decisions

1. **Generic plans for `$n`.** PostgreSQL 16+ plans parameterised text with `EXPLAIN (GENERIC_PLAN)`,
   which is also how it plans prepared statements after five runs. This works with HypoPG
   (checked: Seq Scan cost 41,526 becomes an Index Scan costing 729 on `bench_s`). We rejected two
   alternatives: filling in values from `pg_stats` (every date range would need a guessed width) and
   sampling literal values from logs or `pg_stat_activity` (needs log access or hours of sampling).
   *Risk:* PostgreSQL has to guess the selectivity of `$n` (0.5% for a range), so predictions may be
   off. The evaluation measures this.
2. **The guard accepts `$n` only on the collector path** (`allow_params=True`); the public API
   still refuses it. Collected text is hostile input: any database user can put text into
   pg_stat_statements by running a query. It goes through the same guard, the same read-only
   advisor role and the same rolled-back transaction, and never reaches the LLM prompt.
3. **Roles:** the stats are read as `querycast_reader`, which already has `pg_read_all_stats` for this
   purpose. Screening runs as `querycast_advisor`, as before. No new privileges.
4. **Inputs come from the database:** calls per hour = calls ÷ hours since `stats_reset`
   (`--hours` overrides it, e.g. for a compressed simulation). Inserts per hour = `n_tup_ins` ÷ hours
   since the database's stats reset. If the stats have never been reset, write rates are unknown,
   default to 0 and the report says so; `--inserts-per-hour table=N` overrides them.
5. **Entries are merged by normalised text** (the same query run by several roles counts once). Only
   top-level statements, only the current database. Ranked by total time; the top N (default 20) that
   pass the guard go to the advisor.
6. **CLI only, no public API:** pg_stat_statements holds every user's SQL text, so it must not be
   shown on a public page. Commands are `querycast-advisor collect` and `querycast-advisor simulate`.
7. **Workload simulator:** there is no application traffic locally or on the server, only our own
   EXPLAIN-wrapped benchmark runs, which the guard correctly refuses. `simulate` runs a template
   workload as the read-only reader role on a database we own (sandbox flag required). Each query runs
   `round(per_hour × hours)` times, shuffled, so that one compressed "hour" of traffic lands in
   pg_stat_statements. `--reset` clears pg_stat_statements first.

## Evaluation (`querycast-advisor collect-eval`; every number measured)

On `bench_s`, start config `fk`, generated templates. Development uses the default seed; the final
run uses unseen seed **778**. The hand-written templates are already spent as a test set.

1. Build the workload (templates × 3 parameter sets, scenario frequencies as in Stage 4).
2. Reset pg_stat_statements, simulate one hour of traffic, then collect.
3. **Collection fidelity:** match entries to templates by `queryid` and compare collected calls with
   the true calls.
4. **Prediction on generic plans:** predicted ms (generic plan) against the measured mean from
   pg_stat_statements, compared with predicted ms on the literal queries (custom plans). Reported as
   q-error.
5. **Advice:** advisor on the collected workload (generic) against the advisor on the full literal
   workload (the Stage 4 way): index overlap. Both sets are built in the sandbox and A/B measured on
   the literal workload, giving read-time reduction, queries helped and queries regressed.

The headline is how much of the full-information advisor's measured saving the collector keeps
using only pg_stat_statements.

## Build order

1. Guard `allow_params`, Screener `generic`, refactor `AdviceService` (shared core), with tests.
2. `advisor/collect.py` (read, merge, rank, guard, rates, advise) and unit tests on fake rows.
3. `advisor/simulate.py` and the CLI commands; an integration test on the xs test schema.
4. Security tests: hostile pg_stat_statements text.
5. `collect-eval`: development run, then the final run on seed 778. Save the reports.
6. Docs: STATUS, report `reports/stage-5-collector.md`, LEARNING, README, CLAUDE.md commands.
