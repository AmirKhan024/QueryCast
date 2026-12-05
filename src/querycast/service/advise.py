"""Index advice for a small workload, against a target database: plans only, nothing executed.

    queries (guarded) -> plans as they are -> candidate indexes -> HypoPG what-if plans ->
    greedy selection by predicted net benefit -> facts -> checked LLM explanation

Every number here is a **prediction** (the latency model on hypothetical-index plans); the
response says so. Measured before/after speedups need the sandbox verifier, which never runs
against a target database (see `querycast-advisor evaluate`).

Safety: the SQL guard first (single read-only SELECT on the benchmark tables), then the advisor
role (`40-advisor-role.sh`: read-only, the only role allowed to call HypoPG, connection limit 5,
5 s statement timeout), one READ ONLY transaction that is rolled back, hypothetical indexes reset
when the connection returns to the pool, a small pool and a time budget per request.
"""

import logging
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from querycast.advisor import explain as X
from querycast.advisor.candidates import Candidate, candidates_for_workload
from querycast.advisor.catalog import read_catalog
from querycast.advisor.score import Workload, WorkloadQuery, greedy
from querycast.advisor.screen import Evaluation, Screener, ScreenError, reset
from querycast.config import Settings
from querycast.data import spec as S
from querycast.predictor.model import TrainedPredictor
from querycast.service.guard import UnsafeSQL, check_sql
from querycast.service.predict import BENCH_TABLES, ServiceError, sig, sql_hash

logger = logging.getLogger("querycast.advise")

MAX_QUERIES = 10
MAX_CANDIDATES = 30
MAX_INDEXES = 5
MAX_PER_HOUR = 1_000_000.0
MAX_INSERTS_PER_HOUR = 10_000_000.0
BUDGET_S = 15.0

# Extra work per inserted row (microseconds) for one B-tree index on each table, measured in the
# sandbox (rolled-back batches of 5,000 sampled rows, median of 9 rounds) by the Stage 4 final
# evaluation: write_calibration_us_per_row in reports/stage-4-results/
# advisor-eval-handwritten-s-fk-20261204T064543Z.json and ...-m-fk-20261204T065219Z.json.
# Per table, the larger of the two (writes priced conservatively). Used to price write overhead
# where we can't measure: a target database is never written to.
WRITE_US_PER_ROW: dict[str, float] = {
    "call_records": 1.447,
    "cell_towers": 0.507,
    "data_sessions": 2.929,
    "devices": 1.169,
    "plans": 1.375,
    "recharges": 1.123,
    "subscribers": 2.072,
}
DEFAULT_WRITE_US_PER_ROW = max(WRITE_US_PER_ROW.values())


def write_us_per_row(table: str) -> float:
    if table in WRITE_US_PER_ROW:
        return WRITE_US_PER_ROW[table]
    return DEFAULT_WRITE_US_PER_ROW


class _OverBudget(Exception):
    pass


