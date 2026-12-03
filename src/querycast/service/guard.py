"""SQL input guard: decide whether user-submitted SQL is safe to `EXPLAIN`.

All SQL from users is hostile until proven otherwise. The guard **parses** the text with
PostgreSQL's own parser (pglast bundles libpg_query, built from the PostgreSQL 18 source, the
same version as our server), so there is no gap between what we check and what the server
reads. Regular expressions are never used to judge SQL: comments, quoting and dollar-quoting
make them easy to fool.

Rules (all must pass):
1. One statement, and it is a plain `SELECT` (incl. `WITH ... SELECT`, `UNION`, `VALUES`).
   No other statement may appear anywhere, e.g. `WITH x AS (DELETE ...) SELECT ...`.
2. No `SELECT INTO` (creates a table), no `FOR UPDATE/SHARE` (row locks), no `$1` parameters.
3. Tables: only the benchmark schema's tables (or CTE names defined in the query). Anything
   starting with `pg_` is refused, so the system catalogs can't be reached through the
   always-searched `pg_catalog` schema.
4. Functions: an allowlist of everyday SQL functions. Unknown functions are refused, which keeps
   out `pg_sleep`, `dblink`, `pg_read_file`, `query_to_xml` (runs a SQL string) and anything
   that could allocate huge memory while the planner folds constants (`repeat`, `lpad`...).
5. No casts to `reg*` types (they look up catalog objects by name).
6. Size limits: characters and AST nodes, so parsing and planning stay cheap.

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
        "left", "right", "split_part", "replace", "concat", "concat_ws", "starts_with",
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
    def __init__(self, schema: str, tables: frozenset[str]):
        super().__init__()
        self.schema = schema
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
        if kind in _FORBIDDEN_NODES:
            raise UnsafeSQL(*_FORBIDDEN_NODES[kind])
        if isinstance(node, ast.CommonTableExpr):
            self.ctes.add(node.ctename)
        elif isinstance(node, ast.RangeVar):
            self.relations.append(node)  # judged after the walk, once all CTE names are known
        elif isinstance(node, ast.FuncCall):
            self._function(_names(node.funcname))
        elif isinstance(node, ast.TypeCast):
            type_name = _names(node.typeName.names)[-1].lower()
            if type_name.startswith("reg"):
                raise UnsafeSQL("type_not_allowed", f"casts to {type_name} are not allowed")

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


def check_sql(text: str, schema: str, tables: frozenset[str]) -> CheckedSQL:
    """Return the checked SQL, or raise `UnsafeSQL` saying why it was refused."""
    if not isinstance(text, str) or not text.strip():
        raise UnsafeSQL("empty", "no SQL given")
    if len(text) > MAX_SQL_CHARS:
        raise UnsafeSQL("too_long", f"SQL is longer than {MAX_SQL_CHARS} characters")
    if "\x00" in text:
        raise UnsafeSQL("nul_byte", "SQL contains a NUL byte")
    sql = text.strip()
    try:
        stmts = parse_sql(sql)
    except ParseError as exc:
        raise UnsafeSQL("syntax_error", f"syntax error: {exc}") from None
    if len(stmts) != 1:
        raise UnsafeSQL("multiple_statements", "send exactly one statement")
    walker = _Walker(schema, tables)
    walker(stmts[0].stmt)
    walker.check_relations()
    return CheckedSQL(sql, frozenset(walker.tables), frozenset(walker.functions))


def explain_sql(checked: CheckedSQL) -> str:
    """The exact text sent to the server, re-parsed to prove it is one plain EXPLAIN.

    Belt and braces: the guard already proved `checked.sql` is a single SELECT, so prefixing it
    can't produce anything else, but the check is cheap and catches mistakes in this module.
    """
    text = "EXPLAIN (VERBOSE, FORMAT JSON) " + checked.sql
    stmts = parse_sql(text)
    stmt = stmts[0].stmt if len(stmts) == 1 else None
    options = (
        sorted((o.defname, getattr(o.arg, "sval", None)) for o in stmt.options or ())
        if isinstance(stmt, ast.ExplainStmt)
        else None
    )
    if options != [("format", "json"), ("verbose", None)] or not isinstance(
        stmt.query, ast.SelectStmt
    ):
        raise UnsafeSQL("internal", "refused: EXPLAIN wrapper check failed")
    return text
