#!/usr/bin/env python3
"""Strict chronological BTC M1 replay for immutable commit c8b43df."""
import csv, json, os, sys, zipfile, urllib.request
from datetime import datetime, timezone

from strategy import find_historical_setups, choose_structural_sl, planned_trade, build_entry

ARTIFACT_ID = 16731162068
REPO = "m3080830-ops/btc-market-engine"
START = 1794728700  # 2026-11-15 07:45 UTC
END = 1795938300    # 2026-11-29 07:45 UTC (exclusive)
SL_PROTECT_ACTIVATION_R = 0.5
SL_PROTECT_LOCK_R = -0.5
TRAIL_ACTIVATION_R = 0.7
M1_SWING_LEFT = 2
M1_SWING_RIGHT = 2
MIN_SETUP_RR = 1.0

def load_rows(zf, name):
    with zf.open("backtest-output/" + name) as f:
        rows = []
        for x in csv.DictReader(line.decode("utf-8") for line in f):
            rows.append({"time": int(float(x["time"])), "open": float(x["open"]),
                         "high": float(x["high"]), "low": float(x["low"]),
                         "close": float(x["close"]), "vol": float(x.get("vol", 0) or 0)})
    return rows

def closed(rows):
    return rows[:-1] if len(rows) > 1 else []

def r_value(direction, entry, sl, price):
    risk = abs(entry-sl)
    if risk <= 0: return 0.0
    return (price-entry)/risk if direction == "LONG" else (entry-price)/risk

def confirmed_m1_swings(m1_rows):
    rows = closed(m1_rows)
    lows, highs = [], []
    for i in range(M1_SWING_LEFT, len(rows)-M1_SWING_RIGHT):
        c = rows[i]
        neighbours = rows[i-M1_SWING_LEFT:i] + rows[i+1:i+M1_SWING_RIGHT+1]
        confirmed_at = rows[i+M1_SWING_RIGHT]["time"]
        if all(c["low"] < x["low"] for x in neighbours):
            lows.append({"confirmed_at": confirmed_at, "price": c["low"]})
        if all(c["high"] > x["high"] for x in neighbours):
            highs.append({"confirmed_at": confirmed_at, "price": c["high"]})
    return lows, highs

def simulate_position(m1_rows, setup, entry, initial_sl):
    sl = initial_sl
    if sl is None: return None
    ep, original_sl = float(entry["price"]), float(initial_sl)
    if ep == original_sl: return None
    direction = setup["direction"]
    swings_low, swings_high = confirmed_m1_swings(m1_rows)
    max_r = min_r = 0.0
    trail_r = trail_time = trail_price = None
    exit_time = exit_price = reason = last_candle = None
    for candle in closed(m1_rows):
        if candle["time"] < entry["time"] or candle["time"] >= END: continue
        last_candle = candle["time"]
        hi_r = r_value(direction, ep, original_sl, candle["high"])
        lo_r = r_value(direction, ep, original_sl, candle["low"])
        max_r, min_r = max(max_r, hi_r, lo_r), min(min_r, hi_r, lo_r)
        # Existing stop is tested first; no same-candle retroactive stop update.
        if direction == "LONG" and candle["low"] <= sl:
            exit_time, exit_price, reason = candle["time"], sl, "SL"; break
        if direction == "SHORT" and candle["high"] >= sl:
            exit_time, exit_price, reason = candle["time"], sl, "SL"; break
        risk = abs(ep-original_sl)
        if max_r >= SL_PROTECT_ACTIVATION_R:
            protected_sl = ep + SL_PROTECT_LOCK_R*risk if direction == "LONG" else ep - SL_PROTECT_LOCK_R*risk
            if direction == "LONG" and protected_sl > sl:
                sl, trail_time, trail_price = protected_sl, candle["time"], protected_sl
            elif direction == "SHORT" and protected_sl < sl:
                sl, trail_time, trail_price = protected_sl, candle["time"], protected_sl
        if max_r >= TRAIL_ACTIVATION_R:
            if direction == "LONG":
                valid = [x for x in swings_low if x["confirmed_at"] < candle["time"] and x["price"] < candle["close"]]
                if valid and valid[-1]["price"] > sl:
                    sl, trail_time, trail_price = valid[-1]["price"], candle["time"], valid[-1]["price"]
            else:
                valid = [x for x in swings_high if x["confirmed_at"] < candle["time"] and x["price"] > candle["close"]]
                if valid and valid[-1]["price"] < sl:
                    sl, trail_time, trail_price = valid[-1]["price"], candle["time"], valid[-1]["price"]
        trail_r = r_value(direction, ep, original_sl, candle["close"])
    if exit_time is None and last_candle is not None:
        last = next(x for x in reversed(closed(m1_rows)) if x["time"] == last_candle)
        trail_r = r_value(direction, ep, original_sl, last["close"])
    elif exit_time is not None:
        trail_r = r_value(direction, ep, original_sl, exit_price)
    return {"sl": sl, "exit_time": exit_time, "exit_price": exit_price, "reason": reason,
            "exit_r": r_value(direction, ep, original_sl, exit_price) if exit_price is not None else None,
            "max_r": max_r, "min_r": min_r, "trail_r": trail_r,
            "trail_time": trail_time, "trail_price": trail_price, "last_candle": last_candle}

