"""Measurement runner: turns the query workload into a labelled dataset.

For every (scale, index configuration, query):
  1. `EXPLAIN (FORMAT JSON)`: the plan and the optimizer's cost estimate. This is exactly what the
     product will see later, because the product never executes user queries.
  2. Timed runs with `EXPLAIN (ANALYZE, BUFFERS, TIMING OFF)`: Postgres executes the query and
     reports its real execution time and how many pages came from memory vs disk. TIMING OFF skips
     per-node clocks, which would otherwise slow the query down and distort the measurement.
  3. The label is the median of the *warm* runs (runs 2..N). Run 1 is kept separately with its
     buffer counts, so the cache state is measured rather than assumed.

Timed runs use the **read-only role**: even a buggy template cannot change data.
Executing queries at all is only acceptable because this is our own benchmark database.
"""

import json
import logging
import statistics
import time
import zlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import psycopg
from psycopg import sql

from querycast.config import Settings
from querycast.data import spec as S
from querycast.data.load import read_meta
from querycast.data.schema import INDEX_CONFIGS, apply_index_config
from querycast.workload.fingerprint import collect_fingerprint
from querycast.workload.templates import Query, WorkloadContext, build_queries

logger = logging.getLogger("querycast.workload")

# Bump when the dataset's columns or their meaning change.
DATASET_VERSION = "1"


@dataclass
class CollectConfig:
    scales: list[str]
    index_configs: list[str] = field(default_factory=lambda: list(INDEX_CONFIGS))
    per_template: int = 8
    runs: int = 5
    timeout_ms: int = 30_000
    # If the first run is slower than this, do only 2 more runs (keeps big scales affordable).
    slow_ms: float = 5_000
    seed: int = S.DEFAULT_SEED  # picks query parameters
    template_ids: list[str] | None = None
    # scale name -> schema to read from (tests use throwaway schemas). Defaults to bench_<scale>.
    schemas: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------- plan helpers (pure, unit-tested)


def plan_shape(node: dict[str, Any]) -> str:
    """Compact description of a plan tree: node types plus the relation or index each touches."""
    target = node.get("Index Name") or node.get("Relation Name") or ""
    label = f"{node['Node Type']}({target})" if target else node["Node Type"]
    children = node.get("Plans", [])
    if not children:
        return label
    return f"{label}[{','.join(plan_shape(c) for c in children)}]"


def analyze_summary(result: dict[str, Any]) -> dict[str, Any]:
    """The numbers we keep from one EXPLAIN ANALYZE run (root node counts include children)."""
    plan = result["Plan"]
    jit = result.get("JIT", {}).get("Timing", {})
    total_jit = jit.get("Total") if isinstance(jit, dict) else None
    return {
        "execution_ms": float(result["Execution Time"]),
        "planning_ms": float(result.get("Planning Time", 0.0)),
        "actual_rows": float(plan.get("Actual Rows", 0.0)),
        "shared_hit": int(plan.get("Shared Hit Blocks", 0)),
        "shared_read": int(plan.get("Shared Read Blocks", 0)),
        "temp_written": int(plan.get("Temp Written Blocks", 0)),
        "jit_ms": float(total_jit) if total_jit is not None else None,
    }


def warm_median(runs_ms: list[float]) -> float | None:
    """Median of runs 2..N; with a single run, that run."""
    if not runs_ms:
        return None
    warm = runs_ms[1:] or runs_ms
    return float(statistics.median(warm))


# ---------------------------------------------------------------- measuring one query


