"""Collector and simulator logic without a database: merging, guarding, rates, run plans."""

from datetime import UTC, datetime, timedelta

import pytest

from querycast.advisor import collect as C
from querycast.advisor import simulate as SIM
from querycast.advisor.collect_eval import _qstats, fidelity
from querycast.advisor.score import WorkloadQuery
from querycast.cli_advisor import _inserts

SCHEMA = "bench_s"


class FakeConn:
    """Answers `execute(...).fetchone()/fetchall()` from a list of canned results, in order."""

    def __init__(self, *results):
        self.results = list(results)
        self.sql: list[str] = []

    def execute(self, query, params=None):
        self.sql.append(query)
        self.current = self.results.pop(0)
        return self

    def fetchone(self):
        return self.current[0]

    def fetchall(self):
        return self.current


def test_merge_sums_by_text_and_ranks_by_total_time():
    rows = [
        (1, "SELECT 1 FROM plans WHERE plan_id = $1", 10, 50.0, 10, "app"),
        (2, "SELECT 2 FROM devices", 1, 400.0, 5, "app"),
        (3, "SELECT 1 FROM plans WHERE plan_id = $1", 30, 100.0, 30, "batch"),  # other role
    ]
    merged = C.merge(rows)
    assert [m.query for m in merged] == ["SELECT 2 FROM devices", rows[0][1]]
    m = merged[1]
    assert (m.calls, m.total_ms, m.rows) == (40, 150.0, 40)
    assert m.queryids == {1, 3} and m.roles == {"app", "batch"}
    assert m.mean_ms == pytest.approx(3.75)


def test_guard_keeps_parameterised_selects_and_says_why_others_are_refused():
    stmts = [
        C.Statement("SELECT * FROM call_records WHERE started_at >= $1::timestamptz"),
        C.Statement("UPDATE plans SET name = $1"),
        C.Statement("SELECT pg_sleep($1)"),
        C.Statement("SELECT * FROM pg_authid"),
        C.Statement(C.INSUFFICIENT),
        C.Statement("SAVEPOINT $1"),
        C.Statement("SELECT * FROM other_schema.plans"),
    ]
    out = C.guard(stmts, SCHEMA)
    assert [s.query for s, _ in out.accepted] == [stmts[0].query]
    codes = [code for _, code, _ in out.rejected]
    assert codes == [
        "not_select",
        "function_not_allowed",
        "table_not_allowed",
        "no_privilege",
        "syntax_error",
        "table_not_allowed",
    ]


def test_window_from_stats_reset_or_given():
    since = datetime.now(UTC) - timedelta(hours=2)
    win = C.window(FakeConn([(since,)]))
    assert win.source == "stats_reset" and win.hours == pytest.approx(2, abs=0.01)
    given = C.window(FakeConn([(since,)]), hours=0.5)
    assert (given.hours, given.source) == (0.5, "given")
    with pytest.raises(C.CollectError):
        C.window(FakeConn([(None,)]))
    with pytest.raises(C.CollectError):
        C.window(FakeConn([(since,)]), hours=0)
    just_now = C.window(FakeConn([(datetime.now(UTC),)]))
    assert just_now.hours == C.MIN_HOURS  # never divides by ~0


def test_insert_rates_unknown_when_stats_were_never_reset():
    rates, why = C.insert_rates(FakeConn([(None,)]), SCHEMA)
    assert rates is None and why.startswith("unknown")


def test_insert_rates_only_for_benchmark_tables():
    since = datetime.now(UTC) - timedelta(hours=10)
    conn = FakeConn([(since,)], [("call_records", 1000), ("not_ours", 50), ("plans", 0)])
    rates, why = C.insert_rates(conn, SCHEMA)
    assert rates == {"call_records": pytest.approx(100, rel=0.01)}
    assert "n_tup_ins" in why


def test_collect_rejects_bad_arguments_before_touching_the_database():
    with pytest.raises(C.CollectError):
        C.collect(None, None, "nope")  # type: ignore[arg-type]
    with pytest.raises(C.CollectError):
        C.collect(None, None, "s", top=0)  # type: ignore[arg-type]
    with pytest.raises(C.CollectError):
        C.collect(None, None, "s", top=C.MAX_TOP + 1)  # type: ignore[arg-type]


