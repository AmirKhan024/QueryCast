"""Stage 4 spike: is `BEGIN; DROP INDEX; measure; ROLLBACK` a sound A/B method on one build?

Runs on bench_s (our own database). Builds two throwaway indexes named spike_*, drops them at the
end. Run (from the repo root):
    uv run python reports/stage-4-results/spike_ab.py
(output saved as spike-ab-bench_s-laptop.json next to this file)
"""

import json
import statistics
import time

import psycopg
from psycopg import sql

from querycast.config import get_settings

SCHEMA = "bench_s"
RUN = "EXPLAIN (ANALYZE, TIMING OFF, SERIALIZE TEXT, FORMAT JSON) "
READ_Q = (
    "SELECT count(*), sum(duration_s) FROM call_records "
    "WHERE started_at >= '2026-07-15' AND started_at < '2026-07-15 06:00'"
)
CANDS = {
    "spike_cr_started_at": "call_records (started_at)",  # append-only key
    "spike_cr_other_party": "call_records (other_party)",  # random key
}
BATCH = 5000
ROUNDS = 5

s = get_settings()
conn = psycopg.connect(**s.admin_conninfo(), autocommit=True)
conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(SCHEMA)))
conn.execute("SET statement_timeout = '60s'")
out = {}


def one(q):
    doc = conn.execute(q).fetchone()[0][0]
    return doc


def shape(node):
    return node["Node Type"] + "".join(
        f"[{n.get('Index Name', '')}]" if "Index Name" in n else "" for n in walk(node)
    )


def walk(node):
    yield node
    for c in node.get("Plans", []):
        yield from walk(c)


def arm(drop: str | None, query: str, runs: int, as_reader: bool) -> tuple[float, str, float]:
    """One transaction: optional DROP INDEX, then `runs` timed runs; returns warm median."""
    t0 = time.perf_counter()
    conn.execute("BEGIN")
    try:
        if drop:
            conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(drop)))
        if as_reader:
            conn.execute("SET LOCAL ROLE querycast_reader")
            conn.execute("SET TRANSACTION READ ONLY")
        ms, shp = [], None
        for _ in range(runs):
            d = one(RUN + query)
            ms.append(d["Execution Time"])
            shp = shape(d["Plan"])
    finally:
        conn.execute("ROLLBACK")
    return statistics.median(ms[1:]) if len(ms) > 1 else ms[0], shp, time.perf_counter() - t0


# 0. reset leftovers
for name in CANDS:
    conn.execute(sql.SQL("DROP INDEX IF EXISTS {}").format(sql.Identifier(name)))

# 1. build
for name, target in CANDS.items():
    t = time.perf_counter()
    conn.execute(sql.SQL("CREATE INDEX {} ON " + target).format(sql.Identifier(name)))
    size = conn.execute("SELECT pg_relation_size(%s::regclass)", (name,)).fetchone()[0]
    out[f"build_{name}"] = {"s": round(time.perf_counter() - t, 2), "mb": round(size / 2**20, 1)}

# 2. role check: the "without" arm can run as the read-only role in a READ ONLY transaction,
#    after the admin's DROP INDEX in the same transaction
conn.execute("BEGIN")
conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier("spike_cr_started_at")))
conn.execute("SET LOCAL ROLE querycast_reader")
conn.execute("SET TRANSACTION READ ONLY")
cu = conn.execute("SELECT current_user, current_setting('transaction_read_only')").fetchone()
try:
    conn.execute("CREATE TEMP TABLE x (a int)")
    write_refused = False
except psycopg.Error as e:
    write_refused = type(e).__name__
conn.execute("ROLLBACK")
still = conn.execute(
    "SELECT indisvalid FROM pg_index WHERE indexrelid = 'spike_cr_started_at'::regclass"
).fetchone()
out["role_check"] = {
    "user": cu[0],
    "read_only": cu[1],
    "write_refused": write_refused,
    "index_valid_after_rollback": still[0],
}

# 3. read A/B, ABBA rounds
pairs = []
for r in range(ROUNDS):
    order = ["with", "without"] if r % 2 == 0 else ["without", "with"]
    res = {}
    for a in order:
        res[a] = arm("spike_cr_started_at" if a == "without" else None, READ_Q, 4, True)
    pairs.append({k: (round(v[0], 3), v[1], round(v[2], 3)) for k, v in res.items()})
ratios = [p["without"][0] / p["with"][0] for p in pairs]
out["read_ab"] = {
    "pairs(ms, plan, txn_s)": pairs,
    "speedup_median": round(statistics.median(ratios), 2),
    "speedup_min_max": [round(min(ratios), 2), round(max(ratios), 2)],
}

# 4. write A/B: rolled-back batch of sampled rows, new keys, timestamps after the newest row
conn.execute("DROP TABLE IF EXISTS spike_batch")
t = time.perf_counter()
conn.execute(
    sql.SQL(
        """
    CREATE UNLOGGED TABLE spike_batch AS
    WITH m AS (SELECT max(cdr_id) AS id, max(started_at) AS ts FROM call_records),
         smp AS (SELECT * FROM call_records TABLESAMPLE SYSTEM (1) LIMIT {})
    SELECT m.id + row_number() OVER () AS cdr_id, smp.subscriber_id, smp.other_party,
           smp.call_type, smp.direction,
           m.ts + row_number() OVER () * interval '50 ms' AS started_at,
           smp.duration_s, smp.cell_id, smp.result, smp.charge
    FROM smp, m"""
    ).format(sql.Literal(BATCH))
)
out["batch_prep_s"] = round(time.perf_counter() - t, 2)
INS = "INSERT INTO call_records SELECT * FROM spike_batch"


def write_arm(drop: list[str]) -> float:
    conn.execute("BEGIN")
    try:
        for d in drop:
            conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(d)))
        doc = one("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + INS)
    finally:
        conn.execute("ROLLBACK")
    return doc["Execution Time"]


write = {}
vac = []
for name in CANDS:
    others = [n for n in CANDS if n != name]
    rows = []
    for r in range(ROUNDS):
        order = ["with", "without"] if r % 2 == 0 else ["without", "with"]
        res = {}
        for a in order:
            # isolate one candidate: drop the other spike index in both arms
            res[a] = write_arm(others + ([name] if a == "without" else []))
            t = time.perf_counter()
            conn.execute("VACUUM call_records")
            vac.append(time.perf_counter() - t)
        rows.append(res)
    diffs = [(x["with"] - x["without"]) * 1000 / BATCH for x in rows]  # us per row
    write[name] = {
        "with_ms": [round(x["with"], 1) for x in rows],
        "without_ms": [round(x["without"], 1) for x in rows],
        "overhead_us_per_row_median": round(statistics.median(diffs), 2),
        "overhead_us_per_row_all": [round(d, 2) for d in diffs],
    }
out["write_ab"] = write
out["vacuum_s_median"] = round(statistics.median(vac), 2)
out["rows_after"] = conn.execute("SELECT count(*) FROM call_records").fetchone()[0]

# cleanup
for name in CANDS:
    conn.execute(sql.SQL("DROP INDEX IF EXISTS {}").format(sql.Identifier(name)))
conn.execute("DROP TABLE IF EXISTS spike_batch")
print(json.dumps(out, indent=1))
