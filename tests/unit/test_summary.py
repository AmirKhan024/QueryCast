"""Dataset summary statistics on a small hand-made frame."""

import pytest

from querycast.workload.runner import to_frame
from querycast.workload.summary import summarize


def _row(scale, config, cost, ms, status="ok", **extra):
    return {
        "scale": scale,
        "index_config": config,
        "template_id": f"t{int(cost)}",
        "family": "lookup",
        "status": status,
        "censored": status == "timeout",
        "est_total_cost": cost,
        "median_ms": ms if status == "ok" else None,
        "min_ms": ms,
        "max_ms": ms * 1.1 if ms else None,
        "first_ms": ms * 2 if ms else None,
        "est_rows": 10.0,
        "actual_rows": 100.0,
        "plan_shape": f"Seq Scan(t{int(cost)})",
        "plan_changed": False,
        "cold_retry": False,
        "jit_functions": 0,
        "source": "generated" if cost > 3 else "handwritten",
        "plan_json": '{"Plan": {"Node Type": "Seq Scan"}}',
        **extra,
    }


def test_summary_counts_and_rank_correlation():
    rows = [_row("xs", "pk_only", c, c / 10) for c in (1.0, 2.0, 3.0, 4.0)]
    rows.append(_row("xs", "fk", 5.0, None, status="timeout"))
    s = summarize(to_frame(rows))
    assert s["rows"] == 5
    assert s["status"] == {"ok": 4, "timeout": 1}
    xs = s["by_scale"]["xs"]
    assert xs["spearman_cost_vs_latency"] == pytest.approx(1.0)
    assert xs["index_configs"]["fk"]["censored"] == 1
    assert xs["index_configs"]["pk_only"]["sum_of_labels_ms"] == pytest.approx(1.0)
    assert s["root_row_estimate_q_error"]["p50"] == pytest.approx(10.0)
    assert s["run_noise"]["median_first_over_warm"] == pytest.approx(2.0)
    assert s["by_source"]["generated"]["templates"] == 2
    assert s["operator_templates"]["Seq Scan"] == {"all": 5, "generated": 2, "handwritten": 3}
