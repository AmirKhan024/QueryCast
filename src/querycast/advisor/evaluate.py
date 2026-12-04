"""Index advisor evaluation (source of truth §12): do the recommendations actually help, net of
write cost, compared with simple alternatives? Every number here is measured in the sandbox.

One run = one scale, one starting index configuration, one workload:
  1. Plan the workload as it is; propose candidates (candidates.py).
  2. Calibrate write cost: per table, measure the insert overhead of one reference index.
  3. Choose index sets:
       naive    a single-column index on every filtered / joined column (a common rule of thumb)
       expert   the hand-made `tuned` config from Stage 1 (minus what the start config has)
       advisor  greedy selection on HypoPG plans + predicted ms (one per write profile)
  4. Measure each distinct set in the sandbox: every query with vs without the set (A/B, see
     verify.py), each advisor index's own share (leave-one-out), and every index's insert overhead.
  5. "Verified advisor": drop advisor indexes whose *measured* net benefit is ≤ 0, re-measure.
     "Guarded advisor": also ban any index that measurably slows a query it is used by (by at
     least `guard_min_loss_ms` per run), ask greedy selection again without the banned ones (it
     may find e.g. a composite that serves both queries), re-measure; up to `guard_rounds` times.
  6. Score all methods under each write profile, and how well screening predicted reality.

Inputs that are scenario choices, not results (labelled as such in the output):
  - read frequencies per template family (FAMILY_PER_HOUR);
  - write profiles: none, the data's own arrival rate (rows / hours of history, measured from the
    data), and 100x that. Each index's break-even insert rate (where its write cost cancels its
    read gain) is reported too, which doesn't depend on any profile.
"""

import json
import logging
import statistics
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from scipy import stats

from querycast.advisor.candidates import Candidate, candidates_for_workload, extract
from querycast.advisor.catalog import Catalog, read_catalog
from querycast.advisor.score import Selection, Workload, WorkloadQuery, greedy
from querycast.advisor.screen import Screener
from querycast.advisor.verify import (
    TIME_COLUMN,
    ABResult,
    Sandbox,
    VerifyConfig,
    WriteResult,
)
from querycast.config import Settings
from querycast.data import spec as S
from querycast.data.load import read_meta
from querycast.data.schema import INDEX_CONFIGS, apply_index_config
from querycast.predictor.model import TrainedPredictor
from querycast.workload.generated import DEFAULT_GEN_SEED, generate_templates
from querycast.workload.templates import WorkloadContext, build_queries

logger = logging.getLogger("querycast.advisor")

EVAL_VERSION = "3"  # 2: guarded advisor, fresh generated seeds; 3: guard also uses set evidence

# Scenario: executions per hour of each template (split evenly over its parameter sets).
FAMILY_PER_HOUR: dict[str, float] = {
    # hand-written
    "lookup": 3600,
    "subscriber_activity": 600,
    "range_filter": 60,
    "top_n": 60,
    "aggregate": 12,
    "join_subquery": 12,
    # generated
    "gen_select": 600,
    "gen_top_n": 60,
    "gen_exists": 60,
    "gen_in_subquery": 60,
    "gen_distinct": 12,
    "gen_aggregate": 12,
    "gen_window": 12,
}
# Reference index per table for write-cost calibration: a non-append key (the costly kind).
CALIBRATION_COLUMN = {
    "call_records": "subscriber_id",
    "data_sessions": "subscriber_id",
    "recharges": "subscriber_id",
    "devices": "subscriber_id",
    "subscribers": "plan_id",
    "cell_towers": "region",
    "plans": "plan_type",
}
HEAVY_FACTOR = 100.0


@dataclass
class EvalConfig:
    scale: str = "s"
    start: str = "fk"
    source: str = "handwritten"  # or "generated" (development runs: thresholds are tuned there)
    params: int = 3  # parameter sets per template
    generated: int = 60  # generated templates used when source = generated
    # Another seed gives templates the models never saw (a clean test of generated workloads);
    # any that happen to equal one of the training dataset's `train_generated` are left out.
    gen_seed: int = DEFAULT_GEN_SEED
    train_generated: int = 200
    seed: int = 20261204
    max_indexes: int = 5
    min_net_share: float = 0.01
    guard_min_loss_ms: float = 1.0  # a measured regression at least this big bans the index
    guard_rounds: int = 3
    verify: VerifyConfig = field(default_factory=VerifyConfig)
    schema: str | None = None  # default: the scale's benchmark schema (tests use their own)


