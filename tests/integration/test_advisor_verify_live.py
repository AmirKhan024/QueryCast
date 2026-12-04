"""Sandbox verification against real Postgres (the xs test schema, `fk` index config).

The local/CI database counts as a sandbox: it is ours and holds only generated data. The module
fixture flags it (`qc.sandbox = on`), as `querycast-advisor` setup does.
"""

import psycopg
import pytest
from psycopg import sql

from querycast.advisor.candidates import Candidate
from querycast.advisor.verify import (
    SANDBOX_SETTING,
    Sandbox,
    SandboxError,
    VerifyConfig,
    verify_set,
)
from querycast.data.schema import apply_index_config

pytestmark = pytest.mark.integration

FAST = VerifyConfig(rounds=3, runs_per_arm=2, write_rounds=3, batch_rows=500, timeout_ms=20_000)
WINDOW = (
    "SELECT count(*), sum(duration_s) FROM call_records "
    "WHERE started_at >= '2026-07-01 08:00' AND started_at < '2026-07-01 09:00'"
)
LOOKUP = "SELECT * FROM plans WHERE plan_id = 3"
T = Candidate("call_records", ("started_at",))
R = Candidate("subscribers", ("home_region",))


@pytest.fixture(scope="module")
def schema(settings, bench_schema):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        apply_index_config(admin, bench_schema, "fk")
        db = admin.execute("SELECT current_database()").fetchone()[0]
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET {} = 'on'").format(
                sql.Identifier(db), sql.Identifier(*SANDBOX_SETTING.split("."))
            )
        )
    return bench_schema


@pytest.fixture
def box(settings, schema):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        b = Sandbox(conn, schema, settings.db_reader_user, FAST)
        b.drop_all()
        yield b
        b.drop_all()


def _count(conn, table: str) -> int:
    return conn.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
    ).fetchone()[0]


def test_refuses_a_database_not_flagged_as_sandbox(settings, schema):
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        conn.execute(f"SET {SANDBOX_SETTING} = 'off'")
        with pytest.raises(SandboxError, match="not flagged"):
            Sandbox(conn, schema, settings.db_reader_user)


def test_refuses_a_connection_in_a_transaction(settings, schema):
    with psycopg.connect(**settings.admin_conninfo()) as conn, pytest.raises(SandboxError):
        Sandbox(conn, schema, settings.db_reader_user)


def test_build_and_measure_a_helpful_index(box):
    built = box.build(T)
    assert built.size_bytes > 0 and built.name in box.managed_indexes()
    res = box.measure_reads(WINDOW, [built.name])
    assert res.used == [built.name]
    assert "qca_call_records__started_at" in res.with_shape
    assert "qca_" not in res.without_shape
    assert res.helped and res.speedup > 2, res.to_dict()
    # the transactional DROP INDEX was rolled back: the index is still there and valid
    valid = box.conn.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
        (f"{box.schema}.{built.name}",),
    ).fetchone()
    assert valid == (True,)


def test_unrelated_query_is_not_helped(box):
    built = box.build(T)
    res = box.measure_reads(LOOKUP, [built.name])
    assert res.used == [] and not res.helped


def test_query_runs_as_the_read_only_role(box):
    """Even a write smuggled into the measured text fails: the arm runs read-only as the reader."""
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        box.measure_reads("SELECT 1 FROM plans; DELETE FROM plans", [])


def test_write_overhead_leaves_the_data_unchanged(box):
    before = _count(box.conn, "call_records")
    w = box.measure_writes(T)
    assert len(w.with_ms) == len(w.without_ms) == FAST.write_rounds
    assert all(v > 0 for v in w.with_ms + w.without_ms)
    assert _count(box.conn, "call_records") == before
    assert box.conn.execute("SELECT to_regclass('qca_batch_call_records')").fetchone()[0] is None


def test_write_batch_respects_unique_text_columns(box):
    """subscribers.msisdn is UNIQUE: sampled rows must get new values, or every insert fails."""
    w = box.measure_writes(R)
    assert len(w.per_row_us) == FAST.write_rounds


def test_verify_set_end_to_end(box):
    v = verify_set(box, {"w": WINDOW, "l": LOOKUP}, [T, R], measure_writes=False)
    names = {b.name for b in v.built}
    assert names == {T.name, R.name}
    assert v.queries["w"].helped and v.queries["w"].used == [T.name]
    assert not v.queries["l"].helped
    assert set(v.leave_one_out[T.name]) == {"w"} and v.leave_one_out[R.name] == {}


def test_drop_all_removes_only_advisor_indexes(box, settings):
    box.build(T)
    box.drop_all()
    assert box.managed_indexes() == []
    left = box.conn.execute(
        "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname LIKE 'qcx%%'",
        (box.schema,),
    ).fetchone()[0]
    assert left > 0  # the fk config's own indexes are untouched
