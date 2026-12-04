"""Candidate generation from EXPLAIN (VERBOSE) plans.

The fixture holds real plans of the 41 hand-written templates (bench_s, `fk` index config). To
regenerate it: render `build_queries(WorkloadContext(get_scale("s")), 1)`, run
`EXPLAIN (VERBOSE, FORMAT JSON)` on each as the reader role with `search_path = bench_s` and
`TimeZone = UTC`, and store {template_id: {sql, plan}}.
"""

import json
import re
from pathlib import Path

import pytest
from psycopg import sql

from querycast.advisor.candidates import (
    PREFIX_OPCLASS,
    Candidate,
    candidates_for_plan,
    candidates_for_workload,
    extract,
)
from querycast.advisor.catalog import Catalog, IndexInfo
from querycast.data.schema import CONSTRAINTS, INDEX_CONFIGS, TABLES

FIXTURE = Path(__file__).parent / "fixtures" / "advisor_plans_bench_s_fk.json"
PLANS = {k: v["plan"] for k, v in json.loads(FIXTURE.read_text())["plans"].items()}

OPCLASS = {"bigint": "int8_ops", "integer": "int4_ops", "text": "text_ops"}


def _columns() -> dict[str, dict[str, str]]:
    out = {}
    for table, body in TABLES.items():
        cols = {}
        for line in body.strip().splitlines():
            name, typ = line.split()[:2]
            cols[name] = typ
        out[table] = cols
    return out


COLUMNS = _columns()


def catalog(config: str = "fk") -> Catalog:
    """The bench catalog for an index config, built from the schema code (no database)."""

    def ix(name, table, cols, unique=False, primary=False):
        ops = tuple(OPCLASS.get(COLUMNS[table][c], "x_ops") for c in cols)
        return IndexInfo(name, table, cols, ops, unique=unique, primary=primary)

    indexes = []
    for stmt in CONSTRAINTS:
        table = stmt.split()[2]
        for kind, cols in re.findall(r"ADD (PRIMARY KEY|UNIQUE) \(([^)]*)\)", stmt):
            cols = tuple(c.strip() for c in cols.split(","))
            indexes.append(
                ix(f"{table}_{kind}", table, cols, unique=True, primary=kind == "PRIMARY KEY")
            )
    for table, cols in INDEX_CONFIGS[config]:
        indexes.append(ix(f"qcx_{table}__{'_'.join(cols)}", table, cols))
    return Catalog("bench_s", {t: tuple(c) for t, c in COLUMNS.items()}, tuple(indexes))


def labels(cands) -> set[str]:
    return {c.label for c in cands}


def scan(table: str, alias: str, **conds) -> dict:
    node = {"Node Type": "Seq Scan", "Relation Name": table, "Alias": alias, "Schema": "bench_s"}
    node.update({k.replace("_", " "): v for k, v in conds.items()})
    return node


def plan(*nodes, **top) -> dict:
    root = {"Node Type": "Result", "Plans": list(nodes)}
    root.update({k.replace("_", " "): v for k, v in top.items()})
    return {"Plan": root}


# ---------------------------------------------------------------- real plans


def test_every_condition_in_the_workload_is_readable():
    for tid, doc in PLANS.items():
        assert extract(doc, catalog()).unparsed == [], tid


def test_rediscovers_the_hand_tuned_config_from_fk():
    """Every index of the `tuned` config that `fk` lacks is proposed (from plans alone)."""
    found = labels(candidates_for_workload(PLANS, catalog("fk")))
    missing = set(INDEX_CONFIGS["tuned"]) - set(INDEX_CONFIGS["fk"])
    assert missing
    for table, cols in missing:
        assert f"{table}({', '.join(cols)})" in found


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("calls_of_subscriber_window", "call_records(subscriber_id, started_at)"),
        ("last_calls_of_subscriber", "call_records(subscriber_id, started_at)"),  # ORDER BY
        ("latest_sessions_on_cell", "data_sessions(cell_id, started_at)"),
        ("subscribers_by_region_status", "subscribers(home_region, status)"),
        ("msisdn_prefix_search", f"subscribers(msisdn {PREFIX_OPCLASS})"),
        ("churned_but_active", "data_sessions(subscriber_id, started_at)"),  # join + range
        ("calls_in_window_count", "call_records(started_at)"),
    ],
)
def test_expected_candidate(template, expected):
    cands, _ = candidates_for_plan(PLANS[template], catalog())
    assert expected in labels(cands)


def test_point_lookups_on_keys_need_nothing():
    for tid in ("sub_by_msisdn", "sub_profile", "device_by_imei", "devices_of_subscriber"):
        cands, _ = candidates_for_plan(PLANS[tid], catalog())
        assert cands == set(), tid


def test_existing_indexes_remove_candidates():
    """Under `tuned`, the composite (subscriber_id, started_at) already exists."""
    cands, _ = candidates_for_plan(PLANS["calls_of_subscriber_window"], catalog("tuned"))
    assert "call_records(subscriber_id, started_at)" not in labels(cands)
    assert "call_records(started_at)" not in labels(cands)


def test_candidates_only_use_catalog_columns():
    cat = catalog()
    for c in candidates_for_workload(PLANS, cat):
        assert all(cat.has_column(c.table, col) for col in c.columns), c
        assert 1 <= len(c.columns) <= 3


