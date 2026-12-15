#!/usr/bin/env python3
"""Cross-period, strict chronological M1 replay: Nov 1-18 vs Dec 7-14."""
import csv, importlib.util, json, os, sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
RUNNER_PATH = os.path.join(ROOT, "tools", "full_week_m1_production_backtest.py")
spec = importlib.util.spec_from_file_location("m1_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

INPUT = os.path.join(ROOT, "cross-period-input")
OUT = os.path.join(ROOT, "backtest-output", "cross-period-m1")
os.makedirs(OUT, exist_ok=True)
SYMBOLS = ("BTC_USDT", "ETH_USDT")
INTERVALS = ("Min1", "Min15", "Min60", "Hour4", "Day1")
PERIODS = {
    "nov_01_18": (
        int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()),
        int(datetime(2026, 11, 19, tzinfo=timezone.utc).timestamp()),
        "nov"
    ),
    "dec_07_14": (
        int(datetime.fromisoformat("2026-12-07T07:45:00+00:00").timestamp()),
        int(datetime.fromisoformat("2026-12-14T07:45:00+00:00").timestamp()),
        "dec"
    ),
}

def read_rows(path):
    with open(path, newline="") as f:
        return [{"time": int(float(x["time"])),
                 "open": float(x["open"]), "high": float(x["high"]),
                 "low": float(x["low"]), "close": float(x["close"]),
                 "vol": float(x.get("vol") or 0)} for x in csv.DictReader(f)]

def load_data(period_key, source):
    data = {}
    for symbol in SYMBOLS:
        data[symbol] = {}
        for interval in INTERVALS:
            if source == "nov":
                path = os.path.join(INPUT, "nov", symbol, interval + ".csv")
            else:
                path = os.path.join(INPUT, "dec", "backtest-output",
                                    f"{symbol}_{interval}.csv")
            data[symbol][interval] = read_rows(path)
    return data

def complete_november_tail(data):
    # The archived Nov 18 run stopped at 09:24 UTC. Fetch only the missing
    # tail for each timeframe from the public MEXC kline endpoint.
    nov_end = PERIODS["nov_01_18"][1]
    for symbol in SYMBOLS:
        for interval in INTERVALS:
            step = runner.INTERVALS[interval]
            rows = data[symbol][interval]
            last_time = max(int(x["time"]) for x in rows)
            target_last = nov_end - step
            if last_time < target_last:
                extra, _pages = runner.fetch(symbol, interval, last_time + step, target_last)
                merged = {int(x["time"]): x for x in rows}
                merged.update({int(x["time"]): x for x in extra})
                data[symbol][interval] = sorted(merged.values(), key=lambda x: int(x["time"]))
        m1_times = [int(x["time"]) for x in data[symbol]["Min1"]
                    if PERIODS["nov_01_18"][0] <= int(x["time"]) < nov_end]
        expected = list(range(PERIODS["nov_01_18"][0], nov_end, 60))
        if m1_times != expected:
            missing = sorted(set(expected) - set(m1_times))[:10]
            raise RuntimeError(f"{symbol}: November M1 still incomplete after MEXC tail fetch; missing={missing}")
    return data

