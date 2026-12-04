"""Workload scoring and greedy selection, with a hand-made fake 'database' so every number can be
checked on paper."""

import pytest

from querycast.advisor.candidates import Candidate
from querycast.advisor.score import Workload, WorkloadQuery, _prune, greedy
from querycast.advisor.screen import Evaluation, PlanEval

A = Candidate("call_records", ("subscriber_id",))
AB = Candidate("call_records", ("subscriber_id", "started_at"))
T = Candidate("call_records", ("started_at",))
S = Candidate("subscribers", ("home_region",))
MB = 2**20


class FakeDB:
    """Each query has a base latency and, per index, the latency when the planner uses it.

    The planner picks the fastest available index (or a fixed choice from `prefer`, to imitate a
    planner preferring a worse plan). Every call is recorded.
    """

    def __init__(self, table_of, base, faster, sizes=None, prefer=None):
        self.table_of, self.base, self.faster = table_of, base, faster
        self.sizes = sizes or {}
        self.prefer = prefer or {}
        self.calls: list[tuple[frozenset[str], tuple[Candidate, ...]]] = []

    def __call__(self, queries, cands):
        self.calls.append((frozenset(queries), tuple(cands)))
        plans = {}
        for qid in queries:
            options = [(ms, c) for c, ms in self.faster.get(qid, {}).items() if c in cands]
            forced = [o for o in options if o[1] == self.prefer.get((qid, frozenset(cands)))]
            ms, used = (
                (forced or [min(options, key=lambda o: o[0])])[0]
                if options
                else (
                    self.base[qid],
                    None,
                )
            )
            plans[qid] = PlanEval(
                cost=ms,
                predicted_ms=ms,
                used=frozenset({used}) if used else frozenset(),
                plan={"Plan": {"Node Type": "X", "Relation Name": self.table_of[qid]}},
            )
        sizes = {c: self.sizes.get(c, MB) for c in cands}
        return Evaluation(plans, sizes, {})


def workload(freqs, inserts=None):
    return Workload(
        tuple(WorkloadQuery(q, f"SELECT {q}", f) for q, f in freqs.items()), inserts or {}
    )


TABLE = {"q1": "call_records", "q2": "call_records", "q3": "subscribers"}


def no_write(_c):
    return 0.0


def test_picks_by_net_benefit_and_stops():
    db = FakeDB(
        TABLE,
        {"q1": 100.0, "q2": 50.0, "q3": 10.0},
        {"q1": {A: 20.0, AB: 2.0}, "q2": {T: 5.0}, "q3": {S: 9.99}},
    )
    w = workload({"q1": 10, "q2": 4, "q3": 1})
    sel = greedy(db, w, [A, AB, T, S], no_write)
    # AB saves 10*98 = 980 ms/h; T saves 4*45 = 180; A is dominated; S saves 0.01 (< 1% threshold)
    assert sel.chosen == [AB, T]
    assert [round(s.read_gain_ms_per_hour, 6) for s in sel.steps] == [980.0, 180.0]
    assert sel.before_ms_per_hour == pytest.approx(10 * 100 + 4 * 50 + 10)
    assert sel.after_read_ms_per_hour == pytest.approx(10 * 2 + 4 * 5 + 10)
    assert sel.net_ms_per_hour == pytest.approx(1160)
    assert "threshold" in sel.rejected[S]
    assert sel.storage_bytes == 2 * MB


def test_write_cost_can_reject_an_index():
    db = FakeDB(TABLE, {"q1": 100.0, "q2": 50.0, "q3": 10.0}, {"q1": {A: 10.0}})
    w = workload({"q1": 1, "q2": 1, "q3": 1}, inserts={"call_records": 1_000_000})
    # read gain 90 ms/h; 1M inserts/h at 0.001 ms each = 1000 ms/h of extra write work
    sel = greedy(db, w, [A], lambda c: 0.001)
    assert sel.chosen == []
    assert "net benefit" in sel.rejected[A]
    # the same index is worth it when the table is read-mostly
    sel = greedy(db, workload({"q1": 1, "q2": 1, "q3": 1}), [A], lambda c: 0.001)
    assert sel.chosen == [A]


