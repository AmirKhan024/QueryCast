"""Security suite: the read-only role must not be able to change anything.

Every attack we think of becomes a case here. Later stages add the SQL-input guard cases.
"""

import psycopg
import pytest

pytestmark = pytest.mark.integration

WRITE_ATTEMPTS = [
    "INSERT INTO qc_test_items VALUES (999999, 1, 'x')",
    "UPDATE qc_test_items SET note = 'x' WHERE id = 1",
    "DELETE FROM qc_test_items WHERE id = 1",
    "TRUNCATE qc_test_items",
    "DROP TABLE qc_test_items",
    "CREATE TABLE qc_evil (id int)",
    "CREATE INDEX qc_evil_idx ON qc_test_items (note)",
    "ALTER TABLE qc_test_items ADD COLUMN evil int",
    "CREATE ROLE qc_evil_role",
    "COPY qc_test_items TO PROGRAM 'id'",
]


@pytest.mark.parametrize("sql", WRITE_ATTEMPTS)
def test_reader_cannot_write(reader_conn, sample_table, sql):
    with pytest.raises(psycopg.Error):
        reader_conn.execute(sql)


def test_writes_blocked_even_if_read_only_mode_is_switched_off(reader_conn, sample_table):
    # A session can turn off default_transaction_read_only; privileges must still stop it.
    reader_conn.execute("SET default_transaction_read_only = off")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        reader_conn.execute("INSERT INTO qc_test_items VALUES (999999, 1, 'x')")


def test_statement_timeout_stops_long_queries(reader_conn):
    with pytest.raises(psycopg.errors.QueryCanceled):
        reader_conn.execute("SELECT pg_sleep(5)")


def test_reader_is_not_superuser(reader_conn):
    is_super = reader_conn.execute(
        "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
    ).fetchone()[0]
    assert is_super is False
