"""Measurement runner: turns the query workload into a labelled dataset.

For every (scale, index configuration, query):
  1. `EXPLAIN (FORMAT JSON)`: the plan and the optimizer's cost estimate. This is exactly what the
     product will see later, because the product never executes user queries.
  2. Timed runs with `EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SERIALIZE TEXT)`: Postgres executes
     the query, converts every result row to text (what a client would receive) and reports the
     total time plus how many pages came from shared buffers vs the OS. TIMING OFF skips per-node
     clocks, which would otherwise slow the query down and distort the measurement.
  3. The label is the median of the *warm* runs (runs 2..N): server time to execute the query and
     produce its result, excluding network transfer. Run 1 is kept separately; it reflects whatever
     was cached before (not a true cold cache: pages may still be in the OS page cache).

Queries that hit the timeout are kept as *censored* rows: we only know they took longer than the
timeout. Timed runs use the **read-only role**: even a buggy template cannot change data.
Executing queries at all is only acceptable because this is our own benchmark database.
"""

import hashlib
import json
import logging
import statistics
import time
import zlib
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
from querycast.workload.generated import DEFAULT_GEN_SEED, QUERYGEN_VERSION, generate_templates
from querycast.workload.templates import (
    TEMPLATES,
    Query,
    Template,
    WorkloadContext,
    build_queries,
)

logger = logging.getLogger("querycast.workload")

# Bump when the dataset's columns or their meaning change.
DATASET_VERSION = "2"  # v2: generated templates (source, tags columns)

EXPLAIN_PLAN = "EXPLAIN (FORMAT JSON) "
EXPLAIN_RUN = "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SERIALIZE TEXT, FORMAT JSON) "


@dataclass
class CollectConfig:
    scales: list[str]
    index_configs: list[str] = field(default_factory=lambda: list(INDEX_CONFIGS))
    per_template: int = 8
    runs: int = 5
    timeout_ms: int = 30_000
    # If the first run is slower than this, do only 2 more runs (keeps big scales affordable).
    slow_ms: float = 5_000
    seed: int = S.DEFAULT_SEED  # picks query parameters and measurement order
    template_ids: list[str] | None = None
    # Randomly generated templates (see generated.py), measured in the same shuffled run as the
    # hand-written ones so both get identical conditions.
    generated: int = 0
    per_generated: int = 4
    gen_seed: int = DEFAULT_GEN_SEED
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
    """The numbers we keep from one EXPLAIN ANALYZE run (root node counts include children).

    With TIMING OFF Postgres omits JIT *timing*, but still reports how many functions it
    JIT-compiled; compile time is part of Execution Time, so the flag explains latency jumps.
    """
    plan = result["Plan"]
    serialization = result.get("Serialization") or {}
    return {
        "execution_ms": float(result["Execution Time"]),
        "planning_ms": float(result.get("Planning Time", 0.0)),
        "actual_rows": float(plan.get("Actual Rows", 0.0)),
        "shared_hit": int(plan.get("Shared Hit Blocks", 0)),
        "shared_read": int(plan.get("Shared Read Blocks", 0)),
        "temp_written": int(plan.get("Temp Written Blocks", 0)),
        "jit_functions": int((result.get("JIT") or {}).get("Functions", 0)),
        "serialized_kb": int(serialization.get("Output Volume", 0)),
        "shape": plan_shape(plan),
    }


def warm_median(runs_ms: list[float]) -> float | None:
    """Median of runs 2..N; with a single run, that run."""
    if not runs_ms:
        return None
    warm = runs_ms[1:] or runs_ms
    return float(statistics.median(warm))


