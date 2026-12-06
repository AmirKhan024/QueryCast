"""`querycast-advisor`: index advice from a real workload, and the advisor's evaluations.

    querycast-advisor collect --scale s         # pg_stat_statements -> advice (read-only)
    querycast-advisor simulate --scale s --reset   # application traffic (sandbox only)
    querycast-advisor collect-eval --scale s    # collector evaluation -> reports/stage-5-results/
    querycast-advisor sandbox --enable          # flag this (our own) database as a sandbox
    querycast-advisor evaluate --scale s        # measured evaluation -> reports/stage-4-results/
    querycast-advisor explain-eval <results.json>...   # live LLM explainer eval (needs COFFEE)

`collect` only reads statistics and plans (EXPLAIN, hypothetical indexes): safe on a target
database. Simulation and the evaluations execute queries and build indexes, so they only run on
a database flagged as a sandbox: one we own, holding generated data (never a target database).
"""

import argparse
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql

from querycast.advisor.evaluate import EvalConfig, run
from querycast.advisor.verify import SANDBOX_SETTING, VerifyConfig
from querycast.config import get_settings
from querycast.data import spec as S
from querycast.data.schema import INDEX_CONFIGS
from querycast.predictor.model import load, load_champion

RESULTS = Path("reports/stage-4-results")
COLLECT_RESULTS = Path("reports/stage-5-results")
log = logging.getLogger("querycast.advisor")


def cmd_sandbox(args: argparse.Namespace) -> int:
    settings = get_settings()
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        if args.enable or args.disable:
            value = "on" if args.enable else "off"
            conn.execute(
                sql.SQL("ALTER DATABASE {} SET {} = {}").format(
                    sql.Identifier(db),
                    sql.Identifier(*SANDBOX_SETTING.split(".")),
                    sql.Literal(value),
                )
            )
    # a new session sees the database-level setting
    with psycopg.connect(**settings.admin_conninfo()) as conn:
        flag = conn.execute("SELECT current_setting(%s, true)", (SANDBOX_SETTING,)).fetchone()[0]
    print(f"{db}: {SANDBOX_SETTING} = {flag!r}")
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    settings = get_settings()
    root = Path(settings.models_dir)
    # --model: e.g. a hold-out model trained without the templates being evaluated
    predictor = load(root, args.model) if args.model else load_champion(root)
    cfg = EvalConfig(
        scale=args.scale,
        start=args.start,
        source=args.source,
        params=args.params,
        generated=args.generated,
        gen_seed=args.gen_seed,
        guard_min_loss_ms=args.guard_min_loss_ms,
        max_indexes=args.max_indexes,
        verify=VerifyConfig(rounds=args.rounds, write_rounds=args.write_rounds),
    )
    path = run(settings, cfg, predictor, Path(args.out))
    print(path)
    return 0


def cmd_explain_eval(args: argparse.Namespace) -> int:
    from querycast.advisor import explain_eval
    from querycast.advisor.explain import DEFAULT_MODEL

    settings = get_settings()
    if settings.llm_api_key is None or not settings.llm_api_key.get_secret_value():
        log.error("COFFEE (the Groq API key) is not set in .env")
        return 1
    logging.getLogger("httpx").setLevel(logging.WARNING)
    path = explain_eval.run(
        [Path(p) for p in args.results],
        settings.llm_api_key,
        Path(args.out),
        model=args.model or settings.llm_model or DEFAULT_MODEL,
        judge_model=args.judge_model,
        limit=args.limit,
    )
    print(path)
    return 0


def _predictor(settings, model: str | None):
    root = Path(settings.models_dir)
    return load(root, model) if model else load_champion(root)


def _inserts(pairs: list[str] | None) -> dict[str, float] | None:
    if not pairs:
        return None
    out = {}
    for pair in pairs:
        table, sep, value = pair.partition("=")
        if not sep:
            raise ValueError(f"--inserts-per-hour wants table=rows, got {pair!r}")
        out[table.strip()] = float(value)
    return out


def _eval_config(args: argparse.Namespace) -> EvalConfig:
    return EvalConfig(
        scale=args.scale,
        start=args.start,
        source=args.source,
        params=args.params,
        generated=args.generated,
        gen_seed=args.gen_seed,
        max_indexes=args.max_indexes,
        verify=VerifyConfig(rounds=args.rounds, write_rounds=args.write_rounds),
    )


