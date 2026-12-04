"""`querycast-advisor`: evaluate the index advisor in a sandbox database.

    querycast-advisor sandbox --enable          # flag this (our own) database as a sandbox
    querycast-advisor evaluate --scale s        # measured evaluation -> reports/stage-4-results/
    querycast-advisor explain-eval <results.json>...   # live LLM explainer eval (needs COFFEE)

Evaluation executes queries and builds indexes, so it only runs on a database flagged as a
sandbox: one we own, holding generated data (never a target database).
"""

import argparse
import logging
import sys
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


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="querycast-advisor", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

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
