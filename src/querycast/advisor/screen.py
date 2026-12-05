"""Screening: what would the plan (and the predicted latency) be if this index existed?

HypoPG creates *hypothetical* indexes: entries the planner sees but that are never built, so
`EXPLAIN` shows the plan as if the index existed, in milliseconds instead of minutes, and nothing
is written to disk. We then run the Stage 2 latency model on both plans, so the advisor reasons in
predicted milliseconds rather than abstract cost units. The predictor's accuracy on these plans
is measured in the Stage 4 evaluation (sandbox), not assumed.

Safety (this runs against a target database):
- the `querycast_advisor` role: SELECT on benchmark data, and the only non-admin role allowed
  to call HypoPG (see docker/postgres/initdb/40-advisor-role.sh);
- one READ ONLY transaction, always rolled back, with a statement timeout;
- `hypopg_reset()` before and after: hypothetical indexes belong to the database *session*, not
  the transaction, so a rollback alone doesn't remove them, and a pooled connection would
  carry them into the next request;
- index statements are built with `psycopg.sql` from catalog-checked names (see candidates.py).
"""

import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from querycast.advisor.candidates import Candidate, walk
from querycast.data import spec as S
from querycast.predictor.model import TrainedPredictor
from querycast.service.guard import (
    EXPLAIN_PREFIX,
    GENERIC_EXPLAIN_PREFIX,
    UnsafeSQL,
    verify_explain,
)


class ScreenError(RuntimeError):
    pass


@dataclass(frozen=True)
class PlanEval:
    """One query's plan under one set of (hypothetical) indexes."""

    cost: float
    predicted_ms: float | None
    used: frozenset[Candidate]  # which of the hypothetical indexes the plan uses
    plan: dict[str, Any]


@dataclass(frozen=True)
class Evaluation:
    plans: dict[str, PlanEval]  # query id -> plan with the indexes
    sizes: dict[Candidate, int]  # HypoPG's size estimate (bytes) per hypothetical index
    failed: dict[Candidate, str]  # candidates HypoPG refused, with the reason


def index_names_used(plan_doc: dict[str, Any]) -> set[str]:
    return {n["Index Name"] for n in walk(plan_doc["Plan"]) if "Index Name" in n}


def relations(plan_doc: dict[str, Any]) -> set[str]:
    return {n["Relation Name"] for n in walk(plan_doc["Plan"]) if "Relation Name" in n}


