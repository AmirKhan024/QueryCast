"""What the advisor needs to know about a schema: tables, columns, existing indexes, sizes.

Only catalog reads (`pg_class`, `pg_attribute`, `pg_index`...), which every role may do; no table
data is read. Hypothetical (HypoPG) indexes never appear here: they are not in `pg_index`.
"""

from dataclasses import dataclass, field

import psycopg

# Operator classes that change what a B-tree index can answer (e.g. LIKE 'abc%' under a
# non-C collation). Any other operator class is the type's default one.
PATTERN_OPCLASSES = frozenset({"text_pattern_ops", "varchar_pattern_ops", "bpchar_pattern_ops"})


@dataclass(frozen=True)
class IndexInfo:
    name: str
    table: str
    columns: tuple[str, ...]  # key columns, in order ("" for an expression column)
    opclasses: tuple[str, ...]
    method: str = "btree"
    unique: bool = False
    primary: bool = False
    partial_or_expression: bool = False

    def answers(self, columns: tuple[str, ...], opclass: str | None) -> bool:
        """Does this index already start with `columns` (same operator class kind)?

        A B-tree on (a, b) serves every query an index on (a) would, so (a) is redundant.
        """
        if self.method != "btree" or self.partial_or_expression:
            return False
        if self.columns[: len(columns)] != columns:
            return False
        lead = self.opclasses[: len(columns)]
        if opclass is None:
            return not any(o in PATTERN_OPCLASSES for o in lead)
        return all(o == opclass for o in lead)


@dataclass(frozen=True)
class Catalog:
    schema: str
    columns: dict[str, tuple[str, ...]]  # table -> column names (attnum order)
    indexes: tuple[IndexInfo, ...] = ()
    rows: dict[str, float] = field(default_factory=dict)  # planner's row estimate (reltuples)
    pages: dict[str, int] = field(default_factory=dict)

    def has_column(self, table: str, column: str) -> bool:
        return column in self.columns.get(table, ())

    def covering_index(
        self, table: str, columns: tuple[str, ...], opclass: str | None = None
    ) -> IndexInfo | None:
        for ix in self.indexes:
            if ix.table == table and ix.answers(columns, opclass):
                return ix
        return None


_TABLES_SQL = """
SELECT c.relname, c.reltuples, c.relpages,
       array_agg(a.attname ORDER BY a.attnum) AS columns
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
GROUP BY c.relname, c.reltuples, c.relpages
"""

_INDEXES_SQL = """
SELECT i.relname, t.relname, am.amname, ix.indisunique, ix.indisprimary,
       ix.indexprs IS NOT NULL OR ix.indpred IS NOT NULL,
       ARRAY(SELECT coalesce(a.attname, '')
             FROM unnest((ix.indkey::int2[])[0:ix.indnkeyatts - 1]) WITH ORDINALITY AS k(num, ord)
             LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.num
             ORDER BY k.ord),
       ARRAY(SELECT o.opcname
             FROM unnest((ix.indclass::oid[])[0:ix.indnkeyatts - 1]) WITH ORDINALITY AS k(oid, ord)
             JOIN pg_opclass o ON o.oid = k.oid
             ORDER BY k.ord)
FROM pg_index ix
JOIN pg_class i ON i.oid = ix.indexrelid
JOIN pg_class t ON t.oid = ix.indrelid
JOIN pg_namespace n ON n.oid = t.relnamespace
JOIN pg_am am ON am.oid = i.relam
WHERE n.nspname = %s AND ix.indisvalid
ORDER BY i.relname
"""


def read_catalog(conn: psycopg.Connection, schema: str) -> Catalog:
    tables = conn.execute(_TABLES_SQL, (schema,)).fetchall()
    indexes = conn.execute(_INDEXES_SQL, (schema,)).fetchall()
    return Catalog(
        schema=schema,
        columns={name: tuple(cols) for name, _, _, cols in tables},
        indexes=tuple(
            IndexInfo(
                name=name,
                table=table,
                columns=tuple(cols),
                opclasses=tuple(ops),
                method=method,
                unique=unique,
                primary=primary,
                partial_or_expression=special or "" in cols,
            )
            for name, table, method, unique, primary, special, cols, ops in indexes
        ),
        rows={name: max(float(reltuples), 0.0) for name, reltuples, _, _ in tables},
        pages={name: int(relpages) for name, _, relpages, _ in tables},
    )
