"""Runner logic that doesn't need a database: plan parsing, labels, timeouts, output schema."""

import json

import psycopg
import pytest

from querycast.workload.runner import (
    COLUMNS,
    analyze_summary,
    measure,
    plan_shape,
    to_frame,
    warm_median,
)

PLAN = {
    "Plan": {
        "Node Type": "Hash Join",
        "Startup Cost": 1.5,
        "Total Cost": 120.25,
        "Plan Rows": 42,
        "Plan Width": 16,
        "Plans": [
            {"Node Type": "Seq Scan", "Relation Name": "call_records"},
            {
                "Node Type": "Hash",
                "Plans": [{"Node Type": "Index Scan", "Index Name": "subscribers_pkey"}],
            },
        ],
    }
}


def analyzed(ms: float, node: str = "Hash Join") -> dict:
    doc = json.loads(json.dumps(PLAN))
    doc["Plan"]["Node Type"] = node
    doc["Plan"].update({"Actual Rows": 40, "Shared Hit Blocks": 10, "Shared Read Blocks": 3})
    doc.update({"Execution Time": ms, "Planning Time": 0.2})
    return doc


class FakeConn:
    """Plays back EXPLAIN results in order; an Exception in the script is raised instead."""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[str] = []
        self._last = None

    def execute(self, query: str) -> "FakeConn":
        self.calls.append(query)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        self._last = item
        return self

    def fetchone(self):
        return [[self._last]]


def test_plan_shape_lists_nodes_and_targets():
    assert plan_shape(PLAN["Plan"]) == (
        "Hash Join[Seq Scan(call_records),Hash[Index Scan(subscribers_pkey)]]"
    )


def test_analyze_summary_reads_root_totals():
    doc = analyzed(12.5)
    doc["JIT"] = {"Timing": {"Total": 3.25}}
    s = analyze_summary(doc)
    assert s == {
        "execution_ms": 12.5,
        "planning_ms": 0.2,
        "actual_rows": 40.0,
        "shared_hit": 10,
        "shared_read": 3,
        "temp_written": 0,
        "jit_ms": 3.25,
    }


@pytest.mark.parametrize(
    ("runs", "expected"),
    [([10.0, 2.0, 4.0, 3.0], 3.0), ([10.0, 2.0], 2.0), ([5.0], 5.0), ([], None)],
)
def test_label_is_median_of_warm_runs(runs, expected):
    assert warm_median(runs) == expected


def test_measure_happy_path():
    conn = FakeConn(
        [PLAN, analyzed(9.0), analyzed(3.0), analyzed(2.0), analyzed(4.0), analyzed(5.0)]
    )
    m = measure(conn, "SELECT 1", runs=5, slow_ms=1000)
    assert m["status"] == "ok"
    assert m["runs_ms"] == [9.0, 3.0, 2.0, 4.0, 5.0]
    assert m["first_ms"] == 9.0
    assert m["median_ms"] == 3.5  # median of the 4 warm runs
    assert m["est_total_cost"] == 120.25 and m["est_rows"] == 42
    assert m["plan_changed"] is False
    assert conn.calls[0].startswith("EXPLAIN (FORMAT JSON) ")
    assert all("ANALYZE" in c and "TIMING OFF" in c for c in conn.calls[1:])


def test_slow_first_run_reduces_repeats_to_three():
    conn = FakeConn([PLAN, analyzed(9000.0), analyzed(8000.0), analyzed(8500.0)])
    m = measure(conn, "SELECT 1", runs=5, slow_ms=5000)
    assert m["n_runs"] == 3


def test_timeout_is_recorded_not_raised():
    conn = FakeConn([PLAN, analyzed(100.0), psycopg.errors.QueryCanceled("timeout")])
    m = measure(conn, "SELECT 1", runs=5, slow_ms=1000)
    assert m["status"] == "timeout"
    assert m["runs_ms"] == [100.0]
    assert m["median_ms"] is None  # censored: we only know it's at least the timeout


def test_plan_change_between_explain_and_execution_is_flagged():
    conn = FakeConn([PLAN, analyzed(1.0, node="Merge Join"), analyzed(1.0, node="Merge Join")])
    assert measure(conn, "SELECT 1", runs=2, slow_ms=1000)["plan_changed"] is True


def test_errors_are_recorded_with_type_only():
    conn = FakeConn([psycopg.errors.SyntaxError("secret detail")])
    m = measure(conn, "SELEC 1", runs=3, slow_ms=1000)
    assert m["status"] == "error" and m["error"] == "SyntaxError"


def test_to_frame_has_fixed_schema_even_for_partial_rows():
    df = to_frame([{"template_id": "x", "status": "timeout"}])
    assert df.columns == list(COLUMNS)
    assert df["median_ms"][0] is None
