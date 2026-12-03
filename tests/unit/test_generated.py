"""Generated query templates: deterministic, varied, valid, and inside the guard rails."""

import re
from collections import Counter

import pytest

from querycast.data import spec as S
from querycast.workload.generated import FACTS, SHAPES, generate_templates
from querycast.workload.runner import CollectConfig, workload
from querycast.workload.templates import TEMPLATES, WorkloadContext, build_queries

GEN = generate_templates(200)


def _top_level(sql_text: str) -> str:
    """The SQL with everything inside parentheses removed (drops subqueries)."""
    out, depth = [], 0
    for ch in sql_text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def test_same_seed_same_templates_other_seed_different():
    again = generate_templates(200)
    assert [(t.id, t.sql) for t in GEN] == [(t.id, t.sql) for t in again]
    assert [t.sql for t in generate_templates(50, seed=8)] != [t.sql for t in GEN[:50]]


def test_ids_and_sql_are_unique():
    assert [t.id for t in GEN] == [f"gen_{i:03d}" for i in range(200)]
    assert len({t.sql for t in GEN}) == 200
    assert not {t.id for t in GEN} & {t.id for t in TEMPLATES}


def test_every_shape_and_feature_is_well_represented():
    shapes = Counter(t.family for t in GEN)
    assert set(shapes) == {f"gen_{s}" for s in SHAPES}
    assert min(shapes.values()) >= 10
    tags = Counter(tag for t in GEN for tag in t.tags)
    for feature, at_least in {
        "join": 50,
        "group_by": 20,
        "having": 5,
        "limit": 30,
        "window": 10,
        "exists": 10,
        "not_exists": 5,
        "in_subquery": 10,
        "distinct": 5,
        "distinct_on": 3,
        "group_by_expression": 3,
        "order_by_two": 3,
        "count_distinct": 5,
        "id_list": 10,
    }.items():
        assert tags[feature] >= at_least, feature


def test_at_most_one_event_table_outside_subqueries():
    for t in GEN:
        tables = re.findall(r"(?:FROM|JOIN) (\w+) ", _top_level(t.sql) + " ")
        assert sum(name in FACTS for name in tables) <= 1, t.sql


def test_no_correlated_scalar_subqueries():
    for t in GEN:
        select_list = t.sql.split(" FROM ", 1)[0]
        assert "(SELECT" not in select_list, t.sql


def test_window_queries_always_filter_time():
    for t in (t for t in GEN if "window" in t.tags):
        assert re.search(r"\.(started_at|recharged_at) >= \{p\d+\}", t.sql), t.sql


def test_generated_templates_are_marked():
    assert all(t.source == "generated" and t.family.startswith("gen_") for t in GEN)


@pytest.mark.parametrize("scale", list(S.SCALES))
def test_every_generated_template_renders_valid_parameters(scale):
    ctx = WorkloadContext(S.SCALES[scale], 42)
    queries = build_queries(ctx, 3, templates=GEN)
    assert {q.template_id for q in queries} == {t.id for t in GEN}
    for q in queries:
        assert q.sql.startswith("SELECT ") and "{" not in q.sql, q.sql
        assert q.source == "generated"
        for v in q.params.values():
            if isinstance(v, list):
                assert v and all(isinstance(i, int) for i in v)


def test_workload_combines_both_sources():
    ctx = WorkloadContext(S.SCALES["xs"], 42)
    cfg = CollectConfig(scales=["xs"], per_template=2, per_generated=1, generated=10)
    queries = workload(ctx, cfg, GEN[:10])
    by_source = Counter(q.source for q in queries)
    assert by_source["handwritten"] == 2 * len(TEMPLATES)
    assert by_source["generated"] == 10


def test_workload_template_filter_spans_both_pools():
    ctx = WorkloadContext(S.SCALES["xs"], 42)
    cfg = CollectConfig(scales=["xs"], template_ids=["sub_profile", "gen_003"], per_template=1)
    assert {q.template_id for q in workload(ctx, cfg, GEN)} == {"sub_profile", "gen_003"}
    with pytest.raises(ValueError, match="unknown templates"):
        workload(ctx, CollectConfig(scales=["xs"], template_ids=["gen_999"]), GEN)
