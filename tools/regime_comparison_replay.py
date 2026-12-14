#!/usr/bin/env python3
"""Replay baseline vs regime/SL candidate on the exact archived M1 dataset.

Uses a fixed 0.5% minimum stop distance in both versions to isolate strategy changes.
"""
import csv
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("week_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

INPUT = os.path.join(ROOT, "backtest-input", "archive", "backtest-output")
BASELINE_PATH = os.path.join(ROOT, "backtest-input", "strategy_baseline.py")
IMPROVED_PATH = os.path.join(ROOT, "backtest-input", "strategy_improved.py")
ITERATION_2_PATH = os.path.join(ROOT, "backtest-input", "strategy_iteration_2.py")
OUTPUT = os.path.join(ROOT, "backtest-output", "regime_comparison")
os.makedirs(OUTPUT, exist_ok=True)


def read_csv(path):
    with open(path, newline="") as f:
        return [
            {k: (int(float(v)) if k == "time" else float(v))
             for k, v in row.items()}
            for row in csv.DictReader(f)
        ]


def load_market_data():
    data = {}
    manifest = {}
    for symbol in runner.SYMBOLS:
        data[symbol] = {}
        for interval in runner.WARMUP_DAYS:
            rows = read_csv(os.path.join(INPUT, f"{symbol}_{interval}.csv"))
            data[symbol][interval] = rows
            manifest[f"{symbol}_{interval}"] = len(rows)
    return data, manifest


def load_baseline():
    spec = importlib.util.spec_from_file_location("strategy_baseline", BASELINE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_strategy(path, module_name):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_variant(label, strategy_module, data):
    runner.strategy = strategy_module
    per_symbol = {}
    all_trades = []
    diagnostics = {}
    for symbol in runner.SYMBOLS:
        result = runner.process_symbol(
            symbol, data[symbol], label,
            trend_min_sl_pct=0.005, range_min_sl_pct=0.005
        )
        per_symbol[symbol] = runner.summarize(result["closed_trades"])
        all_trades.extend(result["closed_trades"])
        diagnostics[symbol] = {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "closed_trades": len(result["closed_trades"]),
            "open_at_end": result["open_at_end"],
        }
    by_class = {}
    for cls in ("TREND", "RANGE", "OTHER"):
        subset = [
            t for t in all_trades
            if (t["setup_model"].startswith(cls) if cls != "OTHER"
                else not t["setup_model"].startswith(("TREND", "RANGE")))
        ]
        by_class[cls] = runner.summarize(subset)
    all_summary = runner.summarize(all_trades)
    with open(os.path.join(OUTPUT, f"{label}_trades.csv"), "w", newline="") as f:
        if all_trades:
            writer = csv.DictWriter(f, fieldnames=list(all_trades[0]))
            writer.writeheader()
            writer.writerows(all_trades)
    return {
        "combined": all_summary,
        "by_symbol": per_symbol,
        "by_setup_class": by_class,
        "diagnostics": diagnostics,
        "trades": all_trades,
    }


def main():
    data, manifest = load_market_data()
    baseline = load_baseline()
    improved = load_strategy(IMPROVED_PATH, "strategy_improved")
    iteration_2 = load_strategy(ITERATION_2_PATH, "strategy_iteration_2")
    iteration_3 = __import__("strategy")
    results = {
        "baseline_303ae26": run_variant("baseline_303ae26", baseline, data),
        "previous_e5c9b3e": run_variant("previous_e5c9b3e", improved, data),
        "iteration_2_base": run_variant("iteration_2_base", iteration_2, data),
        "iteration_3_candidate": run_variant("iteration_3_candidate", iteration_3, data),
    }
    # Keep full trade rows in separate CSVs; JSON carries summaries and diagnostics.
    output = {
        "status": "COMPLETED",
        "period_start_utc": runner.iso(runner.START),
        "period_end_utc_exclusive": runner.iso(runner.END),
        "data_source": "Archived full-week M1 replay artifact from run 49246064987; identical CSV candles reused for both versions.",
        "data_manifest_candle_counts": manifest,
        "baseline_strategy_commit": "303ae268263d4ecf7135a5b3bf40304138b99c7e",
        "previous_strategy_commit": "e5c9b3e71634d83a071e4a3ddcf0c1371899b597",
        "iteration_2_base_commit": "a5e6cfd77085c2958c7ac289505db8d95d7d4c2a",
        "iteration_3_candidate_branch": "research/trend-entry-sl-iteration-3",
        "minimum_stop_distance": {"BTC_USDT": "0.5%", "ETH_USDT": "0.5%"},
        "execution_model": "Same replay engine, M1 chronology, SL-first OHLC handling, 0.08% taker per side, 5 bps model slippage per side, same protection/trailing settings and $100 illustrative price-risk budget.",
        "results": {
            key: {k: v for k, v in value.items() if k != "trades"}
            for key, value in results.items()
        },
        "comparison_net_R_iteration_3_minus_iteration_2": round(
            results["iteration_3_candidate"]["combined"]["net_R_est"]
            - results["iteration_2_base"]["combined"]["net_R_est"], 5
        ),
        "comparison_net_R_iteration_3_minus_baseline": round(
            results["iteration_3_candidate"]["combined"]["net_R_est"]
            - results["baseline_303ae26"]["combined"]["net_R_est"], 5
        ),
        "limitations": [
            "This is an M1 OHLC replay, not exchange fills or proof of live profitability.",
            "Five basis points slippage per side is a model assumption, not measured historical slippage.",
            "The live adapter's executable quote, 0.20% chase guard, order latency and exact exchange stop-update acknowledgements are not reproduced.",
            "M1 OHLC cannot resolve tick ordering; conservative stop-first handling is used.",
        ],
    }
    with open(os.path.join(OUTPUT, "regime_comparison.json"), "w") as f:
        json.dump(output, f, indent=2)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()

# Same-data comparison runner: use the archived market candles unchanged.
