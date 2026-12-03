"""Security suite: the database-side layers behind the SQL guard.

Each test sends SQL **straight to the explainer, bypassing the guard**, to prove the layer below
still holds on its own (defense in depth: one broken layer must not be enough).
"""

import pytest

from querycast.service.predict import PostgresExplainer, ServiceError

pytestmark = pytest.mark.integration


@pytest.fixture
def explainer(settings):
    e = PostgresExplainer(settings)
    e.open()
    yield e
    e.close()


def test_default_cursor_would_run_stacked_statements(reader_conn):
    """Why layer 5 exists: without parameters, psycopg uses the simple query protocol, which runs
    several statements. If this ever starts raising, the explainer test below still matters."""
    reader_conn.execute("SELECT 1; SELECT 2")


def test_explainer_refuses_stacked_statements_by_protocol(explainer, bench_schema):
    # A harmless second SELECT: read-only mode and privileges can't be what stops it.
    with pytest.raises(ServiceError) as err:
        explainer.explain("EXPLAIN (FORMAT JSON) SELECT 1; SELECT 2", bench_schema)
    assert "multiple commands" in err.value.message


def test_stacked_write_through_the_explainer_fails(explainer, bench_schema):
    with pytest.raises(ServiceError):
        explainer.explain("EXPLAIN (FORMAT JSON) SELECT 1; DROP TABLE plans", bench_schema)


@pytest.mark.parametrize(
    "sql",
    [
        "EXPLAIN (ANALYZE, FORMAT JSON) DELETE FROM plans",
        "EXPLAIN (ANALYZE, FORMAT JSON) UPDATE plans SET name = 'x'",
        "EXPLAIN (ANALYZE, FORMAT JSON) INSERT INTO plans SELECT * FROM plans",
        "EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM plans FOR UPDATE",
    ],
)
def test_read_only_transaction_blocks_writes_even_with_analyze(explainer, bench_schema, sql):
    with pytest.raises(ServiceError) as err:
        explainer.explain(sql, bench_schema)
    assert err.value.status == 422


def test_timeout_stops_execution_even_with_analyze(explainer, bench_schema, settings):
    with pytest.raises(ServiceError) as err:
        explainer.explain("EXPLAIN (ANALYZE, FORMAT JSON) SELECT pg_sleep(10)", bench_schema)
    assert err.value.code == "explain_timeout"


def test_session_settings_cannot_be_changed_for_later_requests(explainer, bench_schema):
    # Even if a SET slipped through, the transaction is rolled back: nothing persists.
    with explainer.pool.connection() as conn:
        before = conn.execute("SHOW statement_timeout").fetchone()[0]
        conn.rollback()
    with pytest.raises(ServiceError):
        explainer.explain("SET statement_timeout = 0", bench_schema)  # not a plan: fails
    with explainer.pool.connection() as conn:
        assert conn.execute("SHOW statement_timeout").fetchone()[0] == before
        conn.rollback()


def test_reader_cannot_see_password_hashes(explainer, bench_schema):
    with pytest.raises(ServiceError):
        explainer.explain("EXPLAIN (FORMAT JSON) SELECT rolpassword FROM pg_authid", bench_schema)


def test_schema_name_is_validated(explainer):
    with pytest.raises(ValueError):
        explainer.explain("EXPLAIN (FORMAT JSON) SELECT 1", "public; DROP TABLE plans")
