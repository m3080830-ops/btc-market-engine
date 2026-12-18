from __future__ import annotations
import argparse
import json
from pathlib import Path

from research.futures_hedge.data_loader import download_last_7_days, load_csv
from research.futures_hedge.backtest import BacktestConfig, run_backtest
from research.futures_hedge.filters import FilterConfig
from research.futures_hedge.costs import CostConfig


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default=None, help="Optional normalized vendor CSV")
    parser.add_argument("--output", default="research/futures_hedge/backtest_report.json")
    parser.add_argument("--sl-points", type=float, default=10.0)
    parser.add_argument("--slippage-ticks", type=float, default=1.0)
    parser.add_argument("--squeeze-threshold", type=float, default=4.0)
    args = parser.parse_args()
    csv_path = Path(args.csv) if args.csv else Path("research/futures_hedge/data/nq_1m_7d.csv")
    data = load_csv(csv_path) if csv_path.exists() else download_last_7_days(output=csv_path)

    standard = run_backtest(data, BacktestConfig(
        base_r_points=args.sl_points,
        filter=FilterConfig(squeeze_threshold=args.squeeze_threshold, use_squeeze=True),
        costs=CostConfig(slippage_ticks_per_side=args.slippage_ticks),
    ))
    diagnostic = run_backtest(data, BacktestConfig(
        base_r_points=args.sl_points,
        filter=FilterConfig(use_squeeze=False),
        costs=CostConfig(slippage_ticks_per_side=args.slippage_ticks),
    ))
    report = {
        "symbol_price_feed": "NQ=F",
        "execution_contract_model": "MNQ (simulation; $2/point, 0.25 tick)",
        "data_source": "Yahoo Finance via yfinance" if not args.csv else "user-supplied normalized CSV",
        "bars": len(data),
        "from_utc": str(data.timestamp_utc.min()),
        "to_utc": str(data.timestamp_utc.max()),
        "configuration": {
            "min_sl_spread_pct": 0.002, "squeeze_threshold": args.squeeze_threshold,
            "blocked_hours_timezone": "Europe/Warsaw", "blocked_hours": ["00:00-07:30"],
            "allow_overlapping_cycles": False, "commission_per_side": 0.62,
            "slippage_ticks_per_side": args.slippage_ticks,
        },
        "with_squeeze_filter": standard,
        "diagnostic_without_squeeze": diagnostic,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    for label, result in (("WITH SQUEEZE", standard), ("NO SQUEEZE DIAGNOSTIC", diagnostic)):
        print(label)
        print(json.dumps({k: v for k, v in result.items() if k != "cycle_details"}, indent=2))
    print(f"Full report: {output}")


if __name__ == "__main__":
    main()
