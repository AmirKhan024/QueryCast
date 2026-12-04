"""Verification: build the recommended indexes for real and *measure* what they change.

Only ever on a sandbox: a database we own, holding the same (synthetic) data as the target.
This module executes queries and creates/drops indexes, so it refuses to run unless the database
is flagged as a sandbox (`ALTER DATABASE … SET qc.sandbox = 'on'`, set by an admin and read on
the verifier's own connection; it protects against pointing the verifier at the wrong database
by mistake), and it only ever drops indexes with the advisor's own `qca_` prefix.

Reads, A/B on one build (proved in reports/stage-4-results/spike_ab.py):
    with:     BEGIN; SET LOCAL ROLE reader; SET TRANSACTION READ ONLY; EXPLAIN ANALYZE …; ROLLBACK
    without:  BEGIN; DROP INDEX qca_…; (same as above)                                  ; ROLLBACK
PostgreSQL DDL is transactional, so the rollback brings the index back instantly, no rebuild.
(`hypopg_hide_index` was tried first: it hides an index from EXPLAIN but not from EXPLAIN
ANALYZE.) The query itself runs as the read-only role in a READ ONLY transaction, as in Stage 1.
Rounds alternate the order (with/without, then without/with: "ABBA") so slow drift in the
machine's speed affects both arms equally. Each arm: warm median of runs 2..N (run 1 warms the
cache), Stage 1's timing method: `EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE TEXT)`.

Speedup = without / with, per round (paired). "Helped" = median ≥ 1.2×, the bootstrap 95%
confidence interval's lower end > 1, and at least 0.05 ms saved per execution (median). The
ratio thresholds were fixed before any results; the absolute floor was added after a test showed
a 20 µs query rated "1.4× faster" from noise alone (3 rounds), while measuring the method itself
showed no bias (15 rounds: plain 13.5 µs, after a DROP INDEX in the same transaction 14.0 µs).

Writes: a batch of rows sampled from the table (BERNOULLI, so not whole pages), with new keys
and timestamps after the newest row, inserted inside a transaction that is rolled back, with
and without the index (same DROP INDEX trick), a plain `VACUUM` after each round (removes the
dead heap rows of the rolled-back batch; ABBA order cancels what's left), and a full
`VACUUM (INDEX_CLEANUP ON)` at the end. Overhead per row = (with − without) / rows.
"""

import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import psycopg
from psycopg import sql

from querycast.advisor.candidates import INDEX_PREFIX, Candidate, walk
from querycast.data import spec as S

SANDBOX_SETTING = "qc.sandbox"
RUN = "EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE TEXT, FORMAT JSON) "
HELPED_RATIO = 1.2
MIN_SAVED_MS = 0.05  # below this, a difference is timer noise, not a speedup
# Time column of each table: inserted rows get timestamps after the newest one (append-only, as
# real event data arrives). Tables not listed keep the sampled values.
TIME_COLUMN = {
    "call_records": "started_at",
    "data_sessions": "started_at",
    "recharges": "recharged_at",
    "devices": "first_seen_at",
    "subscribers": "activated_at",
}


class SandboxError(RuntimeError):
    pass


@dataclass(frozen=True)
class VerifyConfig:
    rounds: int = 5
    runs_per_arm: int = 3  # run 1 warms the cache; the label is the median of runs 2..N
    slow_ms: float = 1000.0  # above this (first run), fewer rounds and runs (as in Stage 1)
    slow_rounds: int = 3
    slow_runs_per_arm: int = 2
    timeout_ms: int = 60_000
    write_rounds: int = 9
    batch_rows: int = 5000
    seed: int = 20261204


