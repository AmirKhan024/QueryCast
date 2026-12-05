"""Collector evaluation: how much of the advisor's value survives when all it knows about the
workload is what pg_stat_statements recorded? Every number here is measured in the sandbox.

1. Build a workload of literal queries with known frequencies (as in the Stage 4 evaluation).
   Plan each one: its `queryid` (the key pg_stat_statements uses) and the model's prediction on
   its real, custom plan.
2. Reset pg_stat_statements and simulate one hour of that traffic (simulate.py).
3. Collect (collect.py): normalised text, calls, mean time; generic plans; advice.
4. **Fidelity**: match recorded statements to templates by queryid; collected calls vs the calls
   that were actually run.
5. **Prediction on generic plans**: for each statement advised on, predicted ms on its generic plan
   vs the mean time pg_stat_statements measured; the same for predictions on the literal queries'
   custom plans (weighted by runs). q-error = max(pred/actual, actual/pred).
6. **Advice**: the "full-information" advisor (literal queries, true frequencies, custom plans) vs
   the collector (pg_stat_statements only). Both sets are built in the sandbox and measured A/B on
   the literal workload with the true frequencies. Headline: the share of the full advisor's
   measured saving that the collector keeps.

Writes are left out on both sides (the simulator only reads), so this isolates the read side.
"""

import json
import logging
import statistics
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import psycopg

from querycast.advisor.collect import CLI_MAX_CANDIDATES, collect, read_statements
from querycast.advisor.evaluate import (
    EvalConfig,
    SetMeasurement,
    build_workload,
    measure_set,
    summarize,
)
from querycast.advisor.score import Workload
from querycast.advisor.screen import Screener, reset
from querycast.advisor.simulate import simulate
from querycast.advisor.verify import Sandbox
from querycast.config import Settings
from querycast.data import spec as S
from querycast.data.load import read_meta
from querycast.data.schema import apply_index_config
from querycast.predictor.metrics import q_error
from querycast.predictor.model import TrainedPredictor
from querycast.service.advise import AdviceService

logger = logging.getLogger("querycast.advisor")

COLLECT_EVAL_VERSION = "1"


def _qstats(pairs: list[tuple[float, float]]) -> dict[str, Any]:
    """q-error summary of (predicted, measured) pairs."""
    pairs = [(p, a) for p, a in pairs if p and a and p > 0 and a > 0]
    if not pairs:
        return {"n": 0}
    q = q_error(np.array([p for p, _ in pairs]), np.array([a for _, a in pairs]))
    return {
        "n": len(pairs),
        "median_q": round(float(np.median(q)), 3),
        "p90_q": round(float(np.quantile(q, 0.9)), 3),
        "max_q": round(float(q.max()), 3),
        "within_2x": round(float(np.mean(q <= 2)), 3),
    }


def fidelity(
    queryid_of: dict[str, int | None],
    template_of: dict[str, str],
    runs: dict[str, int],
    timeouts: dict[str, int],
    recorded: dict[int, tuple[str, int]],  # queryid -> (text, calls)
) -> dict[str, Any]:
    """Do the recorded statements account for exactly the traffic that was run?"""
    by_template: dict[str, list[str]] = {}
    for qid, t in template_of.items():
        by_template.setdefault(t, []).append(qid)
    rows = {}
    exact = one_entry = 0
    for t, qids in sorted(by_template.items()):
        ids = {queryid_of[q] for q in qids if queryid_of.get(q) is not None}
        true_calls = sum(runs[q] - timeouts.get(q, 0) for q in qids)
        got = sum(recorded[i][1] for i in ids if i in recorded)
        exact += got == true_calls
        one_entry += len(ids) == 1
        rows[t] = {"entries": len(ids), "true_calls": true_calls, "collected_calls": got}
    owners: dict[int, set[str]] = {}
    for q, i in queryid_of.items():
        if i is not None:
            owners.setdefault(i, set()).add(template_of[q])
    return {
        "templates": len(by_template),
        "templates_one_entry": one_entry,
        "templates_calls_exact": exact,
        "entries_shared_by_templates": sum(len(v) > 1 for v in owners.values()),
        "per_template": rows,
    }


