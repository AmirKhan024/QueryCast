"""Security suite: HypoPG is usable only by the advisor role, and never leaks between requests."""

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from querycast.advisor import screen
from querycast.advisor.candidates import Candidate

pytestmark = pytest.mark.integration

HYPOPG_FUNCTIONS = """
SELECT p.oid::regprocedure::text
FROM pg_proc p
JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
JOIN pg_extension e ON e.oid = d.refobjid AND e.extname = 'hypopg'
"""


@pytest.fixture
def advisor_conn(settings, db_available):
    with psycopg.connect(**settings.advisor_conninfo()) as conn:
        yield conn


def test_only_the_advisor_may_execute_hypopg(admin_conn, settings):
    functions = [r[0] for r in admin_conn.execute(HYPOPG_FUNCTIONS)]
    assert len(functions) >= 8
    for fn in functions:
        for role, allowed in (
            ("public", False),
            (settings.db_api_user, False),
            (settings.db_reader_user, False),
            (settings.db_advisor_user, True),
        ):
            got = admin_conn.execute(
                "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, fn)
            ).fetchone()[0]
            assert got is allowed, (role, fn)


def test_api_role_is_refused_by_the_database_too(settings, db_available):
    """Layer 2 behind the guard: even raw SQL from the API role can't create one."""
    with (
        psycopg.connect(**settings.api_conninfo()) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("SELECT * FROM public.hypopg_create_index('CREATE INDEX ON x (y)')")


def test_advisor_role_attributes(admin_conn, settings):
    row = admin_conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolconnlimit, rolconfig, "
        "pg_has_role(rolname, 'pg_read_all_stats', 'member') FROM pg_roles WHERE rolname = %s",
        (settings.db_advisor_user,),
    ).fetchone()
    assert row is not None, "run docker/postgres/initdb/40-advisor-role.sh"
    superuser, createdb, createrole, connlimit, config, stats = row
    assert not (superuser or createdb or createrole or stats)
    assert 0 < connlimit <= 5
    for setting in ("default_transaction_read_only=on", "statement_timeout=5s", "lock_timeout=1s"):
        assert setting in config


def test_advisor_cannot_write_or_read_outside_the_benchmark(
    advisor_conn, bench_schema, sample_table
):
    """Even with read-only mode switched off, the role has no privilege to write."""
    advisor_conn.autocommit = True
    advisor_conn.execute(
        sql.SQL("SELECT count(*) FROM {}.plans").format(sql.Identifier(bench_schema))
    )
    advisor_conn.execute("SET default_transaction_read_only = off")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        advisor_conn.execute(sql.SQL("DELETE FROM {}.plans").format(sql.Identifier(bench_schema)))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        advisor_conn.execute("CREATE TABLE public.evil (a int)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        advisor_conn.execute("SELECT * FROM public.qc_test_items")


def _count(conn) -> int:
    n = conn.execute("SELECT count(*) FROM public.hypopg()").fetchone()[0]
    conn.rollback()
    return n


def test_pooled_connection_never_carries_hypothetical_indexes(settings, bench_schema):
    """A request that leaves a hypothetical index behind (bug, crash, bypass) can't affect the
    next request on the same pooled connection: the pool's reset hook removes it."""
    with ConnectionPool(
        kwargs=settings.advisor_conninfo(), min_size=1, max_size=1, reset=screen.reset
    ) as pool:
        with pool.connection() as conn:
            pid = conn.info.backend_pid
            conn.execute(
                "SELECT * FROM public.hypopg_create_index(%s)",
                (Candidate("plans", ("name",)).ddl(bench_schema).as_string(conn),),
            )
            assert _count(conn) == 1
        with pool.connection() as conn:
            assert conn.info.backend_pid == pid  # same server process
            assert _count(conn) == 0


def test_screener_cleans_up_after_an_error(advisor_conn, bench_schema):
    with (
        pytest.raises(screen.ScreenError),
        screen.Screener(advisor_conn, bench_schema) as s,
        s.hypothetical([Candidate("plans", ("name",))]),
    ):
        assert _hypo_in_transaction(advisor_conn) == 1
        s.explain("SELECT * FROM no_such_table")
    assert _count(advisor_conn) == 0


def _hypo_in_transaction(conn) -> int:
    return conn.execute("SELECT count(*) FROM public.hypopg()").fetchone()[0]


def test_screening_transaction_is_read_only(advisor_conn, bench_schema):
    with screen.Screener(advisor_conn, bench_schema):
        ro = advisor_conn.execute("SELECT current_setting('transaction_read_only')").fetchone()
        assert ro[0] == "on"