def query_id(sql_text: str) -> str:
    return hashlib.sha256(sql_text.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- measuring one query


def measure(
    conn: psycopg.Connection,
    query_sql: str,
    runs: int,
    slow_ms: float,
    timeout_ms: int | None = None,
) -> dict[str, Any]:
    """EXPLAIN + timed runs for one query. `conn`: autocommit, search_path + timeout already set."""
    out: dict[str, Any] = {"status": "ok", "error": None, "censored": False}
    try:
        plan_doc = conn.execute(EXPLAIN_PLAN + query_sql).fetchone()[0][0]
    except psycopg.errors.QueryCanceled:
        return {**out, "status": "timeout", "censored": True, "label_lower_bound_ms": timeout_ms}
    except psycopg.Error as exc:
        return {**out, "status": "error", "error": type(exc).__name__}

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
    cold_retry = False
    while len(summaries) < target_runs:
        try:
            last_doc = conn.execute(EXPLAIN_RUN + query_sql).fetchone()[0][0]
        except psycopg.errors.QueryCanceled:
            if not summaries and not cold_retry:
                # The first run pays for an empty cache; give it one more chance so cache state
                # alone doesn't decide whether a query gets a label.
                cold_retry = True
                continue
            out.update(status="timeout", censored=True, timeout_at_run=len(summaries))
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
    shapes = {s["shape"] for s in summaries}
    ok = out["status"] == "ok"
    median = warm_median(runs_ms) if ok else None
    out.update(
        n_runs=len(runs_ms),
        runs_ms=runs_ms,
        cold_retry=cold_retry,
        first_ms=runs_ms[0] if runs_ms else None,
        median_ms=median,
        # For censored rows: the timed-out run took longer than this.
        label_lower_bound_ms=median if ok else (timeout_ms if out["censored"] else None),
        min_ms=min(runs_ms) if runs_ms else None,
        max_ms=max(runs_ms) if runs_ms else None,
        planning_ms=last.get("planning_ms"),
        actual_rows=last.get("actual_rows"),
        shared_hit_first=first.get("shared_hit"),
        shared_read_first=first.get("shared_read"),
        shared_hit_last=last.get("shared_hit"),
        shared_read_last=last.get("shared_read"),
        temp_written_blocks=last.get("temp_written"),
        jit_functions=last.get("jit_functions"),
        serialized_kb=last.get("serialized_kb"),
        analyze_plan_json=json.dumps(last_doc) if last_doc else None,
        # Did any executed run use a different plan from plain EXPLAIN, or differ between runs?
        n_distinct_plans=len(shapes | {out["plan_shape"]}) if shapes else None,
        plan_changed=bool(shapes - {out["plan_shape"]}) if shapes else None,
    )
    return out


# ---------------------------------------------------------------- the whole collection


def _reader(settings: Settings, schema: str, timeout_ms: int) -> psycopg.Connection:
    conn = psycopg.connect(**settings.reader_conninfo(), autocommit=True)
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(int(timeout_ms))))
    conn.execute("SET TimeZone = 'UTC'")  # date_trunc('day', ...) must not depend on the server
    return conn


def _shuffled(items: list, seed: int, *keys: str) -> list:
    """Reproducible shuffle, so cache warm-up isn't tied to template or config order."""
    rng = np.random.default_rng([seed, *(zlib.crc32(k.encode()) for k in keys)])
    return [items[i] for i in rng.permutation(len(items))]


def _check_data(meta: dict[str, str] | None, schema: str, scale_name: str) -> dict[str, str]:
    if meta is None:
        raise RuntimeError(
            f"{schema} has no data; run: querycast-data generate --scales {scale_name}"
        )
    if meta.get("generator_version") != S.GENERATOR_VERSION:
        # The workload re-derives facts about the data (e.g. who the heavy users are) from the
        # generator code, so data from another generator version would get wrong parameters.
        raise RuntimeError(
            f"{schema} was generated by generator v{meta.get('generator_version')}, code is "
            f"v{S.GENERATOR_VERSION}; regenerate it"
        )
    return meta