# ---------------------------------------------------------------------- workload + scenario


def fresh_templates(cfg: EvalConfig) -> list:
    """Generated templates for `cfg.gen_seed`. With a non-default seed: ids prefixed with the seed
    and any template whose SQL is also in the training pool removed (it would not be unseen)."""
    pool = generate_templates(cfg.generated, cfg.gen_seed)
    if cfg.gen_seed == DEFAULT_GEN_SEED:
        return pool
    seen = {t.sql for t in generate_templates(cfg.train_generated, DEFAULT_GEN_SEED)}
    return [replace(t, id=f"s{cfg.gen_seed}_{t.id}") for t in pool if t.sql not in seen]


def build_workload(cfg: EvalConfig, meta: dict[str, str]) -> tuple[list[WorkloadQuery], dict]:
    ctx = WorkloadContext(S.get_scale(cfg.scale), int(meta["seed"]))
    if cfg.source == "handwritten":
        queries = build_queries(ctx, cfg.params, seed=cfg.seed)
    elif cfg.source == "generated":
        pool = fresh_templates(cfg)
        queries = build_queries(ctx, cfg.params, templates=pool, seed=cfg.seed)
    else:
        raise ValueError(f"unknown source {cfg.source!r}")
    per_template: dict[str, int] = {}
    for q in queries:
        per_template[q.template_id] = per_template.get(q.template_id, 0) + 1
    out = [
        WorkloadQuery(
            f"{q.template_id}#{q.param_idx}",
            q.sql,
            FAMILY_PER_HOUR[q.family] / per_template[q.template_id],
        )
        for q in queries
    ]
    return out, {"templates": len(per_template), "queries": len(out)}


def arrival_rates(conn: psycopg.Connection, catalog: Catalog) -> dict[str, float]:
    """Rows per hour each table received over its own history (read from the data)."""
    rates = {}
    for table, col in TIME_COLUMN.items():
        if table not in catalog.columns:
            continue
        span_h = conn.execute(
            sql.SQL("SELECT extract(epoch FROM max({c}) - min({c})) / 3600 FROM {t}").format(
                c=sql.Identifier(col), t=sql.Identifier(table)
            )
        ).fetchone()[0]
        if span_h and span_h > 0:
            rates[table] = round(catalog.rows[table] / float(span_h), 2)
    return rates


def write_profiles(rates: dict[str, float]) -> dict[str, dict[str, float]]:
    return {
        "read_only": {},
        "data_rate": dict(rates),
        "heavy_100x": {t: r * HEAVY_FACTOR for t, r in rates.items()},
    }


# ---------------------------------------------------------------------- index sets


def naive_set(base_plans: dict[str, dict], catalog: Catalog) -> list[Candidate]:
    """Single-column index on every column used in a filter or join (plain B-tree)."""
    cols: set[tuple[str, str]] = set()
    for doc in base_plans.values():
        for use in extract(doc, catalog).uses.values():
            cols |= {(use.table, c) for c in use.eq | use.range | use.join | use.prefix}
    out = [Candidate(t, (c,)) for t, c in sorted(cols)]
    return [c for c in out if catalog.covering_index(c.table, c.columns) is None]


def expert_set(start: str) -> list[Candidate]:
    have = set(INDEX_CONFIGS[start])
    return [Candidate(t, cols) for t, cols in INDEX_CONFIGS["tuned"] if (t, cols) not in have]


# ---------------------------------------------------------------------- measuring


@dataclass
class SetMeasurement:
    indexes: list[Candidate]
    reads: dict[str, ABResult]
    sizes: dict[Candidate, int]
    build_s: dict[Candidate, float]
    loo: dict[Candidate, dict[str, ABResult]] = field(default_factory=dict)
    seconds: float = 0.0


