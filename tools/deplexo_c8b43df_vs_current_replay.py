#!/usr/bin/env python3
"""Replay exact Deplexo c8b43df M15 strategy against current H4+H1 on identical M1 data."""
import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import full_week_m1_production_backtest as runner
from tools import h4_h1_decision_comparison as data_source

SNAPSHOT = os.path.join(ROOT, "research_snapshots", "deplexo_c8b43df_strategy.py")
spec = importlib.util.spec_from_file_location("deplexo_c8b43df_strategy", SNAPSHOT)
deplexo = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = deplexo
spec.loader.exec_module(deplexo)

OUT = os.path.join(ROOT, "backtest-output", "deplexo-c8b43df-comparison")
os.makedirs(OUT, exist_ok=True)
SYMBOLS = ("BTC_USDT", "ETH_USDT")


def add_sentinel(rows, as_of):
    rows = list(rows)
    if not rows:
        return []
    sentinel = dict(rows[-1])
    sentinel["time"] = int(as_of)
    return rows + [sentinel]


def install_deplexo_compatibility_adapter():
    """Adapt only the old function signatures; clip all HTF inputs at decision t."""
    original_h4_context = deplexo._h4_context
    original_find = deplexo.find_latest_setup
    original_sl = deplexo.choose_structural_sl

    def closed_prefix(rows, interval, as_of):
        visible = runner.visible(rows, as_of, interval)
        return add_sentinel(visible, as_of)

    def find_latest_setup(h4_rows, h1_rows, m15_rows, d1_rows=None, as_of_ts=None):
        if as_of_ts is None:
            raise RuntimeError("Historical Deplexo replay requires explicit as_of_ts")
        return original_find(
            closed_prefix(h4_rows, "Hour4", as_of_ts),
            closed_prefix(h1_rows, "Min60", as_of_ts),
            closed_prefix(m15_rows, "Min15", as_of_ts),
            closed_prefix(d1_rows or [], "Day1", as_of_ts),
        )

    def choose_structural_sl(h1_rows, m15_rows, setup, symbol=None):
        # The historical implementation has no symbol argument. Its stop
        # construction is shared and uses M15 structure/ATR, not symbol branches.
        return original_sl(h1_rows, m15_rows, setup)

    def h4_context(rows, rows_are_closed=False):
        if rows_are_closed:
            return original_h4_context(add_sentinel(rows, rows[-1]["time"] + 14400))
        return original_h4_context(rows)

    deplexo.find_latest_setup = find_latest_setup
    deplexo.choose_structural_sl = choose_structural_sl
    deplexo._h4_context = h4_context
    # This diagnostic hook did not exist in the Deplexo snapshot; it is not
    # part of its signal path and therefore reports no such veto events.
    if not hasattr(deplexo, "_h1_counter_reaction_veto"):
        deplexo._h1_counter_reaction_veto = lambda rows, bias: False


def metrics(trades):
    return runner.summarize(trades)


def group_summary(entries, closed, key_fn, keys):
    out = {}
    for key in keys:
        es = [x for x in entries if key_fn(x) == key]
        cs = [x for x in closed if key_fn(x) == key]
        out[key] = {
            "entries": len(es),
            "open_at_period_end": len(es) - len(cs),
            **metrics(cs),
        }
    return out


def class_of(trade):
    model = str(trade.get("setup_model", "OTHER")).upper()
    if model.startswith("TREND"):
        return "TREND"
    if model.startswith("RANGE"):
        return "RANGE"
    return "OTHER"


def run_one(data, symbol, label, mode, min_sl_pct):
    result = runner.process_symbol(
        symbol, data[symbol], label,
        trend_min_sl_pct=min_sl_pct,
        range_min_sl_pct=min_sl_pct,
        decision_mode=mode,
    )
    entries = list(result["closed_trades"])
    if result.get("open_at_end"):
        entries.append(result["open_at_end"])
    return entries, list(result["closed_trades"]), {
        "m1_processed": result["m1_processed"],
        "htf_visibility_checks": result["htf_visibility_checks"],
        "data_quality": result["data_quality"],
        "rejections": result["rejections"],
        "closed_trades": len(result["closed_trades"]),
        "open_at_end": bool(result.get("open_at_end")),
    }


