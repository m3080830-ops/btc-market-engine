#!/usr/bin/env python3
"""Strict M1 chronological replay of BTC Market Engine snapshot from 2026-11-11.

Read-only historical replay: archived public MEXC Futures candles only; no account credentials or orders. The strategy module is the exact historical strategy.py from commit e8c6768ea94da79d27fa1e7595dafde59e25c9c0.
All decisions are made at M1 open boundaries after the preceding M1 candle has
closed. Higher-timeframe rows are passed only if their full interval ended by
that boundary. Entries use the next M1 open. Production has no active TP order:
the structural target is only an entry RR eligibility check; exits are SL /
protection / M1 swing trailing.
"""
from __future__ import annotations

import csv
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

START = int(datetime.fromisoformat("2026-11-10T00:00:00+00:00").timestamp())
END = int(datetime.fromisoformat("2026-11-24T00:00:00+00:00").timestamp())
PERIOD_SECONDS = END - START
INTERVALS = {"Min1": 60, "Min15": 900, "Min60": 3600, "Hour4": 14400, "Day1": 86400}
WARMUP_DAYS = {"Min1": 22, "Min15": 30, "Min60": 30, "Hour4": 30, "Day1": 75}
SYMBOLS = ("BTC_USDT",)
BASE_URL = "https://contract.mexc.com/api/v1/contract/kline"
RISK_BUDGET_USDT = 100.0
TAKER_FEE_RATE = 0.0008
MAKER_FEE_RATE_REFERENCE = 0.0006
SLIPPAGE_BUFFER_BPS_PER_SIDE = 5.0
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
        confirmed_at = int(rows[i + SWING_RIGHT]["time"])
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
    taker_fees = (notional_entry + notional_exit) * TAKER_FEE_RATE
    maker_reference = (notional_entry + notional_exit) * MAKER_FEE_RATE_REFERENCE
    slip = (notional_entry + notional_exit) * (SLIPPAGE_BUFFER_BPS_PER_SIDE / 10000.0)
    return {
        "risk_budget_usdt_assumption": RISK_BUDGET_USDT,
        "notional_entry_usdt_est": notional_entry,
        "notional_exit_usdt_est": notional_exit,
        "taker_fees_usdt_est": taker_fees,
        "taker_fees_R_est": taker_fees / RISK_BUDGET_USDT,
        "maker_fees_reference_usdt": maker_reference,
        "slippage_usdt_est": slip,
        "slippage_R_est": slip / RISK_BUDGET_USDT,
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
                if pivot["confirmed_at"] < candle["time"]
                and pivot["price"] < candle["close"]
            ]
            if valid and valid[-1]["price"] > candidate:
                candidate = valid[-1]["price"]
        else:
            valid = [
                pivot for pivot in all_confirmed_highs
                if pivot["confirmed_at"] < candle["time"]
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
        "total_costs_usdt_est": costs["taker_fees_usdt_est"] + costs["slippage_usdt_est"],
        "total_costs_R_est": costs["taker_fees_R_est"] + costs["slippage_R_est"],
        "net_R_est": gross_r - costs["taker_fees_R_est"] - costs["slippage_R_est"],
        "max_R": position["max_R"],
        "min_R": position["min_R"],
        "trail_time_utc": iso(position["trail_time"]) if position["trail_time"] else "",
        "trail_price": position["trail_price"],
        "planned_target_R": position["planned_target_R"],
        "entry_mode": "NEXT_M1_OPEN",
    }


