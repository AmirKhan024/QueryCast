"""Advisor catalog + candidates against real Postgres plans (hand-written + generated templates)."""

import psycopg
import pytest
from psycopg import sql

from querycast.advisor.candidates import candidates_for_plan
from querycast.advisor.catalog import read_catalog
from querycast.data.schema import INDEX_CONFIGS, apply_index_config, index_name
from querycast.data.spec import SCALES
from querycast.workload.generated import generate_templates
from querycast.workload.templates import WorkloadContext, build_queries

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def fk_schema(settings, bench_schema):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        apply_index_config(admin, bench_schema, "fk")
    return bench_schema


def test_catalog_matches_the_index_config(settings, fk_schema):
    with psycopg.connect(**settings.api_conninfo()) as conn:  # least-privileged role can read it
        cat = read_catalog(conn, fk_schema)
    names = {ix.name for ix in cat.indexes}
    assert {index_name(t, c) for t, c in INDEX_CONFIGS["fk"]} <= names
    pk = next(ix for ix in cat.indexes if ix.table == "call_records" and ix.primary)
    assert pk.columns == ("cdr_id",) and pk.unique
    assert cat.covering_index("call_records", ("subscriber_id",)) is not None
    assert cat.rows["call_records"] > 0 and "started_at" in cat.columns["call_records"]


def test_every_workload_plan_is_readable(settings, fk_schema):
    """No condition string in any real plan defeats the parser (hand-written + 200 generated)."""
    ctx = WorkloadContext(SCALES["xs"], 42)
    queries = build_queries(ctx, 1) + build_queries(
        ctx, 1, templates=generate_templates(200), seed=42
    )
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(fk_schema)))
        conn.execute("SET TimeZone = 'UTC'")
        cat = read_catalog(conn, fk_schema)
        unreadable, with_candidates = [], 0
        for q in queries:
            doc = conn.execute("EXPLAIN (VERBOSE, FORMAT JSON) " + q.sql).fetchone()[0][0]
            cands, found = candidates_for_plan(doc, cat)
            unreadable += [(q.template_id, u) for u in found.unparsed]
            with_candidates += bool(cands)
    assert unreadable == []
    assert with_candidates > len(queries) // 2