def print_collect(r: dict) -> None:
    st, win = r["statements"], r["window"]
    print(
        f"{st['seen']} statements over {win['hours']} h ({win['source']}); "
        f"{st['guard_accepted']} passed the guard, advised on {st['advised_on']} "
        f"({100 * (st['share_of_total_time_advised_on'] or 0):.0f}% of total time)"
    )
    if st["guard_rejected"]:
        print(
            "  refused by the guard: "
            + ", ".join(f"{k} {v}" for k, v in st["guard_rejected"].items())
        )
    print(f"  inserts per hour: {r['inserts_source']}")
    print(f"\n{'id':<4} {'calls/h':>9} {'mean ms':>9} {'pred ms':>9} {'after':>9}  query")
    for q in r["queries"]:
        text = " ".join(q["sql"].split())
        print(
            f"{q['id']:<4} {q['per_hour'] or 0:>9.4g} {q['measured_mean_ms']:>9.4g} "
            f"{q['predicted_ms_before'] or 0:>9.4g} {q['predicted_ms_after'] or 0:>9.4g}  "
            f"{text[:70]}"
        )
    print("\nRecommended (predicted):" if r["recommended"] else "\nNo index recommended.")
    for ix in r["recommended"]:
        print(f"  {ix['statement']};  -- {', '.join(ix['queries'])}")
    w = r["workload"]
    print(
        f"Predicted read time {w['read_ms_per_hour_before']} -> {w['read_ms_per_hour_after']} ms/h"
        " (optimistic: generic plans; measured savings were smaller, see the stage-5 report)"
    )
    if "explanation" in r:
        print("\n" + r["explanation"]["text"])


def cmd_collect(args: argparse.Namespace) -> int:
    from querycast.advisor import explain as X
    from querycast.advisor.collect import CLI_MAX_CANDIDATES, collect
    from querycast.advisor.screen import reset
    from querycast.service.advise import AdviceService

    settings = get_settings()

    @contextmanager
    def advisor_conn() -> Iterator[psycopg.Connection]:
        with psycopg.connect(**settings.advisor_conninfo()) as conn:
            yield conn
            reset(conn)

    explainer = X.Explainer(settings.llm_api_key, settings.llm_model) if args.explain else None
    service = AdviceService(
        advisor_conn,
        _predictor(settings, args.model),
        explainer,
        timeout_ms=5000,
        budget_s=600,
        max_candidates=CLI_MAX_CANDIDATES,
    )
    with psycopg.connect(**settings.reader_conninfo(), autocommit=True) as conn:
        r = collect(
            conn,
            service,
            args.scale,
            top=args.top,
            hours=args.hours,
            inserts_per_hour=_inserts(args.inserts_per_hour),
            use_insert_stats=not args.no_writes,
            max_indexes=args.max_indexes,
            explain=args.explain,
        )
    r["generated_at"] = datetime.now(UTC).isoformat()
    print_collect(r)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"collect-{args.scale}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(r, indent=2, default=str), encoding="utf-8")
    print(f"\n{path}")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    from querycast.advisor.evaluate import build_workload
    from querycast.advisor.simulate import simulate
    from querycast.data.load import read_meta

    settings = get_settings()
    cfg = _eval_config(args)
    schema = S.SCALES[args.scale].schema
    with psycopg.connect(**settings.admin_conninfo()) as conn:
        meta = read_meta(conn, schema)
    if meta is None:
        log.error("%s has no data", schema)
        return 1
    workload, info = build_workload(cfg, meta)
    r = simulate(settings, workload, schema, hours=args.hours, reset=args.reset, seed=cfg.seed)
    print(
        f"{schema}: {r['executions']} executions of {r['queries']} queries "
        f"({info['templates']} templates) = {args.hours} h of traffic, run in {r['seconds']} s; "
        f"timeouts {sum(r['timeouts'].values())}"
    )
    print(f"collect it with: querycast-advisor collect --scale {args.scale} --hours {args.hours}")
    return 0


def cmd_collect_eval(args: argparse.Namespace) -> int:
    from querycast.advisor.collect_eval import run as run_collect_eval
    from querycast.advisor.collect_eval import summarize_runs

    settings = get_settings()
    predictor = _predictor(settings, args.model)
    paths = []
    for i in range(args.repeats):
        log.info("collect-eval run %d/%d", i + 1, args.repeats)
        paths.append(
            run_collect_eval(
                settings, _eval_config(args), predictor, Path(args.out), top=args.top,
                hours=args.hours,
            )
        )  # fmt: skip
        print(paths[-1])
    if len(paths) > 1:
        print(summarize_runs(paths, Path(args.out)))
    return 0


