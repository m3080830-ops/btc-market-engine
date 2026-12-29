#!/usr/bin/env python3
"""Strict M1 chronological replay of production strategy at commit 303ae26.

Read-only: public MEXC Futures candles only; no account credentials or orders.
All decisions are made at M1 open boundaries after the preceding M1 candle has
closed. Higher-timeframe rows are passed only if their full interval ended by
that boundary. Entries use the next M1 open. Production has no active TP order:
the structural target is only an entry RR eligibility check; exits are SL /
protection / M1 swing trailing.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import strategy

START = int(datetime.fromisoformat("2026-11-26T18:01:00+00:00").timestamp())
END = int(datetime.fromisoformat("2026-12-15T00:00:00+00:00").timestamp())
PERIOD_SECONDS = END - START
INTERVALS = {"Min1": 60, "Min15": 900, "Min60": 3600, "Hour4": 14400, "Day1": 86400}
WARMUP_DAYS = {"Min1": 3, "Min15": 30, "Min60": 1, "Hour4": 1, "Day1": 1}
SYMBOLS = ("BTC_USDT", "ETH_USDT")
BASE_URL = "https://contract.mexc.com/api/v1/contract/kline"
RISK_BUDGET_USDT = 100.0
TAKER_FEE_RATE = 0.0008  # taker fee each side; fees only, no slippage/funding
SL_PROTECT_ACTIVATION_R = 0.5
SL_PROTECT_LOCK_R = -0.5
TRAIL_ACTIVATION_R = 0.7
SWING_LEFT = 2
SWING_RIGHT = 2


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def request_json(url: str):
    last = None
    for attempt in range(7):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "BTC-Market-Engine-M1-Backtest/1.0"}
            )
            with urllib.request.urlopen(req, timeout=45) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last = exc
            if attempt == 6:
                break
            time.sleep(min(2 ** attempt, 30))
    raise RuntimeError(f"MEXC request failed after retries: {type(last).__name__}: {last}")


def fetch(symbol: str, interval: str, start: int, end_inclusive: int):
    """Fetch inclusive Unix-second range in bounded chunks (<=1999 bars/chunk)."""
    step = INTERVALS[interval]
    chunk_span = 1999 * step
    result = {}
    chunk_start = start
    pages = 0
    while chunk_start <= end_inclusive:
        chunk_end = min(end_inclusive, chunk_start + chunk_span)
        params = urllib.parse.urlencode({
            "interval": interval, "start": chunk_start, "end": chunk_end
        })
        payload = request_json(f"{BASE_URL}/{symbol}?{params}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise RuntimeError(
                f"Unexpected MEXC payload for {symbol} {interval}: {str(payload)[:400]}"
            )
        required = ("time", "open", "high", "low", "close")
        if not all(key in data for key in required):
            raise RuntimeError(f"MEXC payload missing OHLC fields: {symbol} {interval}")
        n = min(len(data[key]) for key in required)
        for i in range(n):
            t = int(float(data["time"][i]))
            if t > 10_000_000_000:
                t //= 1000
            if start <= t <= end_inclusive:
                result[t] = {
                    "time": t,
                    "open": float(data["open"][i]),
                    "high": float(data["high"][i]),
                    "low": float(data["low"][i]),
                    "close": float(data["close"][i]),
                    "vol": float(data.get("vol", [0] * n)[i]),
                }
        pages += 1
        chunk_start = chunk_end + step
        time.sleep(0.12)
    rows = sorted(result.values(), key=lambda row: row["time"])
    if not rows:
        raise RuntimeError(f"No candles returned: {symbol} {interval}")
    return rows, pages


def visible(rows, as_of: int, interval: str):
    """No candle whose open is at/after as_of is exposed to the decision."""
    step = INTERVALS[interval]
    return [row for row in rows if row["time"] < as_of and row["time"] + step <= as_of]


def sl_input_rows(rows, as_of: int):
    """Adapt choose_structural_sl's legacy _closed() convention without future data.

    That function expects the final row to be an unfinished live candle and
    drops it. Append a synthetic sentinel at as_of so the latest genuinely
    closed M15 candle is retained. The sentinel is excluded by _closed().
    """
    base = [row for row in rows if row["time"] < as_of]
    if not base:
        return []
    last = base[-1]
    sentinel = dict(last)
    sentinel["time"] = as_of
    return base + [sentinel]


def r_value(direction: str, entry: float, initial_sl: float, price: float) -> float:
    risk = abs(entry - initial_sl)
    if risk <= 0:
        return 0.0
    return ((price - entry) if direction == "LONG" else (entry - price)) / risk


def confirmed_swings(prior_closed_m1):
    """Return pivots confirmable using only the supplied already-closed prefix."""
    lows, highs = [], []
    rows = prior_closed_m1
    for i in range(SWING_LEFT, len(rows) - SWING_RIGHT):
        candle = rows[i]
        neighbours = rows[i - SWING_LEFT:i] + rows[i + 1:i + SWING_RIGHT + 1]
        confirmed_at = int(rows[i + SWING_RIGHT]["time"]) + 60
        if all(candle["low"] < other["low"] for other in neighbours):
            lows.append({"confirmed_at": confirmed_at, "price": candle["low"]})
        if all(candle["high"] > other["high"] for other in neighbours):
            highs.append({"confirmed_at": confirmed_at, "price": candle["high"]})
    return lows, highs


def trade_costs(entry: float, exit_price: float, initial_sl: float):
    risk_gap = abs(entry - initial_sl)
    if risk_gap <= 0:
        raise ValueError("zero initial risk")
    # Illustrative fixed $100 price-risk budget. This is not a claim about the
    # actual account balance or live order volume.
    notional_entry = RISK_BUDGET_USDT * entry / risk_gap
    notional_exit = RISK_BUDGET_USDT * exit_price / risk_gap
    entry_fee = notional_entry * TAKER_FEE_RATE
    exit_fee = notional_exit * TAKER_FEE_RATE
    fees = entry_fee + exit_fee
    return {
        "risk_budget_usdt_assumption": RISK_BUDGET_USDT,
        "notional_entry_usdt_est": notional_entry,
        "notional_exit_usdt_est": notional_exit,
        "entry_taker_fee_usdt_est": entry_fee,
        "exit_taker_fee_usdt_est": exit_fee,
        "taker_fees_usdt_est": fees,
        "taker_fees_R_est": fees / RISK_BUDGET_USDT,
    }


def update_position_after_bar(position, candle, all_confirmed_lows, all_confirmed_highs):
    """Apply production protection/trailing at this M1 close for the next bar."""
    direction = position["direction"]
    entry = position["entry"]
    initial_sl = position["initial_sl"]
    active_sl = position["active_sl"]
    risk = abs(entry - initial_sl)

    high_r = r_value(direction, entry, initial_sl, candle["high"])
    low_r = r_value(direction, entry, initial_sl, candle["low"])
    position["max_R"] = max(position["max_R"], high_r, low_r)
    position["min_R"] = min(position["min_R"], high_r, low_r)

    candidate = active_sl
    if position["max_R"] >= SL_PROTECT_ACTIVATION_R:
        protected = (
            entry + SL_PROTECT_LOCK_R * risk
            if direction == "LONG"
            else entry - SL_PROTECT_LOCK_R * risk
        )
        if (direction == "LONG" and protected > candidate) or (
            direction == "SHORT" and protected < candidate
        ):
            candidate = protected

    if position["max_R"] >= TRAIL_ACTIVATION_R:
        if direction == "LONG":
            valid = [
                pivot for pivot in all_confirmed_lows
                if pivot["confirmed_at"] <= candle["time"] + 60
                and pivot["price"] < candle["close"]
            ]
            if valid and valid[-1]["price"] > candidate:
                candidate = valid[-1]["price"]
        else:
            valid = [
                pivot for pivot in all_confirmed_highs
                if pivot["confirmed_at"] <= candle["time"] + 60
                and pivot["price"] > candle["close"]
            ]
            if valid and valid[-1]["price"] < candidate:
                candidate = valid[-1]["price"]

    if candidate != active_sl:
        position["active_sl"] = candidate
        position["trail_time"] = candle["time"] + 60
        position["trail_price"] = candidate


def close_position(position, candle, index, reason, exit_price):
    gross_r = r_value(
        position["direction"], position["entry"], position["initial_sl"], exit_price
    )
    costs = trade_costs(position["entry"], exit_price, position["initial_sl"])
    return {
        "symbol": position["symbol"],
        "variant": position["variant"],
        "setup_model": position["setup_model"],
        "min_sl_pct_applied": position["min_sl_pct_applied"],
        "direction": position["direction"],
        "signal_time_utc": iso(position["signal_time"]),
        "entry_time_utc": iso(position["entry_time"]),
        "exit_time_utc": iso(candle["time"] + 60),
        "entry": position["entry"],
        "initial_sl": position["initial_sl"],
        "exit": exit_price,
        "final_active_sl": position["active_sl"],
        "exit_reason": reason,
        "gross_R": gross_r,
        **costs,
        "total_costs_usdt_est": costs["taker_fees_usdt_est"],
        "total_costs_R_est": costs["taker_fees_R_est"],
        "net_R_est": gross_r - costs["taker_fees_R_est"],
        "max_R": position["max_R"],
        "min_R": position["min_R"],
        "trail_time_utc": iso(position["trail_time"]) if position["trail_time"] else "",
        "trail_price": position["trail_price"],
        "planned_target_R": position["planned_target_R"],
        "entry_mode": "NEXT_M1_OPEN",
    }


def process_symbol(symbol: str, data, variant: str, trend_min_sl_pct: float, range_min_sl_pct: float):
    m1 = data["Min1"]
    htf = {"Min15": data["Min15"]}
    expected = PERIOD_SECONDS // 60
    test_rows = [row for row in m1 if START <= row["time"] < END]
    times = [row["time"] for row in test_rows]
    if len(test_rows) != expected:
        raise RuntimeError(
            f"{symbol}: expected {expected} M1 candles, got {len(test_rows)}"
        )
    expected_times = list(range(START, END, 60))
    if times != expected_times:
        missing = sorted(set(expected_times) - set(times))[:10]
        extra = sorted(set(times) - set(expected_times))[:10]
        raise RuntimeError(f"{symbol}: M1 timestamp gaps/duplicates missing={missing} extra={extra}")

    all_confirmed_lows, all_confirmed_highs = confirmed_swings(m1)
    # Detect M15 sequences once. _detect_setups only uses pivots/events confirmed
    # before each signal; the production strategy's no-lookahead tests cover this.
    historical_setups = strategy.find_historical_setups([], [], htf["Min15"])
    setups_by_signal_time = {int(item["signal_time"]): item for item in historical_setups}
    closed_trades = []
    rejected = Counter()
    h1_veto_events = []
    seen_signal_times = set()
    position = None
    decisions = 0
    m1_processed = 0
    htf_visibility_checks = 0
    previous_exit_time = None

    # Iterate in ascending M1 open-time. At t, the prior M1 candle has just
    # closed. All signal inputs are filtered to full interval close <= t.
    for i, candle in enumerate(test_rows):
        t = int(candle["time"])
        m1_processed += 1

        # If a position existed at this candle's open, it owns this entire bar.
        # Even if OHLC shows an exit, that exit is only knowable at candle close
        # (t+60); never open a replacement position retroactively at this t.
        had_position_at_open = position is not None
        if had_position_at_open:
            sl = position["active_sl"]
            direction = position["direction"]
            if direction == "LONG":
                if candle["open"] <= sl:
                    closed_trades.append(close_position(position, candle, i, "SL_GAP", candle["open"]))
                    position = None
                elif candle["low"] <= sl:
                    closed_trades.append(close_position(position, candle, i, "SL", sl))
                    position = None
            else:
                if candle["open"] >= sl:
                    closed_trades.append(close_position(position, candle, i, "SL_GAP", candle["open"]))
                    position = None
                elif candle["high"] >= sl:
                    closed_trades.append(close_position(position, candle, i, "SL", sl))
                    position = None

            if position is not None:
                # The current candle is now closed; the update is effective no
                # earlier than the next M1 candle, never retroactively.
                update_position_after_bar(
                    position, candle, all_confirmed_lows, all_confirmed_highs
                )
            # Whether it survived or exited, do not reuse this bar's open for
            # another entry. A new decision may occur at the next M1 boundary.
            continue

        # The strategy evaluates only at an M15 close boundary. H1 boundaries
        # are also M15 boundaries, so the hourly diagnostics remain complete.
        if t % 900 != 0:
            continue

        # Decision at t is based on closed M1 history and completed HTF bars.
        m15c = visible(htf["Min15"], t, "Min15")
        htf_visibility_checks += 1
        for rows, interval in ((m15c, "Min15"),):
            step = INTERVALS[interval]
            if any(row["time"] + step > t for row in rows):
                raise RuntimeError(f"LOOKAHEAD ASSERTION FAILED {symbol} {interval} at {iso(t)}")

        # Count actual closed-H1 counter-reaction veto activations at H1 boundaries.
        # M15-only model: no H1/H4 veto or context.

        # The production signal is an M15 close event. Do not replay a stale
        # signal in later M1 minutes.
        decisions += 1
        signal_time = t - 900
        setup = setups_by_signal_time.get(signal_time)
        if not setup:
            continue
        signal_time = int(setup["signal_time"])
        if signal_time in seen_signal_times:
            continue
        seen_signal_times.add(signal_time)
        if signal_time + 900 != t:
            rejected["stale_or_non_boundary_signal"] += 1
            continue

        direction = str(setup.get("direction", "")).upper()
        if direction not in ("LONG", "SHORT"):
            rejected["invalid_direction"] += 1
            continue

        entry_price = float(candle["open"])
        sl_rows = sl_input_rows(htf["Min15"], t)
        initial_sl = strategy.choose_structural_sl([], sl_rows, setup, symbol=symbol, entry_price=entry_price)
        if initial_sl is None:
            rejected["no_valid_structural_sl"] += 1
            continue
        initial_sl = float(initial_sl)
        if direction == "LONG" and initial_sl >= entry_price:
            rejected["sl_wrong_side"] += 1
            continue
        if direction == "SHORT" and initial_sl <= entry_price:
            rejected["sl_wrong_side"] += 1
            continue

        # Exact pivot stop is not widened: reject when it is below the 0.5% minimum.
        setup_model = str(setup.get("model", "UNKNOWN")).upper()
        min_sl_pct = 0.005
        if abs(entry_price - initial_sl) + 1e-9 < entry_price * min_sl_pct:
            rejected["structural_sl_below_0_5pct"] += 1
            continue
        plan = strategy.planned_trade([], htf["Min15"], setup, entry_price, initial_sl)
        if not plan or float(plan.get("rr", 0.0)) < 1.0:
            rejected["no_structural_target_or_rr_below_1"] += 1
            continue

        position = {
            "symbol": symbol,
            "variant": variant,
            "setup_model": setup_model,
            "min_sl_pct_applied": min_sl_pct,
            "direction": direction,
            "signal_time": signal_time,
            "entry_time": t,
            "entry": entry_price,
            "initial_sl": initial_sl,
            "active_sl": initial_sl,
            "max_R": 0.0,
            "min_R": 0.0,
            "trail_time": None,
            "trail_price": None,
            "planned_target_R": float(plan["rr"]),
        }
        # The signal is known at t and the entry is the current M1 open at t.
        # The same M1 bar may hit the initial SL; it cannot be ignored.
        if direction == "LONG":
            if candle["open"] <= initial_sl:
                closed_trades.append(close_position(position, candle, i, "SL_GAP_ON_ENTRY", candle["open"]))
                position = None
            elif candle["low"] <= initial_sl:
                closed_trades.append(close_position(position, candle, i, "SL_ON_ENTRY_BAR", initial_sl))
                position = None
        else:
            if candle["open"] >= initial_sl:
                closed_trades.append(close_position(position, candle, i, "SL_GAP_ON_ENTRY", candle["open"]))
                position = None
            elif candle["high"] >= initial_sl:
                closed_trades.append(close_position(position, candle, i, "SL_ON_ENTRY_BAR", initial_sl))
                position = None
        if position is not None:
            update_position_after_bar(
                position, candle, all_confirmed_lows, all_confirmed_highs
            )

    open_at_end = None
    if position is not None:
        last = test_rows[-1]
        mark_r = r_value(position["direction"], position["entry"], position["initial_sl"], last["close"])
        open_at_end = {
            "symbol": symbol,
            "direction": position["direction"],
            "entry_time_utc": iso(position["entry_time"]),
            "entry": position["entry"],
            "initial_sl": position["initial_sl"],
            "active_sl": position["active_sl"],
            "mark_time_utc": iso(last["time"] + 60),
            "mark_price": last["close"],
            "unrealized_gross_R": mark_r,
            "max_R": position["max_R"],
            "min_R": position["min_R"],
            "note": "OPEN at period end; excluded from closed-trade statistics",
        }

    return {
        "symbol": symbol,
        "m1_processed": m1_processed,
        "htf_visibility_checks": htf_visibility_checks,
        "closed_trades": closed_trades,
        "open_at_end": open_at_end,
        "rejections": dict(rejected),
        "h1_counter_reaction_veto_events": h1_veto_events,
        "data_quality": {
            "expected_m1": expected,
            "actual_m1": len(test_rows),
            "first_m1_open_utc": iso(times[0]),
            "last_m1_open_utc": iso(times[-1]),
            "missing_or_duplicate_m1": False,
        },
    }


def summarize(trades):
    trades = sorted(trades, key=lambda trade: trade["entry_time_utc"])
    gross = sum(trade["gross_R"] for trade in trades)
    fees_usdt = sum(trade["taker_fees_usdt_est"] for trade in trades)
    fees_r = sum(trade["taker_fees_R_est"] for trade in trades)
    net_values = [trade["net_R_est"] for trade in trades]
    wins = sum(value > 0 for value in net_values)
    gross_wins = sum(max(0.0, trade["gross_R"]) for trade in trades)
    gross_losses = abs(sum(min(0.0, trade["gross_R"]) for trade in trades))
    equity = peak = max_dd = 0.0
    for value in net_values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "trades_closed": len(trades),
        "win_rate_net_pct": round(100 * wins / len(trades), 2) if trades else 0.0,
        "gross_R": round(gross, 5),
        "taker_fees_usdt_est": round(fees_usdt, 4),
        "taker_fees_R_est": round(fees_r, 5),
        "total_costs_usdt_est": round(fees_usdt, 4),
        "total_costs_R_est": round(fees_r, 5),
        "net_R_est": round(gross - fees_r, 5),
        "max_drawdown_net_R": round(max_dd, 5),
        "average_net_R_per_trade": round(sum(net_values) / len(net_values), 5) if trades else 0.0,
        "profit_factor_gross": round(gross_wins / gross_losses, 5) if gross_losses else (None if not gross_wins else "INF"),
    }


def read_archived_csv(path):
    rows = []
    with open(path, newline="") as file:
        for raw in csv.DictReader(file):
            stamp = int(float(raw["time"]))
            if stamp >= 10_000_000_000:
                stamp //= 1000
            rows.append({"time": stamp, "open": float(raw["open"]), "high": float(raw["high"]),
                         "low": float(raw["low"]), "close": float(raw["close"]),
                         "vol": float(raw.get("vol") or 0.0)})
    return sorted(rows, key=lambda row: row["time"])


def git_blob_sha(path):
    with open(path, "rb") as file:
        payload = file.read()
    header = b"blob " + str(len(payload)).encode("ascii") + bytes([0])
    return hashlib.sha1(header + payload).hexdigest()


def summarize_slippage(trades, bps_per_side):
    trades = sorted(trades, key=lambda trade: trade["entry_time_utc"])
    net_values, gross_values = [], []
    fee_r = slip_r = 0.0
    for trade in trades:
        risk_gap = abs(float(trade["entry"]) - float(trade["initial_sl"]))
        if risk_gap <= 0:
            continue
        gross = float(trade["gross_R"])
        fee = float(trade["taker_fees_R_est"])
        slip = ((float(trade["entry"]) + float(trade["exit"])) / risk_gap) * (float(bps_per_side) / 10000.0)
        gross_values.append(gross)
        fee_r += fee
        slip_r += slip
        net_values.append(gross - fee - slip)
    equity = peak = max_dd = 0.0
    for value in net_values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    gross_wins = sum(max(0.0, value) for value in gross_values)
    gross_losses = abs(sum(min(0.0, value) for value in gross_values))
    return {
        "trades_closed": len(net_values), "gross_R": round(sum(gross_values), 5),
        "taker_fees_R_est": round(fee_r, 5), "slippage_R_est": round(slip_r, 5),
        "total_costs_R_est": round(fee_r + slip_r, 5),
        "net_R_est": round(sum(net_values), 5),
        "win_rate_net_pct": round(100 * sum(value > 0 for value in net_values) / len(net_values), 2) if net_values else 0.0,
        "average_net_R_per_trade": round(sum(net_values) / len(net_values), 5) if net_values else 0.0,
        "max_drawdown_net_R": round(max_dd, 5),
        "profit_factor_gross": round(gross_wins / gross_losses, 5) if gross_losses else (None if not gross_wins else "INF"),
    }


def slippage_sensitivity(trades):
    return {str(bps): {
        "combined": summarize_slippage(trades, bps),
        "by_symbol": {symbol: summarize_slippage([t for t in trades if t["symbol"] == symbol], bps) for symbol in SYMBOLS},
    } for bps in (0, 1, 2, 5)}


def main():
    os.makedirs("backtest-output", exist_ok=True)
    archive_mode = os.environ.get("REPLAY_FROM_ARCHIVE", "0") == "1"
    data = {}
    download_manifest = {}
    for symbol in SYMBOLS:
        data[symbol] = {}
        for interval, days in WARMUP_DAYS.items():
            start = START - days * 86400
            # End-exclusive period; fetch through the final required candle open.
            end = END - 1
            if archive_mode:
                archive_path = f"backtest-output/{symbol}_{interval}.csv"
                if not os.path.isfile(archive_path):
                    raise RuntimeError(f"Archived candle input missing: {archive_path}")
                rows, pages = read_archived_csv(archive_path), 0
            else:
                rows, pages = fetch(symbol, interval, start, end)
            data[symbol][interval] = rows
            download_manifest[f"{symbol}_{interval}"] = {
                "candles_downloaded": len(rows),
                "api_batches": pages,
                "warmup_days_requested": days,
                "source": "archived_artifact_run_52104960284" if archive_mode else "mexc_public_api",
                "first_open_utc": iso(rows[0]["time"]),
                "last_open_utc": iso(rows[-1]["time"]),
            }
            with open(f"backtest-output/{symbol}_{interval}.csv", "w", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=["time", "open", "high", "low", "close", "vol"])
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
            print(f"{'ARCHIVED' if archive_mode else 'DOWNLOADED'} {symbol} {interval}: {len(rows)} candles ({pages} API batches)", flush=True)

    variants = {
        "ema9_ema18_m15_double_break_fee_only": {"trend": 0.005, "range": 0.005},
    }
    comparison = {
        "status": "COMPLETED",
        "period_start_utc": iso(START),
        "period_end_utc_exclusive": iso(END),
        "strategy_commit": "1d7e511f7fe7fa0d7e6b9c78d2738cf291acef0d",
        "variants": {},
    }

    for variant, thresholds in variants.items():
        results = {}
        all_trades = []
        for symbol in SYMBOLS:
            print(f"REPLAY START {variant} {symbol}", flush=True)
            result = process_symbol(
                symbol, data[symbol], variant,
                thresholds["trend"], thresholds["range"]
            )
            results[symbol] = result
            all_trades.extend(result["closed_trades"])
            print(
                f"REPLAY DONE {variant} {symbol}: M1={result['m1_processed']} "
                f"closed_trades={len(result['closed_trades'])} "
                f"open_at_end={bool(result['open_at_end'])}",
                flush=True,
            )

        combined = summarize(all_trades)
        per_symbol = {symbol: summarize(results[symbol]["closed_trades"]) for symbol in SYMBOLS}
        report = {
        "status": "COMPLETED",
        "replay_commit": os.environ.get("GITHUB_SHA", "unknown"),
        "strategy_source_commit": os.environ.get("STRATEGY_SOURCE_COMMIT", "1d7e511f7fe7fa0d7e6b9c78d2738cf291acef0d"),
        "strategy_file_sha": git_blob_sha(strategy.__file__),
        "input_source": "archived_github_actions_artifact_52104960284" if archive_mode else "mexc_public_api",
        "period": {
            "start_utc": iso(START),
            "requested_full_window_start_utc": "2026-11-15T00:00:00+00:00",
            "full_window_coverage": "PARTIAL: MEXC public Min1 endpoint returned data only from 2026-11-26T18:01:00Z; 2026-11-15 through 2026-11-26T18:00:00Z unavailable from this API query.",
            "end_utc_exclusive": iso(END),
            "m1_expected_per_symbol": PERIOD_SECONDS // 60,
        },
        "methodology": {
            "chronology": "M1 bar-by-bar in ascending time. Decision at each M1 open boundary t, after prior M1 bar has closed. Entry at current M1 open only.",
            "lookahead_control": "EMA values are causal. Each M15 pivot uses 2 left + 2 right bars and is referenced only after its second right-hand candle has closed before the relevant break. The runner admits signals only at their exact M15 close boundary. M1 trailing pivots become eligible only after 2 right M1 bars have closed; SL updates apply from the next M1 bar. H1/H4/D1 are not signal filters.",
            "signal": "M15-only strategy.find_historical_setups([], [], M15) generates FIRST_BREAK -> RECLAIM -> confirmed HL/LH -> SECOND_BREAK signals. Entries use the first M1 open at the signal's M15 close boundary.",
            "sl": "Production strategy.choose_structural_sl() exact pivot stop; never widened. Reject the setup when exact stop distance is below 0.5% of entry. Recompute planned_trade RR using the unchanged exact stop.",
            "target": "Production planned_trade() structural target and >=1R are used only as entry eligibility. Current live path sends stop-loss protection; no TP order is submitted, so no artificial TP exit is simulated.",
            "position_management": "main.py protection at +0.5R locks -0.5R; M1 confirmed swing trailing starts at +0.7R, 2 left/2 right. Pivots are precomputed but exposed only after their right-side confirmation candle closes before current t. Updates become active on the next M1 candle. Existing stop is tested before any same-bar favourable excursion; if stop and favourable target region occur in the same candle, stop wins. A bar occupied by a position cannot also host a replacement entry even if its stop is hit intrabar.",
            "fills": "Stop touched intrabar fills at stop; gap-through stop fills at worse candle open. Entry at next M1 open after signal close.",
            "costs": "Only 0.08% taker fee on entry and 0.08% on exit. Slippage=0 and funding=0. $100 price-risk budget is illustrative for USDT fee estimates.",
            "fee_model": "Taker 0.08% on entry and 0.08% on exit; no maker discount assumed.",
            "open_positions": "Positions still open at period end are marked to market and excluded from closed-trade metrics.",
            "limitations": "OHLC M1 cannot establish intrabar tick order; conservative stop-first rule used. This is a candle simulation, not exchange fills or proof of actual live PnL.",
        },
        "download_manifest": download_manifest,
        "results_by_symbol": per_symbol,
        "combined": combined,
        "slippage_sensitivity_bps_per_side": slippage_sensitivity(all_trades),
        "diagnostics": {
            symbol: {
                "m1_processed": results[symbol]["m1_processed"],
                "htf_visibility_checks": results[symbol]["htf_visibility_checks"],
                "data_quality": results[symbol]["data_quality"],
                "rejections": results[symbol]["rejections"],
                "h1_counter_reaction_veto_event_count": len(results[symbol]["h1_counter_reaction_veto_events"]),
                "h1_counter_reaction_veto_events": results[symbol]["h1_counter_reaction_veto_events"],
                "open_at_end": results[symbol]["open_at_end"],
            }
            for symbol in SYMBOLS
        },
        "trades": all_trades,
        "variant": variant,
        "minimum_sl_pct": thresholds,
    }

        # Persist an independent report and complete trade journal per variant.
        report_path = f"backtest-output/{variant}_report.json"
        trades_path = f"backtest-output/{variant}_trades.csv"
        with open(report_path, "w") as file:
            json.dump(report, file, indent=2)
        fields = list(all_trades[0].keys()) if all_trades else [
            "symbol", "variant", "setup_model", "direction", "signal_time_utc",
            "entry_time_utc", "exit_time_utc", "entry", "initial_sl", "exit",
            "exit_reason", "gross_R", "taker_fees_usdt_est", "taker_fees_R_est",
            "slippage_usdt_est", "slippage_R_est", "total_costs_usdt_est",
            "total_costs_R_est", "net_R_est",
        ]
        with open(trades_path, "w", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(all_trades)

        # Break out TREND and RANGE so the SL policy can be evaluated by setup class.
        by_class = {}
        for setup_class in ("TREND", "RANGE", "OTHER"):
            subset = [trade for trade in all_trades if (
                trade["setup_model"].startswith(setup_class)
                if setup_class != "OTHER"
                else not trade["setup_model"].startswith(("TREND", "RANGE"))
            )]
            by_class[setup_class] = summarize(subset)

        comparison["variants"][variant] = {
            "thresholds": thresholds,
            "BTC_USDT": per_symbol["BTC_USDT"],
            "ETH_USDT": per_symbol["ETH_USDT"],
            "COMBINED": combined,
            "by_setup_class": by_class,
            "diagnostics": report["diagnostics"],
            "report_file": report_path,
            "trades_file": trades_path,
        }
        print("FINAL SUMMARY " + variant)
        print(json.dumps(comparison["variants"][variant], indent=2), flush=True)

    with open("backtest-output/sl_variant_comparison.json", "w") as file:
        json.dump(comparison, file, indent=2)


if __name__ == "__main__":
    main()

# Trigger the isolated research-branch workflow after its workflow definition exists.