def process_symbol(symbol: str, data, variant: str, trend_min_sl_pct: float = 0.0, range_min_sl_pct: float = 0.0):
    m1 = data["Min1"]
    htf = {key: data[key] for key in ("Min15", "Min60", "Hour4", "Day1")}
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
    closed_trades = []
    rejected = Counter()
    h1_veto_events = []
    seen_signal_times = set()
    stale_signal_examples = []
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
        h4c = visible(htf["Hour4"], t, "Hour4")
        h1c = visible(htf["Min60"], t, "Min60")
        m15c = visible(htf["Min15"], t, "Min15")
        d1c = visible(htf["Day1"], t, "Day1")
        htf_visibility_checks += 1
        for rows, interval in ((h4c, "Hour4"), (h1c, "Min60"), (m15c, "Min15"), (d1c, "Day1")):
            step = INTERVALS[interval]
            if any(row["time"] + step > t for row in rows):
                raise RuntimeError(f"LOOKAHEAD ASSERTION FAILED {symbol} {interval} at {iso(t)}")

        # The production signal is an M15 close event. Do not replay a stale
        # signal in later M1 minutes.
        decisions += 1
        # Historical strategy.py uses the legacy _closed(rows) convention:
        # it drops the final row. Append a synthetic sentinel at decision time
        # to each already-closed HTF prefix, so no unfinished/future candle is
        # visible while the latest genuinely closed candle remains available.
        def with_sentinel(rows, as_of):
            if not rows:
                return []
            sentinel = dict(rows[-1])
            sentinel["time"] = as_of
            return list(rows) + [sentinel]

        h4_input = with_sentinel(h4c, t)
        h1_input = with_sentinel(h1c, t)
        m15_input = with_sentinel(m15c, t)
        d1_input = with_sentinel(d1c, t)
        setup = strategy.find_latest_setup(
            h4_input, h1_input, m15_input, d1_input
        )
        if not setup:
            continue
        signal_time = int(setup["signal_time"])
        if signal_time in seen_signal_times:
            continue
        seen_signal_times.add(signal_time)
        if signal_time + 900 != t:
            rejected["stale_or_non_boundary_signal"] += 1
            if len(stale_signal_examples) < 20:
                stale_signal_examples.append({
                    "decision_time_utc": iso(t),
                    "signal_time_utc": iso(signal_time),
                    "signal_to_entry_boundary_seconds": signal_time + 900 - t,
                    "model": setup.get("model"),
                    "h1_signal_time_utc": iso(setup.get("h1_signal_time")) if setup.get("h1_signal_time") else None,
                })
            continue

        direction = str(setup.get("direction", "")).upper()
        if direction not in ("LONG", "SHORT"):
            rejected["invalid_direction"] += 1
            continue

        # Historical BTC had no later-added 0.5% hard SL floor.
        # Its structural SL is calculated directly from the Nov-11 strategy.
        initial_sl = strategy.choose_structural_sl(
            h1_input, m15_input, setup
        )
        if initial_sl is None:
            rejected["no_valid_structural_sl"] += 1
            continue
        entry_price = float(candle["open"])
        initial_sl = float(initial_sl)
        if direction == "LONG" and initial_sl >= entry_price:
            rejected["sl_wrong_side"] += 1
            continue
        if direction == "SHORT" and initial_sl <= entry_price:
            rejected["sl_wrong_side"] += 1
            continue

        setup_model = str(setup.get("model", "UNKNOWN")).upper()
        # On the historical snapshot BTC did not have the 0.5% floor added
        # in December. Keep the structural stop unchanged.
        min_sl_pct = 0.0
        plan = strategy.planned_trade(
            h1_input, m15_input, setup, entry_price, initial_sl
        )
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
        "h1_counter_reaction_veto_events": [],
        "stale_signal_examples": stale_signal_examples,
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
    maker_reference_usdt = sum(trade["maker_fees_reference_usdt"] for trade in trades)
    slip_usdt = sum(trade["slippage_usdt_est"] for trade in trades)
    fees_r = sum(trade["taker_fees_R_est"] for trade in trades)
    slip_r = sum(trade["slippage_R_est"] for trade in trades)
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
        "maker_fees_reference_usdt": round(maker_reference_usdt, 4),
        "slippage_usdt_est": round(slip_usdt, 4),
        "slippage_R_est": round(slip_r, 5),
        "total_costs_usdt_est": round(fees_usdt + slip_usdt, 4),
        "total_costs_R_est": round(fees_r + slip_r, 5),
        "net_R_est": round(gross - fees_r - slip_r, 5),
        "max_drawdown_net_R": round(max_dd, 5),
        "average_net_R_per_trade": round(sum(net_values) / len(net_values), 5) if trades else 0.0,
        "profit_factor_gross": round(gross_wins / gross_losses, 5) if gross_losses else (None if not gross_wins else "INF"),
    }


PERIODS = {
    "nov_2w": {
        "start": "2026-11-10T00:00:00+00:00",
        "end": "2026-11-24T00:00:00+00:00",
        "folder": "backtest-input/nov_2w",
        "label": "10-24 Nov 2026",
        "archive_m1_rows": 44376,
    },
    "dec_2w": {
        "start": "2026-12-07T07:45:00+00:00",
        "end": "2026-12-14T07:45:00+00:00",
        "folder": "backtest-input/dec_2w",
        "label": "7-14 Dec 2026",
        "archive_m1_rows": 41760,
    },
    "dec_1w": {
        "start": "2026-12-16T08:16:00+00:00",
        "end": "2026-12-23T07:00:00+00:00",
        "folder": "backtest-input/dec_1w",
        "label": "16-23 Dec 2026",
        "archive_m1_rows": 41684,
    },
    "dec_1d": {
        "start": "2026-12-23T10:00:00+00:00",
        "end": "2026-12-24T22:00:00+00:00",
        "folder": "backtest-input/dec_1d",
        "label": "23-24 Dec 2026 (36h archive window)",
        "archive_m1_rows": 33840,
    },
}

