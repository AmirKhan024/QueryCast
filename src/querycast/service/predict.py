"""The prediction pipeline: guarded SQL -> plain EXPLAIN -> features -> model -> risk flags.

Safety layers around the database call (the guard in `guard.py` is layer 1):
2. Plain `EXPLAIN` only: the query is planned, never executed (no ANALYZE, ever).
3. The API's own role: SELECT on the benchmark schemas only, read-only by default, at most 10
   connections, short lock/idle timeouts (docker/postgres/initdb/30-api-role.sh).
4. `SET TRANSACTION READ ONLY` + a short `statement_timeout`, inside a transaction that is
   always rolled back, so not even session settings survive the request.
5. The EXPLAIN goes through a binary cursor, which forces the extended query protocol: the
   server then refuses more than one statement on its own. (A default psycopg cursor without
   parameters uses the simple protocol, which happily runs `SELECT 1; DROP ...`: tested.)
6. The plan is checked afterwards: every relation must be in the requested benchmark schema
   (the authoritative answer to "what did this query touch?").
7. The connection pool caps how many EXPLAINs run at once.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool, PoolTimeout

from querycast.config import Settings
from querycast.data import spec as S
from querycast.data.schema import TABLES
from querycast.predictor import metrics as M
from querycast.predictor import risk
from querycast.predictor.features import FEATURE_NAMES, plan_features
from querycast.predictor.model import TrainedPredictor
from querycast.service.guard import ALLOWED_FUNCTIONS, UnsafeSQL, check_sql, explain_sql
from querycast.workload.fingerprint import PLAN_SETTINGS, plan_mismatches

logger = logging.getLogger("querycast.service")
BENCH_TABLES = frozenset(TABLES)
MAX_PLAN_NODES_SHOWN = 200


class ServiceError(Exception):
    """A request that can't be served. `status` is the HTTP status the API should return."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Explainer(Protocol):
    def explain(self, text: str, schema: str) -> dict[str, Any]: ...
    def available_schemas(self) -> list[str]: ...
    def server_settings(self) -> tuple[str, dict[str, str]]: ...


class PostgresExplainer:
    """Runs the EXPLAIN as the API's least-privilege role, through a small connection pool."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.pool = ConnectionPool(
            kwargs=settings.api_conninfo(),
            min_size=1,
            max_size=settings.pool_size,
            open=False,
            name="querycast-api",
        )

    def open(self) -> None:
        self.pool.open(wait=False)

    def close(self) -> None:
        self.pool.close()

    def available_schemas(self) -> list[str]:
        """Benchmark schemas that finished loading (their qc_meta table exists)."""
        names = [S.SCALES[n].schema for n in S.SCALES]
        with self.pool.connection(timeout=self.settings.pool_timeout_s) as conn:
            rows = conn.execute(
                "SELECT s FROM unnest(%s::text[]) AS s WHERE to_regclass(s || '.qc_meta') IS NOT "
                "NULL",
                (names,),
            ).fetchall()
            conn.rollback()
        found = {r[0] for r in rows}
        return [n for n in names if n in found]

    def server_settings(self) -> tuple[str, dict[str, str]]:
        """(server version, plan-relevant settings) of the database we plan against."""
        with self.pool.connection(timeout=self.settings.pool_timeout_s) as conn:
            version = conn.execute("SHOW server_version").fetchone()[0]
            rows = conn.execute(
                "SELECT name, current_setting(name) FROM pg_settings WHERE name = ANY(%s)",
                (list(PLAN_SETTINGS),),
            ).fetchall()
            conn.rollback()
        return version, dict(rows)

    def explain(self, text: str, schema: str) -> dict[str, Any]:
        S.check_schema_name(schema)
        timeout = int(self.settings.explain_timeout_ms)
        try:
            with (
                self.pool.connection(timeout=self.settings.pool_timeout_s) as conn,
                conn.transaction(force_rollback=True),
            ):
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
                conn.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(timeout))
                conn.execute("SET LOCAL TimeZone = 'UTC'")  # as in data collection
                # binary=True: extended protocol = one statement per call (layer 5 above).
                return conn.cursor(binary=True).execute(text).fetchone()[0][0]
        except PoolTimeout:
            raise ServiceError(503, "busy", "the service is busy; try again shortly") from None
        except psycopg.errors.QueryCanceled:
            raise ServiceError(
                422, "explain_timeout", f"planning took longer than {timeout} ms"
            ) from None
        except psycopg.OperationalError:
            raise ServiceError(503, "database_unavailable", "database unavailable") from None
        except psycopg.Error as exc:
            # Errors in the user's own query (unknown column, type mismatch...): only the
            # primary message, which describes their SQL, never connection details.
            message = (exc.diag.message_primary or type(exc).__name__)[:300]
            raise ServiceError(422, "explain_error", message) from None


def walk(node: dict[str, Any]):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def check_plan(doc: dict[str, Any], schema: str) -> None:
    """Defense in depth: everything the planner touched must be in the requested schema."""
    for node in walk(doc["Plan"]):
        if "Relation Name" in node and node.get("Schema") != schema:
            raise ServiceError(422, "table_not_allowed", "query touches a table outside the demo")
        fn = node.get("Function Name")
        if fn is not None and fn.lower() not in ALLOWED_FUNCTIONS:
            raise ServiceError(422, "function_not_allowed", f"function {fn}() is not allowed")


def compact_plan(node: dict[str, Any], budget: list[int]) -> dict[str, Any] | None:
    """The plan tree as shown in the UI: estimates only (nothing was executed)."""
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    out = {
        "node": node.get("Node Type"),
        "relation": node.get("Relation Name"),
        "index": node.get("Index Name"),
        "join_type": node.get("Join Type"),
        "strategy": node.get("Strategy"),
        "est_rows": node.get("Plan Rows"),
        "total_cost": node.get("Total Cost"),
    }
    children = [compact_plan(c, budget) for c in node.get("Plans", [])]
    out = {k: v for k, v in out.items() if v is not None}
    out["children"] = [c for c in children if c is not None]
    return out


def sig(value: float, digits: int = 4) -> float:
    """Round to significant digits: 0.0031234 ms and 31234.5 ms both keep their precision."""
    return float(f"{value:.{digits}g}")


def sql_hash(text: str) -> str:
    """Logs carry this instead of the SQL (queries can hold personal data in literals)."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