class AdviceService:
    def __init__(
        self,
        connect: Callable[[], AbstractContextManager[psycopg.Connection]],
        predictor: TrainedPredictor | None,
        explainer: X.Explainer | None = None,
        timeout_ms: int = 2000,
        budget_s: float = BUDGET_S,
        max_candidates: int = MAX_CANDIDATES,
    ):
        # max_candidates: the public API screens at most 30 (its time budget); the collector CLI
        # and the evaluations, which have no request deadline, screen all of them
        self.max_candidates = max_candidates
        self.connect = connect
        self.predictor = predictor
        self.explainer = explainer
        self.timeout_ms = timeout_ms
        self.budget_s = budget_s

    def advise(
        self,
        queries: Sequence[tuple[str, float]],
        scale: str,
        schemas: list[str],
        inserts_per_hour: dict[str, float] | None = None,
        max_indexes: int = 3,
        explain: bool = True,
    ) -> dict[str, Any]:
        if self.predictor is None:
            raise ServiceError(503, "no_model", "no trained model is loaded")
        if scale not in S.SCALES or S.SCALES[scale].schema not in schemas:
            raise ServiceError(422, "unknown_scale", f"scale {scale!r} is not available")
        if not 1 <= len(queries) <= MAX_QUERIES:
            raise ServiceError(422, "too_many_queries", f"send 1 to {MAX_QUERIES} queries")
        inserts = dict(inserts_per_hour or {})
        unknown = set(inserts) - BENCH_TABLES
        if unknown:
            raise ServiceError(422, "unknown_table", f"unknown table: {sorted(unknown)[0]}")
        schema = S.SCALES[scale].schema
        workload = []
        for i, (text, per_hour) in enumerate(queries, 1):
            try:
                checked = check_sql(text, schema, BENCH_TABLES)
            except UnsafeSQL as exc:
                raise ServiceError(422, exc.code, f"Q{i}: {exc.message}") from None
            workload.append(WorkloadQuery(f"Q{i}", checked.sql, float(per_hour)))
        return self.advise_workload(
            Workload(tuple(workload), inserts), scale, max_indexes=max_indexes, explain=explain
        )

    def advise_workload(
        self,
        wl: Workload,
        scale: str,
        max_indexes: int = 3,
        explain: bool = True,
        generic: bool = False,
        with_candidates: bool = False,
    ) -> dict[str, Any]:
        """The advice itself, for a workload whose SQL has already passed the guard.

        `generic`: the SQL has `$n` placeholders (a collected workload) and is planned with
        `EXPLAIN (GENERIC_PLAN)`. `with_candidates`: also return the chosen `Candidate` objects
        under `"_candidates"` (for building them in the sandbox; not JSON).
        """
        if self.predictor is None:
            raise ServiceError(503, "no_model", "no trained model is loaded")
        schema = S.SCALES[scale].schema
        workload = wl.queries
        started = time.perf_counter()
        deadline = started + self.budget_s
        try:
            with (
                self.connect() as conn,
                Screener(conn, schema, self.predictor, self.timeout_ms, generic=generic) as scr,
            ):

                def evaluate(qs: dict[str, str], cands: Sequence[Candidate] = ()) -> Evaluation:
                    if time.perf_counter() > deadline:
                        raise _OverBudget
                    return scr.evaluate(qs, cands)

                catalog = read_catalog(conn, schema)
                base = evaluate(wl.sql)
                pool = candidates_for_workload({q: p.plan for q, p in base.plans.items()}, catalog)
                ranked = sorted(pool, key=lambda c: (-len(pool[c]), c.label))
                cands = ranked[: self.max_candidates]
                sel = greedy(
                    evaluate,
                    wl,
                    cands,
                    lambda c: write_us_per_row(c.table) / 1000,
                    max_indexes=max(1, min(max_indexes, MAX_INDEXES)),
                )
                explains = scr.explains
        except _OverBudget:
            raise ServiceError(
                422, "too_complex", f"advice took over {self.budget_s:.0f} s; send fewer queries"
            ) from None
        except PoolTimeout:
            raise ServiceError(503, "busy", "the advisor is busy; try again shortly") from None
        except ScreenError as exc:
            raise ServiceError(422, "explain_error", str(exc)[:300]) from None
        except psycopg.OperationalError:
            raise ServiceError(503, "database_unavailable", "database unavailable") from None
        seconds = time.perf_counter() - started

        result = self._result(wl, base, sel, len(pool), scale, schema)
        result["screening"] = {"explains": explains, "seconds": round(seconds, 2)}
        if explain:
            facts = result.pop("_facts")
            result["explanation"] = (
                self.explainer.explain(facts)
                if self.explainer
                else {"text": X.template(facts), "source": "template", "reason": "disabled"}
            )
        else:
            result.pop("_facts")
        if with_candidates:
            result["_candidates"] = list(sel.chosen)
        logger.info(
            "advise queries=%s scale=%s chosen=%d candidates=%d explains=%d seconds=%.2f",
            ",".join(sql_hash(q.sql) for q in workload),
            scale,
            len(sel.chosen),
            len(pool),
            explains,
            seconds,
        )
        return result

    def _result(self, wl, base, sel, considered, scale, schema) -> dict[str, Any]:
        steps = {s.candidate: s for s in sel.steps}
        queries_out = []
        for q in wl.queries:
            before, after = base.plans[q.qid], sel.plans_after.get(q.qid, base.plans[q.qid])
            queries_out.append(
                {
                    "id": q.qid,
                    "per_hour": q.per_hour,
                    "predicted_ms_before": sig(before.predicted_ms),
                    "predicted_ms_after": sig(after.predicted_ms),
                    "operators_before": X.plan_operators(before.plan),
                    "operators_after": X.plan_operators(after.plan),
                    "uses": sorted(c.label for c in after.used),
                }
            )
        indexes, facts = [], []
        for c in sel.chosen:
            step = steps.get(c)
            users = [q for q in queries_out if c.label in q["uses"]]
            us = write_us_per_row(c.table)
            rate = wl.inserts_per_hour.get(c.table, 0.0)
            gain = step.read_gain_ms_per_hour if step else None
            break_even = gain / (us / 1000) if gain and gain > 0 and us > 0 else None
            size = step.size_bytes if step else None
            ddl = c.ddl(schema, c.name).as_string(None)
            indexes.append(
                {
                    "index": c.label,
                    "statement": ddl,
                    "size_mb": sig(size / 2**20) if size else None,
                    "queries": [q["id"] for q in users],
                    "read_gain_ms_per_hour": sig(gain) if gain is not None else None,
                    "write_us_per_row": us,
                    "write_ms_per_hour": sig(rate * us / 1000),
                    "break_even_inserts_per_hour": sig(break_even) if break_even else None,
                }
            )
            facts.append(
                X.index_facts(
                    label=c.label,
                    ddl=ddl,
                    status="predicted",
                    size_mb=size / 2**20 if size else None,
                    queries=[
                        {
                            "query": q["id"],
                            "ms_before": q["predicted_ms_before"],
                            "ms_after": q["predicted_ms_after"],
                            "operators_before": q["operators_before"],
                            "operators_after": q["operators_after"],
                        }
                        for q in users
                        if q["predicted_ms_before"] is not None
                        and q["predicted_ms_after"] is not None
                    ],
                    write_us_per_row=us,
                    inserts_per_hour=rate or None,
                    read_gain_ms_per_hour=gain,
                    break_even_inserts_per_hour=break_even,
                )
            )
        rejected: dict[str, int] = {}
        for why in sel.rejected.values():
            key = why.split(":")[0].split("(")[0].strip()
            rejected[key] = rejected.get(key, 0) + 1
        return {
            "status": "predicted",
            "note": "Predicted from hypothetical indexes (HypoPG) and the latency model; nothing "
            "was executed or built. Verify in a sandbox before creating indexes in production.",
            "scale": scale,
            "queries": queries_out,
            "recommended": indexes,
            "workload": {
                "read_ms_per_hour_before": sig(sel.before_ms_per_hour),
                "read_ms_per_hour_after": sig(sel.after_read_ms_per_hour),
                "write_ms_per_hour": sig(sel.after_write_ms_per_hour),
                "net_ms_per_hour_saved": sig(sel.net_ms_per_hour),
            },
            "candidates_considered": considered,
            "not_chosen": rejected,
            "_facts": X.recommendation_facts(
                facts, workload_queries=len(wl.queries), considered=considered
            ),
        }


class AdvisorPool:
    """Pooled connections as the advisor role; opened on first use, reset on every return."""

    def __init__(self, settings: Settings, size: int = 2):
        self.settings = settings
        self.pool = ConnectionPool(
            kwargs=settings.advisor_conninfo(),
            min_size=1,
            max_size=size,
            open=False,
            reset=reset,  # no hypothetical index survives into the next request
            name="querycast-advisor",
        )
        self._opened = False

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        if not self._opened:
            self.pool.open(wait=False)
            self._opened = True
        with self.pool.connection(timeout=self.settings.pool_timeout_s) as conn:
            yield conn

    def close(self) -> None:
        if self._opened:
            self.pool.close()
