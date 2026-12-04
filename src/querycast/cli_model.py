"""`querycast-model`: evaluate and train the latency predictor on a collected dataset.

    querycast-model evaluate latest            # all splits -> artifacts/evals/<id>/eval.{json,md}
    querycast-model train latest               # evaluate, train on everything, gate, save model

`latest` means the newest complete run under data/datasets/. Offline: no database needed.
"""

import argparse
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from querycast.predictor import metrics as M
from querycast.predictor import risk
from querycast.predictor.evaluate import (
    DEFAULT_BOOT,
    DEFAULT_FOLDS,
    evaluate,
    prepare,
    to_markdown,
)
from querycast.predictor.model import CostBaseline, GbmModel, TrainedPredictor, save
from querycast.workload.fingerprint import describe_server, git_info

DATASETS = Path("data/datasets")
EVALS = Path("artifacts/evals")
MODELS = Path("artifacts/models")
log = logging.getLogger("querycast.model")


def _complete(run: Path) -> bool:
    try:
        manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return manifest.get("complete") is True and (run / "workload.parquet").is_file()


def resolve_run(arg: str, root: Path = DATASETS, allow_incomplete: bool = False) -> Path:
    """A dataset directory, or `latest`: the newest run whose manifest says complete.

    An interrupted collection leaves a partial dataset (some scales or configs missing); training
    on it silently would skew every number, so it is refused unless explicitly allowed.
    """
    if arg != "latest":
        path = Path(arg)
        if not (path / "workload.parquet").is_file():
            raise FileNotFoundError(f"no workload.parquet in {path}")
        if not allow_incomplete and not _complete(path):
            raise ValueError(f"{path} is not a complete run (use --allow-incomplete to override)")
        return path
    for run in sorted((p for p in root.glob("*") if p.is_dir()), reverse=True):
        if _complete(run):
            return run
    raise FileNotFoundError(f"no complete dataset under {root}")


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _write(out: Path, results: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "eval.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out / "eval.md").write_text(to_markdown(results), encoding="utf-8")


def _evaluate(args: argparse.Namespace) -> tuple[Path, dict[str, Any], dict[str, np.ndarray]]:
    run = resolve_run(args.dataset, allow_incomplete=args.allow_incomplete)
    log.info("dataset %s", run)
    df = pl.read_parquet(run / "workload.parquet")
    results, oof = evaluate(df, k=args.folds, n_boot=args.bootstrap, seed=args.seed, log=log.info)
    results["code"] = git_info()
    results["dataset"]["path"] = str(run)
    results["created_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return run, results, oof


def _reference_server(run: Path, label: str | None) -> dict[str, Any] | None:
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    server = (manifest.get("fingerprint") or {}).get("server")
    if not server:
        return None
    return {**server, "label": label, "description": describe_server(server, label)}


def cmd_evaluate(args: argparse.Namespace) -> int:
    _, results, _ = _evaluate(args)
    out = Path(args.out) / _stamp()
    _write(out, results)
    print(to_markdown(results))
    print(f"results: {out / 'eval.json'}")
    return 0


def cmd_train(args: argparse.Namespace) -> int:
    run, results, oof = _evaluate(args)
    df = pl.read_parquet(run / "workload.parquet")
    if args.train_source != "all":
        # A hold-out model: e.g. trained on generated templates only, so an evaluation on the
        # hand-written ones (the advisor's) uses a model that never saw those queries.
        df = df.filter(pl.col("source") == args.train_source)
        if df.is_empty():
            raise ValueError(f"no rows with source {args.train_source!r}")
    p = prepare(df)
    log.info(
        "training the final model on %d labelled rows (source: %s)",
        int(p.ok.sum()),
        args.train_source,
    )
    model = GbmModel().fit(p.x[p.ok], p.ms[p.ok])
    baseline = CostBaseline().fit(p.cost[p.ok], p.ms[p.ok])
    # 90% range from grouped out-of-fold errors: error on templates the model hadn't seen.
    if not oof:
        raise ValueError("no grouped cross-validation results: need at least 2 templates")
    factor = M.interval_factor(oof["pred"], oof["actual"])
    meta = {
        "trained_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": results["dataset"],
        "code": results["code"],
        "train_rows": int(p.ok.sum()),
        "train_source": args.train_source,
        "gate": results["gate"],
        # Evaluation numbers come from models trained per split (e.g. generated-only for the
        # headline); this saved model is then trained on all labelled rows.
        "eval_summary": {
            name: {k: v["q_error"] for k, v in s.get("predictors", {}).items()}
            for name, s in results["splits"].items()
        },
        "interval_source": "grouped_kfold out-of-fold q-error, 90th percentile (labelled rows)",
        "feature_importance_gain": model.importance(),
        # When to distrust a prediction, measured on the same out-of-fold rows (see risk.py).
        "risk": risk.calibrate(oof["x"], oof["pred"], oof["actual"], p.x[p.ok]),
        # The server the labels were measured on: predictions mean "latency there".
        "reference_server": _reference_server(run, args.reference_label),
    }
    model_id = f"gbm_{_stamp()}"
    out = save(TrainedPredictor(model, baseline, factor, meta), Path(args.models), model_id)
    _write(out, results)
    print(to_markdown(results))
    print(f"model: {out}")
    if args.no_promote:
        print("not promoted (--no-promote): the champion is unchanged")
    elif results["gate"]["passed"]:
        champion = {"model_id": model_id, "promoted_at": meta["trained_at"]}
        (Path(args.models) / "champion.json").write_text(json.dumps(champion), encoding="utf-8")
        print(f"promoted {model_id} to champion")
    else:
        print("NOT promoted: the gate failed (see above); the champion is unchanged")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="querycast-model", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("dataset", help="dataset directory, or 'latest'")
        p.add_argument("--folds", type=int, default=DEFAULT_FOLDS)
        p.add_argument("--bootstrap", type=int, default=DEFAULT_BOOT, help="resamples for CIs")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--allow-incomplete", action="store_true", help="accept a partial run")

    ev = sub.add_parser("evaluate", help="run every evaluation split and save the results")
    common(ev)
    ev.add_argument("--out", default=str(EVALS))
    ev.set_defaults(func=cmd_evaluate)

    tr = sub.add_parser("train", help="evaluate, train on all data, gate, save the model")
    common(tr)
    tr.add_argument("--models", default=str(MODELS))
    tr.add_argument(
        "--reference-label",
        default=None,
        help='name of the measurement server, e.g. "AWS m7i-flex.large"',
    )
    tr.add_argument(
        "--train-source",
        choices=["all", "generated", "handwritten"],
        default="all",
        help="rows the saved model is trained on (default all; evaluation always uses all)",
    )
    tr.add_argument("--no-promote", action="store_true", help="save, but never make it champion")
    tr.set_defaults(func=cmd_train)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
