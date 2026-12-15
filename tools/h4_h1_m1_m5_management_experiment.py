#!/usr/bin/env python3
"""Isolated H4+H1 signal-cohort comparison: identical entries, M1 vs M5 management."""
import json
import os
import importlib.util
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("m1_runner_m5_experiment", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

BASELINE_PATH = os.path.join(ROOT, "tools", "h4_h1_decision_comparison.py")
base_spec = importlib.util.spec_from_file_location("h4_h1_data", BASELINE_PATH)
base = importlib.util.module_from_spec(base_spec)
sys.modules[base_spec.name] = base
base_spec.loader.exec_module(base)

OUT = os.path.join(ROOT, "backtest-output", "h4-h1-m1-m5-management")
os.makedirs(OUT, exist_ok=True)
SYMBOLS = ("BTC_USDT", "ETH_USDT")


def parse_ts(value):
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def aggregate_m1_to_m5(rows):
    """Build only complete, contiguous five-minute candles from M1."""
    buckets = {}
    for row in rows:
        start = int(row["time"]) - int(row["time"]) % 300
        buckets.setdefault(start, []).append(row)
    result = []
    for start, group in sorted(buckets.items()):
        group = sorted(group, key=lambda x: int(x["time"]))
        expected = list(range(start, start + 300, 60))
        actual = [int(x["time"]) for x in group]
        if actual != expected:
            continue
        result.append({
            "time": start,
            "open": float(group[0]["open"]),
            "high": max(float(x["high"]) for x in group),
            "low": min(float(x["low"]) for x in group),
            "close": float(group[-1]["close"]),
            "vol": sum(float(x.get("vol") or 0) for x in group),
        })
    return result


def _position_from_entry(trade):
    return {
        "symbol": trade["symbol"],
        "variant": "H4_H1_FIXED_SIGNAL_COHORT",
        "setup_model": trade.get("setup_model", "UNKNOWN"),
        "min_sl_pct_applied": float(trade.get("min_sl_pct_applied", 0.005)),
        "direction": trade["direction"],
        "signal_time": parse_ts(trade.get("signal_time_utc", trade["entry_time_utc"])),
        "entry_time": parse_ts(trade["entry_time_utc"]),
        "entry": float(trade["entry"]),
        "initial_sl": float(trade["initial_sl"]),
        "active_sl": float(trade["initial_sl"]),
        "max_R": 0.0,
        "min_R": 0.0,
        "trail_time": None,
        "trail_price": None,
        "planned_target_R": float(trade.get("planned_target_R", 1.0)),
    }


def update_position_after_management_bar(position, bar, all_confirmed_lows, all_confirmed_highs, management_seconds):
    """Update protection/trailing at a fully closed M1 or M5 bar boundary."""
    previous_sl = position["active_sl"]
    runner.update_position_after_bar(
        position, bar, all_confirmed_lows, all_confirmed_highs
    )
    if position["active_sl"] != previous_sl:
        position["trail_time"] = int(bar["time"]) + int(management_seconds)


def replay_fixed_entry(trade, m1_rows, management_seconds):
    """Replay one already-accepted entry independently at M1 or M5 resolution.

    The signal and entry are fixed before this function runs. A M5 stop/trail
    update is applied only after five complete M1 candles have closed.
    """
    if management_seconds not in (60, 300):
        raise ValueError("management_seconds must be 60 or 300")
    entry_time = parse_ts(trade["entry_time_utc"])
    management_rows = (
        m1_rows if management_seconds == 60 else aggregate_m1_to_m5(m1_rows)
    )
    lows, highs = runner.confirmed_swings(management_rows)
    position = _position_from_entry(trade)

    for bar in management_rows:
        bar_time = int(bar["time"])
        close_time = bar_time + management_seconds
        if bar_time < entry_time or close_time > runner.END:
            continue
        if bar_time == entry_time and management_seconds == 300 and entry_time % 300:
            raise RuntimeError("H1 entry must align to a complete M5 boundary")
        if close_time <= entry_time:
            continue

        sl = float(position["active_sl"])
        direction = position["direction"]
        exit_reason, exit_price = None, None
        if direction == "LONG":
            if float(bar["open"]) <= sl:
                exit_reason, exit_price = "SL_GAP", float(bar["open"])
            elif float(bar["low"]) <= sl:
                exit_reason, exit_price = "SL", sl
        else:
            if float(bar["open"]) >= sl:
                exit_reason, exit_price = "SL_GAP", float(bar["open"])
            elif float(bar["high"]) >= sl:
                exit_reason, exit_price = "SL", sl

        if exit_reason:
            closed = runner.close_position(position, bar, 0, exit_reason, exit_price)
            closed["exit_time_utc"] = runner.iso(close_time)
            closed["management_interval"] = f"M{management_seconds // 60}"
            return closed

        # The stop update is effective only after this complete management bar.
        update_position_after_management_bar(
            position, bar, lows, highs, management_seconds
        )
    return None


def summarize(trades):
    result = runner.summarize(trades)
    ordered = sorted(trades, key=lambda x: x["exit_time_utc"])
    equity = peak = max_dd = 0.0
    for trade in ordered:
        equity += float(trade["net_R_est"])
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    result["max_drawdown_net_R"] = round(max_dd, 5)
    result["closed_trades"] = len(trades)
    return result


def class_of(trade):
    model = str(trade.get("setup_model", "OTHER")).upper()
    if model.startswith("TREND"):
        return "TREND"
    if model.startswith("RANGE"):
        return "RANGE"
    return "OTHER"


def build_variant_summary(entries, closed, symbol):
    selected_entries = [x for x in entries if x["symbol"] == symbol]
    selected_closed = [x for x in closed if x["symbol"] == symbol]
    return {
        "entries": len(selected_entries),
        "open_at_period_end": len(selected_entries) - len(selected_closed),
        **summarize(selected_closed),
    }


def run_period(period_key, period, source):
    runner.START, runner.END = period[0], period[1]
    runner.PERIOD_SECONDS = runner.END - runner.START
    data = base.load_data(period_key, source)
    if source == "nov":
        data = base.complete_november_tail(data)

    signal_entries, data_manifest, diagnostics = [], {}, {}
    for symbol in SYMBOLS:
        result = runner.process_symbol(
            symbol, data[symbol], "H4_H1_FIXED_COHORT",
            trend_min_sl_pct=0.005,
            range_min_sl_pct=0.005,
            decision_mode="H1",
        )
        accepted = list(result["closed_trades"])
        if result.get("open_at_end"):
            accepted.append(result["open_at_end"])
        signal_entries.extend(accepted)
        diagnostics[symbol] = {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "closed_trades_from_signal_generator": len(result["closed_trades"]),
            "open_at_end_from_signal_generator": bool(result["open_at_end"]),
        }
        data_manifest[symbol] = {
            "m1_rows": len(data[symbol]["Min1"]),
            "m5_complete_rows": len(aggregate_m1_to_m5(data[symbol]["Min1"])),
        }

    # Replay the exact same accepted H4+H1 entry cohort at both resolutions.
    outcomes = {"M1": [], "M5": []}
    open_counts = {"M1": 0, "M5": 0}
    for entry in signal_entries:
        symbol = entry["symbol"]
        rows = data[symbol]["Min1"]
        for label, seconds in (("M1", 60), ("M5", 300)):
            closed = replay_fixed_entry(entry, rows, seconds)
            if closed is None:
                open_counts[label] += 1
            else:
                outcomes[label].append(closed)

    # For every signal cohort, entry count is fixed and identical. A position
    # still open at the end is counted as an entry but excluded from closed PnL.
    variants = {}
    for label in ("M1", "M5"):
        closed = outcomes[label]
        by_symbol = {
            symbol: build_variant_summary(signal_entries, closed, symbol)
            for symbol in SYMBOLS
        }
        by_class = {}
        for cls in ("TREND", "RANGE", "OTHER"):
            selected_entries = [x for x in signal_entries if class_of(x) == cls]
            selected_closed = [x for x in closed if class_of(x) == cls]
            by_class[cls] = {
                "entries": len(selected_entries),
                "open_at_period_end": len(selected_entries) - len(selected_closed),
                **summarize(selected_closed),
            }
        variants[label] = {
            "entries": len(signal_entries),
            "open_at_period_end": len(signal_entries) - len(closed),
            **summarize(closed),
            "by_symbol": by_symbol,
            "by_setup_class": by_class,
        }

    # Validate that the independent M1 fixed-entry replay reproduces the
    # sequential M1 signal-generator outcomes for every closed trade.
    source_closed = [
        x for x in signal_entries
        if x.get("exit_time_utc") and x.get("net_R_est") is not None
    ]
    source_net = sorted(round(float(x["net_R_est"]), 6) for x in source_closed)
    replay_net = sorted(round(float(x["net_R_est"]), 6) for x in outcomes["M1"])
    if source_net != replay_net:
        raise RuntimeError(
            f"{period_key}: M1 parity mismatch: source={source_net} replay={replay_net}"
        )

    return {
        "period_utc": {
            "start": runner.iso(runner.START),
            "end_exclusive": runner.iso(runner.END),
        },
        "data": data_manifest,
        "signal_cohort": {
            "accepted_entries": len(signal_entries),
            "closed_by_source_M1": len(source_closed),
            "open_at_end_by_source_M1": len(signal_entries) - len(source_closed),
            "same_entries_used_for_M1_and_M5": True,
        },
        "variants": variants,
        "diagnostics": diagnostics,
        "trades": {
            "M1": outcomes["M1"],
            "M5": outcomes["M5"],
        },
    }


def main():
    periods = {}
    for key, period in base.PERIODS.items():
        periods[key] = run_period(key, period, period[2])

    report = {
        "status": "COMPLETED",
        "strategy_branch_base": "research/h4-h1-decision-experiment",
        "method": (
            "H4 context plus H1 close PA/structure signal. EMA-zone retests and "
            "directional structure continuation/breakouts are eligible; no M15 "
            "entry trigger. Signal/entry cohort is generated once using the M1 "
            "sequential replay, then every accepted entry is replayed independently "
            "at M1 and M5 management resolution. This isolates trailing/position "
            "management from signal-count changes. Overlapping fixed-cohort trades "
            "are allowed in this isolated trade-level comparison; portfolio capital "
            "constraints and competition between simultaneous positions are not modeled."
        ),
        "shared_rules": {
            "BTC_ETH": "same thresholds and logic",
            "LONG_SHORT": "mirrored signed rules",
            "minimum_SL_distance": "0.5%",
            "R": "abs(entry - initial_sl)",
            "MIN_RR": 1.0,
            "taker_fee_per_side": "0.08%",
            "slippage_per_side": "5 bps assumption",
            "protection_activation_R": 0.5,
            "protection_lock_R": -0.5,
            "trailing_activation_R": 0.7,
            "target": "structural planned_trade target is qualification only; no synthetic TP exit",
            "intrabar_ambiguity": "SL-first",
        },
        "management": {
            "M1": "Each completed M1 candle is evaluated; update applies from next M1.",
            "M5": "Five consecutive completed M1 candles are aggregated; exit/update is evaluated only at M5 close and applies from next M5.",
            "M5_OHLC": "open=first M1 open, high=max highs, low=min lows, close=last M1 close",
            "lookahead": "Only completed management bars are consumed; swing pivots are usable only after their right-side confirmation bars have closed.",
        },
        "periods": periods,
        "limitations": [
            "The fixed signal cohort is the set accepted by the sequential M1 H4+H1 replay; M5 does not create additional entries after earlier exits.",
            "Fixed entries are replayed independently, so overlapping trades can occur in the M5 cohort. This isolates per-trade management but is not a one-position-per-symbol portfolio simulation.",
            "M5 aggregates M1 OHLC and cannot recover tick order; SL-first resolves ambiguous intrabar ordering conservatively.",
            "5 bps slippage per side is a model assumption, not measured historical slippage.",
            "Exchange order latency, live quote chase guard and exchange stop-update acknowledgements are not reproduced.",
            "Open positions at the period end are counted as entries but excluded from closed-trade WR, Net R, PF and MaxDD.",
        ],
    }
    path = os.path.join(OUT, "h4_h1_m1_m5_management_comparison.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=2)
    for period_key, result in periods.items():
        for label, summary in result["variants"].items():
            print(f"FINAL {period_key} {label}: {json.dumps(summary, sort_keys=True)}", flush=True)
    print(f"REPORT {path}", flush=True)


if __name__ == "__main__":
    main()