def run_period(period_key, period, source):
    runner.START, runner.END = period[0], period[1]
    runner.PERIOD_SECONDS = runner.END - runner.START
    data = data_source.load_data(period_key, source)
    if source == "nov":
        data = data_source.complete_november_tail(data)

    original_strategy = runner.strategy
    results = {}
    diagnostics = {}
    try:
        # Exact historical signal logic; same M1 management engine and cost model.
        runner.strategy = deplexo
        deplexo_entries, deplexo_closed, per_symbol = [], [], {}
        for symbol in SYMBOLS:
            e, c, d = run_one(data, symbol, "DEPLEXO_C8B43DF_NATIVE_SL", "M15", 0.0)
            deplexo_entries += e
            deplexo_closed += c
            per_symbol[symbol] = d
        results["DEPLEXO_C8B43DF_NATIVE_SL_M1"] = {
            "entries": len(deplexo_entries),
            "open_at_period_end": len(deplexo_entries) - len(deplexo_closed),
            **metrics(deplexo_closed),
            "by_symbol": group_summary(
                deplexo_entries, deplexo_closed,
                lambda x: x["symbol"], SYMBOLS
            ),
            "by_setup_class": group_summary(
                deplexo_entries, deplexo_closed, class_of,
                ("TREND", "RANGE", "OTHER")
            ),
        }
        diagnostics["DEPLEXO_C8B43DF_NATIVE_SL_M1"] = per_symbol

        # Same historical signal logic, but normalize the minimum SL floor to
        # 0.5% so it can be compared directly with the current experiment.
        deplexo_entries_05, deplexo_closed_05, per_symbol_05 = [], [], {}
        for symbol in SYMBOLS:
            e, c, d = run_one(data, symbol, "DEPLEXO_C8B43DF_COMMON_05_SL", "M15", 0.005)
            deplexo_entries_05 += e
            deplexo_closed_05 += c
            per_symbol_05[symbol] = d
        results["DEPLEXO_C8B43DF_COMMON_0_5PCT_SL_M1"] = {
            "entries": len(deplexo_entries_05),
            "open_at_period_end": len(deplexo_entries_05) - len(deplexo_closed_05),
            **metrics(deplexo_closed_05),
            "by_symbol": group_summary(
                deplexo_entries_05, deplexo_closed_05,
                lambda x: x["symbol"], SYMBOLS
            ),
            "by_setup_class": group_summary(
                deplexo_entries_05, deplexo_closed_05, class_of,
                ("TREND", "RANGE", "OTHER")
            ),
        }
        diagnostics["DEPLEXO_C8B43DF_COMMON_0_5PCT_SL_M1"] = per_symbol_05
    finally:
        runner.strategy = original_strategy

    # Current experimental H4+H1 strategy, same data, M1 management and 0.5% floor.
    current_entries, current_closed, current_diag = [], [], {}
    for symbol in SYMBOLS:
        e, c, d = run_one(data, symbol, "CURRENT_H4_H1_M1", "H1", 0.005)
        current_entries += e
        current_closed += c
        current_diag[symbol] = d
    results["CURRENT_H4_H1_M1"] = {
        "entries": len(current_entries),
        "open_at_period_end": len(current_entries) - len(current_closed),
        **metrics(current_closed),
        "by_symbol": group_summary(
            current_entries, current_closed,
            lambda x: x["symbol"], SYMBOLS
        ),
        "by_setup_class": group_summary(
            current_entries, current_closed, class_of,
            ("TREND", "RANGE", "OTHER")
        ),
    }
    diagnostics["CURRENT_H4_H1_M1"] = current_diag

    data_manifest = {
        symbol: {
            "m1_rows": len(data[symbol]["Min1"]),
            "m15_rows": len(data[symbol]["Min15"]),
            "h1_rows": len(data[symbol]["Min60"]),
            "h4_rows": len(data[symbol]["Hour4"]),
        } for symbol in SYMBOLS
    }
    return {
        "period_utc": {
            "start": runner.iso(runner.START),
            "end_exclusive": runner.iso(runner.END),
        },
        "data": data_manifest,
        "variants": results,
        "diagnostics": diagnostics,
    }


def main():
    install_deplexo_compatibility_adapter()
    periods = {
        key: run_period(key, period, period[2])
        for key, period in data_source.PERIODS.items()
    }
    report = {
        "status": "COMPLETED",
        "deplexo_deployment_commit": "c8b43dfac56d4e543662e3d4553077a01fb1640d",
        "deplexo_strategy_snapshot_sha": "8aed5c89ddc60fc7f049ccccfa629ef1984cc312",
        "current_experiment_branch": "research/h4-h1-m5-management",
        "current_experiment_commit": "5f383c59069334001ab0210454842baf9aa3e5c2",
        "method": (
            "Exact Deplexo strategy.py snapshot is replayed with its M15 close "
            "trigger and next M15 open entry (same timestamp as first M1 open at "
            "that boundary). Current H4+H1 strategy is replayed on H1 close. Both "
            "use the same archived M1 data, sequential one-position-per-symbol "
            "execution, M1 swing/protection management and fee/slippage model. "
            "A second Deplexo run applies a shared 0.5% SL floor to normalize "
            "the comparison with the current experiment."
        ),
        "shared_management_and_costs": {
            "management": "M1",
            "protection_activation_R": 0.5,
            "protection_lock_R": -0.5,
            "trailing_activation_R": 0.7,
            "swing_confirmation": "2 left + 2 right M1 candles",
            "taker_fee_per_side": "0.08%",
            "slippage_per_side": "5 bps assumption",
            "R": "abs(entry - initial_sl)",
            "MIN_RR": 1.0,
            "intrabar_ambiguity": "SL-first",
        },
        "stop_floor_note": (
            "The Deplexo c8b43df source has no explicit 0.5% minimum stop floor; "
            "its native variant retains the historical ATR/structure stop rule. "
            "The normalized Deplexo variant adds the same 0.5% floor used by the "
            "current experiment. Do not treat the native and normalized runs as "
            "identical to the original live account fills."
        ),
        "periods": periods,
        "limitations": [
            "M1 OHLC replay is not tick-level execution; SL-first resolves ambiguous bars conservatively.",
            "5 bps slippage per side is an assumption, not measured historical slippage.",
            "The old Deplexo code was adapted only for replay interfaces; its signal and structural SL algorithms are loaded from the exact c8b43df strategy.py snapshot.",
            "The replay uses archived market candles and the common current accounting model, not historical exchange fills or actual account position sizes.",
            "Open positions at period end count as entries but are excluded from closed-trade WR, Net R, PF and MaxDD.",
        ],
    }
    path = os.path.join(OUT, "deplexo_c8b43df_vs_current_h4_h1.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=2)
    for period_key, result in periods.items():
        for variant, summary in result["variants"].items():
            print(f"FINAL {period_key} {variant}: {json.dumps(summary, sort_keys=True)}", flush=True)
    print(f"REPORT {path}", flush=True)


if __name__ == "__main__":
    main()
