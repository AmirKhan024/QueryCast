"""The measurement runner against real Postgres: every template runs, output is complete."""

import json

import polars as pl
import psycopg
import pytest
from psycopg import sql

from querycast.data.spec import SCALES
from querycast.workload.generated import generate_templates
from querycast.workload.runner import COLUMNS, CollectConfig, collect, measure
from querycast.workload.templates import TEMPLATES, WorkloadContext, build_queries

pytestmark = pytest.mark.integration

N_GEN = 10
N_TEMPLATES = len(TEMPLATES) + N_GEN


@pytest.fixture(scope="module")
def dataset(settings, bench_schema, tmp_path_factory):
    out = tmp_path_factory.mktemp("datasets")
    cfg = CollectConfig(
        scales=["xs"],
        per_template=1,
        runs=2,
        timeout_ms=10_000,
        schemas={"xs": bench_schema},
        generated=N_GEN,
        per_generated=1,
    )
    run_dir = collect(settings, cfg, out)
    return pl.read_parquet(run_dir / "workload.parquet"), json.loads(
        (run_dir / "manifest.json").read_text(encoding="utf-8")
    )


def test_every_template_runs_under_every_index_config(dataset):
    df, _ = dataset
    assert df.columns == list(COLUMNS)
    assert df.height == N_TEMPLATES * 3
    failures = df.filter(pl.col("status") != "ok").select("template_id", "status", "error")
    assert failures.height == 0, failures.to_dicts()
    combos = df.group_by("template_id", "index_config").len()
    assert combos.height == N_TEMPLATES * 3 and (combos["len"] == 1).all()


def test_rows_have_plans_and_measurements(dataset):
    df, _ = dataset
    assert df["median_ms"].min() > 0
    assert (df["n_runs"] == 2).all()
    assert df["est_total_cost"].min() > 0
    plan = json.loads(df["plan_json"][0])
    assert "Plan" in plan and "Total Cost" in plan["Plan"]
    assert df["sql_text"].str.contains("EXPLAIN").not_().all()  # raw query, not the wrapper
    assert df["serialized_kb"].null_count() == 0 and df["jit_functions"].null_count() == 0
    assert not df["censored"].any()
    # The same query (same id) is measured exactly once under each index config.
    assert df["query_id"].n_unique() == N_TEMPLATES
    assert (df.group_by("query_id", "index_config").len()["len"] == 1).all()


def test_indexes_change_plans(dataset):
    df, _ = dataset
    shapes = df.group_by("template_id").agg(pl.col("plan_shape").n_unique().alias("n"))
    # A good share of templates must get a different plan when indexes change.
    assert (shapes["n"] > 1).sum() >= N_TEMPLATES // 3


def test_manifest_records_environment(dataset):
    _, manifest = dataset
    assert manifest["complete"] is True
    assert manifest["rows_by_status"] == {"ok": N_TEMPLATES * 3}
    fp = manifest["fingerprint"]
    assert len(fp["hardware_id"]) == 12
    assert fp["server"]["version"].startswith("18")
    assert "work_mem" in fp["server"]["settings"]
    assert manifest["scales"]["xs"]["seed"] == "42"
    assert "numpy" in fp["client"] and "SERIALIZE" in manifest["label"]


def test_index_configs_are_measured_in_shuffled_order(dataset):
    df, _ = dataset
    positions = df.group_by("index_config").agg(pl.col("config_position").unique())
    assert positions.height == 3
    assert sorted(p[0] for p in positions["config_position"]) == [0, 1, 2]


def test_both_sources_are_measured_together(dataset):
    df, manifest = dataset
    assert df.group_by("source").agg(pl.col("template_id").n_unique()).sort("source").rows() == [
        ("generated", N_GEN),
        ("handwritten", len(TEMPLATES)),
    ]
    assert manifest["querygen_version"] == "1"
    assert manifest["dataset_version"] == "2"


def test_all_generated_templates_are_valid_sql(settings, bench_schema):
    queries = build_queries(WorkloadContext(SCALES["xs"], 42), 1, templates=generate_templates(200))
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(bench_schema)))
        for q in queries:
            conn.execute("EXPLAIN " + q.sql)  # raises on any invalid SQL


def test_timeout_is_recorded_and_connection_survives(settings, db_available):
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as conn:
        conn.execute("SET statement_timeout = 200")
        m = measure(conn, "SELECT pg_sleep(2)", runs=3, slow_ms=10_000, timeout_ms=200)
        assert m["status"] == "timeout" and m["censored"] is True and m["median_ms"] is None
        assert m["cold_retry"] is True and m["label_lower_bound_ms"] == 200
        assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_collect_refuses_missing_schema(settings, db_available, tmp_path):
    cfg = CollectConfig(scales=["xs"], schemas={"xs": "bench_does_not_exist"})
    with pytest.raises(RuntimeError, match="has no data"):
        collect(settings, cfg, tmp_path)
