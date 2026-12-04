"""Example queries for the UI, taken from the hand-written benchmark templates (`templates.py`).

They run against the synthetic telecom schema: subscribers, plans, devices, cell_towers,
call_records (CDRs), data_sessions and recharges. A "Workload:" example holds several queries,
each ending with ";" at the end of a line, for index advice (`workload_queries` splits it).
"""

import re

EXAMPLES: list[dict[str, str]] = [
    {
        "title": "Look up a subscriber by phone number",
        "sql": "SELECT subscriber_id, msisdn, plan_id, home_region, status\n"
        "FROM subscribers\nWHERE msisdn = '916184356664'",
    },
    {
        "title": "Last 100 calls of one subscriber",
        "sql": "SELECT cdr_id, started_at, call_type, duration_s\nFROM call_records\n"
        "WHERE subscriber_id = 494152\nORDER BY started_at DESC\nLIMIT 100",
    },
    {
        "title": "Recharge revenue by plan (one day)",
        "sql": "SELECT p.name, count(*) AS recharges, sum(r.amount) AS revenue\n"
        "FROM recharges r\nJOIN subscribers s ON s.subscriber_id = r.subscriber_id\n"
        "JOIN plans p ON p.plan_id = s.plan_id\nWHERE r.status = 'success'\n"
        "  AND r.recharged_at >= '2026-07-31'::timestamptz\n"
        "  AND r.recharged_at < '2026-08-01'::timestamptz\n"
        "GROUP BY p.name\nORDER BY revenue DESC",
    },
    {
        "title": "Top 50 voice talkers in a week",
        "sql": "SELECT subscriber_id, sum(duration_s) AS seconds\nFROM call_records\n"
        "WHERE call_type = 'voice'\n  AND started_at >= '2026-08-10'::timestamptz\n"
        "  AND started_at < '2026-08-17'::timestamptz\n"
        "GROUP BY subscriber_id\nORDER BY seconds DESC\nLIMIT 50",
    },
    {
        "title": "Daily active callers (CTE)",
        "sql": "WITH daily AS (\n  SELECT date_trunc('day', started_at) AS day, subscriber_id\n"
        "  FROM call_records\n  WHERE started_at >= '2026-07-20'::timestamptz\n"
        "    AND started_at < '2026-07-27'::timestamptz\n)\n"
        "SELECT day, count(DISTINCT subscriber_id) AS active\nFROM daily\n"
        "GROUP BY day\nORDER BY day",
    },
    {
        "title": "Dormant devices (NOT EXISTS + LIMIT: a risky plan shape)",
        "sql": "SELECT d.device_id, d.brand, d.model\nFROM devices d\n"
        "WHERE d.brand = 'Realme'\n  AND NOT EXISTS (\n    SELECT 1 FROM data_sessions ds\n"
        "    WHERE ds.device_id = d.device_id\n"
        "      AND ds.started_at >= '2026-08-24'::timestamptz\n  )\n"
        "ORDER BY d.device_id\nLIMIT 10",
    },
    {
        "title": "Workload: 3 queries for index advice (press Recommend indexes)",
        "sql": "SELECT count(*) FROM call_records\n"
        "WHERE started_at >= '2026-07-01'::timestamptz\n"
        "  AND started_at < '2026-07-02'::timestamptz;\n\n"
        "SELECT subscriber_id, msisdn, status FROM subscribers\n"
        "WHERE msisdn = '916184356664';\n\n"
        "SELECT cell_id, sum(bytes_down) AS bytes\nFROM data_sessions\n"
        "WHERE started_at >= '2026-07-01'::timestamptz\n"
        "  AND started_at < '2026-07-01 06:00'::timestamptz\n"
        "GROUP BY cell_id;",
    },
    {
        "title": "Refused: tries to delete data",
        "sql": "WITH gone AS (DELETE FROM subscribers RETURNING *)\nSELECT count(*) FROM gone",
    },
]


def workload_queries(sql: str) -> list[str]:
    """Split a workload example like the UI does: ";" at the end of a line ends a query."""
    return [q.strip() for q in re.split(r";[ \t]*(?:\r?\n|$)", sql) if q.strip()]
