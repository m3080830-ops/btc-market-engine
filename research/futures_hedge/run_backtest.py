from __future__ import annotations
import argparse, json
from pathlib import Path
from data_loader import download_last_7_days, load_csv
from hedge_engine import Config, HedgeBacktester

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--csv", default=None)
    p.add_argument("--output", default="research/futures_hedge/backtest_report.json")
    p.add_argument("--sl-points", type=float, default=10.0)
    p.add_argument("--slippage-ticks", type=float, default=1.0)
    args = p.parse_args()
    csv_path = Path(args.csv) if args.csv else Path("research/futures_hedge/data/nq_1m_7d.csv")
    data = load_csv(csv_path) if csv_path.exists() else download_last_7_days(output=csv_path)
    # Research baseline: one hedge cycle at the first available bar.
    bt = HedgeBacktester(Config(sl_points=args.sl_points, slippage_ticks_per_side=args.slippage_ticks))
    cycles = bt.run(data, signal_indices=[0])
    report = {
        "symbol": "NQ=F", "bars": len(data),
        "from_utc": str(data.timestamp_utc.min()), "to_utc": str(data.timestamp_utc.max()),
        "cycles": len(cycles),
        "gross_R": sum(x["gross_R"] for x in cycles),
        "net_R": sum(x["net_R"] for x in cycles),
        "gross_dollars": sum(x["gross_dollars"] for x in cycles),
        "net_dollars": sum(x["net_dollars"] for x in cycles),
        "commission_dollars": sum(x["commission_dollars"] for x in cycles),
        "slippage_dollars": sum(x["slippage_dollars"] for x in cycles),
        "costs_dollars": sum(x["costs_dollars"] for x in cycles),
        "cycle_details": cycles,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k != "cycle_details"}, indent=2))

if __name__ == "__main__":
    main()
