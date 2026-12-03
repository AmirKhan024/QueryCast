"""Turn a plain `EXPLAIN (FORMAT JSON)` plan into a fixed-length numeric feature vector.

Leakage rule: features come only from what plain EXPLAIN returns, because that is all QueryCast
has in production (it never executes the query). The extractor reads a whitelist of plan keys
(`_PLAN_KEYS`), so `Actual ...` fields, buffers or timings in an EXPLAIN ANALYZE plan cannot
change a feature even by accident (tested).

Counts and sizes are log-transformed (`log1p`) because they span many orders of magnitude.
"""

import math
from typing import Any

import numpy as np

FEATURE_VERSION = "2"  # v2: limit-discount and max-node-cost features

# Operators that get their own count / cost / rows features. Anything else goes to "other".
NODE_TYPES = (
    "Seq Scan",
    "Index Scan",
    "Index Only Scan",
    "Bitmap Heap Scan",
    "Bitmap Index Scan",
    "BitmapAnd",
    "BitmapOr",
    "Nested Loop",
    "Hash Join",
    "Merge Join",
    "Hash",
    "Sort",
    "Incremental Sort",
    "Aggregate",
    "WindowAgg",
    "Unique",
    "Limit",
    "Gather",
    "Gather Merge",
    "Materialize",
    "Memoize",
    "Result",
    "Append",
    "SetOp",
    "Subquery Scan",
    "CTE Scan",
)
OTHER = "other"

# The only keys the extractor reads from a plan node.
_PLAN_KEYS = frozenset(
    {
        "Node Type",
        "Startup Cost",
        "Total Cost",
        "Plan Rows",
        "Plan Width",
        "Plans",
        "Parent Relationship",
        "Relation Name",
        "Join Type",
        "Strategy",
        "Workers Planned",
        "Parallel Aware",
        "Filter",
        "Index Cond",
        "Join Filter",
    }
)


def _slug(node_type: str) -> str:
    return node_type.lower().replace(" ", "_")


def _build_names() -> list[str]:
    names = [
        "root_log_total_cost",
        "root_log_startup_cost",
        "root_log_rows",
        "root_width",
        "n_nodes",
        "depth",
        "n_relations",
        "n_subplans",
        "n_joins",
        "n_semi_anti_joins",
        "n_filters",
        "n_index_conds",
        "n_join_filters",
        "n_parallel_aware",
        "workers_planned",
        "n_agg_hashed",
        "n_agg_sorted",
        "log_max_node_rows",
        "log_scan_rows",
        "log_sort_bytes",
        "log_hash_bytes",
        "log_max_node_cost",
        "log_limit_discount",
        "jit_planned",
        "jit_functions",
        "jit_inlining",
        "jit_optimization",
    ]
    for node_type in (*NODE_TYPES, OTHER):
        s = _slug(node_type)
        names += [f"cnt_{s}", f"cost_{s}", f"rows_{s}"]
    return names


FEATURE_NAMES: tuple[str, ...] = tuple(_build_names())
COST_ONLY_FEATURES: tuple[str, ...] = (
    "root_log_total_cost",
    "root_log_startup_cost",
    "root_log_rows",
    "root_width",
)


def _get(node: dict[str, Any], key: str, default: Any = None) -> Any:
    if key not in _PLAN_KEYS:  # programming guard: only whitelisted keys are ever read
        raise KeyError(f"plan key {key!r} is not whitelisted for features")
    return node.get(key, default)


# Top-level plan-document keys read for JIT (planned compilation, reported by plain EXPLAIN).
_JIT_KEYS = frozenset({"Functions", "Options"})
_JIT_OPTIONS = frozenset({"Inlining", "Optimization"})


def _jit(explain: dict[str, Any], key: str, default: Any = None) -> Any:
    if key not in _JIT_KEYS:
        raise KeyError(f"JIT key {key!r} is not whitelisted for features")
    jit = explain.get("JIT")
    return jit.get(key, default) if isinstance(jit, dict) else default


