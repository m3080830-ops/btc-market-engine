#!/usr/bin/env python3
"""Compare current M15-trigger strategy with experimental H4+H1 decision path."""
import csv
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("m1_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

INPUT = os.path.join(ROOT, "cross-period-input")
OUT = os.path.join(ROOT, "backtest-output", "h4-h1-decision-comparison")
os.makedirs(OUT, exist_ok=True)
SYMBOLS = ("BTC_USDT", "ETH_USDT")
INTERVALS = ("Min1", "Min15", "Min60", "Hour4", "Day1")
PERIODS = {
    "nov_01_18": (
        int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()),
        int(datetime(2026, 11, 19, tzinfo=timezone.utc).timestamp()),
        "nov"
    ),
    "dec_07_14": (
        int(datetime.fromisoformat("2026-12-07T07:45:00+00:00").timestamp()),
        int(datetime.fromisoformat("2026-12-14T07:45:00+00:00").timestamp()),
        "dec"
    ),
}


def read_rows(path):
    with open(path, newline="") as f:
        return [{
            "time": int(float(row["time"])),
            "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]), "close": float(row["close"]),
            "vol": float(row.get("vol") or 0),
        } for row in csv.DictReader(f)]


def load_data(period_key, source):
    data = {}
    for symbol in SYMBOLS:
        data[symbol] = {}
        for interval in INTERVALS:
            if source == "nov":
                path = os.path.join(INPUT, "nov", symbol, interval + ".csv")
            else:
                path = os.path.join(
                    INPUT, "dec", "backtest-output", f"{symbol}_{interval}.csv"
                )
            data[symbol][interval] = read_rows(path)
    return data


def complete_november_tail(data):
    end = PERIODS["nov_01_18"][1]
    for symbol in SYMBOLS:
        for interval in INTERVALS:
            step = runner.INTERVALS[interval]
            rows = data[symbol][interval]
            last_time = max(int(row["time"]) for row in rows)
            target_last = end - step
            if last_time < target_last:
                extra, _ = runner.fetch(symbol, interval, last_time + step, target_last)
                merged = {int(row["time"]): row for row in rows}
                merged.update({int(row["time"]): row for row in extra})
                data[symbol][interval] = sorted(
                    merged.values(), key=lambda row: int(row["time"])
                )
        m1_times = [
            int(row["time"]) for row in data[symbol]["Min1"]
            if PERIODS["nov_01_18"][0] <= int(row["time"]) < end
        ]
        expected = list(range(PERIODS["nov_01_18"][0], end, 60))
        if m1_times != expected:
            missing = sorted(set(expected) - set(m1_times))[:10]
            raise RuntimeError(f"{symbol}: November M1 incomplete: {missing}")
    return data


def run_variant(period_key, period, label, decision_mode, data):
    start, end, _ = period
    runner.START, runner.END = start, end
    runner.PERIOD_SECONDS = end - start
    runner.strategy = __import__("strategy")
    by_symbol, all_trades, diagnostics = {}, [], {}
    for symbol in SYMBOLS:
        print(f"START {period_key} {label} {symbol}", flush=True)
        result = runner.process_symbol(
            symbol, data[symbol], label,
            trend_min_sl_pct=0.005, range_min_sl_pct=0.005,
            decision_mode=decision_mode,
        )
        by_symbol[symbol] = runner.summarize(result["closed_trades"])
        all_trades.extend(result["closed_trades"])
        diagnostics[symbol] = {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "closed_trades": len(result["closed_trades"]),
            "open_at_end": result["open_at_end"],
        }
        print(
            f"DONE {period_key} {label} {symbol}: "
            f"{len(result['closed_trades'])} closed",
            flush=True,
        )

    by_class = {}
    for cls in ("TREND", "RANGE", "OTHER"):
        subset = [
            trade for trade in all_trades
            if (
                str(trade["setup_model"]).startswith(cls)
                if cls != "OTHER"
                else not str(trade["setup_model"]).startswith(("TREND", "RANGE"))
            )
        ]
        by_class[cls] = runner.summarize(subset)

    trades_path = os.path.join(OUT, f"{period_key}_{label}_trades.csv")
    fields = list(all_trades[0]) if all_trades else [
        "symbol", "variant", "setup_model", "direction", "signal_time_utc",
        "entry_time_utc", "exit_time_utc", "entry", "initial_sl", "exit",
        "exit_reason", "gross_R", "net_R_est",
    ]
    with open(trades_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(all_trades)

    return {
        "combined": runner.summarize(all_trades),
        "by_symbol": by_symbol,
        "by_setup_class": by_class,
        "diagnostics": diagnostics,
        "trades_csv": os.path.basename(trades_path),
    }


def main():
    current = __import__("strategy")
    results, manifests = {}, {}
    for period_key, period in PERIODS.items():
        data = load_data(period_key, period[2])
        if period_key == "nov_01_18":
            data = complete_november_tail(data)
        start, end, _ = period
        manifests[period_key] = {
            "start_utc": runner.iso(start),
            "end_utc_exclusive": runner.iso(end),
            "m1_counts": {symbol: len(data[symbol]["Min1"]) for symbol in SYMBOLS},
            "m15_counts": {symbol: len(data[symbol]["Min15"]) for symbol in SYMBOLS},
        }
        results[period_key] = {
            "current_base_h4_h1_m15": run_variant(
                period_key, period, "current_base_h4_h1_m15", "M15", data
            ),
            "experimental_h4_h1": run_variant(
                period_key, period, "experimental_h4_h1", "H1", data
            ),
        }

    report = {
        "status": "COMPLETED",
        "strategy_base_commit": "dfa127737915ac64dafdfd982cb5efbe0aeba591",
        "experimental_strategy_commit": os.environ.get("GITHUB_SHA", "local"),
        "method": (
            "Identical archived candles per period and symbol. Strict ascending M1 replay. "
            "Baseline signals only at completed M15 boundaries; experiment signals only "
            "at completed H1 boundaries. Both enter at the next M1 open. HTF candles are "
            "filtered to close_time <= decision_time with runtime assertions. SL-first "
            "for ambiguous M1 OHLC. The H1 experiment does not use M15 as an entry trigger."
        ),
        "shared_execution": {
            "minimum_stop_distance": "0.5% for BTC and ETH",
            "taker_fee_per_side": "0.08%",
            "slippage_per_side": "5 bps assumption",
            "protection_activation_R": 0.5,
            "protection_lock_R": -0.5,
            "trailing_activation_R": 0.7,
            "risk_budget": "$100 illustrative pure-price-risk budget, not actual account PnL",
            "R_definition": "abs(entry - initial_sl); fees and slippage deducted separately",
            "MIN_RR": 1.0,
        },
        "periods": manifests,
        "results": results,
        "limitations": [
            "M1 OHLC is not tick-level execution; SL-first resolves ambiguous intrabar ordering conservatively.",
            "5 bps slippage per side is a model assumption, not measured historical slippage.",
            "Exchange order latency, quote chase guard and stop-update acknowledgements are not reproduced.",
            "The experimental signal is H1-close based; structural SL and planned target still use completed H1/M15 structure.",
            "Open positions at the period end are marked but excluded from closed-trade statistics.",
        ],
    }
    path = os.path.join(OUT, "h4_h1_decision_comparison.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
