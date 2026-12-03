"""Parameterised query templates: the workload whose latency QueryCast learns to predict.

A template is one query *shape* (e.g. "calls of one subscriber in a time window"); its parameters
change selectivity and so the plan and the runtime. Stage 2 splits train/test **by template**, so
the model is evaluated on query shapes it has never seen (no leakage).

Parameters are rendered into the SQL as literals (properly quoted by psycopg), because the product
receives plain SQL text and runs EXPLAIN on it; the dataset should contain the same thing.
Every value comes from this module, never from users.
"""

import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from string import Formatter
from typing import Any

import numpy as np
from psycopg import sql

from querycast.data import spec as S
from querycast.data.generator import TelecomGenerator

FAMILIES = (
    "lookup",  # fetch a few rows by a key
    "subscriber_activity",  # one or a few subscribers' history
    "range_filter",  # filters over a time range or a value
    "aggregate",  # GROUP BY over a slice of the data
    "top_n",  # ORDER BY ... LIMIT
    "join_subquery",  # multi-table joins, EXISTS / NOT EXISTS, scalar subqueries, windows
)


class WorkloadContext:
    """Picks parameter values that exist in the generated data for one scale."""

    def __init__(self, scale: S.ScaleSpec, seed: int = S.DEFAULT_SEED):
        self.scale = scale
        self.seed = seed
        self._call_cdf = TelecomGenerator(scale, seed).subscriber_call_cdf()

    def subscriber(self, rng: np.random.Generator) -> int:
        # Mix of heavy users (picked by activity) and typical users, so per-subscriber queries
        # touch anything from a handful of rows to thousands.
        if rng.random() < 0.5:
            return int(np.searchsorted(self._call_cdf, rng.random(), side="right")) + 1
        return int(rng.integers(1, self.scale.subscribers + 1))

    def subscribers(self, rng: np.random.Generator, max_k: int = 300) -> list[int]:
        k = int(np.exp(rng.uniform(0, np.log(min(max_k, self.scale.subscribers)))))
        return sorted({self.subscriber(rng) for _ in range(max(k, 1))})

    def device(self, rng: np.random.Generator) -> int:
        # Every subscriber has at least one device, so ids 1..subscribers always exist.
        return int(rng.integers(1, self.scale.subscribers + 1))

    def cell(self, rng: np.random.Generator) -> int:
        return int(rng.integers(1, self.scale.cell_towers + 1))

    def cells(self, rng: np.random.Generator, max_k: int = 20) -> list[int]:
        k = int(rng.integers(1, max_k + 1))
        return sorted({self.cell(rng) for _ in range(k)})

    @staticmethod
    def window(
        rng: np.random.Generator, min_minutes: float = 15, max_days: float = 60
    ) -> tuple[datetime, datetime]:
        """A time range inside the data window; its width is log-uniform (minutes to weeks)."""
        lo, hi = np.log(min_minutes * 60), np.log(min(max_days, S.WINDOW_DAYS) * 86400)
        width = int(np.exp(rng.uniform(lo, hi)))
        start = int(rng.integers(0, S.WINDOW_DAYS * 86400 - width + 1))
        start -= start % 60  # whole minutes read more naturally
        t0 = S.WINDOW_START + timedelta(seconds=start)
        return t0, t0 + timedelta(seconds=width)

    @staticmethod
    def since(rng: np.random.Generator, max_days: float = 60) -> datetime:
        """An open-ended 'since t0' cut-off: from 1 hour to max_days before the window ends."""
        back = int(np.exp(rng.uniform(np.log(3600), np.log(max_days * 86400))))
        t0 = S.WINDOW_END - timedelta(seconds=back)
        return t0.replace(second=0)

    @staticmethod
    def choice(rng: np.random.Generator, values: list | tuple) -> Any:
        v = values[int(rng.integers(0, len(values)))]
        return v.item() if isinstance(v, np.generic) else v


Sampler = Callable[[np.random.Generator, WorkloadContext], dict[str, Any]]


@dataclass(frozen=True)
class Template:
    id: str
    family: str
    sql: str
    sample: Sampler = field(repr=False)
    source: str = "handwritten"  # or "generated" (see generated.py)
    tags: frozenset[str] = frozenset()  # structural features, for analysis and tests

    @property
    def placeholders(self) -> set[str]:
        return {name for _, name, _, _ in Formatter().parse(self.sql) if name}