def workload(ctx: WorkloadContext, cfg: CollectConfig, generated: list[Template]) -> list[Query]:
    """Hand-written + generated queries for one scale (`template_ids` may narrow both)."""
    queries: list[Query] = []
    for pool, per in ((TEMPLATES, cfg.per_template), (generated, cfg.per_generated)):
        ids = None
        if cfg.template_ids:
            ids = [t.id for t in pool if t.id in cfg.template_ids]
            if not ids:
                continue
        if pool:
            queries += build_queries(ctx, per, ids, seed=cfg.seed, templates=pool)
    if cfg.template_ids:
        known = {q.template_id for q in queries}
        missing = set(cfg.template_ids) - known
        if missing:
            raise ValueError(f"unknown templates: {', '.join(sorted(missing))}")
    return queries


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
    generated = generate_templates(cfg.generated, cfg.gen_seed) if cfg.generated else []

    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        fingerprint = collect_fingerprint(admin)
        try:
            for scale_name in cfg.scales:
                schema = S.check_schema_name(cfg.schemas.get(scale_name, f"bench_{scale_name}"))
                meta = _check_data(read_meta(admin, schema), schema, scale_name)
                scale = S.get_scale(meta["scale"])
                scales_meta[scale_name] = {"schema": schema, **meta}
                ctx = WorkloadContext(scale, int(meta["seed"]))
                queries = workload(ctx, cfg, generated)

                configs = _shuffled(list(cfg.index_configs), cfg.seed, scale_name)
                for position, config in enumerate(configs):
                    t = time.perf_counter()
                    admin.execute("SET maintenance_work_mem = '512MB'")
                    indexes = apply_index_config(admin, schema, config)
                    # Flush the dirty pages from index builds now, not during measurements.
                    admin.execute("CHECKPOINT")
                    logger.info(
                        "%s/%s: %d indexes ready in %.1fs; measuring %d queries",
                        schema, config, len(indexes), time.perf_counter() - t, len(queries),
                    )  # fmt: skip
                    with _reader(settings, schema, cfg.timeout_ms) as reader:
                        t_cfg = time.perf_counter()
                        ordered = _shuffled(queries, cfg.seed, scale_name, config)
                        for i, q in enumerate(ordered, 1):
                            m = measure(reader, q.sql, cfg.runs, cfg.slow_ms, cfg.timeout_ms)
                            rows.append(
                                _row(run_id, fingerprint, scale, config, position, cfg, q, m)
                            )
                            if i % 50 == 0 or i == len(queries):
                                took = time.perf_counter() - t_cfg
                                logger.info(
                                    "  %s/%s: %d/%d queries (%.0fs)",
                                    scale_name, config, i, len(queries), took,
                                )  # fmt: skip
            complete = True
        finally:
            # Even if a run is interrupted, keep what was measured (marked incomplete).
            _write(run_dir, rows, cfg, fingerprint, scales_meta, complete, started)
    return run_dir


def _row(run_id, fingerprint, scale, config, position, cfg, q: Query, m: dict) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "dataset_version": DATASET_VERSION,
        "hardware_id": fingerprint["hardware_id"],
        "scale": scale.name,
        "index_config": config,
        "config_position": position,
        "template_id": q.template_id,
        "source": q.source,
        "family": q.family,
        "tags": ",".join(sorted(q.tags)),
        "param_idx": q.param_idx,
        "query_id": query_id(q.sql),
        "sql_text": q.sql,
        "params_json": json.dumps(q.params_json()),
        "timeout_ms": cfg.timeout_ms,
        "measured_at": datetime.now(UTC),
        **m,
    }


COLUMNS: dict[str, Any] = {
    "run_id": pl.String,
    "dataset_version": pl.String,
    "hardware_id": pl.String,
    "scale": pl.String,
    "index_config": pl.String,
    "config_position": pl.Int32,
    "template_id": pl.String,
    "source": pl.String,
    "family": pl.String,
    "tags": pl.String,
    "param_idx": pl.Int32,
    "query_id": pl.String,
    "sql_text": pl.String,
    "params_json": pl.String,
    "status": pl.String,
    "error": pl.String,
    "censored": pl.Boolean,
    "timeout_at_run": pl.Int32,
    "label_lower_bound_ms": pl.Float64,
    "plan_json": pl.String,
    "plan_shape": pl.String,
    "plan_node_type": pl.String,
    "est_startup_cost": pl.Float64,
    "est_total_cost": pl.Float64,
    "est_rows": pl.Float64,
    "est_width": pl.Int32,
    "n_runs": pl.Int32,
    "runs_ms": pl.List(pl.Float64),
    "cold_retry": pl.Boolean,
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
    "jit_functions": pl.Int32,
    "serialized_kb": pl.Int64,
    "n_distinct_plans": pl.Int32,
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
        "label": "median of warm runs (2..N) of EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE TEXT) "
        "Execution Time: server execution + result serialization, excluding network transfer",
        "config": asdict(cfg),
        "querygen_version": QUERYGEN_VERSION,
        "scales": scales_meta,
        "fingerprint": fingerprint,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str), encoding="utf-8"
    )
    logger.info("wrote %d rows to %s (complete=%s)", df.height, run_dir, complete)