def main():
    token = os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/artifacts/{ARTIFACT_ID}/zip",
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    zip_path = "/tmp/candles.zip"
    with urllib.request.urlopen(req, timeout=60) as response, open(zip_path, "wb") as out:
        out.write(response.read())
    with zipfile.ZipFile(zip_path) as zf:
        m1 = load_rows(zf, "BTC_USDT_Min1.csv")
        m15 = load_rows(zf, "BTC_USDT_Min15.csv")
        h1 = load_rows(zf, "BTC_USDT_Min60.csv")
        h4 = load_rows(zf, "BTC_USDT_Hour4.csv")
        d1 = load_rows(zf, "BTC_USDT_Day1.csv")

    # Exact M1 archive integrity and selected replay window.
    selected = [x for x in m1 if START <= x["time"] < END]
    gaps = [i for i in range(1, len(selected)) if selected[i]["time"]-selected[i-1]["time"] != 60]
    if len(selected) != 20160 or gaps:
        raise RuntimeError(f"M1 window integrity failed: rows={len(selected)} gaps={len(gaps)}")
    if not all(selected[i]["time"] < selected[i+1]["time"] for i in range(len(selected)-1)):
        raise RuntimeError("M1 chronology is not strictly increasing")

    # Preserve pre-window context for indicators and structures; only entries in window are counted.
    found = find_historical_setups(h4, h1, m15, d1)
    trades = []
    active_until = None
    for setup in found:
        if not (START <= setup["signal_time"] < END): continue
        entry = build_entry(setup, m15)
        if entry is None or not (START <= entry["time"] < END): continue
        if active_until is not None and entry["time"] <= active_until: continue
        sl = choose_structural_sl(h1, m15, setup)
        plan = planned_trade(h1, m15, setup, entry["price"], sl)
        if sl is None or plan is None or plan["rr"] < MIN_SETUP_RR: continue
        sim = simulate_position(m1, setup, entry, sl)
        if sim is None: continue
        row = {"symbol":"BTC_USDT","signal_time":setup["signal_time"],"entry_time":entry["time"],
               "direction":setup["direction"],"model":setup.get("model"),"entry_price":entry["price"],
               "initial_sl":sl,"planned_target":plan["target"],"planned_rr":plan["rr"],**sim}
        trades.append(row)
        active_until = sim["exit_time"] if sim["exit_time"] else END + 1

    closed_trades = [x for x in trades if x["exit_r"] is not None]
    wins = [x for x in closed_trades if x["exit_r"] > 0]
    losses = [x for x in closed_trades if x["exit_r"] < 0]
    report = {
        "commit":"c8b43dfac56d4e543662e3d4553077a01fb1640d",
        "symbol":"BTC_USDT","method":"chronological M1 replay; closed candles only; no lookahead",
        "archive":{"artifact_id":ARTIFACT_ID,"available_start_utc":datetime.fromtimestamp(m1[0]["time"],timezone.utc).isoformat(),
                   "available_end_utc":datetime.fromtimestamp(m1[-1]["time"],timezone.utc).isoformat(),
                   "replay_start_utc":datetime.fromtimestamp(START,timezone.utc).isoformat(),
                   "replay_end_exclusive_utc":datetime.fromtimestamp(END,timezone.utc).isoformat(),
                   "m1_rows":len(selected),"m1_gap_count":len(gaps)},
        "rules":{"sl_protect_activation_r":SL_PROTECT_ACTIVATION_R,"sl_protect_lock_r":SL_PROTECT_LOCK_R,
                 "trailing_activation_r":TRAIL_ACTIVATION_R,"m1_swing_left":M1_SWING_LEFT,
                 "m1_swing_right":M1_SWING_RIGHT,"min_setup_rr":MIN_SETUP_RR,
                 "one_open_position_per_instrument":True,"tp_execution":"none; planned target is diagnostic only"},
        "summary":{"setups_considered":len(found),"trades":len(trades),"closed":len(closed_trades),
                   "open_at_end":len(trades)-len(closed_trades),"wins":len(wins),"losses":len(losses),
                   "win_rate_pct":round(100*len(wins)/len(closed_trades),2) if closed_trades else None,
                   "net_closed_r":round(sum(x["exit_r"] for x in closed_trades),4),
                   "avg_closed_r":round(sum(x["exit_r"] for x in closed_trades)/len(closed_trades),4) if closed_trades else None,
                   "max_trade_mfe_r":round(max((x["max_r"] for x in trades),default=0),4),
                   "max_trade_mae_r":round(min((x["min_r"] for x in trades),default=0),4)},
        "trades":trades}
    os.makedirs("replay-output",exist_ok=True)
    with open("replay-output/report.json","w") as f: json.dump(report,f,indent=2)
    if trades:
        with open("replay-output/trades.csv","w",newline="") as f:
            w=csv.DictWriter(f,fieldnames=list(trades[0].keys())); w.writeheader(); w.writerows(trades)
    print(json.dumps(report["archive"],indent=2))
    print(json.dumps(report["summary"],indent=2))

if __name__ == "__main__": main()
