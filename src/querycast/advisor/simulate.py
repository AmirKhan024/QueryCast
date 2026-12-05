"""Workload simulator: application traffic for the collector to find, on a database we own.

Neither the local database nor the demo server has an application in front of it; its
pg_stat_statements only holds our own benchmark runs (wrapped in EXPLAIN, which the collector's
guard correctly refuses). The simulator plays the application: it runs a workload of literal
queries as the read-only reader role, each `round(per_hour * hours)` times (at least once) in a
shuffled order, so one compressed "hour" of traffic lands in pg_stat_statements. Collect it
afterwards with `hours` set to the simulated hours.

It **executes** queries, so, like the verifier, it refuses a database not flagged as a sandbox
(`qc.sandbox = on`, see verify.py). The queries are read-only and run under the reader role's
read-only transactions and statement timeout.
"""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import psycopg
from psycopg import sql

from querycast.advisor.score import WorkloadQuery
from querycast.advisor.verify import SANDBOX_SETTING
from querycast.config import Settings
from querycast.data import spec as S

logger = logging.getLogger("querycast.simulate")

MAX_EXECUTIONS = 200_000


class SimulateError(RuntimeError):
    pass


@dataclass(frozen=True)
class Plan:
    """How many times each query runs."""

    runs: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.runs.values())


def plan_runs(workload: Sequence[WorkloadQuery], hours: float) -> Plan:
    if hours <= 0:
        raise SimulateError("hours must be positive")
    runs = {q.qid: max(1, round(q.per_hour * hours)) for q in workload}
    plan = Plan(runs)
    if plan.total > MAX_EXECUTIONS:
        raise SimulateError(f"{plan.total} executions is over the limit of {MAX_EXECUTIONS}")
    return plan


def order(plan: Plan, seed: int) -> list[str]:
    """Every execution once, shuffled (repeatable for a given seed)."""
    seq = [qid for qid, n in sorted(plan.runs.items()) for _ in range(n)]
    np.random.default_rng(seed).shuffle(seq)
    return seq


def check_sandbox(admin: psycopg.Connection) -> None:
    flag = admin.execute("SELECT current_setting(%s, true)", (SANDBOX_SETTING,)).fetchone()[0]
    if flag != "on":
        raise SimulateError(
            f"database is not flagged as a sandbox ({SANDBOX_SETTING} = {flag!r}); the simulator "
            "executes queries, so it only runs on a database we own"
        )


def simulate(
    settings: Settings,
    workload: Sequence[WorkloadQuery],
    schema: str,
    hours: float = 1.0,
    reset: bool = False,
    seed: int = 20261205,
) -> dict[str, Any]:
    schema = S.check_schema_name(schema)
    plan = plan_runs(workload, hours)
    by_id = {q.qid: q.sql for q in workload}
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        check_sandbox(admin)
        if reset:
            admin.execute("SELECT pg_stat_statements_reset()")
    seq = order(plan, seed)
    timeouts: dict[str, int] = {}
    started = time.perf_counter()
    with psycopg.connect(
        **settings.reader_conninfo(), autocommit=True, prepare_threshold=None
    ) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        conn.execute("SET TimeZone = 'UTC'")
        for i, qid in enumerate(seq, 1):
            try:
                conn.execute(by_id[qid]).fetchall()
            except psycopg.errors.QueryCanceled:  # statement timeout: not recorded by pg_stat_*
                timeouts[qid] = timeouts.get(qid, 0) + 1
            if i % 2000 == 0:
                took = time.perf_counter() - started
                logger.info("  %d/%d executions (%.0fs)", i, len(seq), took)
    seconds = time.perf_counter() - started
    logger.info("simulated %.2f h of traffic: %d executions in %.0f s", hours, len(seq), seconds)
    return {
        "schema": schema,
        "hours": hours,
        "reset": reset,
        "seed": seed,
        "queries": len(plan.runs),
        "executions": plan.total,
        "runs": plan.runs,
        "timeouts": timeouts,
        "seconds": round(seconds, 1),
    }
