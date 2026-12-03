"""Load generated data into Postgres (benchmark database only; needs the admin role).

Steps for one scale:
  1. drop + recreate the scale's own schema (only `bench_*` names are allowed)
  2. create bare tables, bulk-load with COPY (much faster than INSERT)
  3. add primary keys, unique constraints, foreign keys (Postgres validates every reference)
  4. VACUUM ANALYZE: fresh planner statistics + visibility map (enables index-only scans)
  5. record what was generated in `qc_meta`; let the read-only role read the schema
"""

import json
import logging
import time
from datetime import UTC, datetime

import psycopg
from psycopg import sql

from querycast.data import spec as S
from querycast.data.generator import TelecomGenerator
from querycast.data.schema import CONSTRAINTS, TABLES, create_table_statements

logger = logging.getLogger("querycast.data")

CSV_OPTIONS = {
    "include_header": False,
    "datetime_format": "%Y-%m-%d %H:%M:%S",  # naive UTC; the session TimeZone is set to UTC
    "date_format": "%Y-%m-%d",
    "float_precision": 6,
    "null_value": "",  # an unquoted empty field is NULL in Postgres CSV format
}


def read_meta(conn: psycopg.Connection, schema: str) -> dict[str, str] | None:
    """What was generated into `schema`, or None if it doesn't exist / isn't complete."""
    S.check_schema_name(schema)
    found = conn.execute("SELECT to_regclass(%s)", (f"{schema}.qc_meta",)).fetchone()
    if found[0] is None:
        return None
    rows = conn.execute(sql.SQL("SELECT key, value FROM {}.qc_meta").format(sql.Identifier(schema)))
    return dict(rows.fetchall())


def generate_scale(
    conn: psycopg.Connection,
    scale: S.ScaleSpec,
    seed: int,
    reader_role: str,
    schema: str | None = None,
    chunk_rows: int = 1_000_000,
    extra_roles: tuple[str, ...] = (),
) -> dict:
    """Generate and load one scale. `conn` must be an admin connection in autocommit mode."""
    if not conn.autocommit:
        raise ValueError("generate_scale needs an autocommit connection (VACUUM can't run in a tx)")
    schema = S.check_schema_name(schema or scale.schema)
    ident = sql.Identifier(schema)
    timings: dict[str, float] = {}
    started = time.perf_counter()

    conn.execute("SET TimeZone = 'UTC'")
    conn.execute("SET maintenance_work_mem = '512MB'")  # faster index / key builds
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(ident))
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
    conn.execute(sql.SQL("SET search_path TO {}").format(ident))
    for stmt in create_table_statements(schema):
        conn.execute(stmt)

    rows: dict[str, int] = {}
    gen = TelecomGenerator(scale, seed)
    for table, chunks in gen.tables(chunk_rows):
        t = time.perf_counter()
        rows[table] = 0
        for df in chunks:
            expected = _columns(table)
            if df.columns != expected:
                raise RuntimeError(f"{table}: generator columns {df.columns} != DDL {expected}")
            copy_sql = sql.SQL("COPY {}.{} ({}) FROM STDIN (FORMAT csv)").format(
                ident, sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, df.columns))
            )
            with conn.cursor().copy(copy_sql) as copy:
                copy.write(df.write_csv(**CSV_OPTIONS))
            rows[table] += df.height
        timings[f"load_{table}_s"] = round(time.perf_counter() - t, 2)
        logger.info("%s.%s: %d rows loaded", schema, table, rows[table])

    t = time.perf_counter()
    for stmt in CONSTRAINTS:
        conn.execute(stmt)  # trusted constant DDL from schema.py
    timings["constraints_s"] = round(time.perf_counter() - t, 2)

    t = time.perf_counter()
    for table in TABLES:
        conn.execute(sql.SQL("VACUUM (ANALYZE) {}.{}").format(ident, sql.Identifier(table)))
    timings["vacuum_analyze_s"] = round(time.perf_counter() - t, 2)

    meta = {
        "scale": scale.name,
        "seed": str(seed),
        "generator_version": S.GENERATOR_VERSION,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "row_counts": json.dumps(rows),
    }
    conn.execute(
        sql.SQL("CREATE TABLE {}.qc_meta (key text PRIMARY KEY, value text NOT NULL)").format(ident)
    )
    with conn.cursor() as cur:
        cur.executemany(
            sql.SQL("INSERT INTO {}.qc_meta (key, value) VALUES (%s, %s)").format(ident),
            list(meta.items()),
        )
    # Read access for the reader role, plus e.g. the public API's role if it exists.
    for name in (reader_role, *extra_roles):
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone() is None:
            continue
        role = sql.Identifier(name)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident, role))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(ident, role))
    conn.execute("RESET search_path")

    timings["total_s"] = round(time.perf_counter() - started, 2)
    size = conn.execute(
        "SELECT pg_size_pretty(sum(pg_total_relation_size(c.oid))::bigint) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'r'",
        (schema,),
    ).fetchone()[0]
    logger.info("%s ready in %.1fs (%s on disk)", schema, timings["total_s"], size)
    return {"schema": schema, "rows": rows, "timings": timings, "size": size, **meta}


def _columns(table: str) -> list[str]:
    cols = []
    for line in TABLES[table].strip().splitlines():
        line = line.strip()
        if line and not line.startswith("--"):
            cols.append(line.split()[0])
    return cols
