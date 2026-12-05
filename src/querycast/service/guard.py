"""SQL input guard: decide whether user-submitted SQL is safe to `EXPLAIN`.

All SQL from users is hostile until proven otherwise. The guard **parses** the text with
PostgreSQL's own parser (pglast bundles libpg_query, built from the PostgreSQL 18 source, the
same version as our server), so there is no gap between what we check and what the server
reads. Regular expressions are never used to judge SQL: comments, quoting and dollar-quoting
make them easy to fool.

Rules (all must pass):
1. One statement, and it is a plain `SELECT` (incl. `WITH ... SELECT`, `UNION`, `VALUES`).
   No other statement may appear anywhere, e.g. `WITH x AS (DELETE ...) SELECT ...`.
2. No `SELECT INTO` (creates a table), no `FOR UPDATE/SHARE` (row locks), no `$1` parameters
   (except for the workload collector, `allow_params=True`: pg_stat_statements stores queries with
   their values replaced by `$1, $2...`, and they are planned with `EXPLAIN (GENERIC_PLAN)`, which
   plans without any values; numbers are capped at MAX_PARAMS).
3. Tables: only the benchmark schema's tables (or CTE names defined in the query). Anything
   starting with `pg_` is refused, so the system catalogs can't be reached through the
   always-searched `pg_catalog` schema.
4. Functions: an allowlist of everyday SQL functions. Unknown functions are refused, which keeps
   out `pg_sleep`, `dblink`, `pg_read_file`, `query_to_xml` (runs a SQL string) and anything
   that could allocate huge memory while the planner folds constants (`repeat`, `lpad`...).
5. Types (casts): an allowlist of plain data types. This keeps out `reg*` types and their array
   forms (`'{postgres}'::_regrole` looks up catalog objects and leaks whether they exist),
   `%TYPE` references, and `bit(1000000)`. `char(n)`/`varchar(n)` lengths are capped: the
   planner folds `'x'::char(10485760)` into a 10 MB padded value.
6. Size limits: characters and AST nodes, so parsing and planning stay cheap. No function can
   multiply its input (`replace` is out: nested, it grows 1000x per level while planning).

This is layer 1. Behind it: plain EXPLAIN only (never ANALYZE), a read-only role, a READ ONLY
transaction that is always rolled back, a statement timeout, and a check of the relations in
the resulting plan (see `querycast.service.predict`).
"""

from dataclasses import dataclass, field

from pglast import ast, parse_sql
from pglast.parser import ParseError
from pglast.visitors import Visitor

MAX_SQL_CHARS = 20_000
MAX_AST_NODES = 5_000
MAX_CHAR_LENGTH = 1_000  # char(n) / varchar(n): padding allocates n characters per value
MAX_PARAMS = 100  # highest $n accepted with allow_params

# Plain data types a query may cast to (parser names; `int` arrives as pg_catalog.int4 etc.).
ALLOWED_TYPES = frozenset(
    {
        "int2", "int4", "int8", "float4", "float8", "numeric", "bool", "text", "varchar",
        "bpchar", "date", "time", "timetz", "timestamp", "timestamptz", "interval", "uuid",
    }
)  # fmt: skip
_LENGTH_TYPES = frozenset({"varchar", "bpchar"})

# Everyday SQL functions; none can sleep, touch files, run SQL strings or connect elsewhere.
# Volatile functions (random, clock_timestamp...) are left out: they don't help prediction.
ALLOWED_FUNCTIONS = frozenset(
    {
        # aggregates
        "count", "sum", "avg", "min", "max", "stddev", "stddev_pop", "stddev_samp",
        "variance", "var_pop", "var_samp", "bool_and", "bool_or", "every", "array_agg",
        "string_agg", "percentile_cont", "percentile_disc", "mode", "corr", "covar_pop",
        "covar_samp", "regr_slope", "regr_intercept", "regr_count",
        # window functions
        "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag",
        "lead", "first_value", "last_value", "nth_value",
        # date and time (EXTRACT / AT TIME ZONE / OVERLAPS parse to extract / timezone / overlaps)
        "date_trunc", "date_part", "extract", "date_bin", "now", "statement_timestamp",
        "transaction_timestamp", "age", "make_date", "make_time", "make_interval",
        "make_timestamp", "make_timestamptz", "to_char", "to_date", "to_timestamp", "timezone",
        "justify_days", "justify_hours", "justify_interval", "isfinite", "overlaps",
        # strings (TRIM / SUBSTRING / POSITION parse to btrim... / substring / position)
        "lower", "upper", "initcap", "length", "char_length", "character_length",
        "octet_length", "substring", "substr", "position", "strpos", "btrim", "ltrim", "rtrim",
        "left", "right", "split_part", "concat", "concat_ws", "starts_with",
        "reverse", "to_number",
        # math
        "abs", "round", "ceil", "ceiling", "floor", "trunc", "mod", "div", "power", "sqrt",
        "cbrt", "ln", "log", "log10", "exp", "sign", "width_bucket",
        # arrays and misc
        "unnest", "array_length", "cardinality", "num_nulls", "num_nonnulls",
    }
)  # fmt: skip

