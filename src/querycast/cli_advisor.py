"""`querycast-advisor`: evaluate the index advisor in a sandbox database.

    querycast-advisor sandbox --enable          # flag this (our own) database as a sandbox
    querycast-advisor evaluate --scale s        # measured evaluation -> reports/stage-4-results/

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
from querycast.predictor.model import load_champion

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
    predictor = load_champion(Path(settings.models_dir))
    cfg = EvalConfig(
        scale=args.scale,
        start=args.start,
        source=args.source,
        params=args.params,
        generated=args.generated,
        max_indexes=args.max_indexes,
        verify=VerifyConfig(rounds=args.rounds, write_rounds=args.write_rounds),
    )
    path = run(settings, cfg, predictor, Path(args.out))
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
    ev.add_argument("--max-indexes", type=int, default=5)
    ev.add_argument("--rounds", type=int, default=VerifyConfig.rounds)
    ev.add_argument("--write-rounds", type=int, default=VerifyConfig.write_rounds)
    ev.add_argument("--out", default=str(RESULTS))
    ev.set_defaults(func=cmd_evaluate)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # concise message for the command line
        log.error("%s: %s", type(exc).__name__, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