def measure_set(
    box: Sandbox, workload: list[WorkloadQuery], cands: Sequence[Candidate], loo: bool
) -> SetMeasurement:
    started = time.perf_counter()
    box.drop_all()
    built = [box.build(c) for c in cands]
    names = [b.name for b in built]
    reads = {}
    for i, q in enumerate(workload, 1):
        reads[q.qid] = box.measure_reads(q.sql, names)
        if i % 25 == 0:
            logger.info(
                "    %d/%d queries (%.0fs)", i, len(workload), time.perf_counter() - started
            )
    m = SetMeasurement(
        list(cands),
        reads,
        {b.candidate: b.size_bytes for b in built},
        {b.candidate: b.build_s for b in built},
    )
    if loo and len(built) > 1:
        by_qid = {q.qid: q.sql for q in workload}
        for b in built:
            users = [qid for qid, r in reads.items() if b.name in r.used]
            m.loo[b.candidate] = {qid: box.measure_reads(by_qid[qid], [b.name]) for qid in users}
    elif loo:
        for b in built:
            m.loo[b.candidate] = {qid: r for qid, r in reads.items() if b.name in r.used}
    m.seconds = round(time.perf_counter() - started, 1)
    box.drop_all()
    return m


def measure_write(box: Sandbox, cand: Candidate) -> WriteResult:
    box.drop_all()
    try:
        return box.measure_writes(cand)
    finally:
        box.drop_all()


# ---------------------------------------------------------------------- scoring


def _median(values: Sequence[float]) -> float:
    return statistics.median(values)


def workload_ms(m: SetMeasurement, freq: dict[str, float], arm: str) -> float:
    pick = (lambda r: r.with_ms) if arm == "with" else (lambda r: r.without_ms)
    return sum(freq[qid] * _median(pick(r)) for qid, r in m.reads.items())


def write_ms_per_hour(
    cands: Sequence[Candidate], profile: dict[str, float], writes: dict[Candidate, WriteResult]
) -> float:
    return sum(profile.get(c.table, 0.0) * writes[c].median_us / 1000 for c in cands)


def index_read_gain(m: SetMeasurement, cand: Candidate, freq: dict[str, float]) -> float:
    """Measured ms/hour this index saves on its own (leave-one-out within the set)."""
    return sum(freq[qid] * r.saved_ms for qid, r in m.loo.get(cand, {}).items())


def summarize(
    m: SetMeasurement,
    freq: dict[str, float],
    profiles: dict[str, dict[str, float]],
    writes: dict[Candidate, WriteResult],
) -> dict[str, Any]:
    before = workload_ms(m, freq, "without")
    after = workload_ms(m, freq, "with")
    helped = [qid for qid, r in m.reads.items() if r.helped]
    regressed = [qid for qid, r in m.reads.items() if r.regressed]
    per_profile = {}
    for name, prof in profiles.items():
        w = write_ms_per_hour(m.indexes, prof, writes)
        per_profile[name] = {
            "write_ms_per_hour": round(w, 3),
            "net_ms_per_hour": round(before - after - w, 3),
            "net_share_of_before": round((before - after - w) / before, 4) if before else None,
        }
    return {
        "indexes": [c.label for c in m.indexes],
        "n_indexes": len(m.indexes),
        "storage_mb": round(sum(m.sizes.values()) / 2**20, 1),
        "build_s": round(sum(m.build_s.values()), 2),
        "read_ms_per_hour_before": round(before, 3),
        "read_ms_per_hour_after": round(after, 3),
        "read_reduction": round(1 - after / before, 4) if before else None,
        "queries_helped": len(helped),
        "queries_regressed": len(regressed),
        "regressed": {qid: m.reads[qid].to_dict() for qid in regressed},
        "profiles": per_profile,
        "measure_s": m.seconds,
    }


def precision(
    m: SetMeasurement,
    freq: dict[str, float],
    profile: dict[str, float],
    writes: dict[Candidate, WriteResult],
) -> dict[str, Any]:
    """Share of the set's indexes that, measured on their own, help at least one query and have a
    positive net benefit under `profile`."""
    rows = {}
    good = 0
    for c in m.indexes:
        gain = index_read_gain(m, c, freq)
        w = profile.get(c.table, 0.0) * writes[c].median_us / 1000
        helped = sum(r.helped for r in m.loo.get(c, {}).values())
        ok = helped > 0 and gain - w > 0
        good += ok
        rows[c.label] = {
            "queries_helped_alone": helped,
            "read_gain_ms_per_hour": round(gain, 3),
            "write_ms_per_hour": round(w, 3),
            "useful": ok,
        }
    return {"precision": round(good / len(m.indexes), 3) if m.indexes else None, "indexes": rows}