@dataclass
class ABResult:
    """One query, measured with vs without a set of indexes."""

    with_ms: list[float]
    without_ms: list[float]
    used: list[str]  # names of the measured indexes the "with" plan used
    with_shape: str
    without_shape: str
    censored_without: bool = False  # "without" hit the timeout (speedup is a lower bound)

    @property
    def ratios(self) -> list[float]:
        return [w / x for w, x in zip(self.without_ms, self.with_ms, strict=True)]

    @property
    def speedup(self) -> float:
        return statistics.median(self.ratios)

    def ci(self, seed: int = 0) -> tuple[float, float]:
        return bootstrap_ci(self.ratios, seed)

    @property
    def saved_ms(self) -> float:
        """Median time saved per execution (negative = slower with the indexes)."""
        return statistics.median(w - x for w, x in zip(self.without_ms, self.with_ms, strict=True))

    @property
    def helped(self) -> bool:
        return self.speedup >= HELPED_RATIO and self.ci()[0] > 1.0 and self.saved_ms >= MIN_SAVED_MS

    @property
    def regressed(self) -> bool:
        return (
            self.speedup <= 1 / HELPED_RATIO
            and self.ci()[1] < 1.0
            and -self.saved_ms >= MIN_SAVED_MS
        )

    def to_dict(self) -> dict[str, Any]:
        lo, hi = self.ci()
        return {
            "with_ms": [round(v, 4) for v in self.with_ms],
            "without_ms": [round(v, 4) for v in self.without_ms],
            "speedup": round(self.speedup, 3),
            "saved_ms": round(self.saved_ms, 4),
            "ci95": [round(lo, 3), round(hi, 3)],
            "helped": self.helped,
            "regressed": self.regressed,
            "used": self.used,
            "with_shape": self.with_shape,
            "without_shape": self.without_shape,
            "censored_without": self.censored_without,
        }


@dataclass
class WriteResult:
    table: str
    index: str
    batch_rows: int
    with_ms: list[float]
    without_ms: list[float]

    @property
    def per_row_us(self) -> list[float]:
        return [
            (w - x) * 1000 / self.batch_rows
            for w, x in zip(self.with_ms, self.without_ms, strict=True)
        ]

    @property
    def median_us(self) -> float:
        return statistics.median(self.per_row_us)

    def ci(self, seed: int = 0) -> tuple[float, float]:
        return bootstrap_ci(self.per_row_us, seed)

    @property
    def detectable(self) -> bool:
        """False = the overhead can't be told apart from zero with this many rounds."""
        return self.ci()[0] > 0

    def to_dict(self) -> dict[str, Any]:
        lo, hi = self.ci()
        return {
            "table": self.table,
            "index": self.index,
            "batch_rows": self.batch_rows,
            "per_row_us_median": round(self.median_us, 3),
            "per_row_us_ci95": [round(lo, 3), round(hi, 3)],
            "detectable": self.detectable,
            "with_ms": [round(v, 2) for v in self.with_ms],
            "without_ms": [round(v, 2) for v in self.without_ms],
        }


@dataclass
class BuiltIndex:
    candidate: Candidate
    name: str
    build_s: float
    size_bytes: int


def bootstrap_ci(values: Sequence[float], seed: int = 0, n: int = 2000) -> tuple[float, float]:
    """95% percentile bootstrap interval of the median (rounds are resampled with replacement)."""
    arr = np.asarray(values, dtype=float)
    if arr.size == 0:
        return (float("nan"), float("nan"))
    if arr.size == 1:
        return (float(arr[0]), float(arr[0]))
    rng = np.random.default_rng(seed)
    medians = np.median(rng.choice(arr, size=(n, arr.size), replace=True), axis=1)
    return (float(np.percentile(medians, 2.5)), float(np.percentile(medians, 97.5)))


def shape(plan: dict[str, Any]) -> str:
    return " > ".join(
        n["Node Type"] + (f"[{n['Index Name']}]" if "Index Name" in n else "") for n in walk(plan)
    )


def _check_managed(name: str) -> str:
    if not name.startswith(INDEX_PREFIX):
        raise SandboxError(f"refusing to touch index {name!r}: not created by the advisor")
    return name