def run(
    settings: Settings,
    cfg: EvalConfig,
    predictor: TrainedPredictor,
    out_dir: Path,
    top: int = 20,
    hours: float = 1.0,
) -> Path:
    started = time.perf_counter()
    schema = S.check_schema_name(cfg.schema or S.SCALES[cfg.scale].schema)
    if S.SCALES[cfg.scale].schema != schema:
        raise ValueError(f"scale {cfg.scale!r} must map to schema {schema!r}")
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result: dict[str, Any] = {
        "eval_version": COLLECT_EVAL_VERSION,
        "run_id": run_id,
        "config": {**asdict(cfg), "verify": asdict(cfg.verify), "top": top, "hours": hours},
        "model_id": predictor.meta.get("model_id"),
        "model_train_source": predictor.meta.get("train_source", "all"),
    }

    @contextmanager
    def advisor_conn() -> Iterator[psycopg.Connection]:
        with psycopg.connect(**settings.advisor_conninfo()) as conn:
            yield conn
            reset(conn)

    service = AdviceService(
        advisor_conn, predictor, None, timeout_ms=10_000, budget_s=3600,
        max_candidates=CLI_MAX_CANDIDATES,
    )  # fmt: skip

    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as admin:
        meta = read_meta(admin, schema)
        if meta is None:
            raise RuntimeError(f"{schema} has no data")
        apply_index_config(admin, schema, cfg.start)
        admin.execute("CHECKPOINT")
        box = Sandbox(admin, schema, settings.db_reader_user, cfg.verify)
        box.drop_all()
        workload, wl_info = build_workload(cfg, meta)
        freq = {q.qid: q.per_hour for q in workload}
        template_of = {q.qid: q.qid.split("#")[0] for q in workload}
        result["workload"] = wl_info

        # 1: literal plans (queryid + custom-plan prediction)
        with advisor_conn() as conn, Screener(conn, schema, predictor, 10_000) as scr:
            base = scr.evaluate({q.qid: q.sql for q in workload})
        queryid_of = {qid: p.plan.get("Query Identifier") for qid, p in base.plans.items()}
        custom_ms = {qid: p.predicted_ms for qid, p in base.plans.items()}

        # 2: one simulated hour of traffic
        sim = simulate(settings, workload, schema, hours=hours, reset=True, seed=cfg.seed)
        result["simulation"] = {k: v for k, v in sim.items() if k != "runs"}

        # 3: collect (read-only advice: the simulator made no writes)
        with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as rconn:
            stmts = read_statements(rconn)
            coll = collect(
                rconn,
                service,
                cfg.scale,
                top=top,
                hours=hours,
                use_insert_stats=False,
                max_indexes=cfg.max_indexes,
                statements=stmts,
                with_candidates=True,
            )
        coll_cands = coll.pop("_candidates")
        result["collected"] = coll

        # 4: fidelity
        # a statement merged from several queryids: count its calls once, under one id
        recorded_once = {}
        for s in stmts:
            ids = sorted(s.queryids)
            for k, i in enumerate(ids):
                recorded_once[i] = (s.query, s.calls if k == 0 else 0)
        result["fidelity"] = fidelity(
            queryid_of, template_of, sim["runs"], sim["timeouts"], recorded_once
        )

        # 5: prediction on generic vs custom plans, against pg_stat_statements' measured mean
        members: dict[int, list[str]] = {}
        for qid, i in queryid_of.items():
            if i is not None:
                members.setdefault(i, []).append(qid)
        rows, generic_pairs, custom_pairs = [], [], []
        for q in coll["queries"]:
            mine = [m for i in q["queryids"] for m in members.get(i, [])]
            weights = [sim["runs"][m] for m in mine if custom_ms.get(m) is not None]
            custom = (
                sum(sim["runs"][m] * custom_ms[m] for m in mine if custom_ms.get(m) is not None)
                / sum(weights)
                if weights
                else None
            )
            measured = q["measured_mean_ms"]
            generic_pairs.append((q["predicted_ms_before"], measured))
            custom_pairs.append((custom, measured))
            rows.append(
                {
                    "id": q["id"],
                    "templates": sorted({template_of[m] for m in mine}),
                    "measured_mean_ms": measured,
                    "predicted_generic_ms": q["predicted_ms_before"],
                    "predicted_custom_ms": round(custom, 4) if custom is not None else None,
                }
            )
        result["prediction"] = {
            "generic_plans": _qstats(generic_pairs),
            "custom_plans": _qstats(custom_pairs),
            "per_query": rows,
            "unmatched_queries": sum(not r["templates"] for r in rows),
        }

        # 6: full-information advice, then measure both sets A/B on the literal workload
        # (relabelled Q1, Q2...: the advice's facts only accept such labels)
        relabelled = tuple(replace(q, qid=f"Q{i}") for i, q in enumerate(workload, 1))
        full = service.advise_workload(
            Workload(relabelled, {}),
            cfg.scale,
            max_indexes=cfg.max_indexes,
            explain=False,
            with_candidates=True,
        )
        full_cands = full.pop("_candidates")
        result["full_advice"] = {
            "recommended": [r["index"] for r in full["recommended"]],
            "workload": full["workload"],
            "screening": full["screening"],
        }
        a = {c.label for c in coll_cands}
        b = {c.label for c in full_cands}
        result["overlap"] = {
            "collector": sorted(a),
            "full": sorted(b),
            "common": sorted(a & b),
            "jaccard": round(len(a & b) / len(a | b), 3) if a | b else None,
        }
        measured: dict[str, Any] = {}
        raw: dict[str, SetMeasurement] = {}
        sets = {"collector": coll_cands, "full": full_cands}
        done: dict[frozenset, SetMeasurement] = {}
        for name, cands in sets.items():
            key = frozenset(c.label for c in cands)
            if key not in done:
                logger.info("measuring %s: %s", name, sorted(key))
                done[key] = measure_set(box, workload, cands, loo=False)
            raw[name] = done[key]
            measured[name] = summarize(raw[name], freq, {}, {})
        result["measured"] = measured
        result["per_query_measured"] = {
            q.qid: {
                "per_hour": q.per_hour,
                **{
                    name: {
                        "without_ms": round(statistics.median(m.reads[q.qid].without_ms), 4),
                        "with_ms": round(statistics.median(m.reads[q.qid].with_ms), 4),
                        "censored_without": m.reads[q.qid].censored_without,
                        "used": m.reads[q.qid].used,
                    }
                    for name, m in raw.items()
                },
            }
            for q in workload
        }
        befores = [measured[n]["read_ms_per_hour_before"] for n in raw]
        result["before_consistency"] = {
            "read_ms_per_hour_before_each_set": befores,
            "spread": round(max(befores) / min(befores), 3) if min(befores) > 0 else None,
        }
        saved = {
            n: m["read_ms_per_hour_before"] - m["read_ms_per_hour_after"]
            for n, m in measured.items()
        }
        result["headline"] = {
            "collector_read_reduction": measured["collector"]["read_reduction"],
            "full_read_reduction": measured["full"]["read_reduction"],
            "share_of_full_saving_kept": (
                round(saved["collector"] / saved["full"], 3) if saved["full"] > 0 else None
            ),
            # each set's reduction is relative to its own measured baseline, so this ratio
            # doesn't move when the machine is faster or slower between the two measurements
            "reduction_ratio": (
                round(
                    measured["collector"]["read_reduction"] / measured["full"]["read_reduction"], 3
                )
                if measured["full"]["read_reduction"]
                else None
            ),
            "jaccard": result["overlap"]["jaccard"],
            "generic_median_q": result["prediction"]["generic_plans"].get("median_q"),
            "custom_median_q": result["prediction"]["custom_plans"].get("median_q"),
        }
        box.drop_all()

    result["seconds"] = round(time.perf_counter() - started, 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{cfg.source}-{cfg.scale}-{cfg.start}"
    if cfg.source == "generated":
        tag += f"-seed{cfg.gen_seed}"
    path = out_dir / f"collect-eval-{tag}-{run_id}.json"
    path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    logger.info(
        "collect-eval: reduction %.1f%% vs full %.1f%% (%s s)",
        100 * (result["headline"]["collector_read_reduction"] or 0),
        100 * (result["headline"]["full_read_reduction"] or 0),
        result["seconds"],
    )
    return path


HEADLINE_KEYS = (
    "collector_read_reduction",
    "full_read_reduction",
    "reduction_ratio",
    "share_of_full_saving_kept",
    "jaccard",
    "generic_median_q",
    "custom_median_q",
)


def summarize_runs(paths: list[Path], out_dir: Path) -> Path:
    """Repeated runs side by side: one run on a laptop is not a result (timings drift, and the
    top-N cut by measured total time can move)."""
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    rows = [{"file": p.name, **r["headline"]} for p, r in zip(paths, runs, strict=True)]
    summary: dict[str, Any] = {"runs": rows}
    for key in HEADLINE_KEYS:
        vals = [r[key] for r in rows if r.get(key) is not None]
        if vals:
            summary[key] = {
                "mean": round(float(np.mean(vals)), 3),
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
            }
    summary["collector_sets"] = [r["overlap"]["collector"] for r in runs]
    summary["full_sets"] = [r["overlap"]["full"] for r in runs]
    summary["fidelity"] = [
        {k: v for k, v in r["fidelity"].items() if k != "per_template"} for r in runs
    ]
    summary["before_spread"] = [r["before_consistency"]["spread"] for r in runs]
    path = out_dir / paths[-1].name.replace("collect-eval-", "collect-eval-summary-")
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return path