def test_workload_keeps_the_source_queries():
    w = candidates_for_workload(PLANS, catalog())
    sources = w[Candidate("call_records", ("subscriber_id", "started_at"))]
    assert {"calls_of_subscriber_window", "last_calls_of_subscriber"} <= sources


# ---------------------------------------------------------------- condition forms


def _uses(doc):
    return extract(doc, catalog()).uses


def test_equality_range_in_list_between():
    doc = plan(
        scan(
            "call_records",
            "c",
            Filter="((c.cell_id = ANY ('{1,2}'::integer[])) AND (c.duration_s BETWEEN 1 AND 9)"
            " AND (c.started_at >= '2026-07-01'::timestamp with time zone)"
            " AND ('voice'::text = c.call_type))",
        )
    )
    u = _uses(doc)["c"]
    assert u.eq == {"cell_id", "call_type"}
    assert u.range == {"duration_s", "started_at"}


def test_join_condition_marks_both_sides():
    doc = plan(
        scan("call_records", "c"),
        scan("subscribers", "s"),
        Hash_Cond="(c.subscriber_id = s.subscriber_id)",
    )
    u = _uses(doc)
    assert u["c"].join == {"subscriber_id"} and u["s"].join == {"subscriber_id"}
    cands, _ = candidates_for_plan(doc, catalog("pk_only"))
    assert "call_records(subscriber_id)" in labels(cands)
    assert "subscribers(subscriber_id)" not in labels(cands)  # primary key


@pytest.mark.parametrize(
    "cond",
    [
        "((c.cell_id)::bigint = 5)",  # cast on the column: a plain index can't be used
        "(date_trunc('day'::text, c.started_at) = '2026-07-01'::timestamp with time zone)",
        "(c.other_party ~~ '%123'::text)",  # leading wildcard
        "((c.cell_id = 5) OR (c.duration_s = 3))",  # OR: out of scope
        "(c.cell_id <> 5)",
        "(c.cell_id = (c.duration_s + 1))",  # value depends on another column
        "(c.no_such_column = 5)",  # not in the catalog
    ],
)
def test_conditions_that_give_no_candidate(cond):
    cands, _ = candidates_for_plan(plan(scan("call_records", "c", Filter=cond)), catalog())
    assert cands == set()


def test_unknown_relation_and_other_schema_are_ignored():
    cte = {"Node Type": "CTE Scan", "Alias": "x", "Filter": "(x.cell_id = 5)"}
    other = scan("call_records", "o", Filter="(o.cell_id = 5)") | {"Schema": "public"}
    cands, _ = candidates_for_plan(plan(cte, other), catalog())
    assert cands == set()


def test_subplan_references_count_as_constants():
    doc = plan(scan("call_records", "c", Filter="(c.duration_s > (InitPlan 1).col1)"))
    assert _uses(doc)["c"].range == {"duration_s"}
    doc = plan(scan("call_records", "c", Filter="(c.cell_id = (hashed SubPlan 2))"))
    assert extract(doc, catalog()).unparsed == []


def test_unreadable_condition_is_reported_not_fatal():
    doc = plan(scan("call_records", "c", Filter="this is not ) sql"))
    assert extract(doc, catalog()).unparsed == ["this is not ) sql"]


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["c.started_at DESC"], ("started_at",)),
        (["c.cell_id", "c.started_at"], ("cell_id", "started_at")),
        (["c.cell_id", "c.started_at DESC"], None),  # mixed directions
        (["c.started_at NULLS FIRST"], None),
        (["(sum(c.duration_s)) DESC"], None),  # expression
    ],
)
def test_sort_keys(keys, expected):
    doc = plan(scan("call_records", "c"), Sort_Key=keys)
    u = _uses(doc).get("c")
    assert (u.sorts if u else []) == ([expected] if expected else [])


def test_column_limit():
    cond = "((c.cell_id = 1) AND (c.call_type = 'x') AND (c.direction = 'MO'))"
    cands, _ = candidates_for_plan(
        plan(scan("call_records", "c", Filter=cond + " AND (c.started_at > now())")), catalog()
    )
    assert all(len(c.columns) <= 3 for c in cands)
    assert "call_records(call_type, cell_id, direction)" in labels(cands)


# ---------------------------------------------------------------- DDL


def test_ddl_quotes_every_name():
    c = Candidate("call_records", ('we"ird', "started_at"))
    text = c.ddl("bench_s", c.name).as_string()
    assert text.startswith('CREATE INDEX "qca_call_records__we""ird_started_at" ON "bench_s"')
    assert '"we""ird", "started_at")' in text


def test_ddl_with_opclass_and_without_name():
    c = Candidate("subscribers", ("msisdn",), PREFIX_OPCLASS)
    assert (
        c.ddl("bench_s").as_string()
        == 'CREATE INDEX ON "bench_s"."subscribers" ("msisdn" "text_pattern_ops")'
    )
    assert isinstance(c.ddl("bench_s"), sql.Composed)


def test_index_names_fit_postgres_limit():
    c = Candidate("data_sessions", ("termination_cause", "subscriber_id", "started_at"))
    assert len(c.name.encode()) <= 63 and c.name.startswith("qca_")
