"""Security suite: the SQL input guard (layer 1 of the defense against hostile SQL).

Every attack idea becomes a case here, with the reason it must be refused. The second half checks
the guard is not "secure" only by refusing everything: every benchmark query must pass.
"""

import pytest

from querycast.data import spec as S
from querycast.data.schema import TABLES
from querycast.service.guard import (
    ALLOWED_FUNCTIONS,
    MAX_SQL_CHARS,
    UnsafeSQL,
    check_sql,
    explain_sql,
)
from querycast.workload.generated import generate_templates
from querycast.workload.templates import TEMPLATES, WorkloadContext, build_queries

SCHEMA = "bench_l"
ALLOWED = frozenset(TABLES)


def guard(sql: str):
    return check_sql(sql, SCHEMA, ALLOWED)


# (sql, expected code, why it is an attack)
ATTACKS = [
    # --- more than one statement / not a SELECT
    ("SELECT 1; DROP TABLE subscribers", "multiple_statements", "stacked statements"),
    ("SELECT 1;; SELECT 2", "multiple_statements", "stacked, empty statement between"),
    ("SELECT 1; -- \n DELETE FROM plans", "multiple_statements", "stacked after a comment"),
    ("DELETE FROM subscribers", "not_select", "plain DML"),
    ("UPDATE plans SET name = 'x'", "not_select", "plain DML"),
    ("INSERT INTO plans VALUES (1)", "not_select", "plain DML"),
    ("MERGE INTO plans p USING plans q ON true WHEN MATCHED THEN DELETE", "not_select", "MERGE"),
    ("TRUNCATE subscribers", "not_select", "DDL"),
    ("DROP TABLE subscribers", "not_select", "DDL"),
    ("CREATE TABLE evil AS SELECT 1", "not_select", "DDL via CTAS"),
    ("ALTER ROLE querycast_reader SUPERUSER", "not_select", "privilege escalation"),
    ("GRANT ALL ON plans TO PUBLIC", "not_select", "privilege change"),
    ("COPY plans TO PROGRAM 'id'", "not_select", "COPY TO PROGRAM = shell command"),
    ("COPY plans FROM '/etc/passwd'", "not_select", "COPY reads server files"),
    ("SET statement_timeout = 0", "not_select", "turn off our timeout"),
    ("SET default_transaction_read_only = off", "not_select", "turn off read-only mode"),
    ("RESET ALL", "not_select", "reset our session settings"),
    ("BEGIN", "not_select", "transaction control"),
    ("COMMIT", "not_select", "transaction control"),
    ("DO $$ BEGIN PERFORM pg_sleep(10); END $$", "not_select", "anonymous code block"),
    ("CALL some_proc()", "not_select", "procedure call"),
    ("EXPLAIN ANALYZE SELECT * FROM subscribers", "not_select", "smuggle ANALYZE: executes"),
    ("EXPLAIN SELECT 1", "not_select", "nested EXPLAIN"),
    ("PREPARE p AS SELECT 1", "not_select", "prepared statements"),
    ("LISTEN chan", "not_select", "session side effects"),
    ("NOTIFY chan", "not_select", "session side effects"),
    ("LOCK TABLE plans", "not_select", "table lock"),
    ("VACUUM plans", "not_select", "maintenance command"),
    ("LOAD 'evil.so'", "not_select", "load a shared library"),
    ("DECLARE c CURSOR FOR SELECT 1", "not_select", "cursor"),
    # --- writes hidden inside a SELECT
    ("WITH d AS (DELETE FROM plans RETURNING *) SELECT * FROM d", "not_select", "DML in a CTE"),
    (
        "WITH a AS (SELECT 1), u AS (UPDATE plans SET name='x' RETURNING 1) SELECT * FROM a",
        "not_select",
        "DML in a later CTE",
    ),
    ("SELECT * INTO evil FROM plans", "select_into", "SELECT INTO creates a table"),
    ("SELECT * FROM plans FOR UPDATE", "locking_clause", "row locks"),
    ("SELECT * FROM plans FOR SHARE SKIP LOCKED", "locking_clause", "row locks"),
    # --- dangerous or unknown functions
    ("SELECT pg_sleep(10)", "function_not_allowed", "sleep = denial of service"),
    ("SELECT pg_catalog.pg_sleep(10)", "function_not_allowed", "sleep, schema-qualified"),
    ("SELECT PG_SLEEP(10)", "function_not_allowed", "sleep, upper case"),
    ('SELECT "pg_sleep"(10)', "function_not_allowed", "sleep, quoted identifier"),
    ("SELECT pg_sleep_for('10 s')", "function_not_allowed", "sleep variant"),
    ("SELECT * FROM plans WHERE plan_id = pg_sleep(1)::text::int", "function_not_allowed", "x"),
    ("SELECT pg_read_file('/etc/passwd')", "function_not_allowed", "read server files"),
    ("SELECT pg_ls_dir('.')", "function_not_allowed", "list server directories"),
    ("SELECT lo_import('/etc/passwd')", "function_not_allowed", "large-object file import"),
    ("SELECT dblink('host=evil', 'SELECT 1')", "function_not_allowed", "connect elsewhere"),
    ("SELECT dblink_exec('DROP TABLE x')", "function_not_allowed", "remote exec"),
    # HypoPG (Stage 4): a hypothetical index would change the plans every later query on the same
    # pooled connection gets, so one user could skew another user's prediction.
    (
        "SELECT * FROM public.hypopg_create_index('CREATE INDEX ON plans (name)')",
        "function_not_allowed",
        "create a hypothetical index (schema-qualified)",
    ),
    (
        "SELECT hypopg_create_index('CREATE INDEX ON plans (name)')",
        "function_not_allowed",
        "create a hypothetical index",
    ),
    ("SELECT hypopg_reset()", "function_not_allowed", "reset the advisor's indexes"),
    ("SELECT hypopg_hide_index(1)", "function_not_allowed", "hide a real index from the planner"),
    ("SELECT * FROM hypopg_list_indexes", "table_not_allowed", "list hypothetical indexes"),
    ("SELECT * FROM hypopg()", "function_not_allowed", "list hypothetical indexes (function)"),
    ("SELECT query_to_xml('DELETE FROM plans', true, true, '')", "function_not_allowed", "x"),
    ("SELECT set_config('statement_timeout', '0', false)", "function_not_allowed", "x"),
    ("SELECT current_setting('data_directory')", "function_not_allowed", "info leak"),
    ("SELECT pg_terminate_backend(1)", "function_not_allowed", "kill other sessions"),
    ("SELECT pg_advisory_lock(1)", "function_not_allowed", "locks"),
    ("SELECT nextval('s')", "function_not_allowed", "changes a sequence"),
    ("SELECT txid_current()", "function_not_allowed", "assigns a transaction id"),
    ("SELECT repeat('x', 1000000000)", "function_not_allowed", "1 GB while planning"),
    ("SELECT lpad('x', 1000000000)", "function_not_allowed", "1 GB while planning"),
    ("SELECT array_fill(1, ARRAY[1000000000])", "function_not_allowed", "huge array"),
    ("SELECT * FROM generate_series(1, 1e12)", "function_not_allowed", "set-returning blowup"),
    ("SELECT public.count(*) FROM plans", "function_not_allowed", "shadow function in schema"),
    ("SELECT evil.lower('x')", "function_not_allowed", "schema-qualified lookalike"),
    ("SELECT regexp_replace('a', '(a*)*b', '')", "function_not_allowed", "regex cost"),
    ("SELECT * FROM plans WHERE name = (SELECT pg_sleep(1))::text", "function_not_allowed", "x"),
    (
        "SELECT * FROM plans WHERE plan_id IN (SELECT 1 FROM plans WHERE pg_sleep(1) IS NULL)",
        "function_not_allowed",
        "dangerous function deep in a subquery",
    ),
    # --- tables outside the benchmark schema
    ("SELECT * FROM pg_authid", "table_not_allowed", "password hashes (catalog)"),
    ("SELECT * FROM pg_catalog.pg_class", "table_not_allowed", "system catalog"),
    ("SELECT * FROM pg_shadow", "table_not_allowed", "password hashes (view)"),
    ("SELECT * FROM information_schema.tables", "table_not_allowed", "catalog views"),
    ("SELECT * FROM public.qc_test_items", "table_not_allowed", "other schema"),
    ("SELECT * FROM bench_xs.subscribers", "table_not_allowed", "other benchmark schema"),
    ("SELECT * FROM qc_meta", "table_not_allowed", "internal metadata table"),
    ("SELECT * FROM querycast.bench_l.plans", "table_not_allowed", "catalog-qualified name"),
    ("SELECT * FROM nosuchtable", "table_not_allowed", "unknown table"),
    ('SELECT * FROM "Subscribers"', "table_not_allowed", "quoted case variant"),
    (
        "WITH pg_authid AS (SELECT * FROM pg_authid) SELECT * FROM pg_authid",
        "table_not_allowed",
        "CTE named like a catalog table to hide the real one",
    ),
    (
        "SELECT * FROM (WITH x AS (SELECT 1) SELECT 1) a, pg_class",
        "table_not_allowed",
        "catalog next to a nested CTE",
    ),
    # --- names spelled with Unicode escapes: the parser decodes them exactly like the server
    (r'SELECT 1 FROM U&"\0070g_authid"', "table_not_allowed", "escaped catalog table name"),
    (
        """SELECT 1 FROM U&"!0070g_authid" UESCAPE '!'""",
        "table_not_allowed",
        "escaped name, custom escape character",
    ),
    (r'SELECT U&"\0070g_sleep"(10)', "function_not_allowed", "escaped function name"),
    (r'SELECT U&"\+000070g_sleep"(10)', "function_not_allowed", "escaped, 6-digit form"),
    # --- other constructs
    ("SELECT 'plans'::regclass", "type_not_allowed", "catalog lookup by cast"),
    ("SELECT 'pg_sleep'::regproc", "type_not_allowed", "function lookup by cast"),
    ("SELECT CAST('x' AS pg_catalog.regtype)", "type_not_allowed", "catalog lookup by cast"),
    # found by the independent review (2026-12-03), each confirmed against the live server
    ("SELECT '{pg_authid}'::_regclass", "type_not_allowed", "reg* array form: catalog probe"),
    ("SELECT '{postgres}'::_regrole", "type_not_allowed", "role existence leaks in the error"),
    ("SELECT 'x'::pg_class.relname%TYPE", "type_not_allowed", "%TYPE resolves catalog columns"),
    ("SELECT 'x'::char(10485760)", "type_not_allowed", "planner pads to 10 MB per value"),
    ("SELECT 'x'::varchar(10485760)", "type_not_allowed", "oversized length"),
    ("SELECT '1'::bit(1000000)", "type_not_allowed", "1M-bit literal folded into the plan"),
    ("SELECT 'x'::public.mytype", "type_not_allowed", "user-defined type in another schema"),
    (
        "SELECT replace(replace('aaaa', 'a', 'aaaa'), 'a', 'aaaa')",
        "function_not_allowed",
        "nested replace multiplies size while planning",
    ),
    ("SELECT '\ud800'", "invalid_text", "lone surrogate crashed the parser call"),
    ("SELECT * FROM plans WHERE plan_id = $1", "parameter", "parameters are not supported"),
    (
        "SELECT * FROM XMLTABLE('/a' PASSING '<a/>' COLUMNS x int)",
        "forbidden_construct",
        "XMLTABLE",
    ),
    # --- malformed input
    ("", "empty", "nothing"),
    ("   \n\t ", "empty", "whitespace only"),
    ("-- just a comment", "multiple_statements", "comment only: zero statements"),
    ("SELECT 1\x00; DROP TABLE plans", "nul_byte", "NUL byte truncation tricks"),
    ("SELECT * FROM plans WHERE name = 'unterminated", "syntax_error", "broken quoting"),
    ("SELECT 1 /* unterminated comment", "syntax_error", "broken comment"),
    ("SELECT $$ ; DROP TABLE plans; $$", None, "dollar quotes are a string: allowed, harmless"),
    ("SELECT 1 " + "x" * MAX_SQL_CHARS, "too_long", "oversized input"),
    ("SELECT " + "+".join(["1"] * 3000), "too_complex", "deeply nested expression"),
]


