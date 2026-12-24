#!/usr/bin/env python3
"""Read-only BTC/ETH M1 replay using the production strategy snapshot.

Downloads candles from public MEXC Futures REST, validates the exact M1 window,
then replays each symbol chronologically. No credentials, account access, orders,
or deployment changes are used.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("strict_m1_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

STRATEGY_COMMIT = "210a5f8f7c2fa4b3d1e36f665186b3998d0b4ec3"
STRATEGY_FILE_SHA = "4cd0ba60c1c4f6156eec44f476af66081ffb79d1"
CLOUD_RUN_REVISION = "btc-market-engine-00042-t44"

START = int(datetime.fromisoformat("2026-12-23T10:00:00+00:00").timestamp())
END = int(datetime.fromisoformat("2026-12-24T22:00:00+00:00").timestamp())
PERIOD_SECONDS = END - START
SYMBOLS = ("BTC_USDT", "ETH_USDT")
INTERVALS = ("Min1", "Min15", "Min60", "Hour4", "Day1")
WARMUP_DAYS = {"Min1": 22, "Min15": 30, "Min60": 30, "Hour4": 30, "Day1": 75}
MIN_SL_PCT = 0.005
OUT = os.path.join(ROOT, "backtest-output", "m1-window-20261223-24")


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def write_candles(symbol: str, interval: str, rows: list[dict]) -> str:
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{symbol}_{interval}.csv")
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["time", "open", "high", "low", "close", "vol"])
        writer.writeheader()
        writer.writerows(rows)
    return path


def main() -> None:
    runner.START = START
    runner.END = END
    runner.PERIOD_SECONDS = PERIOD_SECONDS

    os.makedirs(OUT, exist_ok=True)
    market = {}
    manifest = {}

    for symbol in SYMBOLS:
        market[symbol] = {}
        for interval in INTERVALS:
            warmup_days = WARMUP_DAYS[interval]
            begin = START - warmup_days * 86400
            rows, pages = runner.fetch(symbol, interval, begin, END - 1)
            market[symbol][interval] = rows
            manifest[f"{symbol}_{interval}"] = {
                "candles_downloaded": len(rows),
                "api_batches": pages,
                "warmup_days_requested": warmup_days,
                "first_open_utc": iso(rows[0]["time"]),
                "last_open_utc": iso(rows[-1]["time"]),
                "csv": write_candles(symbol, interval, rows),
            }
            print(
                f"DOWNLOADED {symbol} {interval}: {len(rows)} candles "
                f"in {pages} batches; first={iso(rows[0]['time'])}; "
                f"last={iso(rows[-1]['time'])}",
                flush=True,
            )

    expected_m1 = PERIOD_SECONDS // 60
    symbol_results = {}
    all_closed = []
    setup_diagnostics = {}

    strategy = runner.strategy
    original_find_latest_setup = strategy.find_latest_setup

    for symbol in SYMBOLS:
        stats = Counter()
        models = Counter()

        def counted_find_latest_setup(*args, **kwargs):
            stats["setup_function_calls"] += 1
            result = original_find_latest_setup(*args, **kwargs)
            if result is None:
                stats["no_setup"] += 1
            else:
                stats["setup_found"] += 1
                model = str(result.get("model", "UNKNOWN")).upper()
                models[model] += 1
            return result

        strategy.find_latest_setup = counted_find_latest_setup
        try:
            print(f"REPLAY START {symbol}", flush=True)
            result = runner.process_symbol(
                symbol,
                market[symbol],
                "cloud_run_00042_t44",
                trend_min_sl_pct=MIN_SL_PCT,
                range_min_sl_pct=MIN_SL_PCT,
            )
        finally:
            strategy.find_latest_setup = original_find_latest_setup

        if result["data_quality"]["expected_m1"] != expected_m1:
            raise RuntimeError(f"{symbol}: wrong M1 expected count in result")
        if result["data_quality"]["actual_m1"] != expected_m1:
            raise RuntimeError(f"{symbol}: incomplete M1 window")
        if result["m1_processed"] != expected_m1:
            raise RuntimeError(f"{symbol}: replay did not process every M1 candle")

        non_trend_models = {k: v for k, v in models.items() if not k.startswith("TREND")}
        if non_trend_models:
            raise RuntimeError(
                f"{symbol}: TREND-only strategy returned non-TREND setups: "
                f"{non_trend_models}"
            )

        closed = result["closed_trades"]
        all_closed.extend(closed)
        symbol_results[symbol] = {
            "summary": runner.summarize(closed),
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "h1_counter_reaction_veto_event_count": len(
                result["h1_counter_reaction_veto_events"]
            ),
            "h1_counter_reaction_veto_events": result["h1_counter_reaction_veto_events"],
            "open_at_end": result["open_at_end"],
            "closed_trades": closed,
        }
        setup_diagnostics[symbol] = {
            "setup_function_calls": stats["setup_function_calls"],
            "no_setup": stats["no_setup"],
            "setup_found": stats["setup_found"],
            "setup_models": dict(models),
        }
        print(
            f"REPLAY DONE {symbol}: M1={result['m1_processed']} "
            f"M15_decisions={result['htf_visibility_checks']} "
            f"setup_calls={stats['setup_function_calls']} "
            f"setup_found={stats['setup_found']} "
            f"closed_trades={len(closed)} "
            f"open_at_end={bool(result['open_at_end'])}",
            flush=True,
        )

    combined = runner.summarize(all_closed)
    trades_path = os.path.join(OUT, "trades.csv")
    if all_closed:
        with open(trades_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(all_closed[0].keys()))
            writer.writeheader()
            writer.writerows(sorted(all_closed, key=lambda x: x["entry_time_utc"]))
    else:
        with open(trades_path, "w", newline="") as f:
            f.write("symbol,variant,setup_model,direction,signal_time_utc,entry_time_utc,exit_time_utc,entry,initial_sl,exit,exit_reason,gross_R,net_R_est\n")

    report = {
        "status": "COMPLETED",
        "requested_cloud_run_revision": CLOUD_RUN_REVISION,
        "strategy_source_commit": STRATEGY_COMMIT,
        "strategy_file_blob_sha": STRATEGY_FILE_SHA,
        "strategy_source_note": (
            "The user identified Cloud Run revision 00042-t44 as the correct target. "
            "This replay checks out the corresponding strategy source snapshot at the "
            "repository commit recorded above; it does not inspect the deployed image digest."
        ),
        "period": {
            "start_cet": "2026-12-23T11:00:00+01:00",
            "end_cet_exclusive": "2026-12-24T23:00:00+01:00",
            "start_utc": iso(START),
            "end_utc_exclusive": iso(END),
            "m1_candles_expected_per_symbol": expected_m1,
        },
        "methodology": {
            "chronology": "M1 candles replayed in ascending timestamp order; every M1 candle is processed exactly once.",
            "decision_timing": "The production strategy is evaluated at completed M15 boundaries only. Decision timestamp is the next M1 open after the M15 candle is fully closed.",
            "entry": "Entry at the first M1 open at the valid decision boundary.",
            "lookahead": "M15/H1/H4/D1 data are filtered to candles whose full interval close is <= decision timestamp; runtime assertions verify the visible rows.",
            "stop_and_trailing": "Existing strict replay logic: initial structural SL, 0.5% minimum distance applied identically to BTC/ETH, protection/trailing updated only after candle close and active from the next candle.",
            "range": "Production strategy source must return TREND setups only; a non-TREND setup causes this replay to fail rather than silently trade it.",
            "risk": "1R = abs(entry - initial SL); MIN_RR = 1.0 via production planned_trade eligibility.",
            "fees_and_slippage": "0.08% taker per side and 5 bps modeled slippage per side, as defined in the strict replay runner; estimates, not measured exchange fills.",
            "fills": "M1 OHLC replay with stop-first handling where intrabar ordering is unknowable.",
        },
        "download_manifest": manifest,
        "setup_diagnostics": setup_diagnostics,
        "results_by_symbol": {
            symbol: {k: v for k, v in result.items() if k != "closed_trades"}
            for symbol, result in symbol_results.items()
        },
        "combined": combined,
        "trades_csv": trades_path,
    }

    report_path = os.path.join(OUT, "replay_report.json")
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)
    print("FINAL REPORT")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
