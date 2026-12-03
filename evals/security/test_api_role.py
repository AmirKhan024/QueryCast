"""Security suite: the public API's database role has only what it needs (least privilege)."""

import psycopg
import pytest
from psycopg import sql

pytestmark = pytest.mark.integration


@pytest.fixture
def api_conn(settings, db_available):
    with psycopg.connect(**settings.api_conninfo(), autocommit=True) as conn:
        yield conn


def test_role_attributes(admin_conn, settings):
    row = admin_conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolconnlimit, rolconfig FROM pg_roles "
        "WHERE rolname = %s",
        (settings.db_api_user,),
    ).fetchone()
    assert row is not None, "run docker/postgres/initdb/30-api-role.sh"
    superuser, createdb, createrole, connlimit, config = row
    assert not (superuser or createdb or createrole)
    assert 0 < connlimit <= 10
    for setting in (
        "default_transaction_read_only=on",
        "lock_timeout=1s",
        "idle_in_transaction_session_timeout=10s",
    ):
        assert setting in config


def test_no_statistics_role_membership(admin_conn, settings):
    member = admin_conn.execute(
        "SELECT pg_has_role(%s, 'pg_read_all_stats', 'member')", (settings.db_api_user,)
    ).fetchone()[0]
    assert member is False


def test_cannot_read_tables_outside_the_benchmark(api_conn, sample_table):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api_conn.execute("SELECT * FROM public.qc_test_items")


def test_can_read_benchmark_data(api_conn, bench_schema):
    api_conn.execute(sql.SQL("SELECT count(*) FROM {}.plans").format(sql.Identifier(bench_schema)))


def test_cannot_write_even_benchmark_data(api_conn, bench_schema):
    api_conn.execute("SET default_transaction_read_only = off")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api_conn.execute(sql.SQL("DELETE FROM {}.plans").format(sql.Identifier(bench_schema)))
