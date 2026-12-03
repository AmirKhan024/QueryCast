"""Summarise a collected dataset into `summary.json` (the numbers the Stage 1 report quotes)."""

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import polars as pl

PERCENTILES = (0.05, 0.25, 0.5, 0.75, 0.95, 0.99)


def _latency(df: pl.DataFrame) -> dict[str, Any]:
    ok = df.filter(pl.col("status") == "ok")["median_ms"]
    if ok.is_empty():
        return {}
    out = {f"p{int(p * 100)}": round(float(ok.quantile(p)), 3) for p in PERCENTILES}
    out.update(min=round(float(ok.min()), 3), max=round(float(ok.max()), 3))
    return out


def _operators(node: dict[str, Any], out: set[str]) -> None:
    out.add(node["Node Type"])
    for child in node.get("Plans", []):
        _operators(child, out)


def operator_coverage(df: pl.DataFrame) -> dict[str, dict[str, int]]:
    """For each plan operator: in how many distinct templates it appears, per source.

    Held-out-template evaluation is only fair for operators that many templates contain.
    """
    templates: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    cols = ["template_id", "source", "plan_json"] if "source" in df.columns else None
    if cols is None or df.is_empty():
        return {}
    for template_id, source, plan_json in df.select(cols).iter_rows():
        if plan_json is None:
            continue
        ops: set[str] = set()
        _operators(json.loads(plan_json)["Plan"], ops)
        for op in ops:
            templates[op][source].add(template_id)
            templates[op]["all"].add(template_id)
    return {
        op: {src: len(ids) for src, ids in sorted(by_src.items())}
        for op, by_src in sorted(templates.items(), key=lambda kv: len(kv[1]["all"]))
    }


def summarize(df: pl.DataFrame) -> dict[str, Any]:
    ok = df.filter(pl.col("status") == "ok")
    by_scale: dict[str, Any] = {}
    for (scale,), part in df.group_by("scale", maintain_order=True):
        part_ok = part.filter(pl.col("status") == "ok")
        configs = {}
        for (config,), cpart in part.group_by("index_config", maintain_order=True):
            cok = cpart.filter(pl.col("status") == "ok")
            configs[config] = {
                "rows": cpart.height,
                "censored": int(cpart["censored"].sum()),
                "median_of_labels_ms": round(float(cok["median_ms"].median()), 3)
                if cok.height
                else None,
                "sum_of_labels_ms": round(float(cok["median_ms"].sum()), 1),
            }
        by_scale[scale] = {
            "rows": part.height,
            "status": dict(part.group_by("status").len().sort("status").rows()),
            "latency_ms": _latency(part),
            "index_configs": configs,
            # Rank agreement between optimizer cost and measured latency (1 = same order).
            "spearman_cost_vs_latency": round(
                float(
                    part_ok.select(pl.corr("est_total_cost", "median_ms", method="spearman"))[0, 0]
                ),
                3,
            )
            if part_ok.height > 2
            else None,
        }

    spread = ok.select(
        (pl.col("max_ms") / pl.col("min_ms")).median().alias("median_max_over_min"),
        (pl.col("first_ms") / pl.col("median_ms")).median().alias("median_first_over_warm"),
    ).row(0, named=True)
    est_error = ok.filter(pl.col("actual_rows") > 0).select(
        pl.max_horizontal(
            pl.col("est_rows") / pl.col("actual_rows"), pl.col("actual_rows") / pl.col("est_rows")
        ).alias("q")
    )["q"]
    return {
        "rows": df.height,
        "status": dict(df.group_by("status").len().sort("status").rows()),
        "templates": df["template_id"].n_unique(),
        "families": dict(df.group_by("family").len().sort("family").rows()),
        "distinct_plan_shapes": df["plan_shape"].n_unique(),
        "plan_changed_rows": int(df["plan_changed"].sum()),
        "cold_retry_rows": int(df["cold_retry"].sum()),
        "jit_rows": int((df["jit_functions"].fill_null(0) > 0).sum()),
        "latency_ms": _latency(df),
        "run_noise": {k: round(float(v), 3) if v is not None else None for k, v in spread.items()},
        # Optimizer row-estimate error at the root (q-error: max(est/act, act/est), 1 = perfect).
        "root_row_estimate_q_error": {
            "p50": round(float(est_error.quantile(0.5)), 2) if est_error.len() else None,
            "p90": round(float(est_error.quantile(0.9)), 2) if est_error.len() else None,
            "p99": round(float(est_error.quantile(0.99)), 2) if est_error.len() else None,
        },
        "by_scale": by_scale,
        "by_source": {
            src: {
                "rows": part.height,
                "templates": part["template_id"].n_unique(),
                "status": dict(part.group_by("status").len().sort("status").rows()),
                "latency_ms": _latency(part),
            }
            for (src,), part in df.group_by("source", maintain_order=True)
        }
        if "source" in df.columns
        else {},
        "operator_templates": operator_coverage(df),
    }


def summarize_run(run_dir: Path) -> dict[str, Any]:
    df = pl.read_parquet(run_dir / "workload.parquet")
    summary = summarize(df)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
