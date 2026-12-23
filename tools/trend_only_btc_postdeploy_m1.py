#!/usr/bin/env python3
"""Read-only BTC MEXC post-deployment TREND-only strict M1 replay.

The script imports the repository's existing production strategy and the
validated chronological M1 runner. It changes no production module.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("strict_m1_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

# First full M1 candle whose open is at/after the verified main merge time.
START = int(datetime.fromisoformat("2026-12-16T08:16:00+00:00").timestamp())
# End-exclusive: last included M1 candle opens at 06:59 UTC and closes at 07:00.
END = int(datetime.fromisoformat("2026-12-23T07:00:00+00:00").timestamp())
SYMBOL = "BTC_USDT"
WARMUP_DAYS = {"Min1": 22, "Min15": 30, "Min60": 30, "Hour4": 30, "Day1": 75}
MIN_STOP_PCT = 0.005
OUT = os.path.join(ROOT, "backtest-output", "trend-only-btc-m1-20261216-23")
os.makedirs(OUT, exist_ok=True)


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def main() -> None:
    runner.START = START
    runner.END = END
    runner.PERIOD_SECONDS = END - START
    runner.SYMBOLS = (SYMBOL,)
    runner.WARMUP_DAYS = WARMUP_DAYS

    # These are the replay's estimates. The live adapter's account-specific
    # realTakerFee comes from authenticated MEXC metadata and is not exposed
    # to this read-only public-market-data workflow.
    runner.TAKER_FEE_RATE = float(os.getenv("MEXC_TAKER_FEE_RATE") or "0.0008")
    runner.SLIPPAGE_BUFFER_BPS_PER_SIDE = float(
        os.getenv("MEXC_SLIPPAGE_BUFFER_BPS") or "5"
    )

    data = {}
    manifest = {}
    for interval, days in WARMUP_DAYS.items():
        fetch_start = START - days * 86400
        rows, pages = runner.fetch(SYMBOL, interval, fetch_start, END - 1)
        data[interval] = rows
        manifest[interval] = {
            "candles_downloaded": len(rows),
            "api_batches": pages,
            "warmup_days_requested": days,
            "first_open_utc": iso(rows[0]["time"]),
            "last_open_utc": iso(rows[-1]["time"]),
        }
        path = os.path.join(OUT, f"{SYMBOL}_{interval}.csv")
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["time", "open", "high", "low", "close", "vol"]
            )
            writer.writeheader()
            writer.writerows(rows)
        print(
            f"DOWNLOADED {SYMBOL} {interval}: {len(rows)} candles "
            f"in {pages} MEXC API batches",
            flush=True,
        )

    print("STRICT M1 REPLAY START", flush=True)
    result = runner.process_symbol(
        SYMBOL,
        data,
        "TREND_ONLY_live_min_stop_0_5pct",
        MIN_STOP_PCT,
        MIN_STOP_PCT,
    )
    closed = result["closed_trades"]
    opened = result["open_at_end"]

    non_trend = [
        trade for trade in closed
        if not str(trade.get("setup_model", "")).upper().startswith("TREND")
    ]
    if non_trend:
        raise RuntimeError(f"TREND-only replay emitted non-TREND trades: {non_trend[:3]}")

    summary = runner.summarize(closed)
    expected_m1 = (END - START) // 60
    if result["m1_processed"] != expected_m1:
        raise RuntimeError(
            f"M1 count mismatch: expected {expected_m1}, got {result['m1_processed']}"
        )

    report = {
        "status": "COMPLETED",
        "symbol": SYMBOL,
        "strategy_commit": "210a5f8f7c2fa4b3d1e36f665186b3998d0b4ec3",
        "strategy_branch": "main",
        "period": {
            "deployment_merge_utc": "2026-12-16T08:15:52+00:00",
            "deployment_merge_warsaw": "2026-12-16T09:15:52+01:00",
            "first_included_m1_open_utc": iso(START),
            "first_included_m1_open_warsaw": "2026-12-16T09:16:00+01:00",
            "end_exclusive_utc": iso(END),
            "end_exclusive_warsaw": "2026-12-23T08:00:00+01:00",
            "m1_expected_and_processed": expected_m1,
        },
        "methodology": {
            "chronology": "Ascending M1 loop. Every decision is made at the current M1 open after the previous M1 candle has closed.",
            "entry": "find_latest_setup is evaluated only on M15 close boundaries. A signal is accepted only when signal_time + 900 seconds equals the decision boundary; entry is the current M1 open.",
            "higher_timeframes": "Only fully closed M15/H1/H4/D1 candles are visible at each decision boundary; runner assertions check interval close <= decision timestamp.",
            "indicators": "The exact production strategy.py from main commit 210a5f8 is imported; no vectorized future signal generation.",
            "stop_and_management": "Production structural SL with the live BTC minimum distance of 0.5%; initial risk R = abs(entry - initial SL). Existing SL is checked before any post-bar favourable excursion. Protection at +0.5R and M1 swing trailing from +0.7R are applied for the next bar only; confirmed swings require 2 left + 2 right closed candles.",
            "target": "The live path does not submit a TP order; planned structural target is used as entry eligibility (MIN_RR >= 1.0), not as an exit. Therefore there is no artificial TP fill; existing SL is the operative exit.",
            "same_bar_rule": "If a candle touches the active SL and also reaches a favourable excursion, SL is evaluated first. No intrabar future ordering is assumed.",
            "fees": "Taker fee assumption is 0.08% per side unless MEXC_TAKER_FEE_RATE is supplied. The live adapter reads account-specific realTakerFee from authenticated MEXC metadata; this workflow has no private credentials, so gross and estimated net are reported separately.",
            "slippage": "5 bps per side default, matching MEXC_SLIPPAGE_BUFFER_BPS default in mexc_futures_live.py; overrideable by environment variable. This is a conservative cost estimate, not observed historical slippage.",
            "sizing": "Cost conversion uses the runner's illustrative 100 USDT price-risk budget per trade; not actual account sizing.",
            "open_positions": "Any position still open at the end is marked to market and excluded from closed-trade winrate, Net R and Max DD.",
        },
        "cost_inputs": {
            "taker_fee_rate_per_side": runner.TAKER_FEE_RATE,
            "slippage_bps_per_side": runner.SLIPPAGE_BUFFER_BPS_PER_SIDE,
            "risk_budget_usdt_assumption": runner.RISK_BUDGET_USDT,
            "minimum_stop_distance_pct": MIN_STOP_PCT,
        },
        "download_manifest": manifest,
        "summary": summary,
        "diagnostics": {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "h1_counter_reaction_veto_event_count": len(
                result["h1_counter_reaction_veto_events"]
            ),
            "h1_counter_reaction_veto_events": result["h1_counter_reaction_veto_events"],
            "open_at_end": opened,
            "non_trend_trade_count": len(non_trend),
        },
        "trades": closed,
    }

    report_path = os.path.join(OUT, "report.json")
    trades_path = os.path.join(OUT, "trades.csv")
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)
    if closed:
        with open(trades_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(closed[0]))
            writer.writeheader()
            writer.writerows(closed)
    else:
        with open(trades_path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["symbol", "entry_time_utc", "exit_time_utc", "net_R_est"])

    print("FINAL SUMMARY", flush=True)
    print(json.dumps({k: v for k, v in report.items() if k != "trades"}, indent=2), flush=True)
    print(f"REPORT={report_path}", flush=True)
    print(f"TRADES={trades_path}", flush=True)


if __name__ == "__main__":
    main()