def _literal(value: Any) -> sql.Composable:
    if isinstance(value, list):  # integer id lists -> ARRAY[...]::bigint[]
        if not all(isinstance(v, int) for v in value):
            raise TypeError("only integer lists are supported")
        return sql.SQL("ARRAY[{}]::bigint[]").format(sql.SQL(", ").join(map(sql.Literal, value)))
    if not isinstance(value, int | float | str | datetime):
        raise TypeError(f"unsupported parameter type {type(value).__name__}")
    if isinstance(value, datetime) and value.tzinfo is None:
        raise ValueError("datetimes must be timezone-aware")
    return sql.Literal(value)


def render(template: Template, params: dict[str, Any]) -> str:
    """Template + parameters -> SQL text with safely quoted literals."""
    if set(params) != template.placeholders:
        raise ValueError(f"{template.id}: parameters {sorted(params)} != placeholders")
    composed = sql.SQL(template.sql).format(**{k: _literal(v) for k, v in params.items()})
    return composed.as_string(None)


def _win(rng, ctx, min_minutes=15, max_days=60):
    t0, t1 = ctx.window(rng, min_minutes, max_days)
    return {"t0": t0, "t1": t1}


C = WorkloadContext  # short alias for the samplers below
LIMITS = (10, 50, 100, 500)

