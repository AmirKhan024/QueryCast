"""Markdown tables for the Stage 4 report from saved advisor evaluation results.

    uv run python reports/stage-4-results/summarize_advisor.py \
        reports/stage-4-results/advisor-eval-*.json

Reads only the saved JSON files; prints the method comparison, screening quality, write cost
and break-even tables used in reports/stage-4-advisor.md.
"""

import json
import sys
from pathlib import Path


def fmt(v, nd=1):
    return "–" if v is None else f"{v:,.{nd}f}"


def main(paths: list[str]) -> None:
    for p in paths:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        cfg = d["config"]
        print(f"\n### {cfg['source']} templates, scale {cfg['scale']}, start `{cfg['start']}`")
        print(
            f"\n`{Path(p).name}`: {d['workload']['queries']} queries, "
            f"{d['candidates']} candidates, "
            f"model `{d['model_id']}` (trained on: {d.get('model_train_source', 'all')}), "
            f"{d['screening']['explains']:,} EXPLAINs in {d['screening']['seconds']} s, "
            f"whole run {d['seconds']:,.0f} s. Before-time consistency across sets: "
            f"spread {d['before_consistency']['spread']}×.\n"
        )
        print(
            "| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | "
            "Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |"
        )
        print("|---|---|---|---|---|---|---|---|---|")
        for name, m in d["methods"].items():
            if not m.get("indexes"):
                print(f"| {name} | 0 | – | – | – | – | – | – | – |")
                continue
            nets = " / ".join(fmt(v["net_ms_per_hour"], 0) for v in m["profiles"].values())
            prec = m.get("precision", {}).get("precision")
            print(
                f"| {name} | {m['n_indexes']} | {fmt(m['storage_mb'])} | "
                f"{fmt(m['read_ms_per_hour_before'], 0)} → {fmt(m['read_ms_per_hour_after'], 0)} | "
                f"{m['read_reduction'] * 100:.1f}% | {m['queries_helped']} | "
                f"{m['queries_regressed']} | {nets} | {'–' if prec is None else prec} |"
            )
        print(
            "\n| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, "
            "i.e. timing noise) | Sum ms lost per run (plan changed only) |"
        )
        print("|---|---|---|")
        for name in ("naive", "expert", "advisor_verified:read_only", "advisor_guarded:read_only"):
            reg = d["methods"].get(name, {}).get("regressed", {})

            def same(r):
                return r["with_shape"] == r["without_shape"]

            items = ", ".join(
                f"{q}{'*' if same(r) else ''} ({r['speedup']}×, {-r['saved_ms']:.2f})"
                for q, r in reg.items()
            )
            lost = -sum(r["saved_ms"] for r in reg.values() if not same(r))
            print(f"| {name} | {items or 'none'} | {lost:.1f} |")
        guard = d.get("guard")
        if guard:
            g = guard["profiles"]["read_only"]
            print(
                f"\nGuard (read_only, ban at >= {guard['min_loss_ms']} ms lost per run; "
                f"evidence: {guard.get('evidence', 'leave-one-out only')}):"
            )
            for i, r in enumerate(g["rounds"], 1):
                banned = "; ".join(
                    f"`{ix}` ({', '.join(f'{q} −{ms} ms' for q, ms in qs.items())})"
                    for ix, qs in r["banned"].items()
                )
                print(f"- round {i}: {r['set']} → banned: {banned or 'none'}")
            print(f"- final: {g['final']}")
        sq = d["methods"].get("advisor_screened:read_only", {}).get("screening_quality")
        if sq:
            print(
                f"\nScreening quality (advisor, read_only): Spearman {sq['spearman_speedup']} "
                f"on {sq['queries_compared']} queries; predicted read gain "
                f"{fmt(sq['predicted_read_gain_ms_per_hour'], 0)} ms/h vs measured "
                f"{fmt(sq['measured_read_gain_ms_per_hour'], 0)} ms/h."
            )
            print("\n| Index | HypoPG MB | Real MB |\n|---|---|---|")
            for label, s in sq["hypopg_size_vs_real"].items():
                print(f"| `{label}` | {s['hypopg_mb']} | {s['real_mb']} |")
        be = d["methods"].get("advisor_verified:read_only", {}).get("break_even_inserts_per_hour")
        if be:
            print("\n| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |")
            print("|---|---|---|")
            for label, v in be.items():
                w = d["writes"][label]
                lo, hi = w["per_row_us_ci95"]
                print(
                    f"| `{label}` | {w['per_row_us_median']} ({lo} – {hi}) | "
                    f"{'never' if v is None else f'{v:,}'} |"
                )
        print(f"\nInsert rates (data_rate profile, rows/h): {d['write_profiles']['data_rate']}")


if __name__ == "__main__":
    main(sys.argv[1:])
