"""`querycast-data`: generate benchmark data and collect the labelled workload dataset.

    querycast-data generate --scales xs,s          # build the telecom data (admin role)
    querycast-data collect  --scales xs,s          # measure the workload -> Parquet
    querycast-data build    --scales xs            # both, in one command
    querycast-data templates                       # list the query templates
    querycast-data summarize data/datasets/<run_id> # write summary.json for a dataset
    querycast-data fingerprint                     # hardware_id of the database server
    querycast-data indexes --scales s,m [--config fk]  # show / set a schema's index config

Only ever point this at a database you own: it drops and recreates `bench_*` schemas and executes
the workload queries.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import psycopg

from querycast.config import Settings
from querycast.data import spec as S
from querycast.data.load import generate_scale
from querycast.data.schema import INDEX_CONFIGS, MANAGED_PREFIX, apply_index_config, index_name
from querycast.workload.fingerprint import collect_fingerprint
from querycast.workload.generated import DEFAULT_GEN_SEED, generate_templates
from querycast.workload.runner import CollectConfig, collect
from querycast.workload.summary import summarize_run
from querycast.workload.templates import TEMPLATES

DEFAULT_OUT = Path("data/datasets")


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _generate(args: argparse.Namespace, settings: Settings) -> None:
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        for name in args.scales:
            info = generate_scale(
                conn,
                S.get_scale(name),
                args.seed,
                settings.db_reader_user,
                extra_roles=settings.extra_read_roles,
            )
            print(json.dumps({k: info[k] for k in ("schema", "rows", "size", "timings")}))


def _collect(args: argparse.Namespace, settings: Settings) -> None:
    cfg = CollectConfig(
        scales=args.scales,
        index_configs=args.configs,
        per_template=args.params,
        runs=args.runs,
        timeout_ms=args.timeout_ms,
        seed=args.seed,
        template_ids=args.templates,
        generated=args.generated,
        per_generated=args.per_generated,
        gen_seed=args.gen_seed,
    )
    run_dir = collect(settings, cfg, args.out)
    summarize_run(run_dir)
    print(f"dataset: {run_dir / 'workload.parquet'}")
    print(f"manifest: {run_dir / 'manifest.json'}")
    print(f"summary:  {run_dir / 'summary.json'}")


def current_index_config(conn, schema: str) -> str | None:
    """The index config whose managed indexes exactly match the schema's, or None."""
    existing = {
        row[0]
        for row in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = %s AND indexname LIKE %s",
            (schema, MANAGED_PREFIX.replace("_", r"\_") + "%"),
        )
    }
    for name, indexes in INDEX_CONFIGS.items():
        if existing == {index_name(t, cols) for t, cols in indexes}:
            return name
    return None


def _indexes(args: argparse.Namespace, settings: Settings) -> None:
    with psycopg.connect(**settings.admin_conninfo(), autocommit=True) as conn:
        for name in args.scales:
            schema = S.get_scale(name).schema
            before = current_index_config(conn, schema)
            if args.config and args.config != before:
                apply_index_config(conn, schema, args.config)
            after = current_index_config(conn, schema)
            print(json.dumps({"schema": schema, "before": before, "now": after}))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="querycast-data", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def scales_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--scales", type=_csv, default=["xs"], help=f"from {', '.join(S.SCALES)}")
        p.add_argument("--seed", type=int, default=S.DEFAULT_SEED)

    def collect_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--configs", type=_csv, default=list(INDEX_CONFIGS), help="index configs")
        p.add_argument("--params", type=int, default=8, help="parameter samples per template")
        p.add_argument("--runs", type=int, default=5, help="timed runs per query (1st = cold-ish)")
        p.add_argument("--timeout-ms", type=int, default=30_000)
        p.add_argument("--templates", type=_csv, default=None, help="subset of template ids")
        p.add_argument("--generated", type=int, default=200, help="generated templates (0 = none)")
        p.add_argument("--per-generated", type=int, default=4, help="params per generated template")
        p.add_argument("--gen-seed", type=int, default=DEFAULT_GEN_SEED)
        p.add_argument("--out", type=Path, default=DEFAULT_OUT)

    scales_arg(sub.add_parser("generate", help="generate + load benchmark data"))
    p_collect = sub.add_parser("collect", help="measure the workload into a dataset")
    scales_arg(p_collect)
    collect_args(p_collect)
    p_build = sub.add_parser("build", help="generate, then collect")
    scales_arg(p_build)
    collect_args(p_build)
    p_tpl = sub.add_parser("templates", help="list query templates")
    p_tpl.add_argument("--generated", type=int, default=0, help="also list N generated ones")
    p_tpl.add_argument("--gen-seed", type=int, default=DEFAULT_GEN_SEED)
    p_sum = sub.add_parser("summarize", help="write summary.json for a collected dataset")
    p_sum.add_argument("run_dir", type=Path)
    p_fp = sub.add_parser("fingerprint", help="print the database server's hardware_id")
    p_fp.add_argument("--full", action="store_true", help="print the whole fingerprint as JSON")
    p_ix = sub.add_parser("indexes", help="show or set the index config of benchmark schemas")
    p_ix.add_argument("--scales", type=_csv, default=["xs"], help=f"from {', '.join(S.SCALES)}")
    p_ix.add_argument("--config", choices=list(INDEX_CONFIGS), help="set this config (else show)")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "templates":
        for t in TEMPLATES:
            print(f"{t.family:20} {t.id}")
        for t in generate_templates(args.generated, args.gen_seed) if args.generated else []:
            print(f"{t.family:20} {t.id}  {t.sql}")
        return 0
    if args.command == "summarize":
        print(json.dumps(summarize_run(args.run_dir), indent=2))
        return 0
    if args.command == "fingerprint":
        with psycopg.connect(**Settings().admin_conninfo()) as conn:
            fp = collect_fingerprint(conn)
        print(json.dumps(fp, indent=2) if args.full else fp["hardware_id"])
        return 0
    for name in args.scales:
        S.get_scale(name)  # fail fast on typos
    if args.command == "indexes":
        _indexes(args, Settings())
        return 0
    if args.command != "generate" and (
        args.params < 1 or args.runs < 1 or args.generated < 0 or args.per_generated < 1
    ):
        parser.error("--params, --runs, --per-generated must be >= 1 and --generated >= 0")

    settings = Settings()
    if args.command in ("generate", "build"):
        _generate(args, settings)
    if args.command in ("collect", "build"):
        _collect(args, settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
