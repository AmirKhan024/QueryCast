"""Real-workload collector: index advice from what the database actually runs.

    pg_stat_statements (read-only) -> merge by text -> rank by total time -> SQL guard
      -> generic plan check -> advisor (HypoPG + latency model) -> report

`pg_stat_statements` keeps, per normalised statement, how often it ran and how long it took. The
values are replaced by placeholders (`WHERE started_at >= $2`), so the queries are planned with
`EXPLAIN (GENERIC_PLAN)`: PostgreSQL plans them without values, as it does for prepared
statements. Nothing collected is ever executed.

Collected text is **hostile input**: any user of the database can put text into
pg_stat_statements by running a query. It passes the same SQL guard as the public API (only `$n`
placeholders are additionally allowed), is planned by the read-only advisor role in a rolled-back
transaction, and never reaches the LLM prompt (the explainer only sees catalog-checked names and
our numbers).

Inputs the advisor needs, read from the database rather than assumed:
- calls per hour = calls / hours since pg_stat_statements was last reset (or `hours` given);
- inserts per hour = `n_tup_ins` / hours since the database's statistics were reset. If they were
  never reset the rate is unknown (bulk loads would count as traffic) and is left out, unless given.

Limitation: pg_stat_statements doesn't record the schema a query ran in, so the caller names it
(`scale`). The same text run against two schemas is merged.
"""

import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg

from querycast.advisor.score import Workload, WorkloadQuery
from querycast.advisor.screen import Screener, ScreenError
from querycast.data import spec as S
from querycast.service.advise import AdviceService
from querycast.service.guard import UnsafeSQL, check_sql
from querycast.service.predict import BENCH_TABLES, sig

logger = logging.getLogger("querycast.collect")

DEFAULT_TOP = 20
CLI_MAX_CANDIDATES = 200  # screened per run (the API's limit is 30: its time budget)
MAX_TOP = 50
MAX_ROWS = 2000  # statements read from pg_stat_statements (by total time)
MIN_HOURS = 1 / 60  # a window shorter than a minute gives meaningless rates
INSUFFICIENT = "<insufficient privilege>"

STATS_SQL = """
SELECT s.queryid, s.query, s.calls, s.total_exec_time, s.rows, r.rolname
FROM pg_stat_statements s
LEFT JOIN pg_roles r ON r.oid = s.userid
WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND s.toplevel AND s.calls > 0
ORDER BY s.total_exec_time DESC
LIMIT %s
"""


class CollectError(RuntimeError):
    pass


@dataclass
class Statement:
    """One normalised statement, merged over roles (and schemas: see the module docstring)."""

    query: str
    calls: int = 0
    total_ms: float = 0.0
    rows: int = 0
    queryids: set[int] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)

    @property
    def mean_ms(self) -> float:
        return self.total_ms / self.calls if self.calls else 0.0


@dataclass(frozen=True)
class Window:
    hours: float
    since: datetime | None
    source: str  # "stats_reset" or "given"


def merge(rows: list[tuple]) -> list[Statement]:
    """Rows of STATS_SQL -> statements merged by text, by total time (largest first)."""
    by_text: dict[str, Statement] = {}
    for queryid, query, calls, total_ms, nrows, role in rows:
        text = (query or "").strip()
        st = by_text.setdefault(text, Statement(text))
        st.calls += int(calls)
        st.total_ms += float(total_ms)
        st.rows += int(nrows or 0)
        if queryid is not None:
            st.queryids.add(int(queryid))
        if role:
            st.roles.add(role)
    return sorted(by_text.values(), key=lambda s: (-s.total_ms, s.query))


def read_statements(conn: psycopg.Connection, limit: int = MAX_ROWS) -> list[Statement]:
    try:
        rows = conn.execute(STATS_SQL, (limit,)).fetchall()
    except psycopg.errors.UndefinedTable:
        raise CollectError("pg_stat_statements is not installed in this database") from None
    except psycopg.errors.ObjectNotInPrerequisiteState:
        raise CollectError("pg_stat_statements is not loaded (shared_preload_libraries)") from None
    return merge(rows)