class Screener:
    """Plans queries with and without hypothetical indexes, on one connection.

    Use as a context manager; everything happens in one READ ONLY transaction that is rolled back,
    and hypothetical indexes are reset on entry and exit.
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        schema: str,
        predictor: TrainedPredictor | None = None,
        timeout_ms: int = 2000,
        generic: bool = False,
    ):
        self.conn = conn
        # generic: plan `$n` placeholders without values (collected workloads; see collect.py)
        self.generic = generic
        self.prefix = GENERIC_EXPLAIN_PREFIX if generic else EXPLAIN_PREFIX
        self.schema = S.check_schema_name(schema)
        self.predictor = predictor
        self.timeout_ms = int(timeout_ms)
        self.explains = 0
        self.seconds = 0.0

    def __enter__(self) -> "Screener":
        if self.conn.autocommit:
            raise ScreenError("the screening connection must not be in autocommit mode")
        self.conn.rollback()
        self.conn.execute("SET TRANSACTION READ ONLY")
        self.conn.execute(
            sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(self.schema))
        )
        self.conn.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(self.timeout_ms))
        self.conn.execute("SET LOCAL TimeZone = 'UTC'")  # as in data collection
        self.conn.execute("SELECT public.hypopg_reset()")
        return self

    def __exit__(self, *exc: object) -> None:
        reset(self.conn)

    def _cursor(self) -> psycopg.Cursor:
        # Binary cursor = extended protocol = one statement only. Generic plans need the simple
        # protocol (see guard.verify_explain); there the parse below proves it is one statement.
        return psycopg.ClientCursor(self.conn) if self.generic else self.conn.cursor(binary=True)

    def explain(self, text: str) -> dict[str, Any]:
        """Plain EXPLAIN (never ANALYZE) of one statement, never executed."""
        if self.generic:
            try:
                verify_explain(self.prefix + text)
            except UnsafeSQL as exc:
                raise ScreenError(exc.message) from None
        started = time.perf_counter()
        try:
            with self.conn.transaction():  # a savepoint: an error doesn't end the session
                doc = self._cursor().execute(self.prefix + text).fetchone()[0][0]
        except psycopg.Error as exc:
            raise ScreenError(f"EXPLAIN failed: {type(exc).__name__}") from None
        finally:
            self.explains += 1
            self.seconds += time.perf_counter() - started
        unknown = relations(doc) - set(_bench_tables())
        if unknown:
            raise ScreenError(f"plan reads relations outside the benchmark: {sorted(unknown)}")
        return doc

    @contextmanager
    def hypothetical(
        self, candidates: Sequence[Candidate]
    ) -> Iterator[tuple[dict[str, Candidate], dict[Candidate, int], dict[Candidate, str]]]:
        """Create hypothetical indexes for the block, then remove exactly those."""
        created: dict[str, Candidate] = {}
        oids: list[int] = []
        sizes: dict[Candidate, int] = {}
        failed: dict[Candidate, str] = {}
        try:
            for cand in candidates:
                ddl = cand.ddl(self.schema).as_string(self.conn)
                try:
                    with self.conn.transaction():
                        oid, name = self.conn.execute(
                            "SELECT indexrelid, indexname FROM public.hypopg_create_index(%s)",
                            (ddl,),
                        ).fetchone()
                        size = self.conn.execute(
                            "SELECT public.hypopg_relation_size(%s)", (oid,)
                        ).fetchone()[0]
                except psycopg.Error as exc:
                    failed[cand] = (exc.diag.message_primary or type(exc).__name__)[:200]
                    continue
                created[name] = cand
                oids.append(oid)
                sizes[cand] = int(size)
            yield created, sizes, failed
        finally:
            for oid in oids:
                with self.conn.transaction():
                    self.conn.execute("SELECT public.hypopg_drop_index(%s)", (oid,))

    def evaluate(
        self, queries: Mapping[str, str], candidates: Sequence[Candidate] = ()
    ) -> Evaluation:
        """Plan every query with the given hypothetical indexes in place (none = as it is)."""
        with self.hypothetical(candidates) as (created, sizes, failed):
            docs = {qid: self.explain(text) for qid, text in queries.items()}
        predicted = self._predict(list(docs.values()))
        plans = {
            qid: PlanEval(
                cost=float(doc["Plan"]["Total Cost"]),
                predicted_ms=ms,
                used=frozenset(created[n] for n in index_names_used(doc) if n in created),
                plan=doc,
            )
            for (qid, doc), ms in zip(docs.items(), predicted, strict=True)
        }
        return Evaluation(plans, sizes, failed)

    def _predict(self, docs: list[dict[str, Any]]) -> list[float | None]:
        if self.predictor is None or not docs:
            return [None] * len(docs)
        return [p["predicted_ms"] for p in self.predictor.predict_ms(docs)]


def reset(conn: psycopg.Connection) -> None:
    """Remove every hypothetical index of this session and end any transaction.

    Also the connection pool's `reset` hook, so a pooled connection never carries hypothetical
    indexes into another request. If even this fails, the error propagates and the pool
    discards the connection.
    """
    if conn.closed:
        return
    conn.rollback()
    conn.execute("SELECT public.hypopg_reset()")
    leftover = conn.execute("SELECT count(*) FROM public.hypopg()").fetchone()[0]
    conn.rollback()
    if leftover:
        raise ScreenError(f"{leftover} hypothetical indexes survived a reset")


def _bench_tables() -> tuple[str, ...]:
    from querycast.data.schema import TABLES

    return tuple(TABLES)