_STATEMENT_ALLOWED = "SelectStmt"
_FORBIDDEN_NODES = {
    "IntoClause": ("select_into", "SELECT INTO creates a table; only plain SELECT is allowed"),
    "LockingClause": ("locking_clause", "FOR UPDATE / FOR SHARE takes row locks"),
    "ParamRef": ("parameter", "parameters like $1 are not supported; use literal values"),
    "RangeTableFunc": ("forbidden_construct", "XMLTABLE is not supported"),
    "JsonTable": ("forbidden_construct", "JSON_TABLE is not supported"),
}


class UnsafeSQL(ValueError):
    """The SQL was refused. `code` is stable (for clients and tests); `message` is for people."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CheckedSQL:
    sql: str  # the original text, trimmed (sent to the server as-is after EXPLAIN)
    tables: frozenset[str] = field(default_factory=frozenset)
    functions: frozenset[str] = field(default_factory=frozenset)


def _names(items) -> list[str]:
    return [getattr(i, "sval", None) or "" for i in items or ()]


class _Walker(Visitor):
    def __init__(self, schema: str, tables: frozenset[str], allow_params: bool = False):
        super().__init__()
        self.schema = schema
        self.allow_params = allow_params
        self.allowed_tables = tables
        self.nodes = 0
        self.ctes: set[str] = set()
        self.relations: list[ast.RangeVar] = []
        self.tables: set[str] = set()
        self.functions: set[str] = set()

    def visit(self, ancestors, node):  # called for every AST node
        self.nodes += 1
        if self.nodes > MAX_AST_NODES:
            raise UnsafeSQL("too_complex", f"query is too complex (over {MAX_AST_NODES} nodes)")
        kind = type(node).__name__
        if kind.endswith("Stmt") and kind != _STATEMENT_ALLOWED:
            raise UnsafeSQL("not_select", f"only SELECT is allowed (found {kind[:-4].upper()})")
        if isinstance(node, ast.ParamRef) and self.allow_params:
            if not 1 <= (node.number or 0) <= MAX_PARAMS:
                raise UnsafeSQL("parameter", f"parameters are limited to $1..${MAX_PARAMS}")
        elif kind in _FORBIDDEN_NODES:
            raise UnsafeSQL(*_FORBIDDEN_NODES[kind])
        if isinstance(node, ast.CommonTableExpr):
            self.ctes.add(node.ctename)
        elif isinstance(node, ast.RangeVar):
            self.relations.append(node)  # judged after the walk, once all CTE names are known
        elif isinstance(node, ast.FuncCall):
            self._function(_names(node.funcname))
        elif isinstance(node, ast.TypeName):  # casts, and anywhere else a type is named
            self._type(node)

    def _function(self, parts: list[str]) -> None:
        # Special syntax (EXTRACT, TRIM...) arrives as pg_catalog.<name>; anything else
        # schema-qualified is refused rather than resolved.
        if len(parts) == 2 and parts[0] == "pg_catalog":
            parts = parts[1:]
        name = parts[-1].lower()
        if len(parts) != 1 or name not in ALLOWED_FUNCTIONS:
            shown = ".".join(parts)
            raise UnsafeSQL("function_not_allowed", f"function {shown}() is not allowed")
        self.functions.add(name)

    def _type(self, node: ast.TypeName) -> None:
        parts = _names(node.names)
        if len(parts) == 2 and parts[0] == "pg_catalog":
            parts = parts[1:]
        name = parts[-1].lower() if parts else ""
        shown = ".".join(parts)
        if node.pct_type or len(parts) != 1 or name not in ALLOWED_TYPES:
            raise UnsafeSQL("type_not_allowed", f"type {shown} is not allowed")
        for mod in node.typmods or ():
            value = getattr(getattr(mod, "val", None), "ival", None)
            if not isinstance(mod, ast.A_Const) or not isinstance(value, int):
                raise UnsafeSQL("type_not_allowed", f"type {shown} needs constant modifiers")
            if name in _LENGTH_TYPES and value > MAX_CHAR_LENGTH:
                raise UnsafeSQL(
                    "type_not_allowed", f"{shown} length is limited to {MAX_CHAR_LENGTH}"
                )

    def check_relations(self) -> None:
        for rel in self.relations:
            name = rel.relname
            if rel.catalogname or (rel.schemaname and rel.schemaname != self.schema):
                qualified = ".".join(p for p in (rel.catalogname, rel.schemaname, name) if p)
                raise UnsafeSQL("table_not_allowed", f"table {qualified} is not allowed")
            if name.lower().startswith("pg_"):
                raise UnsafeSQL("table_not_allowed", f"system table {name} is not allowed")
            if name in self.allowed_tables:
                self.tables.add(name)
            elif rel.schemaname or name not in self.ctes:
                raise UnsafeSQL("table_not_allowed", f"unknown table {name}")


def check_sql(
    text: str, schema: str, tables: frozenset[str], allow_params: bool = False
) -> CheckedSQL:
    """Return the checked SQL, or raise `UnsafeSQL` saying why it was refused.

    `allow_params`: accept `$n` placeholders (collected workloads only; plan them with
    `explain_sql(..., generic=True)`).
    """
    if not isinstance(text, str) or not text.strip():
        raise UnsafeSQL("empty", "no SQL given")
    if len(text) > MAX_SQL_CHARS:
        raise UnsafeSQL("too_long", f"SQL is longer than {MAX_SQL_CHARS} characters")
    if "\x00" in text:
        raise UnsafeSQL("nul_byte", "SQL contains a NUL byte")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # e.g. a lone surrogate, sent as "\ud800" in JSON
        raise UnsafeSQL("invalid_text", "SQL is not valid Unicode text") from None
    sql = text.strip()
    try:
        stmts = parse_sql(sql)
    except ParseError as exc:
        raise UnsafeSQL("syntax_error", f"syntax error: {exc}") from None
    except Exception:  # anything unexpected from the parser: refuse, never crash
        raise UnsafeSQL("syntax_error", "the SQL could not be parsed") from None
    if len(stmts) != 1:
        raise UnsafeSQL("multiple_statements", "send exactly one statement")
    walker = _Walker(schema, tables, allow_params)
    try:
        walker(stmts[0].stmt)
    except RecursionError:
        raise UnsafeSQL("too_complex", "query is nested too deeply") from None
    walker.check_relations()
    return CheckedSQL(sql, frozenset(walker.tables), frozenset(walker.functions))


EXPLAIN_PREFIX = "EXPLAIN (VERBOSE, FORMAT JSON) "
GENERIC_EXPLAIN_PREFIX = "EXPLAIN (GENERIC_PLAN, VERBOSE, FORMAT JSON) "


def explain_sql(checked: CheckedSQL, generic: bool = False) -> str:
    """The exact text sent to the server, re-parsed to prove it is one plain EXPLAIN.

    Belt and braces: the guard already proved `checked.sql` is a single SELECT, so prefixing it
    can't produce anything else, but the check is cheap and catches mistakes in this module.
    `generic`: plan `$n` placeholders without values (GENERIC_PLAN; still never executed).
    """
    return verify_explain((GENERIC_EXPLAIN_PREFIX if generic else EXPLAIN_PREFIX) + checked.sql)


def verify_explain(text: str) -> str:
    """Prove `text` is exactly one `EXPLAIN (VERBOSE, FORMAT JSON [, GENERIC_PLAN])` of one SELECT.

    Generic plans must be sent with the *simple* query protocol: with the extended protocol the
    server wants a value for every `$n`, and plans with the values given (a NULL `LIMIT $4`
    removes the Limit node), which is no longer the generic plan. The simple protocol would
    accept several statements, so this parse is what guarantees there is only one.
    """
    try:
        stmts = parse_sql(text)
    except Exception:
        raise UnsafeSQL("internal", "refused: EXPLAIN wrapper does not parse") from None
    stmt = stmts[0].stmt if len(stmts) == 1 else None
    options = (
        sorted((o.defname, getattr(o.arg, "sval", None)) for o in stmt.options or ())
        if isinstance(stmt, ast.ExplainStmt)
        else None
    )
    allowed = (
        [("format", "json"), ("verbose", None)],
        [("format", "json"), ("generic_plan", None), ("verbose", None)],
    )
    if options not in allowed or not isinstance(stmt.query, ast.SelectStmt):
        raise UnsafeSQL("internal", "refused: EXPLAIN wrapper check failed")
    return text