def window(conn: psycopg.Connection, hours: float | None = None) -> Window:
    """The time the statistics cover: since pg_stat_statements was reset, or `hours` given."""
    since = conn.execute("SELECT stats_reset FROM pg_stat_statements_info").fetchone()[0]
    if hours is not None:
        if hours <= 0:
            raise CollectError("hours must be positive")
        return Window(float(hours), since, "given")
    if since is None:
        raise CollectError("pg_stat_statements has no reset time; pass hours")
    elapsed = (datetime.now(UTC) - since).total_seconds() / 3600
    return Window(max(elapsed, MIN_HOURS), since, "stats_reset")


def insert_rates(conn: psycopg.Connection, schema: str) -> tuple[dict[str, float] | None, str]:
    """Rows inserted per hour per benchmark table, from the cumulative table statistics.

    Returns (None, reason) when the database's statistics were never reset: the counters then
    include every bulk load since the cluster was created, which isn't a traffic rate.
    """
    since = conn.execute(
        "SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()"
    ).fetchone()[0]
    if since is None:
        return None, (
            "unknown: the database's statistics were never reset, so n_tup_ins includes every "
            "bulk load; pass inserts per hour, or reset them (pg_stat_reset) and collect later"
        )
    hours = max((datetime.now(UTC) - since).total_seconds() / 3600, MIN_HOURS)
    rows = conn.execute(
        "SELECT relname, n_tup_ins FROM pg_stat_user_tables WHERE schemaname = %s", (schema,)
    ).fetchall()
    rates = {t: round(n / hours, 2) for t, n in rows if t in BENCH_TABLES and n}
    return rates, f"n_tup_ins over {hours:.2f} h since {since.isoformat()}"


@dataclass
class Screened:
    accepted: list[tuple[Statement, str]]  # (statement, guarded SQL)
    rejected: list[tuple[Statement, str, str]]  # (statement, code, message)


def guard(statements: list[Statement], schema: str) -> Screened:
    out = Screened([], [])
    for st in statements:
        if st.query == INSUFFICIENT or not st.query:
            out.rejected.append((st, "no_privilege", "query text not visible to this role"))
            continue
        try:
            checked = check_sql(st.query, schema, BENCH_TABLES, allow_params=True)
        except UnsafeSQL as exc:
            out.rejected.append((st, exc.code, exc.message))
            continue
        out.accepted.append((st, checked.sql))
    return out


def plannable(
    accepted: list[tuple[Statement, str]],
    connect: Callable[[], AbstractContextManager[psycopg.Connection]],
    schema: str,
    top: int,
    timeout_ms: int = 5000,
) -> tuple[list[tuple[Statement, str]], list[tuple[Statement, str, str]]]:
    """The first `top` guarded statements that have a generic plan (in rank order).

    Some placeholders can't be typed without a value (`SELECT $1 + $2`); PostgreSQL then refuses
    to plan, and the statement is reported, not advised on.
    """
    kept: list[tuple[Statement, str]] = []
    failed: list[tuple[Statement, str, str]] = []
    with connect() as conn, Screener(conn, schema, None, timeout_ms, generic=True) as scr:
        for st, text in accepted:
            if len(kept) >= top:
                break
            try:
                scr.explain(text)
            except ScreenError as exc:
                failed.append((st, "explain_error", str(exc)[:200]))
                continue
            kept.append((st, text))
    return kept, failed


