"""Generated data in real Postgres: DB-enforced integrity, determinism, index configs."""

import json

import psycopg
import pytest
from psycopg import sql

from querycast.data.load import generate_scale, read_meta
from querycast.data.schema import CONSTRAINTS, INDEX_CONFIGS, TABLES, apply_index_config
from querycast.data.spec import SCALES

pytestmark = pytest.mark.integration

PKS = {
    "plans": "plan_id",
    "cell_towers": "cell_id",
    "subscribers": "subscriber_id",
    "devices": "device_id",
    "call_records": "cdr_id",
    "data_sessions": "session_id",
    "recharges": "recharge_id",
}


def _q(conn, query: str, schema: str, *args):
    return conn.execute(sql.SQL(query).format(sql.Identifier(schema)), args).fetchall()


def test_row_counts_match_scale_and_meta(admin_conn, bench_schema):
    meta = read_meta(admin_conn, bench_schema)
    assert meta["scale"] == "xs" and meta["seed"] == "42"
    counts = json.loads(meta["row_counts"])
    xs = SCALES["xs"]
    for table in TABLES:
        n = _q(admin_conn, f"SELECT count(*) FROM {{}}.{table}", bench_schema)[0][0]  # noqa: S608
        assert n == counts[table], table
    assert counts["call_records"] == xs.call_records
    assert counts["subscribers"] == xs.subscribers


def test_keys_and_foreign_keys_exist(admin_conn, bench_schema):
    rows = admin_conn.execute(
        "SELECT contype, count(*) FROM pg_constraint c "
        "JOIN pg_namespace n ON n.oid = c.connamespace JOIN pg_class t ON t.oid = c.conrelid "
        "WHERE n.nspname = %s AND t.relname = ANY(%s) GROUP BY contype",
        (bench_schema, list(TABLES)),
    ).fetchall()
    by_type = dict(rows)
    assert by_type["p"] == len(TABLES)  # one primary key per table
    assert by_type["u"] == 3  # plans.name, subscribers.msisdn, devices.imei
    assert by_type["f"] == 8
    assert len(CONSTRAINTS) == 12


def test_session_devices_belong_to_the_session_subscriber(admin_conn, bench_schema):
    bad = _q(
        admin_conn,
        "SELECT count(*) FROM {0}.data_sessions s JOIN {0}.devices d ON d.device_id = s.device_id "
        "WHERE d.subscriber_id <> s.subscriber_id",
        bench_schema,
    )[0][0]
    assert bad == 0


def test_timestamps_are_stored_as_utc_inside_the_window(admin_conn, bench_schema):
    lo, hi = _q(
        admin_conn,
        "SELECT min(started_at) AT TIME ZONE 'UTC', max(started_at) AT TIME ZONE 'UTC' "
        "FROM {}.call_records",
        bench_schema,
    )[0]
    assert str(lo).startswith("2026-06-01")
    assert str(hi) < "2026-08-30"


def test_planner_statistics_exist(admin_conn, bench_schema):
    analysed = admin_conn.execute(
        "SELECT count(DISTINCT tablename) FROM pg_stats WHERE schemaname = %s", (bench_schema,)
    ).fetchone()[0]
    assert analysed == len(TABLES)


def test_same_seed_reproduces_identical_tables(settings, admin_conn, bench_schema):
    copy = "bench_pytest_repro"
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        generate_scale(conn, SCALES["xs"], 42, settings.db_reader_user, schema=copy)
    try:
        for table, pk in PKS.items():
            digests = [
                _q(
                    admin_conn,
                    f"SELECT md5(string_agg(t::text, '|' ORDER BY {pk})) FROM {{}}.{table} t",  # noqa: S608
                    schema,
                )[0][0]
                for schema in (bench_schema, copy)
            ]
            assert digests[0] == digests[1], table
    finally:
        admin_conn.execute(f"DROP SCHEMA IF EXISTS {copy} CASCADE")


def _managed(conn, schema):
    return {
        r[0]
        for r in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = %s AND indexname LIKE 'qcx%%'",
            (schema,),
        )
    }


def test_index_configs_switch_cleanly_and_leave_other_indexes_alone(admin_conn, bench_schema):
    admin_conn.execute(
        sql.SQL("CREATE INDEX manual_idx ON {}.recharges (channel)").format(
            sql.Identifier(bench_schema)
        )
    )
    try:
        for config, wanted in INDEX_CONFIGS.items():
            names = apply_index_config(admin_conn, bench_schema, config)
            assert _managed(admin_conn, bench_schema) == set(names)
            assert len(names) == len(wanted)
        still_there = admin_conn.execute(
            "SELECT 1 FROM pg_indexes WHERE schemaname = %s AND indexname = 'manual_idx'",
            (bench_schema,),
        ).fetchone()
        assert still_there is not None
    finally:
        admin_conn.execute(
            sql.SQL("DROP INDEX IF EXISTS {}.manual_idx").format(sql.Identifier(bench_schema))
        )
        apply_index_config(admin_conn, bench_schema, "pk_only")


def test_reader_can_query_benchmark_tables(reader_conn, bench_schema):
    n = reader_conn.execute(
        sql.SQL("SELECT count(*) FROM {}.subscribers").format(sql.Identifier(bench_schema))
    ).fetchone()[0]
    assert n == SCALES["xs"].subscribers
