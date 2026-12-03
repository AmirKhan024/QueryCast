"""The evaluation harness itself: splits never leak, censored/error rows are handled, results are
reproducible. Uses a small synthetic dataset so it runs anywhere (CI, no database)."""

import json

import numpy as np
import polars as pl
import pytest

from querycast.predictor import evaluate as E

SCALES = ("xs", "s", "m")
HAND_FAMILIES = ("lookup", "aggregate", "top_n")


def _plan(cost: float, rows: float, node: str) -> str:
    return json.dumps(
        {
            "Plan": {
                "Node Type": node,
                "Total Cost": cost,
                "Startup Cost": 0.0,
                "Plan Rows": rows,
                "Plan Width": 16,
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "call_records",
                        "Total Cost": cost * 0.9,
                        "Plan Rows": rows * 10,
                        "Plan Width": 16,
                    }
                ],
            }
        }
    )


def synthetic_dataset(seed: int = 0) -> pl.DataFrame:
    """30 generated + 9 hand-written templates x 3 scales x 2 configs x 2 parameter sets."""
    rng = np.random.default_rng(seed)
    rows = []
    templates = [(f"gen_{i:03d}", "generated", f"gen_{['a', 'b', 'c'][i % 3]}") for i in range(30)]
    templates += [(f"hw_{i}", "handwritten", HAND_FAMILIES[i % 3]) for i in range(9)]
    for n, (tid, source, family) in enumerate(templates):
        node = ["Aggregate", "Sort", "Limit", "Hash Join"][n % 4]
        base = rng.uniform(1, 4)
        for si, scale in enumerate(SCALES):
            for config in ("pk_only", "fk"):
                for param in range(2):
                    cost = 10 ** (base + si + rng.uniform(-0.3, 0.3))
                    ms = cost / 200 * (3.0 if node == "Sort" else 1.0) * rng.lognormal(0, 0.1)
                    rows.append(
                        {
                            "run_id": "synthetic",
                            "dataset_version": "2",
                            "hardware_id": "test",
                            "template_id": tid,
                            "source": source,
                            "family": family,
                            "scale": scale,
                            "index_config": config,
                            "param_idx": param,
                            "status": "ok",
                            "plan_json": _plan(cost, cost / 10, node),
                            "median_ms": ms,
                            "est_total_cost": cost,
                        }
                    )
    df = pl.DataFrame(rows)
    # One censored row (timed out, plan known, no label) and one error row (no plan).
    df = df.with_row_index("i").with_columns(
        status=pl.when(pl.col("i") == 0)
        .then(pl.lit("timeout"))
        .when(pl.col("i") == 1)
        .then(pl.lit("error"))
        .otherwise(pl.col("status")),
        median_ms=pl.when(pl.col("i") <= 1).then(None).otherwise(pl.col("median_ms")),
        plan_json=pl.when(pl.col("i") == 1).then(None).otherwise(pl.col("plan_json")),
    )
    return df.drop("i")


@pytest.fixture(scope="module")
def prepared():
    return E.prepare(synthetic_dataset())


@pytest.fixture(scope="module")
def results():
    res, oof = E.evaluate(synthetic_dataset(), k=3, n_boot=50)
    return res, oof


def test_prepare_drops_errors_and_keeps_censored_without_label(prepared):
    p = prepared
    assert p.meta["rows_dropped_no_plan"] == 1 and p.meta["rows_censored"] == 1
    assert len(p.ms) == p.meta["rows_used"] == p.meta["rows"] - 1
    censored = ~p.ok
    assert np.isnan(p.ms[censored]).all() and p.slow[censored].all()
    assert not np.isnan(p.ms[p.ok]).any()


def test_all_splits_exist(prepared):
    names = [s.name for s in E.make_splits(prepared, k=3)]
    assert names == [
        "generated_to_handwritten",
        "grouped_kfold",
        "heldout_scale",
        "heldout_scale_and_templates",
        "leave_one_family_out",
    ]


def test_no_split_leaks(prepared):
    p = prepared
    for split in E.make_splits(p, k=3):
        tested = np.zeros(len(p.ms), dtype=bool)
        for train, test in split.folds:
            assert not (train & test).any()
            if split.name != "heldout_scale":  # the only split that shares templates by design
                assert not set(p.templates[train]) & set(p.templates[test]), split.name
            if split.name.startswith("heldout_scale"):
                assert set(p.scale[test]) == {"m"} and "m" not in set(p.scale[train])
            if split.name == "generated_to_handwritten":
                assert set(p.source[train]) == {"generated"}
                assert set(p.source[test]) == {"handwritten"}
            if split.name == "leave_one_family_out":
                assert len(set(p.family[test])) == 1 and not set(p.family[test]) & set(
                    p.family[train]
                )
            tested |= test
        if split.name == "grouped_kfold":
            assert tested.all()  # every row is tested exactly once across the folds


def test_overlapping_split_is_refused(prepared):
    everything = np.ones(len(prepared.ms), dtype=bool)
    bad = E.Split("bad", "train == test", [(everything, everything)])
    with pytest.raises(AssertionError, match="overlap"):
        E.run_split(prepared, bad)


def test_results_structure_and_censored_handling(results, prepared):
    res, oof = results
    assert set(res["splits"]) >= {"generated_to_handwritten", "grouped_kfold"}
    kfold = res["splits"]["grouped_kfold"]
    assert kfold["test_rows"] == len(prepared.ms)
    assert kfold["test_rows_labelled"] == int(prepared.ok.sum())  # censored row not in q-error
    for name in E.PREDICTORS:
        r = kfold["predictors"][name]
        assert r["rows"] == int(prepared.ok.sum())
        assert r["slow"]["actual_slow"] == int(prepared.slow.sum())  # censored row counted slow
        lo, hi = r["q_error_p50_ci"]["ci95"]
        assert lo <= r["q_error_p50_ci"]["point"] <= hi
    assert len(oof["pred"]) == int(prepared.ok.sum())
    assert res["interval"]["factor"] >= 1
    assert isinstance(res["gate"]["passed"], bool)
    assert "Gate:" in E.to_markdown(res)


def test_model_beats_baseline_when_structure_matters(results):
    """Sort plans are 3x slower at equal cost: only the plan-feature model can know that."""
    res, _ = results
    ratio = res["splits"]["grouped_kfold"]["gbm_over_baseline"]["q_error_p50_ratio"]
    assert ratio["point"] < 1


def test_evaluation_is_reproducible():
    a, _ = E.evaluate(synthetic_dataset(), k=3, n_boot=20)
    b, _ = E.evaluate(synthetic_dataset(), k=3, n_boot=20)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_gate_rules():
    def res(ci_p50, ci_p90):
        return {
            "splits": {
                E.HEADLINE: {
                    "gbm_over_baseline": {
                        "q_error_p50_ratio": {"point": 0.9, "ci95": ci_p50},
                        "q_error_p90_ratio": {"point": 0.5, "ci95": ci_p90},
                    }
                }
            }
        }

    assert E.gate(res([0.8, 0.95], [0.4, 0.6]))["passed"]
    assert not E.gate(res([0.8, 1.02], [0.4, 0.6]))["passed"]  # p50 not clearly better
    assert not E.gate(res([0.8, 0.95], None))["passed"]
    assert not E.gate({"splits": {}})["passed"]
