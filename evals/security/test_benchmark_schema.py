"""Security cases added in Stage 1.

- The read-only role (used for all timed runs) can read benchmark data but never change it.
- A "query" that tries to write, even if it slipped into the workload, cannot modify anything.
- Data tooling only ever drops schemas named bench_*.
"""

import contextlib

import psycopg
import pytest
from psycopg import sql

from querycast.data import spec as S
from querycast.data.load import generate_scale
from querycast.workload.runner import measure

WRITE_ATTEMPTS = [
    "INSERT INTO {s}.plans SELECT * FROM {s}.plans LIMIT 1",
    "UPDATE {s}.subscribers SET status = 'churned'",
    "DELETE FROM {s}.call_records",
    "TRUNCATE {s}.recharges",
    "DROP TABLE {s}.devices",
    "DROP SCHEMA {s} CASCADE",
    "CREATE TABLE {s}.evil (id int)",
    "CREATE INDEX evil_idx ON {s}.call_records (other_party)",
    "ALTER TABLE {s}.subscribers ADD COLUMN evil int",
    "VACUUM {s}.call_records",
    "ANALYZE {s}.call_records",
]


@pytest.mark.integration
@pytest.mark.parametrize("template", WRITE_ATTEMPTS)
def test_reader_cannot_modify_benchmark_schema(reader_conn, bench_schema, template):
    stmt = template.format(s=bench_schema)
    if stmt.startswith(("VACUUM", "ANALYZE")):
        # Postgres may only warn ("skipping") instead of raising; prove nothing was processed.
        before = _stats_time(reader_conn, bench_schema)
        with contextlib.suppress(psycopg.Error):
            reader_conn.execute(stmt)
        assert _stats_time(reader_conn, bench_schema) == before
        return
    with pytest.raises(psycopg.Error):
        reader_conn.execute(stmt)


@pytest.mark.integration
@pytest.mark.parametrize(
    "template", [w for w in WRITE_ATTEMPTS if not w.startswith(("VAC", "ANA"))]
)
def test_privileges_block_writes_even_with_read_only_mode_off(reader_conn, bench_schema, template):
    # Read-only transactions alone would block these; prove the *grants* are minimal too.
    reader_conn.execute("SET default_transaction_read_only = off")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader_conn.execute(template.format(s=bench_schema))


def _stats_time(conn, schema):
    return conn.execute(
        "SELECT last_vacuum, last_analyze FROM pg_stat_all_tables "
        "WHERE schemaname = %s AND relname = 'call_records'",
        (schema,),
    ).fetchone()


@pytest.mark.integration
def test_measuring_a_write_statement_changes_nothing(settings, bench_schema, admin_conn):
    count_sql = sql.SQL("SELECT count(*) FROM {}.call_records").format(sql.Identifier(bench_schema))
    before = admin_conn.execute(count_sql).fetchone()[0]
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as reader:
        reader.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(bench_schema)))
        m = measure(reader, "DELETE FROM call_records", runs=2, slow_ms=10_000)
    assert m["status"] == "error"
    assert admin_conn.execute(count_sql).fetchone()[0] == before


@pytest.mark.parametrize(
    "schema",
    [
        "public",
        "pg_catalog",
        "Bench_xs",
        "bench_",
        "bench_xs; DROP SCHEMA public CASCADE",
        'bench_xs" CASCADE; --',
        "bench_xs\n",
        "../bench_xs",
    ],
)
def test_data_tooling_refuses_non_benchmark_schemas(schema):
    with pytest.raises(ValueError, match="refusing"):
        S.check_schema_name(schema)
    # generate_scale checks the name before touching the database at all.
    with pytest.raises(ValueError):
        generate_scale(_NeverCalled(), S.SCALES["xs"], 1, "reader", schema=schema)


class _NeverCalled:
    autocommit = True

    def execute(self, *_args, **_kwargs):  # pragma: no cover
        raise AssertionError("database must not be touched")