def _counts(items: list[tuple[Statement, str, str]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for _, code, _ in items:
        out[code] = out.get(code, 0) + 1
    return dict(sorted(out.items()))


def collect(
    stats_conn: psycopg.Connection,
    service: AdviceService,
    scale: str,
    top: int = DEFAULT_TOP,
    hours: float | None = None,
    inserts_per_hour: Mapping[str, float] | None = None,
    use_insert_stats: bool = True,
    max_indexes: int = 5,
    explain: bool = False,
    statements: list[Statement] | None = None,
    with_candidates: bool = False,
) -> dict[str, Any]:
    """Collect the workload and advise on it. `stats_conn` reads the statistics (a role with
    pg_read_all_stats); `service` screens as the advisor role. `statements` replaces reading
    pg_stat_statements (tests)."""
    if scale not in S.SCALES:
        raise CollectError(f"unknown scale {scale!r}")
    if not 1 <= top <= MAX_TOP:
        raise CollectError(f"top must be 1..{MAX_TOP}")
    schema = S.SCALES[scale].schema
    win = window(stats_conn, hours)
    stmts = read_statements(stats_conn) if statements is None else statements
    total_ms = sum(s.total_ms for s in stmts)

    if inserts_per_hour is not None:
        unknown = set(inserts_per_hour) - BENCH_TABLES
        if unknown:
            raise CollectError(f"unknown table: {sorted(unknown)[0]}")
        rates, rates_source = dict(inserts_per_hour), "given"
    elif use_insert_stats:
        found, rates_source = insert_rates(stats_conn, schema)
        rates = found or {}
    else:
        rates, rates_source = {}, "left out (read-only advice)"

    screened = guard(stmts, schema)
    kept, failed = plannable(screened.accepted, service.connect, schema, top)
    if not kept:
        raise CollectError("no collected statement passed the guard and could be planned")

    wl = Workload(
        tuple(
            WorkloadQuery(f"Q{i}", text, st.calls / win.hours)
            for i, (st, text) in enumerate(kept, 1)
        ),
        rates,
    )
    advice = service.advise_workload(
        wl,
        scale,
        max_indexes=max_indexes,
        explain=explain,
        generic=True,
        with_candidates=with_candidates,
    )
    by_id = {q["id"]: q for q in advice["queries"]}
    queries = []
    for (st, text), wq in zip(kept, wl.queries, strict=True):
        a = by_id[wq.qid]
        queries.append(
            {
                "id": wq.qid,
                "sql": text,
                "queryids": sorted(st.queryids),
                "roles": sorted(st.roles),
                "calls": st.calls,
                "per_hour": sig(wq.per_hour),
                "total_ms": round(st.total_ms, 3),
                "share_of_total_time": round(st.total_ms / total_ms, 4) if total_ms else None,
                "measured_mean_ms": round(st.mean_ms, 4),
                "predicted_ms_before": a["predicted_ms_before"],
                "predicted_ms_after": a["predicted_ms_after"],
                "uses": a["uses"],
            }
        )
    covered = sum(st.total_ms for st, _ in kept)
    logger.info(
        "collect scale=%s statements=%d accepted=%d planned=%d chosen=%d",
        scale,
        len(stmts),
        len(screened.accepted),
        len(kept),
        len(advice["recommended"]),
    )
    return {
        "status": "predicted",
        "note": "Workload read from pg_stat_statements; queries planned with EXPLAIN "
        "(GENERIC_PLAN) on hypothetical indexes and priced by the latency model. Nothing was "
        "executed or built. The choice of indexes held up when measured, but the predicted "
        "savings are optimistic: a generic plan assumes a small share of rows matches each "
        "$n filter (see reports/stage-5-collector.md). Measure in a sandbox before trusting "
        "the milliseconds.",
        "scale": scale,
        "window": {
            "hours": round(win.hours, 4),
            "since": win.since.isoformat() if win.since else None,
            "source": win.source,
        },
        "statements": {
            "seen": len(stmts),
            "guard_accepted": len(screened.accepted),
            "guard_rejected": _counts(screened.rejected),
            "not_plannable": _counts(failed),
            "advised_on": len(kept),
            "share_of_total_time_advised_on": round(covered / total_ms, 4) if total_ms else None,
        },
        "inserts_per_hour": rates,
        "inserts_source": rates_source,
        "queries": queries,
        "recommended": advice["recommended"],
        "workload": advice["workload"],
        "candidates_considered": advice["candidates_considered"],
        "not_chosen": advice["not_chosen"],
        "screening": advice["screening"],
        **({"explanation": advice["explanation"]} if "explanation" in advice else {}),
        **({"_candidates": advice["_candidates"]} if with_candidates else {}),
    }
