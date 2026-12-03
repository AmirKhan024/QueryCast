"""Runner logic that doesn't need a database: plan parsing, labels, timeouts, output schema."""

import json

import psycopg
import pytest

from querycast.workload.runner import (
    COLUMNS,
    analyze_summary,
    measure,
    plan_shape,
    query_id,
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
    # Real TIMING OFF output: JIT has Functions/Options but no Timing (verified on Postgres 18).
    doc["JIT"] = {"Functions": 9, "Options": {"Inlining": False, "Expressions": True}}
    doc["Serialization"] = {"Output Volume": 10399, "Format": "text"}
    s = analyze_summary(doc)
    assert s == {
        "execution_ms": 12.5,
        "planning_ms": 0.2,
        "actual_rows": 40.0,
        "shared_hit": 10,
        "shared_read": 3,
        "temp_written": 0,
        "jit_functions": 9,
        "serialized_kb": 10399,
        "shape": "Hash Join[Seq Scan(call_records),Hash[Index Scan(subscribers_pkey)]]",
    }


def test_analyze_summary_without_jit_or_serialization():
    s = analyze_summary(analyzed(1.0))
    assert s["jit_functions"] == 0 and s["serialized_kb"] == 0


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
    assert all("ANALYZE" in c and "TIMING OFF" in c and "SERIALIZE" in c for c in conn.calls[1:])
    assert m["censored"] is False and m["label_lower_bound_ms"] == 3.5


def test_slow_first_run_reduces_repeats_to_three():
    conn = FakeConn([PLAN, analyzed(9000.0), analyzed(8000.0), analyzed(8500.0)])
    m = measure(conn, "SELECT 1", runs=5, slow_ms=5000)
    assert m["n_runs"] == 3


def test_timeout_is_recorded_as_censored_not_raised():
    conn = FakeConn([PLAN, analyzed(100.0), psycopg.errors.QueryCanceled("timeout")])
    m = measure(conn, "SELECT 1", runs=5, slow_ms=1000, timeout_ms=30_000)
    assert m["status"] == "timeout" and m["censored"] is True
    assert m["runs_ms"] == [100.0]
    assert m["timeout_at_run"] == 1
    assert m["median_ms"] is None
    assert m["label_lower_bound_ms"] == 30_000  # the timed-out run took longer than this


def test_cold_first_run_timeout_gets_one_retry():
    canceled = psycopg.errors.QueryCanceled("timeout")
    conn = FakeConn([PLAN, canceled, analyzed(9.0), analyzed(3.0), analyzed(2.0)])
    m = measure(conn, "SELECT 1", runs=3, slow_ms=10_000, timeout_ms=30_000)
    assert m["status"] == "ok" and m["cold_retry"] is True
    assert m["runs_ms"] == [9.0, 3.0, 2.0] and m["median_ms"] == 2.5


def test_second_timeout_on_first_run_is_censored():
    canceled = psycopg.errors.QueryCanceled("timeout")
    conn = FakeConn([PLAN, canceled, canceled])
    m = measure(conn, "SELECT 1", runs=3, slow_ms=10_000, timeout_ms=30_000)
    assert m["status"] == "timeout" and m["timeout_at_run"] == 0 and m["runs_ms"] == []


def test_plan_change_between_explain_and_execution_is_flagged():
    conn = FakeConn([PLAN, analyzed(1.0, node="Merge Join"), analyzed(1.0, node="Merge Join")])
    m = measure(conn, "SELECT 1", runs=2, slow_ms=1000)
    assert m["plan_changed"] is True and m["n_distinct_plans"] == 2


def test_plan_flip_in_a_middle_run_is_caught():
    script = [PLAN, analyzed(1.0), analyzed(1.0, node="Merge Join"), analyzed(1.0)]
    m = measure(FakeConn(script), "SELECT 1", runs=3, slow_ms=1000)
    assert m["plan_changed"] is True and m["n_distinct_plans"] == 2


def test_query_id_is_stable_and_long():
    assert query_id("SELECT 1") == query_id("SELECT 1") != query_id("SELECT 2")
    assert len(query_id("SELECT 1")) == 16


def test_errors_are_recorded_with_type_only():
    conn = FakeConn([psycopg.errors.SyntaxError("secret detail")])
    m = measure(conn, "SELEC 1", runs=3, slow_ms=1000)
    assert m["status"] == "error" and m["error"] == "SyntaxError"


def test_to_frame_has_fixed_schema_even_for_partial_rows():
    df = to_frame([{"template_id": "x", "status": "timeout"}])
    assert df.columns == list(COLUMNS)
    assert df["median_ms"][0] is None