def load_legacy():
    path = os.path.join(INPUT, "strategy_nov.py")
    spec = importlib.util.spec_from_file_location("strategy_nov", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return adapt_legacy(mod)

def append_sentinel(rows, step, at=None):
    if not rows:
        return rows
    last = rows[-1]
    sentinel = dict(last)
    sentinel["time"] = int(at if at is not None else last["time"] + step)
    return list(rows) + [sentinel]

def adapt_legacy(mod):
    # November strategy used the live convention where the final row is the
    # currently-forming candle. The replay exposes completed candles only,
    # so add a synthetic, never-consumed sentinel at each decision boundary.
    original_latest = mod.find_latest_setup
    original_h1_reaction = mod._h1_reaction
    original_h1_range = mod._h1_range_reaction
    original_m15_trigger = mod._m15_trigger
    original_h4_context = mod._h4_context
    original_sl = mod.choose_structural_sl

    def latest(h4, h1, m15, d1=None, as_of_ts=None):
        t = int(as_of_ts)
        # Critical: runner passes the full archive. Clip every timeframe to
        # candles whose complete interval ended by decision boundary t BEFORE
        # adding the legacy forming-candle sentinel. Never expose future rows.
        h4c = [x for x in h4 if int(x["time"]) + 14400 <= t]
        h1c = [x for x in h1 if int(x["time"]) + 3600 <= t]
        m15c = [x for x in m15 if int(x["time"]) + 900 <= t]
        d1c = [x for x in d1 if int(x["time"]) + 86400 <= t] if d1 else None
        h4x = append_sentinel(h4c, 14400, (t // 14400) * 14400)
        h1x = append_sentinel(h1c, 3600, (t // 3600) * 3600)
        m15x = append_sentinel(m15c, 900, t)
        d1x = append_sentinel(d1c, 86400, (t // 86400) * 86400) if d1c else None
        return original_latest(h4x, h1x, m15x, d1x)

    # These helpers are called by the legacy strategy with an already-closed
    # prefix; restore its expected "last row is forming" calling convention.
    mod._h1_reaction = lambda rows, direction: original_h1_reaction(
        append_sentinel(rows, 3600), direction)
    mod._h1_range_reaction = lambda rows: original_h1_range(
        append_sentinel(rows, 3600))
    def m15_trigger(rows, direction, after_time, *args, **kwargs):
        # The H1 reaction candle is only known at its close, not its open.
        # Enforce M15 triggers strictly after that H1 close to remove the
        # historical branch's pre-confirmation M15 lookahead.
        return original_m15_trigger(
            append_sentinel(rows, 900), direction, int(after_time) + 3600,
            *args, **kwargs)
    mod._m15_trigger = m15_trigger

    def h4_context(rows, rows_are_closed=False):
        if rows_are_closed:
            return original_h4_context(append_sentinel(rows, 14400))
        return original_h4_context(rows)
    mod._h4_context = h4_context

    # The shared M1 replay passes a symbol argument to the current SL API;
    # the November implementation has the same calculation with 3 arguments.
    mod.choose_structural_sl = lambda h1, m15, setup, symbol=None: original_sl(h1, m15, setup)
    if not hasattr(mod, "_h1_counter_reaction_veto"):
        mod._h1_counter_reaction_veto = lambda *args, **kwargs: False
    mod.find_latest_setup = latest
    return mod

def summarize_trades(trades):
    return runner.summarize(trades)

def run_one(period_key, period, label, module, data):
    start, end, _ = period
    runner.START, runner.END = start, end
    runner.PERIOD_SECONDS = end - start
    runner.strategy = module
    by_symbol, all_trades, diagnostics = {}, [], {}
    for symbol in SYMBOLS:
        result = runner.process_symbol(
            symbol, data[symbol], label,
            trend_min_sl_pct=0.005, range_min_sl_pct=0.005)
        by_symbol[symbol] = summarize_trades(result["closed_trades"])
        all_trades.extend(result["closed_trades"])
        diagnostics[symbol] = {
            "m1_processed": result["m1_processed"],
            "htf_visibility_checks": result["htf_visibility_checks"],
            "data_quality": result["data_quality"],
            "rejections": result["rejections"],
            "closed_trades": len(result["closed_trades"]),
            "open_at_end": result["open_at_end"],
        }
    by_class = {}
    for cls in ("TREND", "RANGE", "OTHER"):
        subset = [t for t in all_trades if
                  (str(t["setup_model"]).startswith(cls) if cls != "OTHER"
                   else not str(t["setup_model"]).startswith(("TREND", "RANGE")))]
        by_class[cls] = summarize_trades(subset)
    with open(os.path.join(OUT, f"{period_key}_{label}_trades.csv"), "w", newline="") as f:
        if all_trades:
            w = csv.DictWriter(f, fieldnames=list(all_trades[0]))
            w.writeheader()
            w.writerows(all_trades)
    return {"combined": summarize_trades(all_trades), "by_symbol": by_symbol,
            "by_setup_class": by_class, "diagnostics": diagnostics}

def main():
    current = __import__("strategy")
    legacy = load_legacy()
    results = {}
    manifests = {}
    for period_key, period in PERIODS.items():
        data = load_data(period_key, period[2])
        if period_key == "nov_01_18":
            data = complete_november_tail(data)
        start, end, _ = period
        manifests[period_key] = {
            "start_utc": runner.iso(start), "end_utc_exclusive": runner.iso(end),
            "m1_counts": {s: len(data[s]["Min1"]) for s in SYMBOLS},
            "m15_counts": {s: len(data[s]["Min15"]) for s in SYMBOLS},
        }
        results[period_key] = {
            "november_logic_6a967fbe": run_one(period_key, period, "november_logic_6a967fbe", legacy, data),
            "current_iteration_3_dfa12773": run_one(period_key, period, "current_iteration_3_dfa12773", current, data),
        }
    out = {
        "status": "COMPLETED",
        "method": "Each strategy independently scans each M15 close using only completed HTF candles; strict ascending M1 replay; next M1 open execution; no lookahead assertions; SL-first OHLC handling.",
        "strategy_refs": {
            "november_logic": "backtest/m15-consolidation-filter @ 6a967fbeebd9b2fe0329a473f898005eab274936",
            "current_logic": "research/trend-entry-sl-iteration-3 @ dfa127737915ac64dafdfd982cb5efbe0aeba591"
        },
        "shared_execution": {
            "minimum_stop_distance": "0.5% for BTC and ETH",
            "taker_fee_per_side": "0.08%",
            "slippage_model_per_side": "5 bps assumption",
            "protection_activation_R": 0.5, "protection_lock_R": -0.5,
            "trailing_activation_R": 0.7,
            "risk_budget": "$100 illustrative price-risk budget; not actual account PnL"
        },
        "periods": manifests,
        "results": results,
        "limitations": [
            "M1 OHLC replay, not exchange tick-level fills; same conservative SL-first rule for both strategies.",
            "5 bps slippage per side is a model assumption, not measured historical slippage.",
            "Live quote chase guard, order latency and exchange stop-update acknowledgements are not reproduced.",
            "November logic is run through a compatibility adapter that preserves its original signal functions and closed-candle convention; adapter details are logged in the workflow source."
        ]
    }
    with open(os.path.join(OUT, "cross_period_comparison.json"), "w") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out, indent=2))

if __name__ == "__main__":
    main()