TEMPLATES: list[Template] = [
    # ------------------------------------------------------------------ lookup
    Template(
        "sub_by_msisdn",
        "lookup",
        "SELECT subscriber_id, msisdn, plan_id, home_region, status "
        "FROM subscribers WHERE msisdn = {msisdn}",
        lambda r, c: {"msisdn": S.msisdn_for(c.subscriber(r))},
    ),
    Template(
        "sub_profile",
        "lookup",
        "SELECT s.subscriber_id, s.msisdn, s.status, p.name AS plan_name, p.monthly_fee "
        "FROM subscribers s JOIN plans p ON p.plan_id = s.plan_id WHERE s.subscriber_id = {sid}",
        lambda r, c: {"sid": c.subscriber(r)},
    ),
    Template(
        "device_by_imei",
        "lookup",
        "SELECT d.device_id, d.brand, d.model, s.msisdn FROM devices d "
        "JOIN subscribers s ON s.subscriber_id = d.subscriber_id WHERE d.imei = {imei}",
        lambda r, c: {"imei": S.imei_for(c.device(r))},
    ),
    Template(
        "devices_of_subscriber",
        "lookup",
        "SELECT device_id, imei, brand, model, supports_5g FROM devices "
        "WHERE subscriber_id = {sid}",
        lambda r, c: {"sid": c.subscriber(r)},
    ),
    Template(
        "recharges_of_subscriber",
        "lookup",
        "SELECT recharge_id, amount, channel, status, recharged_at FROM recharges "
        "WHERE subscriber_id = {sid} ORDER BY recharged_at DESC",
        lambda r, c: {"sid": c.subscriber(r)},
    ),
    # ------------------------------------------------------------------ subscriber_activity
    Template(
        "calls_of_subscriber_window",
        "subscriber_activity",
        "SELECT cdr_id, started_at, call_type, other_party, duration_s, charge FROM call_records "
        "WHERE subscriber_id = {sid} AND started_at >= {t0} AND started_at < {t1} "
        "ORDER BY started_at",
        lambda r, c: {"sid": c.subscriber(r), **_win(r, c, 60, 90)},
    ),
    Template(
        "last_calls_of_subscriber",
        "subscriber_activity",
        "SELECT cdr_id, started_at, call_type, duration_s FROM call_records "
        "WHERE subscriber_id = {sid} ORDER BY started_at DESC LIMIT {n}",
        lambda r, c: {"sid": c.subscriber(r), "n": C.choice(r, LIMITS)},
    ),
    Template(
        "sessions_of_device_window",
        "subscriber_activity",
        "SELECT session_id, started_at, duration_s, bytes_down, rat FROM data_sessions "
        "WHERE device_id = {did} AND started_at >= {t0} AND started_at < {t1}",
        lambda r, c: {"did": c.device(r), **_win(r, c, 60, 90)},
    ),
    Template(
        "subscriber_usage_summary",
        "subscriber_activity",
        "SELECT call_type, count(*) AS calls, sum(duration_s) AS seconds, sum(charge) AS charged "
        "FROM call_records WHERE subscriber_id = {sid} AND started_at >= {t0} GROUP BY call_type",
        lambda r, c: {"sid": c.subscriber(r), "t0": C.since(r, 90)},
    ),
    Template(
        "calls_for_subscriber_list",
        "subscriber_activity",
        "SELECT subscriber_id, count(*) AS calls FROM call_records "
        "WHERE subscriber_id = ANY({sids}) AND started_at >= {t0} AND started_at < {t1} "
        "GROUP BY subscriber_id",
        lambda r, c: {"sids": c.subscribers(r), **_win(r, c, 60, 60)},
    ),
    # ------------------------------------------------------------------ range_filter
    Template(
        "calls_in_window_count",
        "range_filter",
        "SELECT count(*) FROM call_records WHERE started_at >= {t0} AND started_at < {t1}",
        lambda r, c: _win(r, c, 10, 60),
    ),
    Template(
        "calls_at_cell_window",
        "range_filter",
        "SELECT cdr_id, subscriber_id, call_type, duration_s, result FROM call_records "
        "WHERE cell_id = {cell} AND started_at >= {t0} AND started_at < {t1}",
        lambda r, c: {"cell": c.cell(r), **_win(r, c, 30, 60)},
    ),
    Template(
        "long_voice_calls",
        "range_filter",
        "SELECT cdr_id, subscriber_id, duration_s FROM call_records "
        "WHERE call_type = 'voice' AND duration_s > {min_dur} ORDER BY duration_s DESC LIMIT 100",
        lambda r, c: {"min_dur": int(r.integers(120, 5000))},
    ),
    Template(
        "heavy_data_sessions",
        "range_filter",
        "SELECT session_id, subscriber_id, bytes_down FROM data_sessions "
        "WHERE bytes_down > {min_bytes} AND started_at >= {t0} AND started_at < {t1}",
        lambda r, c: {
            "min_bytes": int(np.exp(r.uniform(np.log(1e6), np.log(5e9)))),
            **_win(r, c, 60, 60),
        },
    ),
    Template(
        "recharges_by_status_window",
        "range_filter",
        "SELECT recharge_id, subscriber_id, amount, channel FROM recharges "
        "WHERE status = {status} AND recharged_at >= {t0} AND recharged_at < {t1}",
        lambda r, c: {"status": C.choice(r, S.RECHARGE_STATUSES), **_win(r, c, 60, 60)},
    ),
    Template(
        "subscribers_by_region_status",
        "range_filter",
        "SELECT subscriber_id, msisdn, activated_at FROM subscribers "
        "WHERE home_region = {region} AND status = {status}",
        lambda r, c: {
            "region": C.choice(r, S.REGION_NAMES),
            "status": C.choice(r, S.SUBSCRIBER_STATUSES),
        },
    ),
    Template(
        "msisdn_prefix_search",
        "range_filter",
        "SELECT subscriber_id, msisdn FROM subscribers WHERE msisdn LIKE {prefix}",
        lambda r, c: {
            "prefix": S.msisdn_for(c.subscriber(r))[: int(r.integers(4, 10))] + "%",
        },
    ),
    # ------------------------------------------------------------------ aggregate
    Template(
        "hourly_call_traffic",
        "aggregate",
        "SELECT date_trunc('hour', started_at) AS hour, count(*) AS calls, "
        "sum(duration_s) AS seconds FROM call_records "
        "WHERE started_at >= {t0} AND started_at < {t1} GROUP BY 1 ORDER BY 1",
        lambda r, c: _win(r, c, 60, 30),
    ),
    Template(
        "failed_calls_by_cell",
        "aggregate",
        "SELECT cell_id, count(*) AS failures FROM call_records "
        "WHERE result <> 'answered' AND started_at >= {t0} AND started_at < {t1} "
        "GROUP BY cell_id ORDER BY failures DESC LIMIT 20",
        lambda r, c: _win(r, c, 60, 30),
    ),
    Template(
        "data_by_apn_rat",
        "aggregate",
        "SELECT apn, rat, count(*) AS sessions, sum(bytes_down) AS bytes_down "
        "FROM data_sessions WHERE started_at >= {t0} AND started_at < {t1} GROUP BY apn, rat",
        lambda r, c: _win(r, c, 60, 60),
    ),
    Template(
        "recharge_revenue_by_plan",
        "aggregate",
        "SELECT p.name, count(*) AS recharges, sum(r.amount) AS revenue FROM recharges r "
        "JOIN subscribers s ON s.subscriber_id = r.subscriber_id "
        "JOIN plans p ON p.plan_id = s.plan_id "
        "WHERE r.status = 'success' AND r.recharged_at >= {t0} AND r.recharged_at < {t1} "
        "GROUP BY p.name ORDER BY revenue DESC",
        lambda r, c: _win(r, c, 360, 90),
    ),
    Template(
        "usage_by_region",
        "aggregate",
        "SELECT s.home_region, count(*) AS calls, avg(c.duration_s) AS avg_duration "
        "FROM call_records c JOIN subscribers s ON s.subscriber_id = c.subscriber_id "
        "WHERE c.started_at >= {t0} AND c.started_at < {t1} AND c.call_type = {call_type} "
        "GROUP BY s.home_region",
        lambda r, c: {"call_type": C.choice(r, S.CALL_TYPES), **_win(r, c, 60, 30)},
    ),
    Template(
        "recharge_channel_mix",
        "aggregate",
        "SELECT channel, status, count(*) AS recharges, sum(amount) AS total FROM recharges "
        "WHERE amount >= {min_amount} GROUP BY channel, status",
        lambda r, c: {"min_amount": C.choice(r, S.RECHARGE_AMOUNTS)},
    ),
    Template(
        "segment_plan_matrix",
        "aggregate",
        "SELECT s.segment, p.plan_type, s.status, count(*) AS subscribers FROM subscribers s "
        "JOIN plans p ON p.plan_id = s.plan_id WHERE s.activated_at >= {t0} GROUP BY 1, 2, 3",
        lambda r, c: {"t0": S.WINDOW_START - timedelta(days=int(r.integers(1, 3 * 365)))},
    ),
    Template(
        "tower_load_in_region",
        "aggregate",
        "SELECT t.cell_id, t.technology, count(*) AS sessions, sum(d.bytes_down) AS bytes_down "
        "FROM data_sessions d JOIN cell_towers t ON t.cell_id = d.cell_id "
        "WHERE t.region = {region} AND d.started_at >= {t0} AND d.started_at < {t1} "
        "GROUP BY t.cell_id, t.technology",
        lambda r, c: {"region": C.choice(r, S.REGION_NAMES), **_win(r, c, 60, 30)},
    ),
    Template(
        "daily_active_callers",
        "aggregate",
        "WITH daily AS (SELECT date_trunc('day', started_at) AS day, subscriber_id "
        "FROM call_records WHERE started_at >= {t0} AND started_at < {t1}) "
        "SELECT day, count(DISTINCT subscriber_id) AS active FROM daily GROUP BY day ORDER BY day",
        lambda r, c: _win(r, c, 1440, 30),
    ),
    Template(
        "call_duration_p95_at_cells",
        "aggregate",
        "SELECT call_type, percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_s) AS p95 "
        "FROM call_records WHERE cell_id = ANY({cells}) AND started_at >= {t0} "
        "AND started_at < {t1} GROUP BY call_type",
        lambda r, c: {"cells": c.cells(r), **_win(r, c, 60, 60)},
    ),
    # ------------------------------------------------------------------ top_n
    Template(
        "top_talkers",
        "top_n",
        "SELECT subscriber_id, sum(duration_s) AS seconds FROM call_records "
        "WHERE call_type = 'voice' AND started_at >= {t0} AND started_at < {t1} "
        "GROUP BY subscriber_id ORDER BY seconds DESC LIMIT {n}",
        lambda r, c: {"n": C.choice(r, LIMITS), **_win(r, c, 60, 30)},
    ),
    Template(
        "top_data_users_in_region",
        "top_n",
        "SELECT s.subscriber_id, s.msisdn, sum(d.bytes_down) AS bytes_down FROM data_sessions d "
        "JOIN subscribers s ON s.subscriber_id = d.subscriber_id "
        "WHERE s.home_region = {region} AND d.started_at >= {t0} AND d.started_at < {t1} "
        "GROUP BY s.subscriber_id, s.msisdn ORDER BY bytes_down DESC LIMIT {n}",
        lambda r, c: {
            "region": C.choice(r, S.REGION_NAMES),
            "n": C.choice(r, LIMITS),
            **_win(r, c, 60, 30),
        },
    ),
    Template(
        "latest_recharges_by_channel",
        "top_n",
        "SELECT recharge_id, subscriber_id, amount, recharged_at FROM recharges "
        "WHERE channel = {channel} ORDER BY recharged_at DESC LIMIT {n}",
        lambda r, c: {"channel": C.choice(r, S.RECHARGE_CHANNELS), "n": C.choice(r, LIMITS)},
    ),
    Template(
        "latest_sessions_on_cell",
        "top_n",
        "SELECT session_id, subscriber_id, started_at, rat FROM data_sessions "
        "WHERE cell_id = {cell} ORDER BY started_at DESC LIMIT {n}",
        lambda r, c: {"cell": c.cell(r), "n": C.choice(r, LIMITS)},
    ),
    Template(
        "longest_sessions_by_rat",
        "top_n",
        "SELECT session_id, subscriber_id, duration_s FROM data_sessions "
        "WHERE rat = {rat} AND started_at >= {t0} ORDER BY duration_s DESC LIMIT {n}",
        lambda r, c: {
            "rat": C.choice(r, ["4G", "5G"]),
            "t0": C.since(r, 60),
            "n": C.choice(r, LIMITS),
        },
    ),
    # ------------------------------------------------------------------ join_subquery
    Template(
        "brand_5g_traffic",
        "join_subquery",
        "SELECT d.brand, count(*) AS sessions, sum(ds.bytes_down) AS bytes_down "
        "FROM data_sessions ds JOIN devices d ON d.device_id = ds.device_id "
        "JOIN cell_towers t ON t.cell_id = ds.cell_id "
        "WHERE t.technology = '5G' AND d.brand = {brand} "
        "AND ds.started_at >= {t0} AND ds.started_at < {t1} GROUP BY d.brand",
        lambda r, c: {"brand": C.choice(r, S.BRAND_NAMES), **_win(r, c, 60, 30)},
    ),
    Template(
        "churned_but_active",
        "join_subquery",
        "SELECT s.subscriber_id, s.msisdn FROM subscribers s "
        "WHERE s.status = 'churned' AND s.home_region = {region} AND EXISTS "
        "(SELECT 1 FROM data_sessions d WHERE d.subscriber_id = s.subscriber_id "
        "AND d.started_at >= {t0})",
        lambda r, c: {"region": C.choice(r, S.REGION_NAMES), "t0": C.since(r, 60)},
    ),
    Template(
        "prepaid_without_recharge",
        "join_subquery",
        "SELECT s.subscriber_id, s.msisdn FROM subscribers s "
        "JOIN plans p ON p.plan_id = s.plan_id "
        "WHERE p.plan_type = 'prepaid' AND s.status = 'active' AND s.home_region = {region} "
        "AND NOT EXISTS (SELECT 1 FROM recharges r WHERE r.subscriber_id = s.subscriber_id "
        "AND r.recharged_at >= {t0})",
        lambda r, c: {"region": C.choice(r, S.REGION_NAMES), "t0": C.since(r, 60)},
    ),
    Template(
        "onnet_calls_into_region",
        "join_subquery",
        "SELECT count(*) FROM call_records c JOIN subscribers callee "
        "ON callee.msisdn = c.other_party WHERE callee.home_region = {region} "
        "AND c.started_at >= {t0} AND c.started_at < {t1}",
        lambda r, c: {"region": C.choice(r, S.REGION_NAMES), **_win(r, c, 30, 14)},
    ),
    Template(
        "above_average_spenders",
        "join_subquery",
        "SELECT r.subscriber_id, sum(r.amount) AS spent FROM recharges r "
        "WHERE r.status = 'success' AND r.recharged_at >= {t0} GROUP BY r.subscriber_id "
        "HAVING sum(r.amount) > {multiplier} * (SELECT avg(amount) FROM recharges "
        "WHERE status = 'success' AND recharged_at >= {t0})",
        lambda r, c: {"t0": C.since(r, 90), "multiplier": C.choice(r, [1, 2, 3, 5])},
    ),
    Template(
        "subscriber_360",
        "join_subquery",
        "SELECT s.subscriber_id, s.msisdn, p.name AS plan_name, "
        "(SELECT count(*) FROM devices d WHERE d.subscriber_id = s.subscriber_id) AS devices, "
        "(SELECT count(*) FROM call_records c WHERE c.subscriber_id = s.subscriber_id "
        "AND c.started_at >= {t0}) AS recent_calls, "
        "(SELECT max(r.recharged_at) FROM recharges r "
        "WHERE r.subscriber_id = s.subscriber_id) AS last_recharge "
        "FROM subscribers s JOIN plans p ON p.plan_id = s.plan_id "
        "WHERE s.subscriber_id = ANY({sids})",
        lambda r, c: {"sids": c.subscribers(r, 50), "t0": C.since(r, 30)},
    ),
    Template(
        "dormant_devices",
        "join_subquery",
        "SELECT d.device_id, d.brand, d.model FROM devices d WHERE d.brand = {brand} "
        "AND NOT EXISTS (SELECT 1 FROM data_sessions ds WHERE ds.device_id = d.device_id "
        "AND ds.started_at >= {t0}) ORDER BY d.device_id LIMIT {n}",
        lambda r, c: {
            "brand": C.choice(r, S.BRAND_NAMES),
            "t0": C.since(r, 60),
            "n": C.choice(r, LIMITS),
        },
    ),
    Template(
        "recharge_running_total",
        "join_subquery",
        "SELECT subscriber_id, recharged_at, amount, sum(amount) OVER "
        "(PARTITION BY subscriber_id ORDER BY recharged_at) AS running_total FROM recharges "
        "WHERE subscriber_id = ANY({sids}) AND status = 'success'",
        lambda r, c: {"sids": c.subscribers(r)},
    ),
    Template(
        "first_call_per_subscriber_on_plan",
        "join_subquery",
        "SELECT DISTINCT ON (c.subscriber_id) c.subscriber_id, c.started_at, c.call_type "
        "FROM call_records c JOIN subscribers s ON s.subscriber_id = c.subscriber_id "
        "WHERE s.plan_id = {plan_id} AND c.started_at >= {t0} AND c.started_at < {t1} "
        "ORDER BY c.subscriber_id, c.started_at",
        lambda r, c: {"plan_id": int(r.integers(1, S.N_PLANS + 1)), **_win(r, c, 60, 30)},
    ),
]

