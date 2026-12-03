"""Plan feature extraction: correct values, fixed layout, and no leakage from execution data."""

import copy
import math

import numpy as np
import pytest

from querycast.predictor import features as F

PLAN = {
    "Plan": {
        "Node Type": "Hash Join",
        "Join Type": "Inner",
        "Startup Cost": 10.0,
        "Total Cost": 500.0,
        "Plan Rows": 1000,
        "Plan Width": 40,
        "Hash Cond": "(c.subscriber_id = s.subscriber_id)",
        "Plans": [
            {
                "Node Type": "Seq Scan",
                "Parent Relationship": "Outer",
                "Relation Name": "call_records",
                "Startup Cost": 0.0,
                "Total Cost": 300.0,
                "Plan Rows": 5000,
                "Plan Width": 24,
                "Filter": "(call_type = 'voice')",
            },
            {
                "Node Type": "Hash",
                "Parent Relationship": "Inner",
                "Startup Cost": 50.0,
                "Total Cost": 50.0,
                "Plan Rows": 200,
                "Plan Width": 16,
                "Plans": [
                    {
                        "Node Type": "Index Scan",
                        "Parent Relationship": "Outer",
                        "Relation Name": "subscribers",
                        "Index Name": "subscribers_pkey",
                        "Startup Cost": 0.3,
                        "Total Cost": 50.0,
                        "Plan Rows": 200,
                        "Plan Width": 16,
                        "Index Cond": "(subscriber_id < 200)",
                    }
                ],
            },
        ],
    }
}


def test_feature_names_are_unique_and_fixed():
    assert len(F.FEATURE_NAMES) == len(set(F.FEATURE_NAMES))
    assert set(F.COST_ONLY_FEATURES) <= set(F.FEATURE_NAMES)
    assert set(F.plan_features(PLAN)) == set(F.FEATURE_NAMES)


def test_structure_counts():
    f = F.plan_features(PLAN)
    assert f["n_nodes"] == 4
    assert f["depth"] == 3
    assert f["n_relations"] == 2
    assert f["n_joins"] == 1 and f["n_semi_anti_joins"] == 0
    assert f["n_filters"] == 1 and f["n_index_conds"] == 1
    assert f["cnt_seq_scan"] == 1 and f["cnt_index_scan"] == 1 and f["cnt_hash"] == 1
    assert f["cnt_other"] == 0 and f["cnt_sort"] == 0


def test_costs_rows_and_sizes():
    f = F.plan_features(PLAN)
    assert f["root_log_total_cost"] == pytest.approx(math.log1p(500.0))
    assert f["root_log_startup_cost"] == pytest.approx(math.log1p(10.0))
    assert f["root_log_rows"] == pytest.approx(math.log1p(1000))
    assert f["root_width"] == 40
    # Own cost of the join = 500 - (300 + 50); of the Hash = 50 - 50 = 0.
    assert f["cost_hash_join"] == pytest.approx(math.log1p(150.0))
    assert f["cost_hash"] == pytest.approx(0.0)
    assert f["rows_seq_scan"] == pytest.approx(math.log1p(5000))
    assert f["log_hash_bytes"] == pytest.approx(math.log1p(200 * 16))
    assert f["log_scan_rows"] == pytest.approx(math.log1p(5200))
    assert f["log_max_node_rows"] == pytest.approx(math.log1p(5000))
    assert f["log_sort_bytes"] == 0 and f["jit_planned"] == 0


def test_unknown_operators_semijoins_subplans_parallel_and_jit():
    plan = {
        "Plan": {
            "Node Type": "Gather",
            "Workers Planned": 2,
            "Total Cost": 10,
            "Plan Rows": 1,
            "Plan Width": 8,
            "Plans": [
                {
                    "Node Type": "Nested Loop",
                    "Join Type": "Anti",
                    "Parallel Aware": True,
                    "Total Cost": 9,
                    "Plan Rows": 1,
                    "Plan Width": 8,
                    "Plans": [
                        {"Node Type": "Tid Scan", "Total Cost": 1, "Plan Rows": 1},
                        {
                            "Node Type": "Aggregate",
                            "Strategy": "Hashed",
                            "Parent Relationship": "SubPlan",
                            "Total Cost": 2,
                            "Plan Rows": 1,
                        },
                    ],
                }
            ],
        },
        "JIT": {"Functions": 12, "Options": {"Inlining": True, "Optimization": False}},
    }
    f = F.plan_features(plan)
    assert f["cnt_other"] == 1  # Tid Scan isn't in NODE_TYPES
    assert f["n_semi_anti_joins"] == 1 and f["n_subplans"] == 1 and f["n_agg_hashed"] == 1
    assert f["workers_planned"] == 2 and f["n_parallel_aware"] == 1
    assert f["jit_planned"] == 1 and f["jit_functions"] == 12
    assert f["jit_inlining"] == 1 and f["jit_optimization"] == 0


def test_sort_bytes():
    plan = {"Plan": {"Node Type": "Sort", "Total Cost": 5, "Plan Rows": 100, "Plan Width": 50}}
    assert F.plan_features(plan)["log_sort_bytes"] == pytest.approx(math.log1p(5000))


def _add_execution_data(node: dict) -> None:
    node.update(
        {
            "Actual Rows": 123456,
            "Actual Loops": 7,
            "Actual Total Time": 999.0,
            "Shared Hit Blocks": 10,
            "Shared Read Blocks": 99999,
            "Temp Written Blocks": 5,
            "Rows Removed by Filter": 4321,
            "Sort Method": "external merge",
            "Workers Launched": 0,
        }
    )
    for child in node.get("Plans", []):
        _add_execution_data(child)


def test_execution_data_cannot_change_features():
    """Leakage guard: an EXPLAIN ANALYZE plan of the same shape gives identical features."""
    analyzed = copy.deepcopy(PLAN)
    _add_execution_data(analyzed["Plan"])
    analyzed.update({"Execution Time": 1234.5, "Planning Time": 1.0, "Serialization": {"x": 1}})
    assert F.plan_features(analyzed) == F.plan_features(PLAN)


def test_only_whitelisted_keys_can_be_read():
    with pytest.raises(KeyError, match="not whitelisted"):
        F._get(PLAN["Plan"], "Actual Rows")


def test_feature_matrix_order_and_shape():
    x = F.feature_matrix([PLAN, PLAN])
    assert x.shape == (2, len(F.FEATURE_NAMES))
    i = F.FEATURE_NAMES.index("n_nodes")
    assert np.all(x[:, i] == 4)
    assert F.feature_matrix([]).shape == (0, len(F.FEATURE_NAMES))


def test_limit_discount_and_max_node_cost():
    """LIMIT optimism: the Limit costs 14 but its input would cost 2,000,000 to run fully."""
    plan = {
        "Plan": {
            "Node Type": "Limit",
            "Total Cost": 14.0,
            "Plan Rows": 10,
            "Plan Width": 8,
            "Plans": [
                {
                    "Node Type": "Merge Join",
                    "Join Type": "Anti",
                    "Total Cost": 2e6,
                    "Plan Rows": 1e5,
                }
            ],
        }
    }
    f = F.plan_features(plan)
    assert f["log_limit_discount"] == pytest.approx(math.log1p(2e6) - math.log1p(14.0))
    assert f["log_max_node_cost"] == pytest.approx(math.log1p(2e6))
    assert F.plan_features(PLAN)["log_limit_discount"] == 0


def test_only_whitelisted_jit_keys_can_be_read():
    with pytest.raises(KeyError, match="not whitelisted"):
        F._jit({"JIT": {"Timing": {}}}, "Timing")