def test_simulator_runs_each_query_per_hour_times_hours_at_least_once():
    wl = [WorkloadQuery("a#0", "SELECT 1", 600.0), WorkloadQuery("b#0", "SELECT 2", 0.1)]
    plan = SIM.plan_runs(wl, hours=0.5)
    assert plan.runs == {"a#0": 300, "b#0": 1} and plan.total == 301
    seq = SIM.order(plan, seed=1)
    assert sorted(seq) == sorted(["a#0"] * 300 + ["b#0"])
    assert seq == SIM.order(plan, seed=1)  # repeatable
    assert seq != sorted(seq)  # shuffled
    with pytest.raises(SIM.SimulateError):
        SIM.plan_runs(wl, hours=0)
    with pytest.raises(SIM.SimulateError):
        SIM.plan_runs([WorkloadQuery("x", "SELECT 1", 1e9)], hours=1)


def test_simulator_refuses_a_database_not_flagged_as_sandbox():
    with pytest.raises(SIM.SimulateError, match="sandbox"):
        SIM.check_sandbox(FakeConn([(None,)]))
    with pytest.raises(SIM.SimulateError):
        SIM.check_sandbox(FakeConn([("off",)]))
    SIM.check_sandbox(FakeConn([("on",)]))


def test_fidelity_counts_calls_per_template_through_queryids():
    queryid_of = {"t1#0": 11, "t1#1": 11, "t2#0": 22, "t3#0": None}
    template_of = {q: q.split("#")[0] for q in queryid_of}
    runs = {"t1#0": 5, "t1#1": 5, "t2#0": 3, "t3#0": 2}
    recorded = {11: ("SELECT ... $1", 10), 22: ("SELECT ...", 2)}  # one t2 run timed out
    f = fidelity(queryid_of, template_of, runs, {"t2#0": 1}, recorded)
    assert f["templates"] == 3
    assert f["per_template"]["t1"] == {"entries": 1, "true_calls": 10, "collected_calls": 10}
    assert f["per_template"]["t2"]["true_calls"] == 2  # timeouts aren't recorded
    assert f["templates_calls_exact"] == 2  # t3 had no queryid
    assert f["entries_shared_by_templates"] == 0


def test_qstats_ignores_missing_and_reports_q_error():
    s = _qstats([(2.0, 1.0), (1.0, 1.0), (None, 3.0), (1.0, 4.0)])
    assert s["n"] == 3 and s["median_q"] == 2.0 and s["max_q"] == 4.0
    assert s["within_2x"] == pytest.approx(0.667, abs=0.001)
    assert _qstats([]) == {"n": 0}


def test_inserts_argument_parsing():
    assert _inserts(None) is None
    assert _inserts(["call_records=1000", "plans = 2"]) == {"call_records": 1000.0, "plans": 2.0}
    with pytest.raises(ValueError):
        _inserts(["call_records"])


def test_summarize_runs_reports_mean_and_range(tmp_path):
    import json

    from querycast.advisor.collect_eval import summarize_runs

    paths = []
    for i, (red, ratio) in enumerate([(0.4, 0.8), (0.5, 1.0)]):
        run = {
            "headline": {
                "collector_read_reduction": red,
                "reduction_ratio": ratio,
                "jaccard": None,
            },
            "overlap": {"collector": ["a"], "full": ["a", "b"]},
            "fidelity": {"templates": 2, "per_template": {}},
            "before_consistency": {"spread": 1.01},
        }
        path = tmp_path / f"collect-eval-x-{i}.json"
        path.write_text(json.dumps(run), encoding="utf-8")
        paths.append(path)
    out = json.loads(summarize_runs(paths, tmp_path).read_text(encoding="utf-8"))
    assert out["collector_read_reduction"] == {"mean": 0.45, "min": 0.4, "max": 0.5}
    assert out["reduction_ratio"]["mean"] == 0.9
    assert "jaccard" not in out  # no values, no summary
    assert len(out["runs"]) == 2 and out["fidelity"] == [{"templates": 2}] * 2