TEMPLATES_BY_ID: dict[str, Template] = {t.id: t for t in TEMPLATES}


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


@dataclass(frozen=True)
class Query:
    template_id: str
    family: str
    param_idx: int
    params: dict[str, Any]
    sql: str
    source: str = "handwritten"
    tags: frozenset[str] = frozenset()

    def params_json(self) -> dict[str, Any]:
        return {k: _jsonable(v) for k, v in self.params.items()}


def build_queries(
    ctx: WorkloadContext,
    per_template: int,
    template_ids: list[str] | None = None,
    seed: int | None = None,
    templates: list[Template] | None = None,
) -> list[Query]:
    """`per_template` distinct queries for each template, the same for a given (scale, seed).

    `templates` is the pool to draw from (default: the hand-written TEMPLATES); `template_ids`
    optionally narrows it. `seed` picks the parameter values; it defaults to the data seed in `ctx`.
    """
    pool = {t.id: t for t in (TEMPLATES if templates is None else templates)}
    unknown = set(template_ids or []) - pool.keys()
    if unknown:
        raise ValueError(f"unknown templates: {', '.join(sorted(unknown))}")
    chosen = [pool[t] for t in template_ids] if template_ids else list(pool.values())
    seed = ctx.seed if seed is None else seed
    queries: list[Query] = []
    for t in chosen:
        key = [seed, zlib.crc32(t.id.encode()), zlib.crc32(ctx.scale.name.encode())]
        rng = np.random.default_rng(key)
        seen: set[str] = set()
        for _ in range(per_template * 5):  # a few retries in case a sample repeats
            if len(seen) == per_template:
                break
            params = t.sample(rng, ctx)
            text = render(t, params)
            if text not in seen:
                seen.add(text)
                queries.append(Query(t.id, t.family, len(seen) - 1, params, text, t.source, t.tags))
    return queries
