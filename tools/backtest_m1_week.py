#!/usr/bin/env python3
"""Read-only chronological M1 replay of the historical baseline_new_tp BTC/ETH strategy variant.

Pinned to Nov-23 baseline entry logic and Nov-26 structural TP logic.
Only public MEXC Futures candle GET endpoints are used. No keys, account access,
orders, stop modifications, repository writes, or deployments.

Decision clock: every M1 boundary. Strategy signals are evaluated only at M15
boundaries, using H4/H1/M15/D1 candles fully closed by that exact timestamp.
Entry: next M1 candle open. The entry candle is managed only after it closes.
Trailing: reproduces main.py's 0.5R protection and 0.7R confirmed M1 swing
trailing; pivots must be confirmed before the managed candle and fit the
rolling 1,999-closed-M1-candle window used by production's 2,000-candle fetch.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import importlib.util
import json
import math
import statistics
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = "m3080830-ops/btc-market-engine"
BASELINE_COMMIT = "23196f23b665ddd23cfed1da90be89f643d35dc4"
TP_COMMIT = "675be0bb66ef0bf581e1c0db89160e2c94de3e0c"
BASELINE_URL = f"https://raw.githubusercontent.com/{REPO}/{BASELINE_COMMIT}/strategy.py"
TP_URL = f"https://raw.githubusercontent.com/{REPO}/{TP_COMMIT}/strategy.py"
BASE_URL = "https://api.mexc.com/api/v1/contract/kline"
SYMBOLS = ("BTC_USDT", "ETH_USDT")
TF = {"Min1": 60, "Min15": 900, "Min60": 3600, "Hour4": 14400, "Day1": 86400}
HISTORY = {"Min15": 500, "Min60": 300, "Hour4": 200, "Day1": 120}
M1_FETCH_LIMIT = 2000  # production M1 request; closed() leaves max. 1,999 bars
PAGE_CANDLES = 1700
REQUEST_PAUSE = 0.10
ENTRY_TAKER_FEE = 0.0008
EXIT_MAKER_FEE = 0.0006
EXIT_TAKER_FEE = 0.0008
MIN_STOP_PCT = {"BTC_USDT": 0.004, "ETH_USDT": 0.005}
SL_PROTECT_ACTIVATION_R = 0.5
SL_PROTECT_LOCK_R = -0.5
TRAIL_ACTIVATION_R = 0.7
SWING_LEFT = 2
SWING_RIGHT = 2
MIN_RR = 1.0


def utc_text(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_json(url: str, timeout: int = 25):
    req = urllib.request.Request(url, headers={"User-Agent": "BTC-Market-Engine-M1-Backtest/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def normalize_kline(payload):
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(data, dict):
        return []
    keys = ("time", "open", "high", "low", "close")
    if any(not isinstance(data.get(k), list) for k in keys):
        return []
    n = min(len(data[k]) for k in keys)
    vols = data.get("vol", [])
    by_time = {}
    for i in range(n):
        try:
            ts = int(float(data["time"][i]))
            if ts > 10_000_000_000:
                ts //= 1000
            row = {"time": ts, "open": float(data["open"][i]), "high": float(data["high"][i]),
                   "low": float(data["low"][i]), "close": float(data["close"][i]),
                   "vol": float(vols[i]) if i < len(vols) else 0.0}
            if ts > 0 and all(math.isfinite(row[k]) for k in ("open", "high", "low", "close")):
                by_time[ts] = row
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
    return [by_time[t] for t in sorted(by_time)]


def fetch_chunk(symbol: str, interval: str, start_ts: int, end_ts: int):
    params = urllib.parse.urlencode({"interval": interval, "start": int(start_ts), "end": int(end_ts)})
    payload = get_json(f"{BASE_URL}/{symbol}?{params}")
    if isinstance(payload, dict) and payload.get("success") is False:
        raise RuntimeError(f"MEXC rejected {symbol}/{interval}: code={payload.get('code')} msg={payload.get('message')}")
    rows = normalize_kline(payload)
    if not rows:
        raise RuntimeError(f"MEXC returned no candles for {symbol}/{interval} {start_ts}-{end_ts}")
    return rows


def fetch_range(symbol: str, interval: str, start_ts: int, end_ts: int):
    step = TF[interval]
    all_rows = []
    cursor = int(start_ts)
    while cursor <= end_ts:
        chunk_end = min(int(end_ts), cursor + (PAGE_CANDLES - 1) * step)
        page = fetch_chunk(symbol, interval, cursor, chunk_end)
        all_rows.extend(r for r in page if cursor <= r["time"] <= chunk_end)
        cursor = chunk_end + step
        time.sleep(REQUEST_PAUSE)
    by_time = {r["time"]: r for r in all_rows}
    return [by_time[t] for t in sorted(by_time)]


def repair_m15_from_m1(m15_rows, m1_rows, start_ts, end_ts):
    """Fill missing M15 bars only when all 15 constituent M1 bars exist."""
    by_m15 = {int(r["time"]): dict(r) for r in m15_rows}
    by_m1 = {int(r["time"]): r for r in m1_rows}
    first = (int(start_ts) // 900) * 900
    recovered = []
    for bucket in range(first, int(end_ts), 900):
        if bucket in by_m15:
            continue
        parts = [by_m1.get(bucket + offset) for offset in range(0, 900, 60)]
        if any(row is None for row in parts):
            continue
        by_m15[bucket] = {
            "time": bucket,
            "open": float(parts[0]["open"]),
            "high": max(float(row["high"]) for row in parts),
            "low": min(float(row["low"]) for row in parts),
            "close": float(parts[-1]["close"]),
            "vol": sum(float(row.get("vol", 0.0)) for row in parts),
            "reconstructed_from_m1": True,
        }
        recovered.append(bucket)
    return [by_m15[t] for t in sorted(by_m15)], recovered


def load_strategy(cache_dir: Path):
    """Exact baseline_new_tp: Nov-23 entry logic plus Nov-26 structural TP."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    loaded = []
    for label, commit, url in (("baseline", BASELINE_COMMIT, BASELINE_URL),
                               ("tp", TP_COMMIT, TP_URL)):
        path = cache_dir / f"strategy_{label}_{commit[:12]}.py"
        if not path.exists():
            req = urllib.request.Request(url, headers={"User-Agent": "BTC-Market-Engine-M1-Backtest/1.0"})
            with urllib.request.urlopen(req, timeout=30) as response:
                path.write_text(response.read().decode("utf-8"), encoding="utf-8")
        spec = importlib.util.spec_from_file_location(f"baseline_new_tp_{label}", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load {label} strategy.py at {commit}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        loaded.append(module)
    baseline, tp = loaded
    baseline.planned_trade = tp.planned_trade
    return baseline


def closed_at(rows, interval: str, as_of_ts: int):
    step = TF[interval]
    return [r for r in rows if int(r["time"]) + step <= int(as_of_ts)]


def confirmed_swings(rows, side: str):
    """Pivots timestamped at the open of their second right-hand candle."""
    pivots = []
    for i in range(SWING_LEFT, len(rows) - SWING_RIGHT):
        value = float(rows[i][side])
        neighbours = [float(rows[j][side]) for j in (i - 2, i - 1, i + 1, i + 2)]
        is_pivot = value < min(neighbours) if side == "low" else value > max(neighbours)
        if is_pivot:
            pivots.append({"index": i, "confirmed_at": int(rows[i + SWING_RIGHT]["time"]), "price": value})
    return pivots


def r_value(direction, entry, initial_sl, price):
    risk = abs(float(entry) - float(initial_sl))
    if risk <= 0:
        return 0.0
    return ((float(price) - float(entry)) if direction == "LONG" else (float(entry) - float(price))) / risk


def fee_r(entry, exit_price, risk, exit_fee_rate):
    if risk <= 0:
        return 0.0
    return (entry * ENTRY_TAKER_FEE + exit_price * exit_fee_rate) / risk


def manage_closed_m1(position, candle, swings_low, swings_high, window_first_index):
    """Mirror main.py ordering: update excursion, test old SL, then trail."""
    direction = position["direction"]
    entry = position["entry_price"]
    original_sl = position["initial_sl"]
    current_sl = position["current_sl"]
    candle_time = int(candle["time"])
    hi_r = r_value(direction, entry, original_sl, candle["high"])
    lo_r = r_value(direction, entry, original_sl, candle["low"])
    position["max_r"] = max(position["max_r"], hi_r, lo_r)
    position["min_r"] = min(position["min_r"], hi_r, lo_r)
    position["last_candle"] = candle_time
    if direction == "LONG" and float(candle["low"]) <= current_sl:
        return {"exit_time": candle_time + 60, "exit_candle_time": candle_time, "exit_price": current_sl, "exit_reason": "SL"}
    if direction == "SHORT" and float(candle["high"]) >= current_sl:
        return {"exit_time": candle_time + 60, "exit_candle_time": candle_time, "exit_price": current_sl, "exit_reason": "SL"}
    risk = abs(entry - original_sl)
    if position["max_r"] >= SL_PROTECT_ACTIVATION_R:
        protected = entry + SL_PROTECT_LOCK_R * risk if direction == "LONG" else entry - SL_PROTECT_LOCK_R * risk
        tighter = protected > current_sl if direction == "LONG" else protected < current_sl
        if tighter:
            current_sl = protected
            position["trail_time"] = candle_time
            position["trail_price"] = current_sl
    if position["max_r"] >= TRAIL_ACTIVATION_R:
        if direction == "LONG":
            valid = [p for p in swings_low if p["index"] >= window_first_index + 2 and p["confirmed_at"] < candle_time and p["price"] < candle["close"]]
            candidate = valid[-1]["price"] if valid else None
            tighter = candidate is not None and candidate > current_sl
        else:
            valid = [p for p in swings_high if p["index"] >= window_first_index + 2 and p["confirmed_at"] < candle_time and p["price"] > candle["close"]]
            candidate = valid[-1]["price"] if valid else None
            tighter = candidate is not None and candidate < current_sl
        if tighter:
            current_sl = candidate
            position["trail_time"] = candle_time
            position["trail_price"] = current_sl
    position["current_sl"] = current_sl
    position["trail_r"] = r_value(direction, entry, original_sl, candle["close"])
    return None


def make_trade(strategy, symbol, setup, decision_time, m1_by_time, histories):
    entry_bar = m1_by_time.get(int(decision_time))
    if entry_bar is None:
        return None, "MISSING_M1_ENTRY_BAR"
    entry_price = float(entry_bar["open"])
    m15_closed = closed_at(histories["Min15"], "Min15", decision_time)[-HISTORY["Min15"]:]
    h1_closed = closed_at(histories["Min60"], "Min60", decision_time)[-HISTORY["Min60"]:]
    # strategy.choose_structural_sl() drops the final input row as if it were
    # the in-progress M15 candle. A flat placeholder preserves every closed bar.
    m15_for_sl = list(m15_closed) + [{"time": int(decision_time), "open": entry_price, "high": entry_price,
                                    "low": entry_price, "close": entry_price, "vol": 0.0}]
    sl = strategy.choose_structural_sl(h1_closed, m15_for_sl, setup)
    if sl is None:
        return None, "NO_STRUCTURAL_SL"
    sl = float(sl)
    if abs(entry_price - sl) < entry_price * MIN_STOP_PCT[symbol]:
        return None, "MIN_STOP_DISTANCE"
    if setup["direction"] == "LONG" and sl >= entry_price:
        return None, "SL_WRONG_SIDE"
    if setup["direction"] == "SHORT" and sl <= entry_price:
        return None, "SL_WRONG_SIDE"
    plan = strategy.planned_trade(h1_closed, m15_closed, setup, entry_price, sl)
    if plan is None or float(plan.get("rr", 0.0)) < MIN_RR:
        return None, "RR_OR_STRUCTURAL_TP"
    return {"symbol": symbol, "direction": setup["direction"], "model": setup.get("model", "unknown"),
            "signal_time": int(setup["signal_time"]), "h1_signal_time": setup.get("h1_signal_time"),
            "entry_time": int(decision_time), "entry_price": entry_price, "initial_sl": sl,
            "current_sl": sl, "target": float(plan["target"]), "planned_rr": float(plan["rr"]),
            "risk_distance": abs(entry_price - sl), "max_r": 0.0, "min_r": 0.0,
            "trail_r": None, "trail_time": None, "trail_price": None, "last_candle": None}, None


def simulate_symbol(strategy, symbol, histories, start_ts, end_ts):
    m1 = histories["Min1"]
    m1_by_time = {int(r["time"]): r for r in m1}
    m1_times = [int(r["time"]) for r in m1]
    swings_low = confirmed_swings(m1, "low")
    swings_high = confirmed_swings(m1, "high")
    counters = defaultdict(int)
    trades = []
    position = None
    historical_signals = strategy.find_historical_setups(
        histories["Hour4"], histories["Min60"], histories["Min15"], histories["Day1"])
    setup_by_entry_time = {}
    for historical_setup in historical_signals:
        historical_entry = strategy.build_entry(historical_setup, histories["Min15"])
        if historical_entry is None:
            continue
        entry_ts = int(historical_entry["time"])
        if int(start_ts) <= entry_ts < int(end_ts):
            setup_by_entry_time[entry_ts] = historical_setup
    first_t = ((int(start_ts) + 59) // 60) * 60
    for decision_time in range(first_t, int(end_ts), 60):
        exited_at_boundary = False
        previous_bar_time = decision_time - 60
        # First manage the previous M1 candle, which is fully closed at t.
        # >= is intentional: the entry candle is managed only after it has fully closed.
        if position is not None and previous_bar_time >= position["entry_time"]:
            previous_bar = m1_by_time.get(previous_bar_time)
            if previous_bar is None:
                counters["m1_gaps_during_open_trade"] += 1
            else:
                end_idx = bisect.bisect_right(m1_times, previous_bar_time)
                window_first_index = max(0, end_idx - (M1_FETCH_LIMIT - 1))
                event = manage_closed_m1(position, previous_bar, swings_low, swings_high, window_first_index)
                if event:
                    completed = dict(position)
                    completed.update(event)
                    completed["gross_r"] = r_value(completed["direction"], completed["entry_price"], completed["initial_sl"], completed["exit_price"])
                    completed["fees_r_taker_maker"] = fee_r(completed["entry_price"], completed["exit_price"], completed["risk_distance"], EXIT_MAKER_FEE)
                    completed["fees_r_taker_taker"] = fee_r(completed["entry_price"], completed["exit_price"], completed["risk_distance"], EXIT_TAKER_FEE)
                    completed["net_r_taker_maker"] = completed["gross_r"] - completed["fees_r_taker_maker"]
                    completed["net_r_taker_taker"] = completed["gross_r"] - completed["fees_r_taker_taker"]
                    completed["status"] = "CLOSED"
                    trades.append(completed)
                    counters["closed_trades"] += 1
                    position = None
                    exited_at_boundary = True
        # No overlapping trades. The production loop also cannot reopen on the
        # same refresh in which the position is only just marked closed.
        if position is not None or exited_at_boundary or decision_time % 900 != 0:
            continue
        setup = setup_by_entry_time.get(decision_time)
        if not setup:
            continue
        counters["setups_found"] += 1
        position, reject = make_trade(strategy, symbol, setup, decision_time, m1_by_time, histories)
        if reject:
            counters[f"rejected_{reject}"] += 1
            position = None
            continue
        counters["entries"] += 1
    if position is not None:
        last_closed = next((r for r in reversed(m1) if r["time"] + 60 <= end_ts), None)
        if last_closed:
            open_row = dict(position)
            mark = float(last_closed["close"])
            open_row.update({"status": "OPEN_MTM", "exit_time": None, "exit_candle_time": None,
                             "exit_price": mark, "exit_reason": "OPEN_AT_END",
                             "gross_r": r_value(position["direction"], position["entry_price"], position["initial_sl"], mark)})
            entry_fee_r = position["entry_price"] * ENTRY_TAKER_FEE / position["risk_distance"]
            open_row["net_r_after_entry_fee"] = open_row["gross_r"] - entry_fee_r
            trades.append(open_row)
            counters["open_at_end"] += 1
    return trades, dict(counters)


def max_drawdown_r(trades, key="net_r_taker_taker"):
    equity = peak = max_dd = 0.0
    for t in sorted((x for x in trades if x.get("status") == "CLOSED"), key=lambda x: x["exit_time"]):
        equity += float(t.get(key, 0.0))
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return max_dd


def summarize(trades, counters):
    closed = [t for t in trades if t.get("status") == "CLOSED"]
    opened = [t for t in trades if t.get("status") == "OPEN_MTM"]
    wins = [t for t in closed if t["net_r_taker_taker"] > 0]
    losses = [t for t in closed if t["net_r_taker_taker"] < 0]
    return {"setups_found": counters.get("setups_found", 0), "entries": counters.get("entries", 0),
            "closed": len(closed), "open_at_end": len(opened), "wins_net_taker_taker": len(wins),
            "losses_net_taker_taker": len(losses),
            "win_rate_pct": round(100 * len(wins) / len(closed), 2) if closed else None,
            "gross_r_closed": round(sum(t["gross_r"] for t in closed), 5),
            "net_r_taker_maker_closed": round(sum(t["net_r_taker_maker"] for t in closed), 5),
            "net_r_taker_taker_closed": round(sum(t["net_r_taker_taker"] for t in closed), 5),
            "open_mtm_gross_r": round(sum(t.get("gross_r", 0.0) for t in opened), 5),
            "open_mtm_after_entry_fee_r": round(sum(t.get("net_r_after_entry_fee", 0.0) for t in opened), 5),
            "max_dd_r_taker_taker_closed": round(max_drawdown_r(trades), 5),
            "avg_net_r_taker_taker": round(statistics.mean(t["net_r_taker_taker"] for t in closed), 5) if closed else None,
            "m1_gaps_during_open_trade": counters.get("m1_gaps_during_open_trade", 0),
            "rejections": {k.replace("rejected_", ""): v for k, v in counters.items() if k.startswith("rejected_")}}


def gap_report(rows, step, start_ts, end_ts):
    ts = sorted({int(r["time"]) for r in rows if start_ts <= int(r["time"]) < end_ts})
    gaps = [{"from": a, "to": b, "missing_bars": max(0, (b - a) // step - 1)}
            for a, b in zip(ts, ts[1:]) if b - a != step]
    expected = max(0, (end_ts - start_ts + step - 1) // step)
    return {"bars": len(ts), "expected_bars": expected, "gaps": len(gaps),
            "missing_bars": sum(g["missing_bars"] for g in gaps), "examples": gaps[:8]}


def run_sanity_tests():
    sample = [{"time": 0}, {"time": 60}, {"time": 120}]
    assert len(closed_at(sample, "Min1", 120)) == 2
    assert len(closed_at(sample, "Min1", 119)) == 1
    vals = [5, 4, 1, 3, 4, 5]
    rows = [{"time": i * 60, "low": v, "high": v + 1} for i, v in enumerate(vals)]
    piv = confirmed_swings(rows, "low")
    assert len(piv) == 1 and piv[0]["index"] == 2 and piv[0]["confirmed_at"] == 240
    assert not (piv[0]["confirmed_at"] < 240) and piv[0]["confirmed_at"] < 300
    pos = {"direction": "LONG", "entry_price": 100.0, "initial_sl": 90.0, "current_sl": 90.0,
           "max_r": 0.0, "min_r": 0.0, "trail_time": None, "trail_price": None, "last_candle": None}
    bar = {"time": 600, "open": 100, "high": 106, "low": 89, "close": 101}
    result = manage_closed_m1(pos, bar, [], [], 0)
    assert result and result["exit_price"] == 90.0


def main():
    parser = argparse.ArgumentParser(description="MEXC BTC/ETH one-week M1 no-lookahead backtest")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--end-utc", type=str, default=None,
                        help="Fixed replay end boundary, e.g. 2026-11-29T08:00:00Z")
    parser.add_argument("--output", type=Path, default=Path("backtest_m1_week_output"))
    parser.add_argument("--cache", type=Path, default=Path(".btc_engine_backtest_cache"))
    args = parser.parse_args()
    if not 1 <= args.days <= 30:
        parser.error("--days must be between 1 and 30")
    strategy = load_strategy(args.cache)
    if args.end_utc:
        try:
            end_dt = datetime.strptime(args.end_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            end_ts = int(end_dt.timestamp())
        except ValueError:
            parser.error("--end-utc must use YYYY-MM-DDTHH:MM:SSZ")
        if end_ts % 60:
            parser.error("--end-utc must be aligned to a full M1 boundary")
    else:
        end_ts = (int(time.time()) // 60) * 60
    start_ts = end_ts - args.days * 86400
    m1_start = start_ts - M1_FETCH_LIMIT * 60
    report = {"meta": {"window_start_utc": utc_text(start_ts), "window_end_utc": utc_text(end_ts),
                       "days": args.days, "baseline_entry_strategy_commit": BASELINE_COMMIT, "structural_tp_strategy_commit": TP_COMMIT, "variant": "baseline_new_tp",
                       "entry_assumption": "next M1 candle open at M15 close boundary; entry candle is not managed",
                       "m1_management": "closed M1 bars only; production 2,000-row request approximated by rolling 1,999 closed bars",
                       "stop_protection_activation_r": SL_PROTECT_ACTIVATION_R, "stop_protection_lock_r": SL_PROTECT_LOCK_R,
                       "trailing_activation_r": TRAIL_ACTIVATION_R, "minimum_stop_pct": MIN_STOP_PCT,
                       "fee_entry_taker": ENTRY_TAKER_FEE, "fee_exit_maker": EXIT_MAKER_FEE, "fee_exit_taker": EXIT_TAKER_FEE,
                       "slippage_funding": "not modelled; OHLC replay cannot reproduce spread, intrabar path, funding or exchange fill precision",
                       "no_lookahead": "each TF snapshot is filtered to open_time + timeframe <= decision_time; entry candle not used for management; M1 swing pivot requires confirmation before managed candle"},
              "results": {}, "trades": []}
    print(f"Range: {utc_text(start_ts)} -> {utc_text(end_ts)} ({args.days} days)")
    print(f"Variant: baseline_new_tp | entry={BASELINE_COMMIT} | TP={TP_COMMIT}")
    print("Public MEXC OHLCV GET only; no API keys, account calls or order endpoints.")
    for symbol in SYMBOLS:
        print(f"\nFetching {symbol}...")
        histories = {
            "Min1": fetch_range(symbol, "Min1", m1_start, end_ts),
            "Min15": fetch_range(symbol, "Min15", start_ts - HISTORY["Min15"] * TF["Min15"], end_ts),
            "Min60": fetch_range(symbol, "Min60", start_ts - HISTORY["Min60"] * TF["Min60"], end_ts),
            "Hour4": fetch_range(symbol, "Hour4", start_ts - HISTORY["Hour4"] * TF["Hour4"], end_ts),
            "Day1": fetch_range(symbol, "Day1", start_ts - HISTORY["Day1"] * TF["Day1"], end_ts),
        }
        histories["Min15"], recovered_m15 = repair_m15_from_m1(
            histories["Min15"], histories["Min1"], start_ts, end_ts
        )
        qc = {"m1": gap_report(histories["Min1"], 60, start_ts, end_ts),
              "m15": gap_report(histories["Min15"], 900, start_ts, end_ts),
              "h1": gap_report(histories["Min60"], 3600, start_ts, end_ts),
              "h4": gap_report(histories["Hour4"], 14400, start_ts, end_ts),
              "d1": gap_report(histories["Day1"], 86400, start_ts, end_ts)}
        qc["m15_recovered_from_m1"] = [utc_text(ts) for ts in recovered_m15]
        report["meta"].setdefault("data_quality", {})[symbol] = qc
        print("M1 QC:", qc["m1"])
        print("M15 recovered from complete M1:", qc["m15_recovered_from_m1"])
        if qc["m1"]["missing_bars"] or qc["m15"]["missing_bars"]:
            raise RuntimeError(
                f"Missing candles for {symbol}: "
                f"M1={qc['m1']['missing_bars']}, M15={qc['m15']['missing_bars']}; "
                "refusing incomplete results"
            )
        trades, counters = simulate_symbol(strategy, symbol, histories, start_ts, end_ts)
        summary = summarize(trades, counters)
        summary["data_quality"] = qc
        report["results"][symbol] = summary
        report["trades"].extend(trades)
        print(f"{symbol}: setups={summary['setups_found']} entries={summary['entries']} closed={summary['closed']} open={summary['open_at_end']} "
              f"wins/losses={summary['wins_net_taker_taker']}/{summary['losses_net_taker_taker']} "
              f"netR(T/M)={summary['net_r_taker_maker_closed']:.3f} netR(T/T)={summary['net_r_taker_taker_closed']:.3f} "
              f"MaxDD={summary['max_dd_r_taker_taker_closed']:.3f}R")
    args.output.mkdir(parents=True, exist_ok=True)
    json_path = args.output / "backtest_m1_week_report.json"
    csv_path = args.output / "backtest_m1_week_trades.csv"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if report["trades"]:
        with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
            fields = sorted({k for row in report["trades"] for k in row})
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(report["trades"])
    print(f"Saved {json_path}")
    if report["trades"]:
        print(f"Saved {csv_path}")


if __name__ == "__main__":
    run_sanity_tests()
    main()