def net_positive(
    m: SetMeasurement,
    cands: Sequence[Candidate],
    freq: dict[str, float],
    profile: dict[str, float],
    writes: dict[Candidate, WriteResult],
) -> list[Candidate]:
    """The indexes that, measured on their own (leave-one-out), help at least one query and save
    more read time than they cost in write time under `profile`."""
    keep = []
    for c in cands:
        gain = index_read_gain(m, c, freq)
        w = profile.get(c.table, 0.0) * writes[c].median_us / 1000
        if any(r.helped for r in m.loo.get(c, {}).values()) and gain - w > 0:
            keep.append(c)
    return keep


def offenders(
    m: SetMeasurement, cands: Sequence[Candidate], min_loss_ms: float
) -> dict[Candidate, dict[str, float]]:
    """Indexes with measured evidence of making a query significantly slower
    (`ABResult.regressed`) by at least `min_loss_ms` per run. Either kind of evidence is enough:

    - leave-one-out: with only this index dropped from the set, a query that uses it is
      significantly faster again;
    - set measurement: a query is significantly slower with the whole set, and its plan uses
      exactly one index of the set, so the slowdown can only be that index's doing.

    A set-level slowdown whose plan uses none of the set's indexes (the same plan both ways) is
    noise and blames nobody; one whose plan uses several is left to the leave-one-out evidence.
    Returns index -> {query id: ms lost per run} (the leave-one-out figure when both exist)."""
    by_name = {c.name: c for c in cands}
    out: dict[Candidate, dict[str, float]] = {}

    def blame(c: Candidate, qid: str, r: ABResult) -> None:
        if r.regressed and -r.saved_ms >= min_loss_ms and qid not in out.get(c, {}):
            out.setdefault(c, {})[qid] = round(-r.saved_ms, 3)

    for c in cands:
        for qid, r in m.loo.get(c, {}).items():
            blame(c, qid, r)
    for qid, r in m.reads.items():
        users = {by_name[n] for n in r.used if n in by_name}
        if len(users) == 1:
            blame(users.pop(), qid, r)
    return {c: out[c] for c in cands if c in out}


def break_even(
    m: SetMeasurement, freq: dict[str, float], writes: dict[Candidate, WriteResult]
) -> dict[str, float | None]:
    """Inserts/hour into the index's table at which its write cost equals its read gain."""
    out: dict[str, float | None] = {}
    for c in m.indexes:
        us = writes[c].median_us
        gain = index_read_gain(m, c, freq)
        out[c.label] = round(gain / (us / 1000)) if us > 0 and gain > 0 else None
    return out


def screening_quality(
    sel: Selection, m: SetMeasurement, freq: dict[str, float], base_pred: dict[str, float]
) -> dict[str, Any]:
    """Predicted (HypoPG + model) vs measured, per query whose plan the set changed."""
    pred_speed, meas_speed = [], []
    for qid, r in m.reads.items():
        after = sel.plans_after.get(qid)
        if after is None or not after.used or after.predicted_ms is None:
            continue
        pred_speed.append(base_pred[qid] / max(after.predicted_ms, 1e-9))
        meas_speed.append(r.speedup)
    rho = stats.spearmanr(pred_speed, meas_speed).statistic if len(pred_speed) >= 3 else None
    predicted_gain = sel.before_ms_per_hour - sel.after_read_ms_per_hour
    measured_gain = workload_ms(m, freq, "without") - workload_ms(m, freq, "with")
    return {
        "queries_compared": len(pred_speed),
        "spearman_speedup": round(float(rho), 3) if rho is not None else None,
        "predicted_read_gain_ms_per_hour": round(predicted_gain, 3),
        "measured_read_gain_ms_per_hour": round(measured_gain, 3),
        "hypopg_size_vs_real": {
            st.candidate.label: {
                "hypopg_mb": round(st.size_bytes / 2**20, 2),
                "real_mb": round(m.sizes.get(st.candidate, 0) / 2**20, 2),
            }
            for st in sel.steps
            if st.candidate in m.sizes
        },
    }


# ---------------------------------------------------------------------- the run