def read_archived_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        rows = []
        for raw in csv.DictReader(handle):
            row = {"time": int(float(raw["time"]))}
            for key in ("open", "high", "low", "close"):
                row[key] = float(raw[key])
            row["vol"] = float(raw.get("vol", raw.get("volume", 0)) or 0)
            rows.append(row)
    times = [row["time"] for row in rows]
    if times != sorted(times) or len(times) != len(set(times)):
        raise RuntimeError(f"Unsorted/duplicate timestamps: {path}")
    if not rows:
        raise RuntimeError(f"Empty archive: {path}")
    return rows

def load_archived_period(period):
    folder = os.path.join(ROOT, period["folder"])
    data, manifest = {}, {}
    for interval in ("Min1", "Min15", "Min60", "Hour4", "Day1"):
        path = os.path.join(folder, f"BTC_USDT_{interval}.csv")
        rows = read_archived_csv(path)
        data[interval] = rows
        manifest[interval] = {
            "rows": len(rows),
            "first_open_utc": iso(rows[0]["time"]),
            "last_open_utc": iso(rows[-1]["time"]),
        }
    start = int(datetime.fromisoformat(period["start"]).timestamp())
    end = int(datetime.fromisoformat(period["end"]).timestamp())
    expected = (end - start) // 60
    test_rows = [r for r in data["Min1"] if start <= r["time"] < end]
    times = [r["time"] for r in test_rows]
    if len(test_rows) != expected or times != list(range(start, end, 60)):
        raise RuntimeError(
            f"{period['label']}: M1 continuity failure expected={expected} actual={len(test_rows)}"
        )
    if manifest["Min1"]["rows"] != period["archive_m1_rows"]:
        raise RuntimeError(
            f"{period['label']}: archive M1 rows {manifest['Min1']['rows']} "
            f"!= expected {period['archive_m1_rows']}"
        )
    manifest["test_window"] = {
        "start_utc_inclusive": period["start"],
        "end_utc_exclusive": period["end"],
        "expected_m1": expected,
        "actual_m1": len(test_rows),
        "continuity": "PASS",
        "archive_m1_rows": manifest["Min1"]["rows"],
    }
    return data, manifest