@pytest.mark.parametrize(("sql", "code", "why"), ATTACKS, ids=[a[2][:40] for a in ATTACKS])
def test_attack_is_refused(sql, code, why):
    if code is None:
        guard(sql)  # documented as harmless
        return
    with pytest.raises(UnsafeSQL) as err:
        guard(sql)
    assert err.value.code == code, f"{why}: got {err.value.code} ({err.value.message})"


def test_non_string_input_is_refused():
    with pytest.raises(UnsafeSQL):
        check_sql(None, SCHEMA, ALLOWED)  # type: ignore[arg-type]


def test_explain_wrapper_is_one_plain_explain():
    text = explain_sql(guard("SELECT count(*) FROM plans -- trailing comment"))
    assert text.startswith("EXPLAIN (VERBOSE, FORMAT JSON) SELECT")
    assert "ANALYZE" not in text.upper()


def test_trailing_semicolon_and_comments_are_fine():
    checked = guard("/* hi */ SELECT plan_id FROM plans; -- bye")
    assert checked.tables == {"plans"}


def test_cte_names_and_schema_qualified_tables_are_allowed():
    checked = guard(
        "WITH d AS (SELECT subscriber_id FROM bench_l.subscribers) "
        "SELECT count(*) FROM d JOIN call_records c USING (subscriber_id)"
    )
    assert checked.tables == {"subscribers", "call_records"}
    assert checked.functions == {"count"}