def run(settings: Settings, cfg: EvalConfig, predictor: TrainedPredictor, out_dir: Path) -> Path:
    started = time.perf_counter()
    schema = S.check_schema_name(cfg.schema or S.SCALES[cfg.scale].schema)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result: dict[str, Any] = {
        "eval_version": EVAL_VERSION,
        "run_id": run_id,
        "config": {**asdict(cfg), "verify": asdict(cfg.verify)},
        "model_id": predictor.meta.get("model_id"),
        "model_train_source": predictor.meta.get("train_source", "all"),
        "scenario_note": "read frequencies (FAMILY_PER_HOUR) and write profiles are scenario "
        "inputs; data_rate = rows / hours of history measured from the data",
        "family_per_hour": FAMILY_PER_HOUR,
    }
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        meta = read_meta(admin, schema)
        if meta is None:
            raise RuntimeError(f"{schema} has no data")
        apply_index_config(admin, schema, cfg.start)
        admin.execute("CHECKPOINT")
        box = Sandbox(admin, schema, settings.db_reader_user, cfg.verify)
        box.drop_all()
        catalog = read_catalog(admin, schema)
        workload, wl_info = build_workload(cfg, meta)
        freq = {q.qid: q.per_hour for q in workload}
        rates = arrival_rates(admin, catalog)
        profiles = write_profiles(rates)
        result.update(
            workload=wl_info,
            data_meta=meta,
            arrival_rates_per_hour=rates,
            write_profiles=profiles,
        )
        logger.info("%s/%s: %d queries", schema, cfg.start, len(workload))

        # 1: plan the workload as it is, propose candidates (advisor role, read-only)
        def screener(conn: psycopg.Connection) -> Screener:
            return Screener(conn, schema, predictor, timeout_ms=10_000)

        t = time.perf_counter()
        with psycopg.connect(**settings.advisor_conninfo()) as aconn, screener(aconn) as scr:
            base = scr.evaluate(Workload(tuple(workload)).sql)
        screen_s = time.perf_counter() - t
        explains = scr.explains
        base_pred = {qid: p.predicted_ms for qid, p in base.plans.items()}
        cands = list(candidates_for_workload({k: p.plan for k, p in base.plans.items()}, catalog))
        result["candidates"] = len(cands)

        # 2: write-cost calibration in the sandbox (outside any screening transaction: the
        # advisor role's idle-in-transaction timeout would end a session left waiting)
        calib: dict[str, float] = {}
        for table in sorted({c.table for c in cands}):
            col = CALIBRATION_COLUMN.get(table)
            if col:
                calib[table] = measure_write(box, Candidate(table, (col,))).median_us
        result["write_calibration_us_per_row"] = {k: round(v, 3) for k, v in calib.items()}
        fallback = max(calib.values()) if calib else 0.0

        def est_write(c: Candidate) -> float:
            return calib.get(c.table, fallback) / 1000

        # 3: greedy selection on HypoPG plans, one per write profile
        t = time.perf_counter()
        selections: dict[str, Selection] = {}
        with psycopg.connect(**settings.advisor_conninfo()) as aconn, screener(aconn) as scr:
            for name, prof in profiles.items():
                ts = time.perf_counter()
                selections[name] = greedy(
                    scr.evaluate,
                    Workload(tuple(workload), prof),
                    cands,
                    est_write,
                    max_indexes=cfg.max_indexes,
                    min_net_share=cfg.min_net_share,
                )
                logger.info(
                    "  advisor[%s]: %s (%.0fs)",
                    name, [c.label for c in selections[name].chosen], time.perf_counter() - ts,
                )  # fmt: skip
        result["screening"] = {
            "explains": explains + scr.explains,
            "seconds": round(screen_s + time.perf_counter() - t, 1),
        }

        sets: dict[str, list[Candidate]] = {
            "naive": naive_set({k: p.plan for k, p in base.plans.items()}, catalog),
            "expert": expert_set(cfg.start),
        }
        for name, sel in selections.items():
            sets[f"advisor_screened:{name}"] = sel.chosen

        # 4: measure every distinct set
        measured: dict[frozenset[Candidate], SetMeasurement] = {}

        def measure(cands_: list[Candidate], loo: bool) -> SetMeasurement:
            key = frozenset(cands_)
            if key not in measured or (loo and not measured[key].loo and cands_):
                logger.info("  measuring %d indexes: %s", len(cands_), [c.label for c in cands_])
                measured[key] = measure_set(box, workload, cands_, loo)
            return measured[key]

        for name, cs in sets.items():
            if cs:
                measure(cs, loo=name.startswith("advisor"))

        writes: dict[Candidate, WriteResult] = {}
        for c in sorted({c for cs in sets.values() for c in cs}):
            logger.info("  write overhead: %s", c.label)
            writes[c] = measure_write(box, c)

        # 5: verified advisor = drop indexes whose measured net benefit is <= 0
        for name, prof in profiles.items():
            screened = sets[f"advisor_screened:{name}"]
            if not screened:
                sets[f"advisor_verified:{name}"] = []
                continue
            keep = net_positive(measured[frozenset(screened)], screened, freq, prof, writes)
            sets[f"advisor_verified:{name}"] = keep
            if keep:
                measure(keep, loo=True)

        # 5b: guarded advisor = no index that measurably slows a query it is used by
        def ensure_writes(cs: Sequence[Candidate]) -> None:
            for c in cs:
                if c not in writes:
                    logger.info("  write overhead: %s", c.label)
                    writes[c] = measure_write(box, c)

        guard_log: dict[str, Any] = {}
        for name, prof in profiles.items():
            chosen = sets[f"advisor_screened:{name}"]
            banned: dict[Candidate, dict[str, float]] = {}
            rounds = []
            for rnd in range(cfg.guard_rounds + 1):
                if not chosen:
                    break
                m = measure(chosen, loo=True)
                bad = offenders(m, chosen, cfg.guard_min_loss_ms)
                labels = [c.label for c in chosen]
                rounds.append({"set": labels, "banned": {c.label: q for c, q in bad.items()}})
                if not bad:
                    break
                banned.update(bad)
                if rnd == cfg.guard_rounds:  # out of rounds: just drop the offenders
                    chosen = [c for c in chosen if c not in bad]
                    break
                allowed = [c for c in cands if c not in banned]
                aconn_info = settings.advisor_conninfo()
                with psycopg.connect(**aconn_info) as aconn, screener(aconn) as scr:
                    chosen = greedy(
                        scr.evaluate,
                        Workload(tuple(workload), prof),
                        allowed,
                        est_write,
                        max_indexes=cfg.max_indexes,
                        min_net_share=cfg.min_net_share,
                    ).chosen
                logger.info(
                    "  guard[%s] round %d: banned %s -> %s",
                    name, rnd + 1, [c.label for c in bad], [c.label for c in chosen],
                )  # fmt: skip
            ensure_writes(chosen)
            if chosen:
                chosen = net_positive(measure(chosen, loo=True), chosen, freq, prof, writes)
            if chosen:
                measure(chosen, loo=True)
            sets[f"advisor_guarded:{name}"] = chosen
            guard_log[name] = {
                "rounds": rounds,
                "banned": {c.label: q for c, q in banned.items()},
                "final": [c.label for c in chosen],
            }
        result["guard"] = {
            "min_loss_ms": cfg.guard_min_loss_ms,
            "evidence": "leave-one-out, or set-level when the plan uses one index of the set",
            "profiles": guard_log,
        }

        # 6: results
        methods = {}
        for name, cs in sets.items():
            if not cs:
                methods[name] = {"indexes": [], "n_indexes": 0, "note": "no index chosen"}
                continue
            m = measured[frozenset(cs)]
            summary = summarize(m, freq, profiles, writes)
            if name.startswith("advisor"):
                prof = profiles[name.split(":")[1]]
                summary["precision"] = precision(m, freq, prof, writes)
                summary["break_even_inserts_per_hour"] = break_even(m, freq, writes)
            if name.startswith("advisor_screened"):
                summary["screening_quality"] = screening_quality(
                    selections[name.split(":")[1]], m, freq, base_pred
                )
            methods[name] = summary
        result["methods"] = methods
        result["writes"] = {c.label: w.to_dict() for c, w in writes.items()}
        result["index_sizes_mb"] = {
            c.label: round(size / 2**20, 2)
            for m in measured.values()
            for c, size in m.sizes.items()
        }
        result["queries"] = {
            "|".join(sorted(c.label for c in key)): {qid: r.to_dict() for qid, r in m.reads.items()}
            for key, m in measured.items()
        }
        befores = [workload_ms(m, freq, "without") for m in measured.values()]
        result["before_consistency"] = {
            "read_ms_per_hour_before_each_set": [round(b, 2) for b in befores],
            "spread": round(max(befores) / min(befores), 3) if befores else None,
        }
        result["seconds"] = round(time.perf_counter() - started, 1)

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"advisor-eval-{cfg.source}-{cfg.scale}-{cfg.start}-{run_id}.json"
    path.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return path
