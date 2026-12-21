from __future__ import annotations
import argparse, json
from pathlib import Path
from research.futures_hedge.data_loader import download_last_7_days, load_csv
from research.futures_hedge.backtest import BacktestConfig, run_ema20_return_backtest
from research.futures_hedge.filters import FilterConfig
from research.futures_hedge.costs import CostConfig

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default=None)
    parser.add_argument("--output", default="research/futures_hedge/ema20_return_report.json")
    parser.add_argument("--sl-points", type=float, default=10.0)
    parser.add_argument("--slippage-ticks", type=float, default=1.0)
    parser.add_argument("--thresholds", default="0.002,0.003,0.004,0.005,0.006")
    args = parser.parse_args()
    path = Path(args.csv) if args.csv else Path("research/futures_hedge/data/nq_1m_7d.csv")
    data = load_csv(path) if path.exists() else download_last_7_days(output=path)
    thresholds = [float(x.strip()) for x in args.thresholds.split(",") if x.strip()]
    cfg = BacktestConfig(base_r_points=args.sl_points, filter=FilterConfig(use_squeeze=False),
                         costs=CostConfig(slippage_ticks_per_side=args.slippage_ticks))
    variants = [run_ema20_return_backtest(data, t, cfg) for t in thresholds]
    report = {"strategy": "M15 EMA20 impulse then completed-candle EMA20 contact; next M1 open",
        "symbol_price_feed": "NQ=F", "execution_contract_model": "MNQ simulation ($2/point, 0.25 tick)",
        "data_source": "Yahoo Finance via yfinance" if not args.csv else "user-supplied normalized CSV",
        "bars": len(data), "from_utc": str(data.timestamp_utc.min()), "to_utc": str(data.timestamp_utc.max()),
        "configuration": {"ema": "EMA20 on completed M15 candles",
            "contact": "M15 low <= EMA20 <= M15 high",
            "impulse_measurement": "max high-to-EMA20 or EMA20-to-low distance before later contact, divided by M15 close",
            "thresholds_percent": [t*100 for t in thresholds],
            "hour_filter_timezone": "Europe/Warsaw", "blocked_hours": ["00:00-07:30"],
            "allow_overlapping_cycles": False, "execution": "first M1 open at/after M15 close",
            "squeeze_filter": False, "min_sl_spread_pct": 0.002,
            "commission_per_side": 0.62, "slippage_ticks_per_side": args.slippage_ticks},
        "variants": variants}
    output = Path(args.output); output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    for result in variants:
        print(json.dumps({k:v for k,v in result.items() if k != "cycle_details"}, indent=2))
    print(f"Full report: {output}")

if __name__ == "__main__": main()