def test_write_cost_counts_in_the_selection_totals():
    db = FakeDB(TABLE, {"q1": 100.0, "q2": 50.0, "q3": 10.0}, {"q1": {A: 10.0}})
    w = workload({"q1": 10, "q2": 1, "q3": 1}, inserts={"call_records": 1000})
    sel = greedy(db, w, [A], lambda c: 0.05)
    assert sel.after_write_ms_per_hour == pytest.approx(50.0)
    assert sel.steps[0].net_ms_per_hour == pytest.approx(900 - 50)
    assert sel.net_ms_per_hour == pytest.approx(900 - 50)


def test_unused_index_and_unread_table_are_rejected():
    db = FakeDB({"q1": "call_records"}, {"q1": 100.0}, {})
    sel = greedy(db, workload({"q1": 1}), [A, S], no_write)
    assert sel.chosen == []
    assert sel.rejected[A] == "no plan uses it"
    assert sel.rejected[S] == "no workload query reads its table"


def test_only_queries_on_the_candidates_table_are_replanned():
    db = FakeDB(TABLE, {"q1": 100.0, "q2": 50.0, "q3": 10.0}, {"q3": {S: 1.0}})
    greedy(db, workload({"q1": 1, "q2": 1, "q3": 1}), [S], no_write)
    with_s = [qs for qs, cands in db.calls if cands == (S,) and len(qs) < 3]
    assert with_s and all(qs == {"q3"} for qs in with_s)


def test_storage_budget_and_max_indexes():
    db = FakeDB(
        TABLE,
        {"q1": 100.0, "q2": 50.0, "q3": 10.0},
        {"q1": {AB: 2.0}, "q2": {T: 5.0}, "q3": {S: 1.0}},
        sizes={AB: 50 * MB, T: 10 * MB, S: 1 * MB},
    )
    w = workload({"q1": 10, "q2": 4, "q3": 1})
    sel = greedy(db, w, [AB, T, S], no_write, storage_budget_bytes=20 * MB)
    assert AB not in sel.chosen and sel.rejected[AB] == "over the storage budget"
    assert sel.storage_bytes <= 20 * MB
    assert len(greedy(db, w, [AB, T, S], no_write, max_indexes=1).chosen) == 1


def test_ties_prefer_the_smaller_index():
    db = FakeDB(
        {"q1": "call_records"},
        {"q1": 100.0},
        {"q1": {A: 10.0, AB: 10.0}},
        sizes={A: 1 * MB, AB: 3 * MB},
    )
    assert greedy(db, workload({"q1": 1}), [AB, A], no_write).chosen == [A]


def test_prune_drops_an_index_the_planner_stopped_using():
    # q1: A alone -> 10 ms; with A and T present the planner prefers T (also 10 ms), so A is
    # dead weight: removing it changes no latency and saves its write cost.
    db = FakeDB(
        TABLE,
        {"q1": 100.0, "q2": 50.0, "q3": 10.0},
        {"q1": {A: 10.0, T: 10.0}, "q2": {T: 5.0}},
        prefer={("q1", frozenset({A, T})): T},
    )
    w = workload({"q1": 1, "q2": 1, "q3": 1}, inserts={"call_records": 100})
    current = db(w.sql, [A, T]).plans
    assert _prune(db, w, [A, T], lambda c: 0.01, lambda p: p.predicted_ms, current) == [A]


def test_screening_without_a_latency_model_is_an_error():
    def no_model(queries, cands):
        plans = {
            q: PlanEval(1.0, None, frozenset(), {"Plan": {"Relation Name": "call_records"}})
            for q in queries
        }
        return Evaluation(plans, {}, {})

    with pytest.raises(ValueError, match="latency model"):
        greedy(no_model, workload({"q1": 1}), [A], no_write)