def main():
    os.makedirs("backtest-output/nov11-snapshot", exist_ok=True)
    output_dir = "backtest-output/nov11-snapshot"
    reports, manifests, summary_rows = {}, {}, []
    for period_name, period in PERIODS.items():
        print(f"DATA LOAD {period_name}", flush=True)
        data, manifest = load_archived_period(period)
        manifests[period_name] = manifest
        start = int(datetime.fromisoformat(period["start"]).timestamp())
        end = int(datetime.fromisoformat(period["end"]).timestamp())
        global START, END, PERIOD_SECONDS
        START, END = start, end
        PERIOD_SECONDS = end - start

        print(f"REPLAY START historical_20261111 {period_name} BTC_USDT", flush=True)
        result = process_symbol("BTC_USDT", data, "HISTORICAL_20261111", 0.0, 0.0)
        metrics = summarize(result["closed_trades"])
        closed = result["closed_trades"]
        open_position = result["open_at_end"]
        report = {
            "status": "COMPLETED",
            "snapshot_date": "2026-11-11",
            "strategy_commit": "e8c6768ea94da79d27fa1e7595dafde59e25c9c0",
            "strategy_file_sha": "436e716864fac5415885b902d036ca4524152d9f",
            "main_file_sha": "1e88a28f238645ead8abe13c203e981349d8d282",
            "instrument": "BTC_USDT only",
            "period": {
                "label": period["label"],
                "start_utc_inclusive": period["start"],
                "end_utc_exclusive": period["end"],
                "m1_expected": manifest["test_window"]["expected_m1"],
            },
            "data_manifest": manifest,
            "strategy_logic": {
                "find_latest_setup": "Exact historical strategy.py: TREND first, then RANGE fallback when no TREND signal; Variant C filter active.",
                "timeframes": "H4 context, H1 setup/reaction confirmed only after full H1 close; trigger timer evaluates each newly closed M15 candle for up to 4 M15 bars; D1 EMA50 conflict filter.",
                "entry": "H1 setup becomes eligible only after its full H1 close. Trigger is evaluated on the newest completed M15 candle only, for up to four M15 bars after H1 close; entry at next M1 open. No stale earlier M15 trigger is replayed.",
                "sl": "Historical choose_structural_sl() only; no December 0.5% BTC hard floor.",
                "minimum_rr": "Historical MIN_RR=1.0; planned structural target is eligibility only, no TP order.",
                "management": "Historical main.py: at +0.5R protect -0.5R; confirmed M1 swing trailing from +0.7R; 2-left/2-right; SL only tightens.",
                "closed_candles": "Each decision sees only H4/H1/M15/D1 candles whose interval close <= decision timestamp; historical _closed() convention is preserved with synthetic sentinels.",
                "execution_replay": "M1 chronological replay; entry at M1 open; stop evaluated before same-bar trailing update; gap-through stop uses worse M1 open; no replacement entry on a bar occupied by a position.",
                "costs": "Taker 0.08% each side and modeled slippage 5 bps each side, matching the prior four-period comparison assumptions.",
                "important_difference": "No December 2026 0.5% BTC minimum stop-distance rule is applied; BTC stop is the historical structural stop.",
            },
            "metrics": metrics,
            "diagnostics": {
                "m1_processed": result["m1_processed"],
                "htf_visibility_checks": result["htf_visibility_checks"],
                "data_quality": result["data_quality"],
                "rejections": result["rejections"],
                "open_at_end": open_position,
                "stale_signal_examples": result["stale_signal_examples"],
            },
            "trades": closed,
        }
        reports[period_name] = report
        with open(os.path.join(output_dir, f"{period_name}_report.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        trade_path = os.path.join(output_dir, f"{period_name}_trades.csv")
        fields = list(closed[0].keys()) if closed else [
            "symbol", "variant", "setup_model", "direction", "signal_time_utc",
            "entry_time_utc", "exit_time_utc", "entry", "initial_sl", "exit",
            "exit_reason", "gross_R", "taker_fees_R_est", "slippage_R_est", "net_R_est"
        ]
        with open(trade_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(closed)
        summary_rows.append({
            "period": period_name,
            "label": period["label"],
            "entries": len(closed) + (1 if open_position else 0),
            "closed_positions": len(closed),
            "open_at_end": 1 if open_position else 0,
            "win_rate_pct": metrics.get("win_rate_pct"),
            "gross_R": metrics.get("gross_R"),
            "net_R": metrics.get("net_R"),
            "expectancy_net_R_per_trade": metrics.get("expectancy_net_R_per_trade"),
            "max_drawdown_net_R": metrics.get("max_drawdown_net_R"),
            "profit_factor_net": metrics.get("profit_factor_net"),
            "long_closed": sum(x["direction"] == "LONG" for x in closed),
            "short_closed": sum(x["direction"] == "SHORT" for x in closed),
        })
        print(
            f"REPLAY DONE {period_name}: entries={summary_rows[-1]['entries']} "
            f"closed={len(closed)} net_R={metrics.get('net_R')} "
            f"max_DD={metrics.get('max_drawdown_net_R')}",
            flush=True,
        )

    with open(os.path.join(output_dir, "summary.csv"), "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)
    final = {
        "status": "COMPLETED",
        "snapshot_date": "2026-11-11",
        "strategy_commit": "e8c6768ea94da79d27fa1e7595dafde59e25c9c0",
        "strategy_file_sha": "436e716864fac5415885b902d036ca4524152d9f",
        "main_file_sha": "1e88a28f238645ead8abe13c203e981349d8d282",
        "instrument": "BTC_USDT only",
        "periods": reports,
        "summary": summary_rows,
        "data_manifests": manifests,
        "limitations": [
            "This is a historical strategy replay, not an exchange fill audit.",
            "M1 OHLC cannot determine exact intrabar tick order; stop-first conservative handling is used.",
            "Fees/slippage are model assumptions, not account-specific historical fills.",
        ],
    }
    with open(os.path.join(output_dir, "comparison_report.json"), "w", encoding="utf-8") as f:
        json.dump(final, f, indent=2)
    print("FINAL SUMMARY", json.dumps(summary_rows, indent=2), flush=True)


if __name__ == "__main__":
    main()

# Trigger the isolated research-branch workflow after its workflow definition exists.

# Trigger run against the four preserved BTC M1 archives.
