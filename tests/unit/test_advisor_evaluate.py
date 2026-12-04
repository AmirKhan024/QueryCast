"""Evaluation harness helpers: index sets, scenario, scoring arithmetic (no database)."""

import json
from pathlib import Path

import pytest

from querycast.advisor import evaluate as E
from querycast.advisor.candidates import Candidate
from querycast.advisor.verify import ABResult, WriteResult
from querycast.data.schema import INDEX_CONFIGS
from tests.unit.test_advisor_candidates import catalog

FIXTURE = Path(__file__).parent / "fixtures" / "advisor_plans_bench_s_fk.json"
PLANS = {k: v["plan"] for k, v in json.loads(FIXTURE.read_text())["plans"].items()}
T = Candidate("call_records", ("started_at",))
H = Candidate("subscribers", ("home_region", "status"))


def test_naive_set_is_single_columns_on_filtered_columns():
    naive = E.naive_set(PLANS, catalog("fk"))
    labels = {c.label for c in naive}
    assert "call_records(started_at)" in labels
    assert "subscribers(home_region)" in labels and "subscribers(status)" in labels
    assert all(len(c.columns) == 1 and c.opclass is None for c in naive)
    assert "call_records(subscriber_id)" not in labels  # fk already has it


def test_expert_set_is_tuned_minus_start():
    expert = E.expert_set("fk")
    assert Candidate("call_records", ("subscriber_id", "started_at")) in expert
    assert Candidate("devices", ("subscriber_id",)) not in expert  # in both fk and tuned
    assert len(E.expert_set("pk_only")) == len(INDEX_CONFIGS["tuned"])


def test_write_profiles():
    p = E.write_profiles({"call_records": 10.0})
    assert p["read_only"] == {}
    assert p["data_rate"] == {"call_records": 10.0}
    assert p["heavy_100x"] == {"call_records": 1000.0}


def test_workload_frequencies_split_over_parameter_sets():
    cfg = E.EvalConfig(scale="xs", params=4)
    workload, info = E.build_workload(cfg, {"seed": "42"})
    by_template: dict[str, float] = {}
    for q in workload:
        tid = q.qid.split("#")[0]
        by_template[tid] = by_template.get(tid, 0.0) + q.per_hour
    assert by_template["sub_by_msisdn"] == pytest.approx(E.FAMILY_PER_HOUR["lookup"])
    assert by_template["top_talkers"] == pytest.approx(E.FAMILY_PER_HOUR["top_n"])
    assert info["templates"] == 41 and info["queries"] == len(workload)


def test_every_family_has_a_frequency():
    from querycast.workload.generated import generate_templates
    from querycast.workload.templates import TEMPLATES

    families = {t.family for t in TEMPLATES} | {t.family for t in generate_templates(200)}
    assert families <= set(E.FAMILY_PER_HOUR)


def _ab(with_ms, without_ms, used=()):
    return ABResult(list(with_ms), list(without_ms), list(used), "", "")


def _measurement():
    reads = {
        "q1": _ab([1.0] * 3, [11.0] * 3, [T.name]),  # T saves 10 ms
        "q2": _ab([2.0] * 3, [2.0] * 3),  # untouched
        "q3": _ab([5.0] * 3, [4.0] * 3, [H.name]),  # H makes it 1 ms slower
    }
    m = E.SetMeasurement([T, H], reads, {T: 2**20, H: 2**20}, {T: 0.5, H: 0.25})
    m.loo = {T: {"q1": reads["q1"]}, H: {"q3": reads["q3"]}}
    return m


FREQ = {"q1": 100.0, "q2": 10.0, "q3": 50.0}
WRITES = {
    T: WriteResult("call_records", T.name, 1000, [2.0] * 3, [1.0] * 3),  # 1 us/row
    H: WriteResult("subscribers", H.name, 1000, [3.0] * 3, [1.0] * 3),  # 2 us/row
}


def test_summary_arithmetic():
    profiles = {"read_only": {}, "busy": {"call_records": 100_000.0}}
    s = E.summarize(_measurement(), FREQ, profiles, WRITES)
    assert s["read_ms_per_hour_before"] == pytest.approx(100 * 11 + 10 * 2 + 50 * 4)
    assert s["read_ms_per_hour_after"] == pytest.approx(100 * 1 + 10 * 2 + 50 * 5)
    assert s["profiles"]["read_only"]["net_ms_per_hour"] == pytest.approx(1000 - 50)
    # 100,000 inserts/h * 1 us = 100 ms/h of write work for T (none for H's table)
    assert s["profiles"]["busy"]["net_ms_per_hour"] == pytest.approx(950 - 100)
    # q3: 4 -> 5 ms is 0.8x (below 1/1.2) and 1 ms lost (over the 0.05 ms floor): a regression
    assert s["queries_helped"] == 1 and s["queries_regressed"] == 1
    assert set(s["regressed"]) == {"q3"}
    assert s["storage_mb"] == 2.0 and s["build_s"] == 0.75


