#!/usr/bin/env python3
"""Same-data M1 replay: iteration 3 baseline vs swing-filtered TREND expansion."""
import csv
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("trend_swing_week_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

INPUT = os.path.join(ROOT, "backtest-input", "archive", "backtest-output")
BASELINE_PATH = os.path.join(ROOT, "backtest-input", "strategy_iteration_3.py")
OUTPUT = os.path.join(ROOT, "backtest-output", "trend_swing_expansion")
os.makedirs(OUTPUT, exist_ok=True)


def read_csv(path):
    with open(path, newline="") as f:
        return [
            {k: (int(float(v)) if k == "time" else float(v))
             for k, v in row.items()}
            for row in csv.DictReader(f)
        ]


def load_market_data():
    data, manifest = {}, {}
    for symbol in runner.SYMBOLS:
        data[symbol] = {}
        for interval in runner.WARMUP_DAYS:
            rows = read_csv(os.path.join(INPUT, f"{symbol}_{interval}.csv"))
            data[symbol][interval] = rows
            manifest[f"{symbol}_{interval}"] = len(rows)
    return data, manifest


def load_strategy(path, module_name):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def empty_swing_diagnostics():
    return {
        "candidate_signals": 0,
        "passed_swing_filter": 0,
        "rejected_swing_filter": 0,
        "seen_signal_keys": set(),
    }


def run_variant(label, strategy_module, data):
    runner.strategy = strategy_module
    per_symbol, diagnostics, all_trades = {}, {}, []
    entry_count = 0
    swing_totals = {
        "candidate_signals": 0,
        "passed_swing_filter": 0,
        "rejected_swing_filter": 0,
    }
    for symbol in runner.SYMBOLS:
        if hasattr(strategy_module, "TREND_SWING_DIAGNOSTICS"):
            strategy_module.TREND_SWING_DIAGNOSTICS = empty_swing_diagnostics()
        result = runner.process_symbol(
            symbol, data[symbol], label,
            trend_min_sl_pct=0.005, range_min_sl_pct=0.005
        )
        closed = list(result["closed_trades"])
        open_trade = result.get("open_at_end")
        symbol_entries = len(closed) + (1 if open_trade else 0)
        entry_count += symbol_entries
        all_trades.extend(closed)
        per_symbol[symbol] = {
            "entries": symbol_entries,
            **runner.summarize(closed),
        }
        diagnostics[symbol] = {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "closed_trades": len(closed),
            "open_at_end": bool(open_trade),
        }
        if hasattr(strategy_module, "TREND_SWING_DIAGNOSTICS"):
            sd = strategy_module.TREND_SWING_DIAGNOSTICS
            for key in swing_totals:
                swing_totals[key] += int(sd.get(key, 0))

    by_class = {}
    for cls in ("TREND", "RANGE", "OTHER"):
        subset = [
            t for t in all_trades
            if (t["setup_model"].startswith(cls) if cls != "OTHER"
                else not t["setup_model"].startswith(("TREND", "RANGE")))
        ]
        open_subset = []
        # The production replay normally has no open position at the period end;
        # preserve class entry counts if one remains open.
        by_class[cls] = {
            "entries": len(subset),
            **runner.summarize(subset),
        }
    with open(os.path.join(OUTPUT, f"{label}_trades.csv"), "w", newline="") as f:
        if all_trades:
            writer = csv.DictWriter(f, fieldnames=list(all_trades[0]))
            writer.writeheader()
            writer.writerows(all_trades)
    return {
        "entries": entry_count,
        "combined": runner.summarize(all_trades),
        "by_symbol": per_symbol,
        "by_setup_class": by_class,
        "swing_filter": swing_totals,
        "diagnostics": diagnostics,
        "trades": all_trades,
    }


def main():
    data, manifest = load_market_data()
    baseline = load_strategy(BASELINE_PATH, "strategy_iteration_3_baseline")
    variant = __import__("strategy")
    results = {
        "iteration_3_baseline": run_variant("iteration_3_baseline", baseline, data),
        "trend_expansion_h1_swing_filter": run_variant(
            "trend_expansion_h1_swing_filter", variant, data
        ),
    }
    output = {
        "status": "COMPLETED",
        "period_start_utc": runner.iso(runner.START),
        "period_end_utc_exclusive": runner.iso(runner.END),
        "data_source": "Archived full-week M1 artifact run 49246064987; identical CSV candles loaded once and reused for both variants.",
        "data_manifest_candle_counts": manifest,
        "baseline_commit": "dfa127737915ac64dafdfd982cb5efbe0aeba591",
        "variant_branch": "research/trend-swing-expansion-iter3",
        "shared_rules": {
            "BTC_ETH": "same thresholds and logic",
            "LONG_SHORT": "mirrored HH/HL and LH/LL conditions",
            "swing_timeframe": "H1",
            "swing_confirmation": "2 left + 2 right fully closed H1 candles",
            "micro_noise_filter": "each HH/HL or LH/LL increment must be at least 0.15 * H1 ATR(14), plus 1 bp price floor",
            "R": "abs(entry - initial_sl)",
            "MIN_RR": 1.0,
            "minimum_SL_distance": "0.5%",
            "position_management": "unchanged iteration 3 M1 protection and trailing",
            "taker_fee_per_side": "0.08%",
            "slippage_per_side": "5 bps model assumption",
            "intrabar_ambiguity": "SL-first",
        },
        "new_setup_definition": (
            "If the original H4/H1 reaction plus M15 trigger is absent, allow an "
            "additional M15 EMA9/18 pullback-and-reclaim while H1 and M15 are "
            "aligned TREND. Require directional price action, existing pullback "
            "quality, no chase beyond 0.65 M15 ATR from EMA18, and confirmed H1 "
            "HH+HL for LONG or LH+LL for SHORT. The filter is applied only to "
            "the added continuation setup family; original iteration 3 entries "
            "remain unchanged."
        ),
        "results": {
            key: {k: v for k, v in value.items() if k != "trades"}
            for key, value in results.items()
        },
        "limitations": [
            "M1 OHLC replay, not exchange fills or proof of live profitability.",
            "Five basis points slippage per side is a model assumption.",
            "M1 OHLC cannot resolve tick ordering; conservative stop-first handling is used.",
            "No change is made to position management, protection or trailing logic.",
        ],
    }
    with open(os.path.join(OUTPUT, "trend_swing_expansion_comparison.json"), "w") as f:
        json.dump(output, f, indent=2)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
