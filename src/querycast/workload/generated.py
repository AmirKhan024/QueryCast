"""Randomly generated query templates: structural variety for training the latency model.

The 41 hand-written templates are realistic but few. A model evaluated on held-out templates
needs to have seen each plan operator in *many* query shapes, so this module builds random but
valid query shapes from the schema's foreign-key graph (the approach used in learned cost-model
research). Each generated template is an ordinary `Template`: fixed structure, parameters sampled
per scale exactly like the hand-written ones.

Shapes: select (filter + optional joins), aggregate (GROUP BY / HAVING), top_n, distinct,
window, exists / not exists, in_subquery.

Guard rails (keep every query realistic and the collection time bounded):
- At most one large event table (call_records / data_sessions / recharges) in the FROM clause.
  Joining two of them through a shared subscriber multiplies rows (1,000 calls x 500 sessions).
- No correlated scalar subqueries over event tables (the hand-written `subscriber_360` already
  covers that pattern; generated ones would mostly just time out).
- Window queries always filter time to a week or less.

Everything is deterministic from (count, seed): same templates, same ids, same SQL.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from querycast.data import spec as S
from querycast.workload.templates import LIMITS, Template, WorkloadContext

QUERYGEN_VERSION = "1"
DEFAULT_GEN_SEED = 7

FACTS = frozenset({"call_records", "data_sessions", "recharges"})
CITIES = tuple(c for r in S.REGIONS for c in r[3])
_THREE_YEARS = timedelta(days=3 * 365)


@dataclass(frozen=True)
class Col:
    name: str
    kind: str  # cat | num | ts | id | bool | text
    values: tuple = ()  # cat: allowed values
    lo: float = 0.0  # num: range
    hi: float = 0.0
    log: bool = False  # num: sample log-uniformly
    integer: bool = True  # num: whole numbers
    ref: str = ""  # id: subscriber | device | cell | plan
    start: datetime = S.WINDOW_START  # ts: range of the column's values
    end: datetime = S.WINDOW_END


@dataclass(frozen=True)
class Table:
    name: str
    alias: str
    pk: str
    cols: tuple[Col, ...]

    def col(self, name: str) -> Col:
        return next(c for c in self.cols if c.name == name)


def _ids(*pairs: tuple[str, str]) -> tuple[Col, ...]:
    return tuple(Col(n, "id", ref=r) for n, r in pairs)


TABLES: dict[str, Table] = {
    t.name: t
    for t in [
        Table(
            "plans",
            "p",
            "plan_id",
            (
                Col("plan_type", "cat", ("prepaid", "postpaid")),
                Col("monthly_fee", "num", lo=99, hi=1999),
                Col("data_quota_mb", "num", lo=1024, hi=102400, log=True),
                Col("is_active", "bool"),
            ),
        ),
        Table(
            "cell_towers",
            "t",
            "cell_id",
            (
                *_ids(("cell_id", "cell")),
                Col("region", "cat", tuple(S.REGION_NAMES)),
                Col("city", "cat", CITIES),
                Col("technology", "cat", ("4G", "5G")),
            ),
        ),
        Table(
            "subscribers",
            "s",
            "subscriber_id",
            (
                *_ids(("subscriber_id", "subscriber"), ("plan_id", "plan")),
                Col("msisdn", "text"),
                Col("home_region", "cat", tuple(S.REGION_NAMES)),
                Col("segment", "cat", ("consumer", "business")),
                Col("status", "cat", tuple(S.SUBSCRIBER_STATUSES)),
                Col("activated_at", "ts", start=S.WINDOW_START - _THREE_YEARS, end=S.WINDOW_START),
            ),
        ),
        Table(
            "devices",
            "d",
            "device_id",
            (
                *_ids(("device_id", "device"), ("subscriber_id", "subscriber")),
                Col("brand", "cat", tuple(S.BRAND_NAMES)),
                Col("os", "cat", ("Android", "iOS", "KaiOS")),
                Col("supports_5g", "bool"),
                Col("first_seen_at", "ts", start=S.WINDOW_START - _THREE_YEARS),
            ),
        ),
        Table(
            "call_records",
            "c",
            "cdr_id",
            (
                *_ids(("subscriber_id", "subscriber"), ("cell_id", "cell")),
                Col("call_type", "cat", tuple(S.CALL_TYPES)),
                Col("direction", "cat", ("MO", "MT")),
                Col("started_at", "ts"),
                Col("duration_s", "num", lo=1, hi=7200, log=True),
                Col("result", "cat", tuple(S.CALL_RESULTS)),
                Col("charge", "num", lo=0.5, hi=100, log=True, integer=False),
            ),
        ),
        Table(
            "data_sessions",
            "ds",
            "session_id",
            (
                *_ids(
                    ("subscriber_id", "subscriber"), ("device_id", "device"), ("cell_id", "cell")
                ),
                Col("started_at", "ts"),
                Col("duration_s", "num", lo=1, hi=86400, log=True),
                Col("bytes_down", "num", lo=1e4, hi=5e9, log=True),
                Col("bytes_up", "num", lo=1e3, hi=1e9, log=True),
                Col("apn", "cat", tuple(S.APNS)),
                Col("rat", "cat", ("4G", "5G")),
                Col(
                    "termination_cause",
                    "cat",
                    ("user_request", "idle_timeout", "lost_carrier", "admin_reset"),
                ),
            ),
        ),
        Table(
            "recharges",
            "r",
            "recharge_id",
            (
                *_ids(
                    ("subscriber_id", "subscriber"),
                ),
                Col("amount", "num", lo=99, hi=2999, log=True),
                Col("channel", "cat", tuple(S.RECHARGE_CHANNELS)),
                Col("status", "cat", tuple(S.RECHARGE_STATUSES)),
                Col("recharged_at", "ts"),
            ),
        ),
    ]
}

# (child table, foreign-key column, parent table, parent key)
EDGES: tuple[tuple[str, str, str, str], ...] = (
    ("subscribers", "plan_id", "plans", "plan_id"),
    ("devices", "subscriber_id", "subscribers", "subscriber_id"),
    ("call_records", "subscriber_id", "subscribers", "subscriber_id"),
    ("call_records", "cell_id", "cell_towers", "cell_id"),
    ("data_sessions", "subscriber_id", "subscribers", "subscriber_id"),
    ("data_sessions", "device_id", "devices", "device_id"),
    ("data_sessions", "cell_id", "cell_towers", "cell_id"),
    ("recharges", "subscriber_id", "subscribers", "subscriber_id"),
)

SHAPES: dict[str, float] = {
    "select": 0.18,
    "aggregate": 0.26,
    "top_n": 0.14,
    "distinct": 0.08,
    "window": 0.08,
    "exists": 0.14,
    "in_subquery": 0.12,
}

ParamFn = Callable[[np.random.Generator, WorkloadContext], tuple]


# ---------------------------------------------------------------- parameter samplers


def _num_value(col: Col, rng: np.random.Generator) -> int | float:
    if col.log:
        v = float(np.exp(rng.uniform(np.log(col.lo), np.log(col.hi))))
    else:
        v = float(rng.uniform(col.lo, col.hi))
    return int(round(v)) if col.integer else round(v, 2)


def _ts_window(col: Col, max_days: float) -> ParamFn:
    span = (col.end - col.start).total_seconds()

    def fn(rng: np.random.Generator, _ctx: WorkloadContext) -> tuple:
        hi = min(max_days * 86400, span)
        width = int(np.exp(rng.uniform(np.log(min(3600, hi)), np.log(hi))))
        start = int(rng.integers(0, int(span) - width + 1))
        start -= start % 60
        t0 = col.start + timedelta(seconds=start)
        return t0, t0 + timedelta(seconds=width)

    return fn


def _id_value(ref: str, rng: np.random.Generator, ctx: WorkloadContext) -> int:
    if ref == "subscriber":
        return ctx.subscriber(rng)
    if ref == "device":
        return ctx.device(rng)
    if ref == "cell":
        return ctx.cell(rng)
    return int(rng.integers(1, S.N_PLANS + 1))


def _id_list(ref: str, rng: np.random.Generator, ctx: WorkloadContext) -> list[int]:
    if ref == "subscriber":
        return ctx.subscribers(rng, 200)
    if ref == "cell":
        return ctx.cells(rng, 30)
    k = int(rng.integers(2, 11))
    return sorted({_id_value(ref, rng, ctx) for _ in range(k)})


# ---------------------------------------------------------------- the builder


@dataclass
class _Builder:
    rng: np.random.Generator
    params: list[tuple[tuple[str, ...], ParamFn]] = field(default_factory=list)
    tags: set[str] = field(default_factory=set)

    def param(self, fn: ParamFn, n: int = 1) -> tuple[str, ...]:
        start = sum(len(names) for names, _ in self.params)
        names = tuple(f"p{start + i}" for i in range(n))
        self.params.append((names, fn))
        return names

    def pick(self, seq):
        return seq[int(self.rng.integers(0, len(seq)))]

    def predicate(self, table: Table, col: Col, max_days: float) -> str:
        a = f"{table.alias}.{col.name}"
        r = self.rng.random()
        if col.kind == "cat":
            if r < 0.2:
                p1, p2 = self.param(lambda g, _c, v=col.values: (_pick(g, v), _pick(g, v)), 2)
                return f"{a} IN ({{{p1}}}, {{{p2}}})"
            op = "<>" if r < 0.35 else "="
            (p,) = self.param(lambda g, _c, v=col.values: (_pick(g, v),))
            return f"{a} {op} {{{p}}}"
        if col.kind == "num":
            if r < 0.3:
                lo, hi = self.param(lambda g, _c, c=col: tuple(sorted(_num2(c, g))), 2)
                return f"{a} BETWEEN {{{lo}}} AND {{{hi}}}"
            op = ">" if r < 0.7 else "<"
            (p,) = self.param(lambda g, _c, c=col: (_num_value(c, g),))
            return f"{a} {op} {{{p}}}"
        if col.kind == "ts":
            t0, t1 = self.param(_ts_window(col, max_days), 2)
            return f"{a} >= {{{t0}}} AND {a} < {{{t1}}}"
        if col.kind == "id":
            if r < 0.4:
                (p,) = self.param(lambda g, c, ref=col.ref: (_id_list(ref, g, c),))
                self.tags.add("id_list")
                return f"{a} = ANY({{{p}}})"
            (p,) = self.param(lambda g, c, ref=col.ref: (_id_value(ref, g, c),))
            return f"{a} = {{{p}}}"
        if col.kind == "bool":
            (p,) = self.param(lambda g, _c: (bool(g.random() < 0.5),))
            return f"{a} = {{{p}}}"
        # text: msisdn prefix search
        (p,) = self.param(
            lambda g, c: (S.msisdn_for(c.subscriber(g))[: int(g.integers(4, 10))] + "%",)
        )
        self.tags.add("like")
        return f"{a} LIKE {{{p}}}"

    def limit(self) -> str:
        (p,) = self.param(lambda g, _c: (int(_pick(g, LIMITS)),))
        self.tags.add("limit")
        return f"LIMIT {{{p}}}"

    def sampler(self) -> Callable[[np.random.Generator, WorkloadContext], dict[str, Any]]:
        params = list(self.params)

        def sample(rng: np.random.Generator, ctx: WorkloadContext) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for names, fn in params:
                out.update(zip(names, fn(rng, ctx), strict=True))
            return out

        return sample


def _pick(rng: np.random.Generator, seq):
    return seq[int(rng.integers(0, len(seq)))]


def _num2(col: Col, rng: np.random.Generator) -> tuple:
    return _num_value(col, rng), _num_value(col, rng)


def _join_tree(b: _Builder, base: str, max_extra: int) -> tuple[list[str], list[str]]:
    """Tables reachable from `base` along foreign keys (at most one event table)."""
    tables, joins = [base], []
    for _ in range(int(b.rng.integers(0, max_extra + 1))):
        options = []
        for child, fk, parent, pk in EDGES:
            if (child in tables) == (parent in tables):
                continue
            new = parent if child in tables else child
            if new in FACTS and any(t in FACTS for t in tables):
                continue
            options.append((new, child, fk, parent, pk))
        if not options:
            break
        new, child, fk, parent, pk = b.pick(options)
        tables.append(new)
        ca, pa = TABLES[child].alias, TABLES[parent].alias
        joins.append(f"JOIN {new} {TABLES[new].alias} ON {ca}.{fk} = {pa}.{pk}")
    if joins:
        b.tags.add("join")
    return tables, joins


def _filter_cols(tables: list[str]) -> list[tuple[Table, Col]]:
    return [(TABLES[t], c) for t in tables for c in TABLES[t].cols]


def _where(
    b: _Builder,
    tables: list[str],
    n_min: int,
    n_max: int,
    max_days: float,
    time_filtered: bool = False,
) -> list[str]:
    """Random predicates; event tables also get a time filter unless the caller added one."""
    cols = _filter_cols(tables)
    if time_filtered:
        cols = [(t, c) for t, c in cols if not (t.name in FACTS and c.kind == "ts")]
    n = int(b.rng.integers(n_min, n_max + 1))
    chosen = [cols[i] for i in b.rng.choice(len(cols), size=min(n, len(cols)), replace=False)]
    preds = [b.predicate(t, c, max_days) for t, c in chosen]
    # Event tables are almost always filtered by time in practice.
    for t in tables:
        if t in FACTS and not time_filtered and b.rng.random() < 0.75:
            ts = next(c for c in TABLES[t].cols if c.kind == "ts")
            if (TABLES[t], ts) not in chosen:
                preds.append(b.predicate(TABLES[t], ts, max_days))
    return preds


def _select_list(b: _Builder, tables: list[str], k_max: int = 4) -> list[str]:
    cols = [f"{TABLES[t].alias}.{c.name}" for t in tables for c in TABLES[t].cols]
    k = int(b.rng.integers(2, k_max + 1))
    return [cols[i] for i in sorted(b.rng.choice(len(cols), size=min(k, len(cols)), replace=False))]


def _of_kind(tables: list[str], kinds: set[str]) -> list[str]:
    return [
        f"{TABLES[t].alias}.{c.name}" for t in tables for c in TABLES[t].cols if c.kind in kinds
    ]


def _sql_where(preds: list[str]) -> str:
    return f" WHERE {' AND '.join(preds)}" if preds else ""


def _base(b: _Builder, fact_weight: float) -> str:
    names = list(TABLES)
    w = np.array([fact_weight if n in FACTS else 1.0 for n in names])
    return names[int(b.rng.choice(len(names), p=w / w.sum()))]


def _gen_select(b: _Builder) -> str:
    max_days = b.pick([1, 7, 30, 90])
    tables, joins = _join_tree(b, _base(b, 2.0), 2)
    cols = _select_list(b, tables)
    q = f"SELECT {', '.join(cols)} FROM {tables[0]} {TABLES[tables[0]].alias} {' '.join(joins)}"
    q += _sql_where(_where(b, tables, 1, 3, max_days))
    if any(t in FACTS for t in tables) and b.rng.random() < 0.4:
        q += f" {b.limit()}"
    return q


def _gen_aggregate(b: _Builder) -> str:
    max_days = b.pick([1, 7, 30, 90])
    tables, joins = _join_tree(b, _base(b, 3.0), 2)
    groupable = _of_kind(tables, {"cat", "bool"})
    ts_cols = _of_kind(tables, {"ts"})
    group: list[str] = []
    r = b.rng.random()
    if r < 0.15 or not groupable:
        pass  # scalar aggregate
    elif r < 0.35 and ts_cols:
        group = [f"date_trunc({b.pick(["'hour'", "'day'"])}, {b.pick(ts_cols)})"]
        b.tags.add("group_by_expression")
    else:
        k = 1 if b.rng.random() < 0.6 else 2
        group = list(dict.fromkeys(b.pick(groupable) for _ in range(k)))
    nums = _of_kind(tables, {"num"})
    aggs = ["count(*) AS n"]
    for i in range(int(b.rng.integers(0, 3))):
        if nums:
            aggs.append(f"{b.pick(['sum', 'avg', 'max', 'min'])}({b.pick(nums)}) AS a{i}")
    ids = _of_kind(tables, {"id"})
    if ids and b.rng.random() < 0.2:
        aggs.append(f"count(DISTINCT {b.pick(ids)}) AS distinct_ids")
        b.tags.add("count_distinct")
    alias0 = TABLES[tables[0]].alias
    q = f"SELECT {', '.join(group + aggs)} FROM {tables[0]} {alias0} {' '.join(joins)}"
    q += _sql_where(_where(b, tables, 0, 2, max_days))
    if group:
        q += f" GROUP BY {', '.join(group)}"
        b.tags.add("group_by")
        if b.rng.random() < 0.25:
            (p,) = b.param(lambda g, _c: (int(np.exp(g.uniform(0, np.log(200)))),))
            q += f" HAVING count(*) > {{{p}}}"
            b.tags.add("having")
        if b.rng.random() < 0.4:
            q += f" ORDER BY n DESC {b.limit()}"
    return q


def _gen_top_n(b: _Builder) -> str:
    max_days = b.pick([1, 7, 30, 90])
    tables, joins = _join_tree(b, _base(b, 3.0), 1)
    orderable = _of_kind(tables, {"num", "ts"})
    if not orderable:
        return _gen_select(b)
    if b.rng.random() < 0.3 and _of_kind(tables, {"id"}):
        order = f"{b.pick(_of_kind(tables, {'id'}))}, {b.pick(orderable)} DESC"
        b.tags.add("order_by_two")
    else:
        order = f"{b.pick(orderable)} {b.pick(['DESC', 'ASC'])}"
    cols = _select_list(b, tables)
    q = f"SELECT {', '.join(cols)} FROM {tables[0]} {TABLES[tables[0]].alias} {' '.join(joins)}"
    q += _sql_where(_where(b, tables, 0, 2, max_days))
    return f"{q} ORDER BY {order} {b.limit()}"


def _gen_distinct(b: _Builder) -> str:
    max_days = b.pick([1, 7, 30])
    tables, joins = _join_tree(b, _base(b, 2.0), 1)
    from_ = f"FROM {tables[0]} {TABLES[tables[0]].alias} {' '.join(joins)}"
    where = _sql_where(_where(b, tables, 1, 2, max_days))
    facts = [t for t in tables if t in FACTS]
    if facts and b.rng.random() < 0.5:
        # Latest event per subscriber: DISTINCT ON (...) ... ORDER BY key, time DESC.
        a = TABLES[facts[0]].alias
        ts = next(c.name for c in TABLES[facts[0]].cols if c.kind == "ts")
        extra = b.pick(_of_kind([facts[0]], {"cat", "num"}))
        b.tags.add("distinct_on")
        return (
            f"SELECT DISTINCT ON ({a}.subscriber_id) {a}.subscriber_id, {a}.{ts}, {extra} "
            f"{from_}{where} ORDER BY {a}.subscriber_id, {a}.{ts} DESC"
        )
    groupable = _of_kind(tables, {"cat", "bool", "id"})
    cols = list(dict.fromkeys(b.pick(groupable) for _ in range(int(b.rng.integers(1, 3)))))
    b.tags.add("distinct")
    return f"SELECT DISTINCT {', '.join(cols)} {from_}{where}"


def _gen_window(b: _Builder) -> str:
    fact = b.pick(sorted(FACTS))
    tables, joins = _join_tree(b, fact, 1)
    a = TABLES[fact].alias
    ts = next(c.name for c in TABLES[fact].cols if c.kind == "ts")
    part = b.pick([c.name for c in TABLES[fact].cols if c.kind in {"id", "cat"}])
    num = b.pick([c.name for c in TABLES[fact].cols if c.kind == "num"])
    fn = b.pick(
        [
            "row_number() OVER w",
            f"sum({a}.{num}) OVER w",
            f"lag({a}.{num}) OVER w",
            f"avg({a}.{num}) OVER w",
        ]
    )
    window = f"WINDOW w AS (PARTITION BY {a}.{part} ORDER BY {a}.{ts})"
    preds = [b.predicate(TABLES[fact], TABLES[fact].col(ts), b.pick([1, 3, 7]))]
    preds += _where(b, tables, 0, 1, 7, time_filtered=True)
    cols = _select_list(b, tables, 3)
    b.tags.add("window")
    return (
        f"SELECT {', '.join(cols)}, {fn} AS w_value FROM {fact} {a} {' '.join(joins)}"
        f"{_sql_where(preds)} {window}"
    )


def _parent_child(b: _Builder) -> tuple[str, str, str, str]:
    child, fk, parent, pk = b.pick(EDGES)
    return child, fk, parent, pk


def _gen_exists(b: _Builder) -> str:
    child, fk, parent, pk = _parent_child(b)
    pt, ct = TABLES[parent], TABLES[child]
    max_days = b.pick([1, 7, 30, 90])
    outer = _where(b, [parent], 0, 2, max_days)
    inner = [f"{ct.alias}.{fk} = {pt.alias}.{pk}", *_where(b, [child], 1, 2, max_days)]
    neg = b.rng.random() < 0.4
    b.tags.add("not_exists" if neg else "exists")
    kind = "NOT EXISTS" if neg else "EXISTS"
    sub = f"{kind} (SELECT 1 FROM {child} {ct.alias} WHERE {' AND '.join(inner)})"
    q = f"SELECT {', '.join(_select_list(b, [parent]))} FROM {parent} {pt.alias}"
    q += _sql_where([*outer, sub])
    if b.rng.random() < 0.4:
        q += f" {b.limit()}"
    return q


def _gen_in_subquery(b: _Builder) -> str:
    child, fk, parent, pk = _parent_child(b)
    pt, ct = TABLES[parent], TABLES[child]
    max_days = b.pick([1, 7, 30, 90])
    inner = _where(b, [child], 1, 2, max_days)
    outer = _where(b, [parent], 0, 1, max_days)
    sub = f"{pt.alias}.{pk} IN (SELECT {ct.alias}.{fk} FROM {child} {ct.alias}{_sql_where(inner)})"
    b.tags.add("in_subquery")
    return (
        f"SELECT {', '.join(_select_list(b, [parent]))} FROM {parent} {pt.alias}"
        f"{_sql_where([sub, *outer])}"
    )


_GENERATORS = {
    "select": _gen_select,
    "aggregate": _gen_aggregate,
    "top_n": _gen_top_n,
    "distinct": _gen_distinct,
    "window": _gen_window,
    "exists": _gen_exists,
    "in_subquery": _gen_in_subquery,
}


def generate_templates(n: int, seed: int = DEFAULT_GEN_SEED) -> list[Template]:
    """`n` distinct generated templates, ids gen_000.., identical for the same (n, seed)."""
    rng = np.random.default_rng([seed, 9001])
    shapes, weights = list(SHAPES), np.array(list(SHAPES.values()))
    out: list[Template] = []
    seen: set[str] = set()
    attempts = 0
    while len(out) < n:
        attempts += 1
        if attempts > n * 50:
            raise RuntimeError("could not generate enough distinct templates")
        shape = shapes[int(rng.choice(len(shapes), p=weights / weights.sum()))]
        b = _Builder(rng)
        text = " ".join(_GENERATORS[shape](b).split())  # normalise whitespace
        if text in seen:
            continue
        seen.add(text)
        out.append(
            Template(
                id=f"gen_{len(out):03d}",
                family=f"gen_{shape}",
                sql=text,
                sample=b.sampler(),
                source="generated",
                tags=frozenset(b.tags | {shape}),
            )
        )
    return out