def measure(conn: psycopg.Connection, query_sql: str, runs: int, slow_ms: float) -> dict[str, Any]:
    """EXPLAIN + timed runs for one query. `conn`: autocommit, search_path + timeout already set."""
    out: dict[str, Any] = {"status": "ok", "error": None}
    try:
        plan_doc = conn.execute("EXPLAIN (FORMAT JSON) " + query_sql).fetchone()[0][0]
    except psycopg.errors.QueryCanceled:
        return {**out, "status": "timeout", "plan_json": None}
    except psycopg.Error as exc:
        return {**out, "status": "error", "error": type(exc).__name__, "plan_json": None}

    root = plan_doc["Plan"]
    out.update(
        plan_json=json.dumps(plan_doc),
        plan_shape=plan_shape(root),
        plan_node_type=root["Node Type"],
        est_startup_cost=float(root["Startup Cost"]),
        est_total_cost=float(root["Total Cost"]),
        est_rows=float(root["Plan Rows"]),
        est_width=int(root["Plan Width"]),
    )

    summaries: list[dict[str, Any]] = []
    last_doc: dict[str, Any] | None = None
    target_runs = runs
    analyze = "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) " + query_sql
    while len(summaries) < target_runs:
        try:
            last_doc = conn.execute(analyze).fetchone()[0][0]
        except psycopg.errors.QueryCanceled:
            out["status"] = "timeout"
            break
        except psycopg.Error as exc:
            out.update(status="error", error=type(exc).__name__)
            break
        summaries.append(analyze_summary(last_doc))
        if len(summaries) == 1 and summaries[0]["execution_ms"] > slow_ms:
            target_runs = min(runs, 3)

    runs_ms = [s["execution_ms"] for s in summaries]
    first = summaries[0] if summaries else {}
    last = summaries[-1] if summaries else {}
    out.update(
        n_runs=len(runs_ms),
        runs_ms=runs_ms,
        first_ms=runs_ms[0] if runs_ms else None,
        median_ms=warm_median(runs_ms) if out["status"] == "ok" else None,
        min_ms=min(runs_ms) if runs_ms else None,
        max_ms=max(runs_ms) if runs_ms else None,
        planning_ms=last.get("planning_ms"),
        actual_rows=last.get("actual_rows"),
        shared_hit_first=first.get("shared_hit"),
        shared_read_first=first.get("shared_read"),
        shared_hit_last=last.get("shared_hit"),
        shared_read_last=last.get("shared_read"),
        temp_written_blocks=last.get("temp_written"),
        jit_ms=last.get("jit_ms"),
        analyze_plan_json=json.dumps(last_doc) if last_doc else None,
        plan_changed=(plan_shape(last_doc["Plan"]) != out["plan_shape"]) if last_doc else None,
    )
    return out


# ---------------------------------------------------------------- the whole collection


def _reader(settings: Settings, schema: str, timeout_ms: int) -> psycopg.Connection:
    conn = psycopg.connect(**settings.reader_conninfo(), autocommit=True)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(int(timeout_ms))))
    return conn


def _ordered(queries: list[Query], seed: int, scale: str, config: str) -> Iterable[Query]:
    # Shuffle (reproducibly) so cache effects aren't tied to template order.
    rng = np.random.default_rng([seed, zlib.crc32(scale.encode()), zlib.crc32(config.encode())])
    return [queries[i] for i in rng.permutation(len(queries))]