class Sandbox:
    """Admin connection to a sandbox schema. Executes queries and builds indexes: sandbox only."""

    def __init__(self, conn: psycopg.Connection, schema: str, reader_role: str, cfg=None):
        if not conn.autocommit:
            raise SandboxError("the sandbox connection must be in autocommit mode")
        self.conn = conn
        self.schema = S.check_schema_name(schema)
        self.reader = reader_role
        self.cfg = cfg or VerifyConfig()
        flag = conn.execute("SELECT current_setting(%s, true)", (SANDBOX_SETTING,)).fetchone()[0]
        if flag != "on":
            raise SandboxError(
                f"database is not flagged as a sandbox ({SANDBOX_SETTING} = {flag!r}); "
                "verification executes queries and builds indexes, so it only runs on one"
            )
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        conn.execute("SET TimeZone = 'UTC'")
        conn.execute(sql.SQL("SET statement_timeout = {}").format(int(self.cfg.timeout_ms)))
        self.built: dict[Candidate, BuiltIndex] = {}

    # ------------------------------------------------------------------ indexes

    def managed_indexes(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = %s AND indexname LIKE %s",
            (self.schema, INDEX_PREFIX.replace("_", r"\_") + "%"),
        ).fetchall()
        return sorted(r[0] for r in rows)

    def drop_all(self) -> None:
        for name in self.managed_indexes():
            self._drop(name)
        self.built.clear()

    def _drop(self, name: str) -> None:
        self.conn.execute(
            sql.SQL("DROP INDEX IF EXISTS {}.{}").format(
                sql.Identifier(self.schema), sql.Identifier(_check_managed(name))
            )
        )

    def build(self, cand: Candidate) -> BuiltIndex:
        if cand in self.built:
            return self.built[cand]
        name = _check_managed(cand.name)
        started = time.perf_counter()
        self.conn.execute("SET maintenance_work_mem = '256MB'")
        self.conn.execute(cand.ddl(self.schema, name))
        took = time.perf_counter() - started
        size = self.conn.execute(
            "SELECT pg_relation_size(to_regclass(%s))",
            (sql.Identifier(self.schema, name).as_string(self.conn),),
        ).fetchone()[0]
        self.conn.execute("CHECKPOINT")  # flush the build's dirty pages before measuring
        built = BuiltIndex(cand, name, round(took, 3), int(size))
        self.built[cand] = built
        return built

    def remove(self, cand: Candidate) -> None:
        if cand in self.built:
            self._drop(self.built.pop(cand).name)

    # ------------------------------------------------------------------ reads

    def _arm(self, query: str, drop: Sequence[str], runs: int) -> tuple[float, dict, bool]:
        """One transaction: optional DROP INDEX, then `runs` timed runs as the read-only role."""
        conn = self.conn
        conn.execute("BEGIN")
        try:
            for name in drop:
                conn.execute(
                    sql.SQL("DROP INDEX {}.{}").format(
                        sql.Identifier(self.schema), sql.Identifier(_check_managed(name))
                    )
                )
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(self.reader)))
            conn.execute("SET TRANSACTION READ ONLY")
            ms: list[float] = []
            doc: dict[str, Any] = {}
            for _ in range(runs):
                try:
                    with conn.transaction():  # savepoint: a timeout doesn't end the arm
                        doc = conn.execute(RUN + query).fetchone()[0][0]
                except psycopg.errors.QueryCanceled:
                    return float(self.cfg.timeout_ms), doc, True
                ms.append(float(doc["Execution Time"]))
        finally:
            conn.execute("ROLLBACK")
        label = statistics.median(ms[1:]) if len(ms) > 1 else ms[0]
        return label, doc, False

    def measure_reads(self, query: str, drop: Sequence[str]) -> ABResult:
        """`query` with all current indexes vs without the indexes named in `drop`."""
        cfg = self.cfg
        rounds, runs = cfg.rounds, cfg.runs_per_arm
        with_ms: list[float] = []
        without_ms: list[float] = []
        with_doc: dict[str, Any] = {}
        without_doc: dict[str, Any] = {}
        censored = False
        r = 0
        while r < rounds:
            order = ("with", "without") if r % 2 == 0 else ("without", "with")
            for arm in order:
                if arm == "with":
                    ms, with_doc, cens = self._arm(query, (), runs)
                    if cens:
                        raise SandboxError("query timed out even with the indexes")
                    with_ms.append(ms)
                else:
                    ms, doc, cens = self._arm(query, drop, runs)
                    without_doc = doc or without_doc
                    censored = censored or cens
                    without_ms.append(ms)
            if r == 0 and max(with_ms[0], without_ms[0]) > cfg.slow_ms:
                rounds, runs = min(rounds, cfg.slow_rounds), min(runs, cfg.slow_runs_per_arm)
            r += 1
        used_names = {n["Index Name"] for n in walk(with_doc.get("Plan", {})) if "Index Name" in n}
        return ABResult(
            with_ms=with_ms,
            without_ms=without_ms,
            used=sorted(used_names & set(drop)),
            with_shape=shape(with_doc["Plan"]) if with_doc else "",
            without_shape=shape(without_doc["Plan"]) if without_doc else "(timed out)",
            censored_without=censored,
        )

    # ------------------------------------------------------------------ writes

    def _prepare_batch(self, table: str) -> tuple[str, int]:
        """An unlogged copy of up to `batch_rows` sampled rows with new keys and later timestamps.

        Small tables (dimension tables at small scales) give a smaller batch: all their rows.
        """
        cols = [
            r[0]
            for r in self.conn.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
                "AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
                (sql.Identifier(self.schema, table).as_string(self.conn),),
            )
        ]
        pk, unique_text = self._keys(table)
        batch = f"qca_batch_{table}"
        n = sql.SQL("row_number() OVER ()")
        exprs = []
        for c in cols:
            ident = sql.Identifier(c)
            if c == pk:
                expr = sql.SQL("(SELECT max({c}) FROM {t}) + {n}").format(
                    c=ident, t=sql.Identifier(table), n=n
                )
            elif c == TIME_COLUMN.get(table):
                expr = sql.SQL("(SELECT max({c}) FROM {t}) + {n} * interval '50 ms'").format(
                    c=ident, t=sql.Identifier(table), n=n
                )
            elif c in unique_text:
                expr = sql.SQL("{c} || '#' || {n}").format(c=sql.Identifier("smp", c), n=n)
            else:
                expr = sql.Identifier("smp", c)
            exprs.append(sql.SQL("{} AS {}").format(expr, ident))
        rows = self.conn.execute(
            "SELECT reltuples FROM pg_class WHERE oid = to_regclass(%s)",
            (sql.Identifier(self.schema, table).as_string(self.conn),),
        ).fetchone()[0]
        k = max(1, min(self.cfg.batch_rows, int(rows)))
        pct = min(100.0, 100.0 * k * 3 / max(float(rows), 1.0))
        self.conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(batch)))
        self.conn.execute(
            sql.SQL(
                "CREATE UNLOGGED TABLE {b} AS SELECT {exprs} FROM (SELECT * FROM {t} "
                "TABLESAMPLE BERNOULLI ({pct}) REPEATABLE ({seed}) LIMIT {k}) smp"
            ).format(
                b=sql.Identifier(batch),
                exprs=sql.SQL(", ").join(exprs),
                t=sql.Identifier(table),
                pct=sql.Literal(pct),
                seed=sql.Literal(self.cfg.seed),
                k=sql.Literal(k),
            )
        )
        got = self.conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(batch)))
        n = got.fetchone()[0]
        if n < k:
            raise SandboxError(f"could not sample {k} rows from {table} (got {n})")
        return batch, n

    def _keys(self, table: str) -> tuple[str | None, set[str]]:
        rows = self.conn.execute(
            """
            SELECT ix.indisprimary, a.attname, format_type(a.atttypid, a.atttypmod)
            FROM pg_index ix
            JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = ANY (ix.indkey)
            WHERE ix.indrelid = to_regclass(%s) AND ix.indisunique AND ix.indnatts = 1
            """,
            (sql.Identifier(self.schema, table).as_string(self.conn),),
        ).fetchall()
        pk = next((name for primary, name, _ in rows if primary), None)
        unique_text = {name for primary, name, typ in rows if not primary and typ == "text"}
        other = {name for primary, name, typ in rows if not primary and typ != "text"}
        if other:
            raise SandboxError(f"{table}: unique non-text columns {sorted(other)} not supported")
        return pk, unique_text

    def _insert_arm(self, table: str, batch: str, drop: Sequence[str]) -> float:
        conn = self.conn
        conn.execute("BEGIN")
        try:
            for name in drop:
                conn.execute(
                    sql.SQL("DROP INDEX {}.{}").format(
                        sql.Identifier(self.schema), sql.Identifier(_check_managed(name))
                    )
                )
            doc = conn.execute(
                sql.SQL(
                    "EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) INSERT INTO {} SELECT * FROM {}"
                ).format(sql.Identifier(table), sql.Identifier(batch))
            ).fetchone()[0][0]
        finally:
            conn.execute("ROLLBACK")
        return float(doc["Execution Time"])

    def measure_writes(self, cand: Candidate) -> WriteResult:
        built = self.build(cand)
        batch, n_rows = self._prepare_batch(cand.table)
        vacuum = sql.SQL("VACUUM {}").format(sql.Identifier(cand.table))
        full = sql.SQL("VACUUM (INDEX_CLEANUP ON) {}").format(sql.Identifier(cand.table))
        with_ms: list[float] = []
        without_ms: list[float] = []
        try:
            self.conn.execute(vacuum)
            for r in range(self.cfg.write_rounds):
                order = ("with", "without") if r % 2 == 0 else ("without", "with")
                for arm in order:
                    if arm == "with":
                        with_ms.append(self._insert_arm(cand.table, batch, ()))
                    else:
                        without_ms.append(self._insert_arm(cand.table, batch, (built.name,)))
                self.conn.execute(vacuum)
        finally:
            self.conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(batch)))
            self.conn.execute(full)
        return WriteResult(cand.table, built.name, n_rows, with_ms, without_ms)