def test_precision_and_break_even():
    m = _measurement()
    p = E.precision(m, FREQ, {}, WRITES)
    assert p["indexes"][T.label]["useful"] and not p["indexes"][H.label]["useful"]
    assert p["precision"] == 0.5
    be = E.break_even(m, FREQ, WRITES)
    assert be[T.label] == pytest.approx(1000 / 0.001)  # 1000 ms/h gain / 0.001 ms per row
    assert be[H.label] is None  # no gain: never worth it


def test_guard_bans_an_index_that_slows_a_query_even_when_its_net_is_positive():
    m = _measurement()
    slow = _ab([9.0] * 3, [6.0] * 3, [T.name])  # T also makes q4 3 ms slower
    m.loo[T] = {"q1": m.reads["q1"], "q4": slow}
    freq = {**FREQ, "q4": 1.0}
    # measured net: T saves 1000 ms/h on q1 and loses 3 on q4: the net rule keeps it ...
    assert E.net_positive(m, [T, H], freq, {}, WRITES) == [T]
    # ... the guard does not: q4 is a significant regression of at least 1 ms per run
    assert E.offenders(m, [T, H], 1.0) == {T: {"q4": 3.0}, H: {"q3": 1.0}}
    assert E.offenders(m, [T, H], 2.0) == {T: {"q4": 3.0}}
    assert E.offenders(m, [T, H], 5.0) == {}


def test_guard_ignores_noise_sized_slowdowns():
    m = _measurement()
    # 1.2x slower but only 0.02 ms per run: below the timer-noise floor, not a regression
    tiny = _ab([0.12] * 3, [0.10] * 3, [H.name])
    m.reads["q3"] = tiny
    m.loo[H] = {"q3": tiny}
    assert E.offenders(m, [T, H], 0.0) == {}


# Real timings (ms) of gen_037#2 from the dev run at scale m: slower with the whole set, and its
# plan used one index of the set, but that index's own leave-one-out A/B was not significant.
SET_WITH = [54.6915, 42.192, 40.4745, 41.3805, 43.856]
SET_WITHOUT = [30.6695, 32.207, 38.1355, 37.3935, 34.052]
LOO_NOISY = _ab([40.1, 33.0, 39.5, 34.2, 36.0], [36.5, 35.1, 34.0, 38.2, 33.9], [T.name])


def test_guard_blames_a_set_level_slowdown_on_the_only_index_the_plan_uses():
    m = _measurement()
    m.reads["q4"] = _ab(SET_WITH, SET_WITHOUT, [T.name])
    m.loo[T] = {"q1": m.reads["q1"], "q4": LOO_NOISY}
    assert m.reads["q4"].regressed and not LOO_NOISY.regressed
    assert E.offenders(m, [T, H], 1.0) == {T: {"q4": 9.804}, H: {"q3": 1.0}}


def test_guard_does_not_blame_a_slowdown_with_an_unchanged_plan_or_several_indexes():
    m = _measurement()
    m.reads["q4"] = _ab(SET_WITH, SET_WITHOUT, [])  # same plan both ways: noise, nobody to blame
    m.reads["q5"] = _ab(SET_WITH, SET_WITHOUT, [T.name, H.name])  # two used: leave-one-out decides
    m.loo[T] = {"q1": m.reads["q1"], "q5": LOO_NOISY}
    assert E.offenders(m, [T, H], 1.0) == {H: {"q3": 1.0}}


def test_guard_prefers_the_leave_one_out_figure_when_both_kinds_of_evidence_exist():
    m = _measurement()
    m.reads["q3"] = _ab([6.0] * 3, [4.0] * 3, [H.name])  # 2 ms lost in the set measurement
    assert E.offenders(m, [T, H], 1.0) == {H: {"q3": 1.0}}  # 1 ms in its own measurement


def test_fresh_generated_templates_are_unseen():
    default = E.EvalConfig(source="generated", generated=20)
    assert [t.id for t in E.fresh_templates(default)][:2] == ["gen_000", "gen_001"]
    fresh = E.fresh_templates(E.EvalConfig(source="generated", generated=40, gen_seed=777))
    train = {t.sql for t in E.generate_templates(200)}
    assert fresh and all(t.id.startswith("s777_gen_") for t in fresh)
    assert not {t.sql for t in fresh} & train