def collect(settings: Settings, cfg: CollectConfig, out_dir: Path) -> Path:
    """Measure the workload and write `<out_dir>/<run_id>/workload.parquet` + `manifest.json`."""
    for c in cfg.index_configs:
        if c not in INDEX_CONFIGS:
            raise ValueError(f"unknown index config {c!r}")
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()
    rows: list[dict[str, Any]] = []
    scales_meta: dict[str, Any] = {}
    complete = False

    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        fingerprint = collect_fingerprint(admin)
        try:
            for scale_name in cfg.scales:
                schema = S.check_schema_name(cfg.schemas.get(scale_name, f"bench_{scale_name}"))
                meta = read_meta(admin, schema)
                if meta is None:
                    raise RuntimeError(
                        f"{schema} has no data; run: querycast-data generate --scale {scale_name}"
                    )
                scale = S.get_scale(meta["scale"])
                scales_meta[scale_name] = {"schema": schema, **meta}
                ctx = WorkloadContext(scale, int(meta["seed"]))
                queries = build_queries(ctx, cfg.per_template, cfg.template_ids, seed=cfg.seed)

                for config in cfg.index_configs:
                    t = time.perf_counter()
                    admin.execute("SET maintenance_work_mem = '512MB'")
                    indexes = apply_index_config(admin, schema, config)
                    logger.info(
                        "%s/%s: %d indexes ready in %.1fs; measuring %d queries",
                        schema, config, len(indexes), time.perf_counter() - t, len(queries),
                    )  # fmt: skip
                    with _reader(settings, schema, cfg.timeout_ms) as reader:
                        t_cfg = time.perf_counter()
                        for i, q in enumerate(_ordered(queries, cfg.seed, scale_name, config), 1):
                            m = measure(reader, q.sql, cfg.runs, cfg.slow_ms)
                            rows.append(
                                {
                                    "run_id": run_id,
                                    "dataset_version": DATASET_VERSION,
                                    "hardware_id": fingerprint["hardware_id"],
                                    "scale": scale.name,
                                    "index_config": config,
                                    "template_id": q.template_id,
                                    "family": q.family,
                                    "param_idx": q.param_idx,
                                    "query_id": f"{zlib.crc32(q.sql.encode()):08x}",
                                    "sql_text": q.sql,
                                    "params_json": json.dumps(q.params_json()),
                                    "timeout_ms": cfg.timeout_ms,
                                    "measured_at": datetime.now(UTC),
                                    **m,
                                }
                            )
                            if i % 50 == 0 or i == len(queries):
                                elapsed = time.perf_counter() - t_cfg
                                logger.info(
                                    "  %s/%s: %d/%d queries (%.0fs)",
                                    scale_name, config, i, len(queries), elapsed,
                                )  # fmt: skip
            complete = True
        finally:
            # Even if a run is interrupted, keep what was measured (marked incomplete).
            _write(run_dir, rows, cfg, fingerprint, scales_meta, complete, started)
    return run_dir


COLUMNS: dict[str, Any] = {
    "run_id": pl.String,
    "dataset_version": pl.String,
    "hardware_id": pl.String,
    "scale": pl.String,
    "index_config": pl.String,
    "template_id": pl.String,
    "family": pl.String,
    "param_idx": pl.Int32,
    "query_id": pl.String,
    "sql_text": pl.String,
    "params_json": pl.String,
    "status": pl.String,
    "error": pl.String,
    "plan_json": pl.String,
    "plan_shape": pl.String,
    "plan_node_type": pl.String,
    "est_startup_cost": pl.Float64,
    "est_total_cost": pl.Float64,
    "est_rows": pl.Float64,
    "est_width": pl.Int32,
    "n_runs": pl.Int32,
    "runs_ms": pl.List(pl.Float64),
    "first_ms": pl.Float64,
    "median_ms": pl.Float64,
    "min_ms": pl.Float64,
    "max_ms": pl.Float64,
    "planning_ms": pl.Float64,
    "actual_rows": pl.Float64,
    "shared_hit_first": pl.Int64,
    "shared_read_first": pl.Int64,
    "shared_hit_last": pl.Int64,
    "shared_read_last": pl.Int64,
    "temp_written_blocks": pl.Int64,
    "jit_ms": pl.Float64,
    "plan_changed": pl.Boolean,
    "analyze_plan_json": pl.String,
    "timeout_ms": pl.Int32,
    "measured_at": pl.Datetime("us", "UTC"),
}


def to_frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    """Rows -> DataFrame with a fixed schema (missing fields become null)."""
    return pl.DataFrame([{k: r.get(k) for k in COLUMNS} for r in rows], schema=COLUMNS)


def _write(run_dir, rows, cfg, fingerprint, scales_meta, complete, started) -> None:
    df = to_frame(rows)
    df.write_parquet(run_dir / "workload.parquet", compression="zstd")
    counts = df.group_by("status").len().sort("status").rows() if rows else []
    manifest = {
        "run_id": run_dir.name,
        "dataset_version": DATASET_VERSION,
        "complete": complete,
        "rows": df.height,
        "rows_by_status": dict(counts),
        "elapsed_s": round(time.perf_counter() - started, 1),
        "config": asdict(cfg),
        "scales": scales_meta,
        "fingerprint": fingerprint,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str), encoding="utf-8"
    )
    logger.info("wrote %d rows to %s (complete=%s)", df.height, run_dir, complete)
