#!/usr/bin/env python3
"""Read-only MEXC M1 replay of the exact production strategy commit.

No credentials, account endpoints, orders, stops, or repository writes.
Strategy signal/SL/TP functions are loaded from the checked-out strategy.py.
Every decision uses only candles available at that timestamp.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import importlib.util

REPO = "m3080830-ops/btc-market-engine"
STRATEGY_COMMIT = "a6fa536bad3cc4ed634360d021bad4431f3ba566"
BASE_URL = "https://api.mexc.com/api/v1/contract/kline"
SYMBOLS = ("BTC_USDT", "ETH_USDT")
STEP = {"Min1": 60, "Min15": 900, "Min60": 3600, "Hour4": 14400, "Day1": 86400}
# The production service asks for these rolling history lengths at each refresh.
LIVE_HISTORY = {"Min15": 2000, "Min60": 300, "Hour4": 200, "Day1": 120}
ENTRY_FEE_TAKER = 0.0008
EXIT_FEE_MAKER = 0.0006
EXIT_FEE_TAKER = 0.0008
MIN_STOP_PCT = {"BTC_USDT": 0.004, "ETH_USDT": 0.005}
PROTECT_ACTIVATION_R = 0.5
PROTECT_LOCK_R = -0.5
TRAIL_ACTIVATION_R = 0.7
SWING_LEFT = 2
SWING_RIGHT = 2
PAGE_SIZE = 2000


def utc(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "BTC-Market-Engine-M1-Backtest/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def parse_klines(payload):
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(data, dict):
        return []
    fields = ("time", "open", "high", "low", "close")
    if any(not isinstance(data.get(k), list) for k in fields):
        return []
    n = min(len(data[k]) for k in fields)
    vols = data.get("vol", [])
    out = []
    for i in range(n):
        try:
            ts = int(float(data["time"][i]))
            if ts > 10_000_000_000:
                ts //= 1000
            row = {
                "time": ts,
                "open": float(data["open"][i]),
                "high": float(data["high"][i]),
                "low": float(data["low"][i]),
                "close": float(data["close"][i]),
                "vol": float(vols[i]) if i < len(vols) else 0.0,
            }
            if row["time"] > 0 and all(math.isfinite(row[k]) for k in fields[1:]):
                out.append(row)
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
    by_time = {x["time"]: x for x in out}
    return [by_time[t] for t in sorted(by_time)]


def fetch_latest(symbol: str, interval: str, count: int, end_ts: int):
    result = []
    end = int(end_ts)
    pages = 0
    while len(result) < count and pages < 20:
        limit = min(PAGE_SIZE, count - len(result))
        query = urllib.parse.urlencode({"interval": interval, "limit": limit, "end": end})
        payload = get_json(f"{BASE_URL}/{symbol}?{query}")
        if isinstance(payload, dict) and payload.get("success") is False:
            raise RuntimeError(f"MEXC rejected {symbol}/{interval}: code={payload.get('code')}")
        page = parse_klines(payload)
        if not page:
            break
        result.extend(page)
        oldest = min(x["time"] for x in page)
        if len(page) < limit:
            break
        end = oldest - 1
        pages += 1
        time.sleep(0.10)
    by_time = {x["time"]: x for x in result}
    rows = [by_time[t] for t in sorted(by_time)]
    if not rows:
        raise RuntimeError(f"No MEXC candles returned for {symbol}/{interval}")
    if len(rows) < count:
        print(f"WARNING {symbol}/{interval}: requested {count} bars, received {len(rows)}")
    return rows[-count:]


def snapshot(rows, as_of_ts: int, limit: int):
    """Same rolling lookback as Cloud Run, retaining the current forming bar for _closed_at."""
    return [x for x in rows if int(x["time"]) <= int(as_of_ts)][-limit:]


def closed_at(rows, interval: str, as_of_ts: int):
    seconds = STEP[interval]
    return [x for x in rows if int(x["time"]) + seconds <= int(as_of_ts)]


def r_value(direction, entry, initial_sl, price):
    risk = abs(float(entry) - float(initial_sl))
    if risk <= 0:
        return 0.0
    if direction == "LONG":
        return (float(price) - float(entry)) / risk
    return (float(entry) - float(price)) / risk


def confirmed_m1_swings_from_closed(rows):
    """Exact production pivot test; rows here are already fully closed."""
    lows, highs = [], []
    left, right = SWING_LEFT, SWING_RIGHT
    for i in range(left, len(rows) - right):
        candle = rows[i]
        neighbours = rows[i-left:i] + rows[i+1:i+right+1]
        confirmed_at = int(rows[i + right]["time"])
        if all(candle["low"] < x["low"] for x in neighbours):
            lows.append({"confirmed_at": confirmed_at, "price": candle["low"]})
        if all(candle["high"] > x["high"] for x in neighbours):
            highs.append({"confirmed_at": confirmed_at, "price": candle["high"]})
    return lows, highs


def fee_r(entry, exit_price, risk, exit_fee_rate):
    return ((entry * ENTRY_FEE_TAKER) + (exit_price * exit_fee_rate)) / risk if risk > 0 else 0.0


def close_trade(position, candle_time, exit_price, reason):
    row = dict(position)
    row.update({
        "exit_time": int(candle_time),
        "exit_price": float(exit_price),
        "exit_reason": reason,
        "gross_r": r_value(row["direction"], row["entry_price"], row["initial_sl"], exit_price),
        "fees_r_taker_maker": fee_r(row["entry_price"], exit_price, row["risk_distance"], EXIT_FEE_MAKER),
        "fees_r_taker_taker": fee_r(row["entry_price"], exit_price, row["risk_distance"], EXIT_FEE_TAKER),
        "status": "CLOSED",
    })
    row["net_r_taker_maker"] = row["gross_r"] - row["fees_r_taker_maker"]
    row["net_r_taker_taker"] = row["gross_r"] - row["fees_r_taker_taker"]
    return row


def manage_one_m1(position, candle, m1_history_closed):
    """Mirror main.py manage_open_positions: stop first, then protect, then trail."""
    direction = position["direction"]
    entry = position["entry_price"]
    initial_sl = position["initial_sl"]
    active_sl = position["current_sl"]
    t = int(candle["time"])
    hi_r = r_value(direction, entry, initial_sl, candle["high"])
    lo_r = r_value(direction, entry, initial_sl, candle["low"])
    position["max_r"] = max(position["max_r"], hi_r, lo_r)
    position["min_r"] = min(position["min_r"], hi_r, lo_r)

    # The stop already active before this candle is checked before any update.
    if direction == "LONG" and candle["low"] <= active_sl:
        return close_trade(position, t, active_sl, "SL")
    if direction == "SHORT" and candle["high"] >= active_sl:
        return close_trade(position, t, active_sl, "SL")

    risk = abs(entry - initial_sl)
    if position["max_r"] >= PROTECT_ACTIVATION_R:
        protected = entry + PROTECT_LOCK_R * risk if direction == "LONG" else entry - PROTECT_LOCK_R * risk
        tighter = protected > active_sl if direction == "LONG" else protected < active_sl
        if tighter:
            active_sl = protected
            position["trail_time"] = t
            position["trail_price"] = active_sl

    if position["max_r"] >= TRAIL_ACTIVATION_R:
        lows, highs = confirmed_m1_swings_from_closed(m1_history_closed)
        if direction == "LONG":
            valid = [x for x in lows if x["confirmed_at"] < t and x["price"] < candle["close"]]
            if valid and valid[-1]["price"] > active_sl:
                active_sl = valid[-1]["price"]
                position["trail_time"] = t
                position["trail_price"] = active_sl
        else:
            valid = [x for x in highs if x["confirmed_at"] < t and x["price"] > candle["close"]]
            if valid and valid[-1]["price"] < active_sl:
                active_sl = valid[-1]["price"]
                position["trail_time"] = t
                position["trail_price"] = active_sl

    position["current_sl"] = active_sl
    position["trail_r"] = r_value(direction, entry, initial_sl, candle["close"])
    position["last_candle"] = t
    return None


def assert_no_lookahead_fixture():
    rows = [
        {"time": 0, "open": 1, "high": 2, "low": 0, "close": 1},
        {"time": 900, "open": 1, "high": 2, "low": 0, "close": 1},
        {"time": 1800, "open": 1, "high": 2, "low": 0, "close": 1},
    ]
    assert [x["time"] for x in closed_at(rows, "Min15", 1800)] == [0, 900]
    assert [x["time"] for x in closed_at(rows, "Min15", 1799)] == [0]
    # A decision at t cannot receive data from a candle whose interval ends after t.
    for decision in (900, 1799, 1800):
        assert all(x["time"] + 900 <= decision for x in closed_at(rows, "Min15", decision))


def simulate_symbol(strategy, symbol, data, start_ts, end_ts):
    m1 = data["Min1"]
    by_m1_time = {int(x["time"]): x for x in m1}
    closed_window = [x for x in m1 if int(x["time"]) + 60 <= end_ts]
    trades, rejects = [], Counter()
    position = None
    detected = 0
    attempted = 0
    last_m1_window = []

    for candle in closed_window:
        t = int(candle["time"])
        if t < start_ts:
            continue
        was_open_at_candle_start = position is not None

        # The candle has now closed; the service's next poll sees it in closed(m1).
        # Reconstruct the same rolling 2,000-closed-M1 window used by main.py.
        recent = [x for x in m1 if int(x["time"]) <= t][-2000:]
        if position is not None:
            result = manage_one_m1(position, candle, recent)
            if result is not None:
                trades.append(result)
                position = None

        # Cloud Run detects new entries only at an M15 boundary. If a position
        # was open at the beginning of this minute, don't re-enter on this candle.
        if was_open_at_candle_start or position is not None or t % 900 != 0:
            continue

        # The M1 open at t is the first executable candle price after the M15 close.
        entry_bar = by_m1_time.get(t)
        if entry_bar is None:
            rejects["MISSING_ENTRY_M1"] += 1
            continue

        h4 = snapshot(data["Hour4"], t, LIVE_HISTORY["Hour4"])
        h1 = snapshot(data["Min60"], t, LIVE_HISTORY["Min60"])
        d1 = snapshot(data["Day1"], t, LIVE_HISTORY["Day1"])
        m15 = snapshot(data["Min15"], t, LIVE_HISTORY["Min15"])
        if not m15 or int(m15[-1]["time"]) != t:
            rejects["MISSING_CURRENT_M15_BAR"] += 1
            continue

        setup = strategy.find_latest_setup(h4, h1, m15, d1, as_of_ts=t)
        if not setup:
            continue
        detected += 1

        # A signal is executable only at the immediately following M15 open.
        if int(setup["signal_time"]) + 900 != t:
            rejects["STALE_SIGNAL_NOT_NEXT_M15_OPEN"] += 1
            continue

        entry_price = float(entry_bar["open"])
        sl = strategy.choose_structural_sl(h1, m15, setup)
        if sl is None:
            rejects["NO_SL"] += 1
            continue
        sl = float(sl)
        if not math.isfinite(sl) or sl <= 0:
            rejects["INVALID_SL"] += 1
            continue
        min_distance = entry_price * MIN_STOP_PCT[symbol]
        if abs(entry_price - sl) < min_distance:
            rejects["MIN_STOP_DISTANCE"] += 1
            continue
        if setup["direction"] == "LONG" and sl >= entry_price:
            rejects["SL_WRONG_SIDE"] += 1
            continue
        if setup["direction"] == "SHORT" and sl <= entry_price:
            rejects["SL_WRONG_SIDE"] += 1
            continue

        # planned_trade itself admits only M15/H1 candles fully closed by t.
        plan = strategy.planned_trade(h1, m15, setup, entry_price, sl)
        if plan is None or float(plan.get("rr", 0)) < 1.0:
            rejects["RR_OR_TP"] += 1
            continue
        attempted += 1

        position = {
            "symbol": symbol,
            "direction": setup["direction"],
            "model": setup.get("model"),
            "signal_time": int(setup["signal_time"]),
            "entry_time": t,
            "entry_price": entry_price,
            "initial_sl": sl,
            "current_sl": sl,
            "target_reference": float(plan["target"]),
            "planned_rr": float(plan["rr"]),
            "risk_distance": abs(entry_price - sl),
            "max_r": 0.0,
            "min_r": 0.0,
            "trail_r": None,
            "trail_time": None,
            "trail_price": None,
            "last_candle": None,
        }
        # The newly opened trade is exposed to the M1 candle that starts at t.
        result = manage_one_m1(position, candle, recent)
        if result is not None:
            trades.append(result)
            position = None

    if position is not None:
        last_closed = closed_window[-1]
        mark = float(last_closed["close"])
        risk = position["risk_distance"]
        gross = r_value(position["direction"], position["entry_price"], position["initial_sl"], mark)
        entry_fee_r = position["entry_price"] * ENTRY_FEE_TAKER / risk if risk > 0 else 0.0
        open_row = dict(position)
        open_row.update({
            "status": "OPEN_AT_END",
            "exit_time": None,
            "exit_price": mark,
            "exit_reason": "MARK_TO_MARKET",
            "gross_r": gross,
            "fees_r_taker_maker": entry_fee_r,
            "fees_r_taker_taker": entry_fee_r,
            "net_r_taker_maker": gross - entry_fee_r,
            "net_r_taker_taker": gross - entry_fee_r,
        })
        trades.append(open_row)

    return trades, {"setups_detected": detected, "valid_plans_attempted": attempted, **dict(rejects)}


def max_drawdown_r(trades, key):
    equity = peak = max_dd = 0.0
    closed = sorted((x for x in trades if x.get("status") == "CLOSED"), key=lambda x: x["exit_time"])
    for trade in closed:
        equity += float(trade[key])
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return max_dd


def summarize(trades, counters):
    closed = [x for x in trades if x.get("status") == "CLOSED"]
    opened = [x for x in trades if x.get("status") == "OPEN_AT_END"]
    wins = [x for x in closed if x["net_r_taker_taker"] > 0]
    losses = [x for x in closed if x["net_r_taker_taker"] < 0]
    return {
        "setups_detected": counters.get("setups_detected", 0),
        "valid_plans_attempted": counters.get("valid_plans_attempted", 0),
        "trades_total": len(trades),
        "closed": len(closed),
        "open_at_end": len(opened),
        "wins_net_taker_taker": len(wins),
        "losses_net_taker_taker": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(closed), 2) if closed else None,
        "gross_r_closed": round(sum(x["gross_r"] for x in closed), 4),
        "net_r_taker_maker_closed": round(sum(x["net_r_taker_maker"] for x in closed), 4),
        "net_r_taker_taker_closed": round(sum(x["net_r_taker_taker"] for x in closed), 4),
        "open_mtm_net_r_taker_taker": round(sum(x["net_r_taker_taker"] for x in opened), 4),
        "max_dd_r_taker_taker": round(max_drawdown_r(trades, "net_r_taker_taker"), 4),
        "rejected_min_stop_distance": counters.get("MIN_STOP_DISTANCE", 0),
        "rejected_rr_or_tp": counters.get("RR_OR_TP", 0),
        "rejected_no_sl": counters.get("NO_SL", 0),
        "rejected_stale_signal": counters.get("STALE_SIGNAL_NOT_NEXT_M15_OPEN", 0),
    }


def gap_count(rows, step, start_ts, end_ts):
    actual = {int(x["time"]) for x in rows if start_ts <= int(x["time"]) < end_ts and int(x["time"]) + step <= end_ts}
    expected = max(0, (end_ts - start_ts) // step)
    return {"bars": len(actual), "expected": expected, "missing": max(0, expected - len(actual))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--output", type=Path, default=Path("backtest_current_m1_output"))
    args = parser.parse_args()
    if args.days < 1 or args.days > 14:
        parser.error("--days must be between 1 and 14")

    assert_no_lookahead_fixture()
    spec = importlib.util.spec_from_file_location("production_strategy", Path(__file__).resolve().parents[1] / "strategy.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load checked-out production strategy.py")
    strategy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(strategy)

    end_ts = (int(time.time()) // 60) * 60
    start_ts = end_ts - args.days * 86400
    # Extra bars preserve Cloud Run's rolling lookback at the first test minute.
    counts = {
        "Min1": 2000 + args.days * 1440 + 5,
        "Min15": LIVE_HISTORY["Min15"] + args.days * 96 + 5,
        "Min60": LIVE_HISTORY["Min60"] + args.days * 24 + 5,
        "Hour4": LIVE_HISTORY["Hour4"] + args.days * 6 + 5,
        "Day1": LIVE_HISTORY["Day1"] + args.days + 5,
    }
    print(f"WINDOW_UTC {utc(start_ts)} -> {utc(end_ts)}")
    print(f"STRATEGY_COMMIT {STRATEGY_COMMIT}")
    print("REPLAY M1 only | entry=next M1 open | closed-candles only | start position=FLAT")
    print("FEES entry taker=0.08% | exit maker=0.06% / taker=0.08% | slippage not modelled")

    report = {
        "meta": {
            "window_start_utc": utc(start_ts),
            "window_end_utc": utc(end_ts),
            "days": args.days,
            "strategy_commit": STRATEGY_COMMIT,
            "fees": {"entry_taker": ENTRY_FEE_TAKER, "exit_maker": EXIT_FEE_MAKER, "exit_taker": EXIT_FEE_TAKER},
            "entry": "next M1 candle open after M15 signal candle fully closes",
            "start_position": "flat; pre-window open positions are not reconstructed",
            "slippage": "not modelled",
            "production_history_limits": LIVE_HISTORY,
            "lookahead": "per-decision snapshots; all strategy contexts closed by decision timestamp; M1 trailing pivots require two right-hand candles",
        },
        "data_quality": {},
        "results": {},
        "trades": [],
    }

    for symbol in SYMBOLS:
        print(f"\nFETCH {symbol}")
        data = {}
        for interval in ("Min1", "Min15", "Min60", "Hour4", "Day1"):
            print(f"  {interval}: requesting {counts[interval]} candles")
            data[interval] = fetch_latest(symbol, interval, counts[interval], end_ts)

        m1_qc = gap_count(data["Min1"], 60, start_ts, end_ts)
        report["data_quality"][symbol] = {
            "M1": m1_qc,
            "M15": gap_count(data["Min15"], 900, start_ts, end_ts),
            "H1": gap_count(data["Min60"], 3600, start_ts, end_ts),
            "H4": gap_count(data["Hour4"], 14400, start_ts, end_ts),
        }
        print("  M1_QC", json.dumps(m1_qc))
        if m1_qc["missing"] > 0:
            raise RuntimeError(f"{symbol} M1 has {m1_qc['missing']} missing candles in the requested week; refusing to publish incomplete results")

        trades, counters = simulate_symbol(strategy, symbol, data, start_ts, end_ts)
        summary = summarize(trades, counters)
        report["results"][symbol] = summary
        report["trades"].extend(trades)
        print("  RESULT", json.dumps(summary, ensure_ascii=False))

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if report["trades"]:
        fields = sorted({key for row in report["trades"] for key in row})
        with (args.output / "trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(report["trades"])
    print("\nFINAL_REPORT")
    print(json.dumps(report["results"], indent=2, ensure_ascii=False))
    print(f"ARTIFACT_DIR {args.output}")
    print("M1 replay completed; inspect data_quality before relying on the results.")


if __name__ == "__main__":
    main()