@dataclass
class SetVerification:
    """The chosen indexes measured together, plus each index's own contribution."""

    built: list[BuiltIndex]
    queries: dict[str, ABResult]  # all indexes vs none, every workload query
    leave_one_out: dict[str, dict[str, ABResult]] = field(default_factory=dict)  # index -> qid ->
    writes: dict[str, WriteResult] = field(default_factory=dict)  # index name -> result


def verify_set(
    box: Sandbox,
    queries: dict[str, str],
    chosen: Sequence[Candidate],
    measure_writes: bool = True,
) -> SetVerification:
    """Build `chosen`, measure every query with all of them vs none, then each index's own share
    (with all vs all but that one) on the queries whose plan used it, then its insert overhead."""
    built = [box.build(c) for c in chosen]
    names = [b.name for b in built]
    per_query = {qid: box.measure_reads(text, names) for qid, text in queries.items()}
    loo: dict[str, dict[str, ABResult]] = {}
    for b in built:
        users = [q for q, res in per_query.items() if b.name in res.used]
        if len(built) == 1:
            loo[b.name] = {q: per_query[q] for q in users}
        else:
            loo[b.name] = {q: box.measure_reads(queries[q], [b.name]) for q in users}
    writes = {b.name: box.measure_writes(b.candidate) for b in built} if measure_writes else {}
    return SetVerification(built, per_query, loo, writes)