def _workload_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--scale", default="s", choices=list(S.SCALES))
    p.add_argument("--start", default="fk", choices=[c for c in INDEX_CONFIGS if c != "tuned"])
    p.add_argument("--source", default="generated", choices=["handwritten", "generated"])
    p.add_argument("--params", type=int, default=3, help="parameter sets per template")
    p.add_argument("--generated", type=int, default=60, help="templates when --source generated")
    p.add_argument("--gen-seed", type=int, default=EvalConfig.gen_seed)
    p.add_argument("--max-indexes", type=int, default=5)
    p.add_argument("--rounds", type=int, default=VerifyConfig.rounds)
    p.add_argument("--write-rounds", type=int, default=VerifyConfig.write_rounds)
    p.add_argument("--hours", type=float, default=1.0, help="hours of traffic to simulate")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="querycast-advisor", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    co = sub.add_parser("collect", help="index advice from pg_stat_statements (read-only)")
    co.add_argument("--scale", default="s", choices=list(S.SCALES))
    co.add_argument("--top", type=int, default=20, help="statements to advise on (by total time)")
    co.add_argument(
        "--hours", type=float, default=None,
        help="hours the statistics cover (default: since pg_stat_statements was reset)",
    )  # fmt: skip
    co.add_argument(
        "--inserts-per-hour", nargs="+", metavar="TABLE=ROWS",
        help="insert rates (default: from table statistics, if they were ever reset)",
    )  # fmt: skip
    co.add_argument("--no-writes", action="store_true", help="leave write cost out")
    co.add_argument("--max-indexes", type=int, default=5)
    co.add_argument("--explain", action="store_true", help="LLM explanation (needs COFFEE)")
    co.add_argument("--model", default=None, help="model id (default: champion)")
    co.add_argument("--out", default=str(COLLECT_RESULTS))
    co.set_defaults(func=cmd_collect)

    si = sub.add_parser("simulate", help="run application traffic (sandbox only)")
    _workload_args(si)
    si.add_argument("--reset", action="store_true", help="reset pg_stat_statements first")
    si.set_defaults(func=cmd_simulate)

    ce = sub.add_parser("collect-eval", help="measured evaluation of the collector (sandbox)")
    _workload_args(ce)
    ce.add_argument("--top", type=int, default=20)
    ce.add_argument("--repeats", type=int, default=1, help="runs, summarised side by side")
    ce.add_argument("--model", default=None, help="model id (default: champion)")
    ce.add_argument("--out", default=str(COLLECT_RESULTS))
    ce.set_defaults(func=cmd_collect_eval)

    sb = sub.add_parser("sandbox", help="show or set the sandbox flag of the configured database")
    flag = sb.add_mutually_exclusive_group()
    flag.add_argument("--enable", action="store_true")
    flag.add_argument("--disable", action="store_true")
    sb.set_defaults(func=cmd_sandbox)

    ev = sub.add_parser("evaluate", help="measured evaluation of the advisor and baselines")
    ev.add_argument("--scale", default="s", choices=list(S.SCALES))
    ev.add_argument("--start", default="fk", choices=[c for c in INDEX_CONFIGS if c != "tuned"])
    ev.add_argument("--source", default="handwritten", choices=["handwritten", "generated"])
    ev.add_argument("--params", type=int, default=3, help="parameter sets per template")
    ev.add_argument("--generated", type=int, default=60, help="templates when --source generated")
    ev.add_argument(
        "--gen-seed", type=int, default=EvalConfig.gen_seed,
        help="generated-template seed (another seed = templates no model has seen)",
    )  # fmt: skip
    ev.add_argument(
        "--guard-min-loss-ms", type=float, default=EvalConfig.guard_min_loss_ms,
        help="a measured per-run regression at least this big bans an index (guarded advisor)",
    )  # fmt: skip
    ev.add_argument("--max-indexes", type=int, default=5)
    ev.add_argument("--rounds", type=int, default=VerifyConfig.rounds)
    ev.add_argument("--write-rounds", type=int, default=VerifyConfig.write_rounds)
    ev.add_argument("--model", default=None, help="model id to screen with (default: champion)")
    ev.add_argument("--out", default=str(RESULTS))
    ev.set_defaults(func=cmd_evaluate)

    ex = sub.add_parser("explain-eval", help="live LLM explainer evaluation (Groq, key COFFEE)")
    ex.add_argument("results", nargs="+", help="advisor-eval-*.json files (the golden set source)")
    ex.add_argument(
        "--model", default=None, help="explainer model (default: LLM_MODEL or built-in)"
    )
    ex.add_argument("--judge-model", default="qwen/qwen3.8-27b")
    ex.add_argument("--limit", type=int, default=None, help="at most this many bundles")
    ex.add_argument("--out", default=str(RESULTS))
    ex.set_defaults(func=cmd_explain_eval)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # concise message for the command line
        log.error("%s: %s", type(exc).__name__, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