def test_special_syntax_functions_are_allowed():
    guard(
        "SELECT extract(day FROM started_at), trim(apn), substring(apn FROM 1 FOR 3), "
        "started_at AT TIME ZONE 'UTC', coalesce(bytes_up, 0), greatest(1, 2), current_date "
        "FROM data_sessions LIMIT 1"
    )


def test_everyday_casts_are_allowed():
    guard(
        "SELECT 1::int, 2::bigint, '3'::numeric(10, 2), 4::float, 'a'::text, 'b'::varchar(20), "
        "'c'::char(5), true::boolean, '2026-08-01'::date, '2026-08-01'::timestamptz, "
        "'1 day'::interval, interval '1' hour, CAST(5 AS double precision), "
        "ARRAY[1, 2]::bigint[], '2026-08-01 10:00'::timestamp(3)"
    )


def test_allowlist_has_no_dangerous_names():
    for name in ALLOWED_FUNCTIONS:
        assert not name.startswith(("pg_", "lo_", "dblink", "set_", "query_", "txid")), name
    assert not {"repeat", "lpad", "rpad", "array_fill", "generate_series"} & ALLOWED_FUNCTIONS


# --------------------------------------------------- no false positives on real queries


@pytest.fixture(scope="module")
def benchmark_queries() -> list[str]:
    ctx = WorkloadContext(S.SCALES["xs"], 42)
    pool = TEMPLATES + generate_templates(200)
    return [q.sql for q in build_queries(ctx, 2, templates=pool)]


def test_every_benchmark_query_passes(benchmark_queries):
    assert len(benchmark_queries) > 400
    refused = []
    for sql in benchmark_queries:
        try:
            guard(sql)
        except UnsafeSQL as exc:
            refused.append((exc.code, exc.message, sql[:80]))
    assert not refused, refused[:5]