@dataclass
class PredictionService:
    """Predictions mean "latency on the reference server" (where the labels were measured).

    The database we EXPLAIN against may run on other hardware (the demo serves from a smaller
    server than it measured on). That's fine as long as it produces the same plans: same data,
    statistics and plan settings. `check_server` compares the settings; `plan_mismatches` is
    None until checked, [] when they match.
    """

    explainer: Explainer
    predictor: TrainedPredictor | None
    plan_mismatches: list[str] | None = None

    @property
    def reference(self) -> dict[str, Any] | None:
        return self.predictor.meta.get("reference_server") if self.predictor else None

    @property
    def reference_description(self) -> str | None:
        return self.reference.get("description") if self.reference else None

    @property
    def plans_match_reference(self) -> bool:
        return self.plan_mismatches == []

    def check_server(self) -> None:
        if self.reference is None:
            self.plan_mismatches = ["the model does not record its reference server"]
            return
        version, settings = self.explainer.server_settings()
        self.plan_mismatches = plan_mismatches(self.reference, version, settings)
        if self.plan_mismatches:
            logger.warning("plans may differ from the reference server: %s", self.plan_mismatches)

    def info(self) -> dict[str, Any]:
        meta = self.predictor.meta if self.predictor else {}
        return {
            "model_id": meta.get("model_id"),
            "trained_at": meta.get("trained_at"),
            "train_rows": meta.get("train_rows"),
            "interval_factor": round(self.predictor.interval_factor, 3) if self.predictor else None,
            "headline_q_error": (meta.get("eval_summary") or {})
            .get("generated_to_handwritten", {})
            .get("gbm"),
            "reference_server": self.reference_description,
            "plans_match_reference": self.plans_match_reference,
            "plan_setting_mismatches": self.plan_mismatches or [],
            "verdict_thresholds_ms": {"fast_below": M.FAST_MS, "slow_from": M.SLOW_MS},
        }

    def predict(self, text: str, scale: str, schemas: list[str]) -> dict[str, Any]:
        if self.predictor is None:
            raise ServiceError(503, "no_model", "no trained model is loaded")
        if scale not in S.SCALES or S.SCALES[scale].schema not in schemas:
            raise ServiceError(422, "unknown_scale", f"scale {scale!r} is not available")
        schema = S.SCALES[scale].schema
        try:
            checked = check_sql(text, schema, BENCH_TABLES)
        except UnsafeSQL as exc:
            raise ServiceError(422, exc.code, exc.message) from None

        started = time.perf_counter()
        doc = self.explainer.explain(explain_sql(checked), schema)
        explain_ms = (time.perf_counter() - started) * 1000
        check_plan(doc, schema)

        feats = plan_features(doc)
        x = np.array([[feats[n] for n in FEATURE_NAMES]])
        predicted = float(self.predictor.model.predict(x)[0])
        cost = float(doc["Plan"]["Total Cost"])
        baseline = float(self.predictor.baseline.predict(np.array([cost]))[0])
        node_types = {n["Node Type"] for n in walk(doc["Plan"])}
        risks, risk_factor = risk.assess(feats, node_types, self.predictor.meta.get("risk"))
        factor = max(self.predictor.interval_factor, risk_factor or 0.0)
        verdict = str(M.verdict(np.array([predicted]))[0])

        logger.info(
            "predict sql=%s scale=%s verdict=%s pred_ms=%.2f risks=%s explain_ms=%.1f",
            sql_hash(checked.sql),
            scale,
            verdict,
            predicted,
            ",".join(r.code for r in risks) or "-",
            explain_ms,
        )
        return {
            "predicted_ms": sig(predicted),
            "low_ms": sig(predicted / factor),
            "high_ms": sig(predicted * factor),
            "range_coverage": M.INTERVAL_COVERAGE,
            "verdict": verdict,
            "risks": [{"code": r.code, "message": r.message} for r in risks],
            "baseline_ms": sig(baseline),
            "optimizer_cost": cost,
            "scale": scale,
            "tables": sorted(checked.tables),
            "plan": compact_plan(doc["Plan"], [MAX_PLAN_NODES_SHOWN]),
            "model_id": self.predictor.meta.get("model_id"),
            "reference_server": self.reference_description,
            "plans_match_reference": self.plans_match_reference,
            "explain_ms": round(explain_ms, 1),
        }
