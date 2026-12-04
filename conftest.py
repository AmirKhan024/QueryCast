"""Shared pytest fixtures.

Integration tests need the Postgres container. Locally they are skipped with a clear message if it
isn't running; in CI (QC_REQUIRE_DB=1) an unreachable database is a failure, not a skip.
"""

import os

import psycopg
import pytest

from querycast.config import Settings


@pytest.fixture(scope="session")
def settings() -> Settings:
    # Short timeout so timeout tests run fast.
    return Settings(QC_READER_STATEMENT_TIMEOUT_MS=1000)


@pytest.fixture(scope="session")
def db_available(settings: Settings) -> None:
    try:
        with psycopg.connect(**settings.admin_conninfo()) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        if os.environ.get("QC_REQUIRE_DB") == "1":
            pytest.fail(f"database required but unreachable: {type(exc).__name__}")
        pytest.skip("database not running (start it with: docker compose up -d db)")


@pytest.fixture
def admin_conn(settings: Settings, db_available: None):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        yield conn


@pytest.fixture
def reader_conn(settings: Settings, db_available: None):
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as conn:
        yield conn


@pytest.fixture
def sample_table(admin_conn):
    """A small table owned by the admin role, dropped after the test."""
    admin_conn.execute("DROP TABLE IF EXISTS qc_test_items")
    admin_conn.execute(
        "CREATE TABLE qc_test_items (id int PRIMARY KEY, category int NOT NULL, note text)"
    )
    admin_conn.execute(
        "INSERT INTO qc_test_items SELECT g, g % 100, 'n' || g FROM generate_series(1, 20000) g"
    )
    admin_conn.execute("ANALYZE qc_test_items")
    yield "qc_test_items"
    admin_conn.execute("DROP TABLE IF EXISTS qc_test_items")


BENCH_TEST_SCHEMA = "bench_pytest"


@pytest.fixture(scope="session")
def bench_schema(settings: Settings, db_available: None):
    """The xs scale generated once into a throwaway schema, dropped after the test session."""
    from querycast.data.load import generate_scale
    from querycast.data.spec import SCALES

    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        generate_scale(
            conn,
            SCALES["xs"],
            42,
            settings.db_reader_user,
            schema=BENCH_TEST_SCHEMA,
            extra_roles=settings.extra_read_roles,
        )
    yield BENCH_TEST_SCHEMA
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {BENCH_TEST_SCHEMA} CASCADE")
