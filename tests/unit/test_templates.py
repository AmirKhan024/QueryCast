"""Query templates: enough variety, valid rendering, deterministic parameters."""

from collections import Counter
from datetime import datetime

import pytest

from querycast.data import spec as S
from querycast.workload.templates import (
    FAMILIES,
    TEMPLATES,
    TEMPLATES_BY_ID,
    WorkloadContext,
    build_queries,
    render,
)


@pytest.fixture(scope="module", params=list(S.SCALES))
def ctx(request) -> WorkloadContext:
    return WorkloadContext(S.SCALES[request.param], 42)


def test_template_count_and_unique_ids():
    assert 30 <= len(TEMPLATES) <= 50
    assert len(TEMPLATES_BY_ID) == len(TEMPLATES)


def test_every_family_is_well_covered():
    counts = Counter(t.family for t in TEMPLATES)
    assert set(counts) == set(FAMILIES)
    assert min(counts.values()) >= 3


def test_queries_are_read_only_selects(ctx):
    for q in build_queries(ctx, 2):
        head = q.sql.lstrip().split()[0].upper()
        assert head in {"SELECT", "WITH"}, q.template_id
        assert "{" not in q.sql and "}" not in q.sql, q.template_id  # all placeholders filled


def test_each_template_yields_distinct_queries(ctx):
    queries = build_queries(ctx, 4)
    per_template = Counter(q.template_id for q in queries)
    # A few templates have small parameter spaces; most must reach the requested count.
    assert sum(1 for c in per_template.values() if c == 4) >= len(TEMPLATES) - 3
    assert len({q.sql for q in queries}) == len(queries)


def test_same_seed_same_queries_different_seed_different(ctx):
    a = [q.sql for q in build_queries(ctx, 3)]
    assert a == [q.sql for q in build_queries(ctx, 3)]
    assert a != [q.sql for q in build_queries(ctx, 3, seed=7)]


def test_parameters_stay_inside_the_data(ctx):
    for q in build_queries(ctx, 5):
        for key, value in q.params.items():
            if key in {"sid"}:
                assert 1 <= value <= ctx.scale.subscribers
            if key == "sids":
                assert all(1 <= v <= ctx.scale.subscribers for v in value) and value
            if key in {"cell"}:
                assert 1 <= value <= ctx.scale.cell_towers
            if key == "t1":
                assert S.WINDOW_START < value <= S.WINDOW_END
            if key == "t0" and q.template_id != "segment_plan_matrix":
                assert S.WINDOW_START <= value < S.WINDOW_END


def test_windows_span_minutes_to_weeks():
    ctx = WorkloadContext(S.SCALES["xs"], 42)
    widths = [
        (q.params["t1"] - q.params["t0"]).total_seconds()
        for q in build_queries(ctx, 8, ["calls_in_window_count"])
    ]
    assert min(widths) < 6 * 3600 and max(widths) > 2 * 86400


def test_render_quotes_strings_safely():
    t = TEMPLATES_BY_ID["subscribers_by_region_status"]
    text = render(t, {"region": "O'Brien'; DROP TABLE subscribers; --", "status": "active"})
    assert "'O''Brien''; DROP TABLE subscribers; --'" in text


def test_render_rejects_bad_parameters():
    t = TEMPLATES_BY_ID["sub_profile"]
    with pytest.raises(ValueError):
        render(t, {"wrong": 1})
    with pytest.raises(TypeError):
        render(t, {"sid": {"a": 1}})
    t2 = TEMPLATES_BY_ID["segment_plan_matrix"]
    with pytest.raises(ValueError, match="timezone"):
        render(t2, {"t0": datetime(2026, 6, 1)})  # noqa: DTZ001 (deliberately naive)


def test_id_lists_render_as_bigint_arrays():
    t = TEMPLATES_BY_ID["recharge_running_total"]
    assert "ARRAY[1, 2, 3]::bigint[]" in render(t, {"sids": [1, 2, 3]})


def test_unknown_template_ids_are_rejected():
    with pytest.raises(ValueError, match="unknown templates"):
        build_queries(WorkloadContext(S.SCALES["xs"]), 1, ["nope"])
