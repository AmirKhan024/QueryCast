"""The database container is set up the way the rest of QueryCast expects."""

import pytest

pytestmark = pytest.mark.integration


def test_postgres_major_version(admin_conn):
    version = admin_conn.execute("SHOW server_version_num").fetchone()[0]
    assert int(version) >= 180000


def test_required_extensions_installed(admin_conn):
    rows = admin_conn.execute("SELECT extname FROM pg_extension").fetchall()
    names = {r[0] for r in rows}
    assert {"pg_stat_statements", "hypopg"} <= names


def test_pg_stat_statements_is_collecting(reader_conn):
    reader_conn.execute("SELECT 1")
    count = reader_conn.execute("SELECT count(*) FROM pg_stat_statements").fetchone()[0]
    assert count > 0


def test_reader_can_explain_and_use_hypothetical_indexes(reader_conn, sample_table):
    query = f"SELECT * FROM {sample_table} WHERE category = 7"  # noqa: S608 (test constant)
    before = reader_conn.execute(f"EXPLAIN (FORMAT JSON) {query}").fetchone()[0]
    assert before[0]["Plan"]["Node Type"] == "Seq Scan"

    # HypoPG works for the read-only role: hypothetical indexes live only in session memory.
    reader_conn.execute(
        f"SELECT * FROM hypopg_create_index('CREATE INDEX ON {sample_table} (category)')"  # noqa: S608
    )
    after = reader_conn.execute(f"EXPLAIN (FORMAT JSON) {query}").fetchone()[0]
    assert "hypopg" in str(after) or "Index" in str(after)
    assert after[0]["Plan"]["Node Type"] != "Seq Scan"
    reader_conn.execute("SELECT hypopg_reset()")
