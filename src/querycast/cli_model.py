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
from querycast.predictor.evaluate import (
    DEFAULT_BOOT,
    DEFAULT_FOLDS,
    evaluate,
    prepare,
    to_markdown,
)
from querycast.predictor.model import CostBaseline, GbmModel, TrainedPredictor, save
from querycast.workload.fingerprint import git_info

DATASETS = Path("data/datasets")
EVALS = Path("artifacts/evals")
MODELS = Path("artifacts/models")
log = logging.getLogger("querycast.model")


def resolve_run(arg: str, root: Path = DATASETS) -> Path:
    """A dataset directory, or `latest`: the newest run whose manifest says complete."""
    if arg != "latest":
        path = Path(arg)
        if not (path / "workload.parquet").is_file():
            raise FileNotFoundError(f"no workload.parquet in {path}")
        return path
    for run in sorted((p for p in root.glob("*") if p.is_dir()), reverse=True):
        manifest = run / "manifest.json"
        if manifest.is_file() and json.loads(manifest.read_text(encoding="utf-8")).get("complete"):
            return run
    raise FileNotFoundError(f"no complete dataset under {root}")


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _write(out: Path, results: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "eval.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out / "eval.md").write_text(to_markdown(results), encoding="utf-8")


def _evaluate(args: argparse.Namespace) -> tuple[Path, dict[str, Any], dict[str, np.ndarray]]:
    run = resolve_run(args.dataset)
    log.info("dataset %s", run)
    df = pl.read_parquet(run / "workload.parquet")
    results, oof = evaluate(df, k=args.folds, n_boot=args.bootstrap, seed=args.seed, log=log.info)
    results["code"] = git_info()
    results["dataset"]["path"] = str(run)
    results["created_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return run, results, oof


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
    p = prepare(df)
    log.info("training the final model on all %d labelled rows", int(p.ok.sum()))
    model = GbmModel().fit(p.x[p.ok], p.ms[p.ok])
    baseline = CostBaseline().fit(p.cost[p.ok], p.ms[p.ok])
    # 90% range from grouped out-of-fold errors: error on templates the model hadn't seen.
    factor = M.interval_factor(oof["pred"], oof["actual"]) if oof else 10.0
    head = results["splits"].get("generated_to_handwritten", {}).get("predictors", {})
    meta = {
        "trained_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": results["dataset"],
        "code": results["code"],
        "train_rows": int(p.ok.sum()),
        "gate": results["gate"],
        "headline": {k: v["q_error"] for k, v in head.items()},
        "feature_importance_gain": model.importance(),
    }
    model_id = f"gbm_{_stamp()}"
    out = save(TrainedPredictor(model, baseline, factor, meta), Path(args.models), model_id)
    _write(out, results)
    print(to_markdown(results))
    print(f"model: {out}")
    if results["gate"]["passed"]:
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

    ev = sub.add_parser("evaluate", help="run every evaluation split and save the results")
    common(ev)
    ev.add_argument("--out", default=str(EVALS))
    ev.set_defaults(func=cmd_evaluate)

    tr = sub.add_parser("train", help="evaluate, train on all data, gate, save the model")
    common(tr)
    tr.add_argument("--models", default=str(MODELS))
    tr.set_defaults(func=cmd_train)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