def plan_features(explain: dict[str, Any]) -> dict[str, float]:
    """Features for one plan, as returned by `EXPLAIN (FORMAT JSON)` (the object holding "Plan")."""
    root = explain["Plan"]
    f = dict.fromkeys(FEATURE_NAMES, 0.0)
    relations: set[str] = set()
    sums = {
        "max_rows": 0.0,
        "scan_rows": 0.0,
        "sort_bytes": 0.0,
        "hash_bytes": 0.0,
        "max_cost": 0.0,
        "limit_discount": 0.0,
    }
    per_type: dict[str, list[float]] = {}  # slug -> [count, own cost, rows]

    def walk(node: dict[str, Any], depth: int) -> None:
        node_type = _get(node, "Node Type")
        children = _get(node, "Plans", [])
        rows = float(_get(node, "Plan Rows", 0))
        width = float(_get(node, "Plan Width", 0))
        total = float(_get(node, "Total Cost", 0))
        # Own cost: what this node adds on top of its children (costs are cumulative).
        own = max(0.0, total - sum(float(_get(c, "Total Cost", 0)) for c in children))
        slug = _slug(node_type) if node_type in NODE_TYPES else OTHER
        acc = per_type.setdefault(slug, [0.0, 0.0, 0.0])
        acc[0] += 1
        acc[1] += own
        acc[2] += rows

        f["n_nodes"] += 1
        f["depth"] = max(f["depth"], depth)
        if _get(node, "Parent Relationship") in ("SubPlan", "InitPlan"):
            f["n_subplans"] += 1
        if (rel := _get(node, "Relation Name")) is not None:
            relations.add(rel)
            sums["scan_rows"] += rows
        if node_type in ("Nested Loop", "Hash Join", "Merge Join"):
            f["n_joins"] += 1
            if _get(node, "Join Type") in ("Semi", "Anti", "Right Semi", "Right Anti"):
                f["n_semi_anti_joins"] += 1
        f["n_filters"] += _get(node, "Filter") is not None
        f["n_index_conds"] += _get(node, "Index Cond") is not None
        f["n_join_filters"] += _get(node, "Join Filter") is not None
        f["n_parallel_aware"] += bool(_get(node, "Parallel Aware", False))
        f["workers_planned"] = max(f["workers_planned"], float(_get(node, "Workers Planned", 0)))
        if node_type == "Aggregate":
            strategy = _get(node, "Strategy")
            f["n_agg_hashed"] += strategy in ("Hashed", "Mixed")
            f["n_agg_sorted"] += strategy == "Sorted"
        if node_type in ("Sort", "Incremental Sort"):
            sums["sort_bytes"] += rows * width
        if node_type == "Hash":
            sums["hash_bytes"] += rows * width
        sums["max_rows"] = max(sums["max_rows"], rows)
        sums["max_cost"] = max(sums["max_cost"], total)
        if node_type == "Limit" and children:
            # A Limit's cost is a fraction of its input's: the planner assumes it can stop early.
            # A big discount flags "LIMIT optimism" (e.g. an anti-join that must scan far before
            # finding enough rows): cost 14 in the plan, 25 s in reality in our dataset.
            child_total = float(_get(children[0], "Total Cost", 0))
            discount = math.log1p(child_total) - math.log1p(total)
            sums["limit_discount"] = max(sums["limit_discount"], discount)
        for child in children:
            walk(child, depth + 1)

    walk(root, 1)

    f["root_log_total_cost"] = math.log1p(float(_get(root, "Total Cost", 0)))
    f["root_log_startup_cost"] = math.log1p(float(_get(root, "Startup Cost", 0)))
    f["root_log_rows"] = math.log1p(float(_get(root, "Plan Rows", 0)))
    f["root_width"] = float(_get(root, "Plan Width", 0))
    f["n_relations"] = float(len(relations))
    f["log_max_node_rows"] = math.log1p(sums["max_rows"])
    f["log_scan_rows"] = math.log1p(sums["scan_rows"])
    f["log_sort_bytes"] = math.log1p(sums["sort_bytes"])
    f["log_hash_bytes"] = math.log1p(sums["hash_bytes"])
    f["log_max_node_cost"] = math.log1p(sums["max_cost"])
    f["log_limit_discount"] = sums["limit_discount"]
    # Plain EXPLAIN reports planned JIT compilation (cost above jit_above_cost) at the top level.
    if isinstance(explain.get("JIT"), dict):
        f["jit_planned"] = 1.0
        f["jit_functions"] = float(_jit(explain, "Functions", 0))
        options = _jit(explain, "Options", {})
        # Inlining and optimisation are the expensive compile steps (the "JIT cliff").
        for opt in _JIT_OPTIONS:
            f[f"jit_{opt.lower()}"] = float(bool(options.get(opt, False)))
    for slug, (count, own, rows) in per_type.items():
        f[f"cnt_{slug}"] = count
        f[f"cost_{slug}"] = math.log1p(own)
        f[f"rows_{slug}"] = math.log1p(rows)
    return f


def feature_matrix(explains: list[dict[str, Any]]) -> np.ndarray:
    """Stack plan features into an (n_plans, n_features) float matrix in FEATURE_NAMES order."""
    out = np.zeros((len(explains), len(FEATURE_NAMES)), dtype=np.float64)
    for i, explain in enumerate(explains):
        feats = plan_features(explain)
        out[i] = [feats[name] for name in FEATURE_NAMES]
    return out
