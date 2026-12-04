"""Candidate indexes, read off a query's EXPLAIN (VERBOSE) plan.

Why the plan and not the SQL text: the planner has already resolved aliases, CTEs, subqueries
and views to real tables, and with VERBOSE every column is written as `alias.column`, with
aliases made unique. So each scan node says which table it reads, and its conditions say which
columns are compared and how:

    Seq Scan on subscribers s   Filter: ((s.status = 'active') AND (s.home_region = 'Kerala'))
    Hash Join                   Hash Cond: (d.subscriber_id = s.subscriber_id)
    Sort                        Sort Key: call_records.started_at DESC

Each condition string is parsed with PostgreSQL's own parser (pglast), never with regular
expressions, and every column is checked against the catalog before it can appear in a
candidate. Literal values (which came from the user) are ignored.

Column roles and the candidates they produce (B-tree, at most `max_columns` columns):
  equality   (=, IN)       -> single columns; all equality columns together
  range      (<, >=, ...)  -> equality columns + one range column   e.g. (subscriber_id, started_at)
  join       (a.x = b.y)   -> join column alone (nested-loop lookups); join column + range column
  sort       (ORDER BY)    -> equality columns + sort columns (an index can return rows in order)
  group      (GROUP BY)    -> equality columns + group columns
  prefix     (LIKE 'ab%')  -> text_pattern_ops index (a plain B-tree can't, under en_US collation)

Over-generating is fine: HypoPG screening and sandbox measurement decide what is kept.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from pglast import ast, enums, parse_sql
from psycopg import sql

from querycast.advisor.catalog import Catalog

MAX_COLUMNS = 3
PREFIX_OPCLASS = "text_pattern_ops"
INDEX_PREFIX = "qca_"  # real indexes the advisor builds (sandbox only)

_EQ_OPS = {"="}
_RANGE_OPS = {"<", "<=", ">", ">="}
_LIKE_OPS = {"~~"}
_COND_KEYS = ("Filter", "Index Cond", "Recheck Cond", "Hash Cond", "Merge Cond", "Join Filter")
_ORDER_KEYS = ("Sort Key", "Presorted Key")
# EXPLAIN prints subquery results in a form that isn't SQL: "(InitPlan 1).col1", "(SubPlan 2)",
# "(hashed SubPlan 1)". They are values computed elsewhere, so they become a parameter (= a
# constant for our purposes). Only server output is rewritten here, never user SQL to be judged.
_SUBPLAN = re.compile(r"\((?:hashed )?(?:InitPlan|SubPlan) \d+\)(?:\.col\d+)?")


@dataclass(frozen=True, order=True)
class Candidate:
    table: str
    columns: tuple[str, ...]
    opclass: str | None = None  # None = the type's default operator class

    @property
    def label(self) -> str:
        cols = ", ".join(f"{c} {self.opclass}" if self.opclass else c for c in self.columns)
        return f"{self.table}({cols})"

    @property
    def name(self) -> str:
        """Deterministic name for the real index (≤ 63 bytes, PostgreSQL's identifier limit)."""
        base = f"{INDEX_PREFIX}{self.table}__{'_'.join(self.columns)}"
        if self.opclass:
            base += "__pattern"
        return base[:63]

    def ddl(self, schema: str, name: str | None = None) -> sql.Composed:
        """CREATE INDEX statement; every name is quoted as an identifier, never pasted in."""
        cols = sql.SQL(", ").join(
            sql.SQL("{} {}").format(sql.Identifier(c), sql.Identifier(self.opclass))
            if self.opclass
            else sql.Identifier(c)
            for c in self.columns
        )
        target = sql.SQL("ON {}.{} ({})").format(
            sql.Identifier(schema), sql.Identifier(self.table), cols
        )
        if name is None:
            return sql.SQL("CREATE INDEX ") + target
        return sql.SQL("CREATE INDEX {} ").format(sql.Identifier(name)) + target


@dataclass
class ColumnUse:
    """How one table (one alias of it) is used by a plan."""

    table: str
    eq: set[str] = field(default_factory=set)
    range: set[str] = field(default_factory=set)
    join: set[str] = field(default_factory=set)
    prefix: set[str] = field(default_factory=set)
    sorts: list[tuple[str, ...]] = field(default_factory=list)
    groups: list[tuple[str, ...]] = field(default_factory=list)


@dataclass
class Extraction:
    uses: dict[str, ColumnUse]  # alias -> use
    unparsed: list[str] = field(default_factory=list)  # condition strings we couldn't read


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", ()):
        yield from walk(child)


def _parse_expr(text: str) -> ast.Node | None:
    try:
        stmts = parse_sql("SELECT " + _SUBPLAN.sub("$1", text))
    except Exception:  # noqa: BLE001 - unreadable server output: skip it, never crash
        return None
    if len(stmts) != 1 or not isinstance(stmts[0].stmt, ast.SelectStmt):
        return None
    targets = stmts[0].stmt.targetList or ()
    return targets[0].val if len(targets) == 1 else None


def _parse_order(text: str) -> tuple[ast.SortBy, ...] | None:
    try:
        stmts = parse_sql("SELECT 1 ORDER BY " + text)
    except Exception:  # noqa: BLE001
        return None
    stmt = stmts[0].stmt if len(stmts) == 1 else None
    return tuple(stmt.sortClause or ()) if isinstance(stmt, ast.SelectStmt) else None


def _conjuncts(node: ast.Node) -> Iterator[ast.Node]:
    if isinstance(node, ast.BoolExpr) and node.boolop == enums.BoolExprType.AND_EXPR:
        for arg in node.args:
            yield from _conjuncts(arg)
    else:
        yield node


def _column(node: Any) -> tuple[str, str] | None:
    """`alias.column` if `node` is a bare column reference (a cast or function hides the index)."""
    if isinstance(node, ast.ColumnRef):
        parts = [getattr(f, "sval", None) for f in node.fields]
        if len(parts) == 2 and all(isinstance(p, str) for p in parts):
            return parts[0], parts[1]
    return None


def _has_column(node: Any) -> bool:
    if isinstance(node, ast.ColumnRef):
        return True
    if isinstance(node, ast.Node):
        return any(_has_column(getattr(node, a)) for a in node)
    if isinstance(node, tuple | list):
        return any(_has_column(n) for n in node)
    return False


def _string_const(node: Any) -> str | None:
    if isinstance(node, ast.TypeCast):
        node = node.arg
    if isinstance(node, ast.A_Const) and isinstance(node.val, ast.String):
        return node.val.sval
    return None


def _is_prefix_pattern(pattern: str | None) -> bool:
    return bool(pattern) and pattern[0] not in "%_" and not pattern.startswith("\\")


class _Collector:
    def __init__(self, aliases: dict[str, str], catalog: Catalog):
        self.aliases = aliases
        self.catalog = catalog
        self.uses: dict[str, ColumnUse] = {}

    def _use(self, ref: tuple[str, str] | None) -> tuple[ColumnUse, str] | None:
        if ref is None:
            return None
        alias, column = ref
        table = self.aliases.get(alias)
        if table is None or not self.catalog.has_column(table, column):
            return None
        return self.uses.setdefault(alias, ColumnUse(table)), column

    def condition(self, node: ast.Node) -> None:
        for part in _conjuncts(node):
            if isinstance(part, ast.A_Expr):
                self._comparison(part)

    def _comparison(self, e: ast.A_Expr) -> None:
        op = e.name[-1].sval if e.name else ""
        kind = e.kind
        if kind == enums.A_Expr_Kind.AEXPR_BETWEEN:
            if (hit := self._use(_column(e.lexpr))) is not None:
                hit[0].range.add(hit[1])
            return
        if kind == enums.A_Expr_Kind.AEXPR_OP_ANY and op in _EQ_OPS:  # x = ANY('{1,2}'), IN (...)
            if not _has_column(e.rexpr) and (hit := self._use(_column(e.lexpr))) is not None:
                hit[0].eq.add(hit[1])
            return
        if kind != enums.A_Expr_Kind.AEXPR_OP:
            return
        left, right = _column(e.lexpr), _column(e.rexpr)
        if left and right:  # column = column
            if op in _EQ_OPS | _RANGE_OPS and left[0] != right[0]:
                for ref in (left, right):
                    if (hit := self._use(ref)) is not None:
                        hit[0].join.add(hit[1])
            return
        # column <op> value (either side); the value must not depend on another column
        ref, other = (left, e.rexpr) if left else (right, e.lexpr)
        if ref is None or _has_column(other):
            return
        hit = self._use(ref)
        if hit is None:
            return
        use, column = hit
        if op in _EQ_OPS:
            use.eq.add(column)
        elif op in _RANGE_OPS:
            use.range.add(column)
        elif op in _LIKE_OPS and left and _is_prefix_pattern(_string_const(e.rexpr)):
            use.prefix.add(column)

    def ordering(self, keys: tuple[ast.SortBy, ...], into: str) -> None:
        """Keys count only if all are plain columns of one alias, ascending or all descending."""
        refs = [_column(k.node) for k in keys]
        if not refs or any(r is None for r in refs) or len({r[0] for r in refs}) != 1:
            return
        if any(k.sortby_nulls != enums.SortByNulls.SORTBY_NULLS_DEFAULT for k in keys):
            return
        if len({k.sortby_dir == enums.SortByDir.SORTBY_DESC for k in keys}) != 1:
            return  # mixed directions need a matching index definition; out of scope
        hits = [self._use(r) for r in refs]
        if any(h is None for h in hits):
            return
        use = hits[0][0]
        getattr(use, into).append(tuple(h[1] for h in hits))


def extract(plan_doc: dict[str, Any], catalog: Catalog) -> Extraction:
    """Column uses per alias, from one `EXPLAIN (VERBOSE, FORMAT JSON)` document."""
    root = plan_doc["Plan"]
    nodes = list(walk(root))
    aliases = {
        n.get("Alias", n["Relation Name"]): n["Relation Name"]
        for n in nodes
        if n.get("Relation Name") in catalog.columns and (n.get("Schema") in (None, catalog.schema))
    }
    collector = _Collector(aliases, catalog)
    unparsed: list[str] = []
    for n in nodes:
        for key in _COND_KEYS:
            if key in n:
                parsed = _parse_expr(n[key])
                if parsed is None:
                    unparsed.append(n[key])
                else:
                    collector.condition(parsed)
        for key, into in (*((k, "sorts") for k in _ORDER_KEYS), ("Group Key", "groups")):
            if key in n:
                order = _parse_order(", ".join(n[key]))
                if order is None:
                    unparsed.append(", ".join(n[key]))
                else:
                    collector.ordering(order, into)
    return Extraction(collector.uses, unparsed)


def _combine(*parts: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for part in parts:
        for column in part:
            if column not in out:
                out.append(column)
    return tuple(out)


def candidates_for_use(use: ColumnUse, max_columns: int = MAX_COLUMNS) -> set[Candidate]:
    t = use.table
    eq = sorted(use.eq)
    rng = sorted(use.range - use.eq)
    join = sorted(use.join)
    out: set[tuple[str, ...]] = {(c,) for c in (*eq, *rng, *join)}
    if len(eq) > 1:
        out.add(tuple(eq))
    leads: list[tuple[str, ...]] = [tuple(eq)] if eq else [()]
    leads += [(j,) for j in join if j not in eq]
    for lead in leads:
        for r in rng:
            out.add(_combine(lead, [r]))
        for tail in (*use.sorts, *use.groups):
            out.add(_combine(lead, tail))
    cands = {Candidate(t, cols) for cols in out if 0 < len(cols) <= max_columns}
    cands |= {Candidate(t, (c,), PREFIX_OPCLASS) for c in use.prefix}
    return cands


def candidates_for_plan(
    plan_doc: dict[str, Any], catalog: Catalog, max_columns: int = MAX_COLUMNS
) -> tuple[set[Candidate], Extraction]:
    """Candidates for one plan, minus those an existing index already answers."""
    found = extract(plan_doc, catalog)
    cands: set[Candidate] = set()
    for use in found.uses.values():
        cands |= candidates_for_use(use, max_columns)
    kept = {c for c in cands if catalog.covering_index(c.table, c.columns, c.opclass) is None}
    return kept, found


def candidates_for_workload(
    plans: dict[str, dict[str, Any]], catalog: Catalog, max_columns: int = MAX_COLUMNS
) -> dict[Candidate, set[str]]:
    """Candidate -> ids of the workload queries it came from (plans: query id -> plan doc)."""
    out: dict[Candidate, set[str]] = {}
    for qid, doc in plans.items():
        cands, _ = candidates_for_plan(doc, catalog, max_columns)
        for c in cands:
            out.setdefault(c, set()).add(qid)
    return dict(sorted(out.items()))
