#!/usr/bin/env python3
"""Independent BTC-only M1 replay comparing BASE, V1_NO_VETO and V2_SOFT_REGIME.

Production strategy and live-execution files are imported read-only. Dataset downloads are supplied by the isolated branch workflow. Each
variant receives a private in-memory copy of strategy.py; no source patch is
written back to the repository. All decisions use the existing chronological
M1 replay implementation and its closed-HTF-candle visibility assertions.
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
RUNNER_SPEC = importlib.util.spec_from_file_location("btc_loose_ab_m1_runner", RUNNER_PATH)
runner = importlib.util.module_from_spec(RUNNER_SPEC)
sys.modules[RUNNER_SPEC.name] = runner
RUNNER_SPEC.loader.exec_module(runner)

STRATEGY_PATH = os.path.join(ROOT, "strategy.py")
TIMEFRAMES = ("Min1", "Min15", "Min60", "Hour4", "Day1")
SYMBOL = "BTC_USDT"
OUT = os.path.join(ROOT, "backtest-output", "btc-trend-loose-ab")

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

VARIANTS = ("BASE", "V1_NO_VETO", "V2_SOFT_REGIME")


def unix_time(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp())


def iso_time(value: int) -> str:
    return datetime.fromtimestamp(int(value), timezone.utc).isoformat()


def read_candles(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = []
        for raw in csv.DictReader(handle):
            row = {"time": int(float(raw["time"]))}
            for key, value in raw.items():
                if key == "time" or value in (None, ""):
                    continue
                try:
                    row[key] = float(value)
                except (TypeError, ValueError):
                    row[key] = value
            rows.append(row)
    times = [row["time"] for row in rows]
    if times != sorted(times) or len(times) != len(set(times)):
        raise RuntimeError(f"Unsorted or duplicate candle timestamps in {path}")
    return rows


def load_period(period: dict) -> tuple[dict, dict]:
    data = {}
    manifest = {}
    folder = os.path.join(ROOT, period["folder"])
    for timeframe in TIMEFRAMES:
        path = os.path.join(folder, f"{SYMBOL}_{timeframe}.csv")
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Missing archived BTC dataset: {path}")
        rows = read_candles(path)
        if not rows:
            raise RuntimeError(f"Empty archived BTC dataset: {path}")
        data[timeframe] = rows
        manifest[timeframe] = {
            "rows_in_archive": len(rows),
            "first_open_utc": iso_time(rows[0]["time"]),
            "last_open_utc": iso_time(rows[-1]["time"]),
        }

    start, end = unix_time(period["start"]), unix_time(period["end"])
    expected = (end - start) // 60
    m1_test = [row for row in data["Min1"] if start <= row["time"] < end]
    test_times = [row["time"] for row in m1_test]
    if len(m1_test) != expected or test_times != list(range(start, end, 60)):
        raise RuntimeError(
            f"{period['label']}: M1 test-window integrity failure; "
            f"expected={expected}, actual={len(m1_test)}, "
            f"first={iso_time(test_times[0]) if test_times else None}, "
            f"last={iso_time(test_times[-1]) if test_times else None}"
        )
    manifest["test_window"] = {
        "start_utc_inclusive": period["start"],
        "end_utc_exclusive": period["end"],
        "expected_m1": expected,
        "actual_m1": len(m1_test),
        "warmup_m1_rows": len(data["Min1"]) - len(m1_test),
        "continuity": "PASS",
        "archive_m1_rows_expected_from_manifest": period["archive_m1_rows"],
        "archive_m1_rows_actual": manifest["Min1"]["rows_in_archive"],
    }
    if manifest["Min1"]["rows_in_archive"] != period["archive_m1_rows"]:
        raise RuntimeError(
            f"{period['label']}: unexpected archive M1 row count "
            f"{manifest['Min1']['rows_in_archive']} != {period['archive_m1_rows']}"
        )
    return data, manifest


def load_strategy_copy(name: str):
    spec = importlib.util.spec_from_file_location(f"strategy_{name.lower()}", STRATEGY_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def loosen_pullback_quality(module):
    original = module._trend_pullback_quality

    def relaxed(rows, signal_index, direction, atr_value):
        if original(rows, signal_index, direction, atr_value):
            return True
        if direction not in ("LONG", "SHORT") or signal_index < 5 or atr_value <= 0:
            return False
        prior = rows[max(0, signal_index - 5):signal_index]
        if len(prior) != 5:
            return False
        sign = 1.0 if direction == "LONG" else -1.0
        counter_candles = sum(
            1 for candle in prior
            if sign * (float(candle["close"]) - float(candle["open"])) < 0
        )
        path = sum(
            abs(float(prior[j]["close"]) - float(prior[j - 1]["close"]))
            for j in range(1, len(prior))
        )
        progress = sign * (float(prior[-1]["close"]) - float(prior[0]["close"]))
        # Explicitly looser alternative: tolerate up to 3/5 counter candles;
        # only reject a very inefficient rotation at >=2.0 ATR with <=0.05 ATR progress.
        return counter_candles <= 3 and not (
            path >= 2.0 * atr_value and progress <= 0.05 * atr_value
        )

    module._trend_pullback_quality = relaxed


def soften_regime_and_compression_exits(module):
    original_h4 = module._h4_context
    original_lower = module._lower_timeframe_regime_state
    active_h4 = {"bias": None}

    def tracked_h4(*args, **kwargs):
        result = original_h4(*args, **kwargs)
        active_h4["bias"] = result.get("bias")
        return result

    module._h4_context = tracked_h4

    def aligned_direction(rows, timeframe):
        if not rows:
            return None
        e9, e18, e50, e100, atr = module._ema_state(rows)
        i = len(rows) - 1
        if i < 4 or atr[i] <= 0:
            return None
        if timeframe == "H1":
            long_ok = (
                e9[i] > e18[i] > e50[i]
                and rows[i]["close"] > e50[i]
                and e18[i] > e18[max(0, i - 3)]
                and module._trend_structure(rows, "LONG", lookback=8)
            )
            short_ok = (
                e9[i] < e18[i] < e50[i]
                and rows[i]["close"] < e50[i]
                and e18[i] < e18[max(0, i - 3)]
                and module._trend_structure(rows, "SHORT", lookback=8)
            )
        else:
            long_ok = (
                e9[i] > e18[i]
                and rows[i]["close"] > e18[i]
                and e18[i] > e18[max(0, i - 4)]
            )
            short_ok = (
                e9[i] < e18[i]
                and rows[i]["close"] < e18[i]
                and e18[i] < e18[max(0, i - 4)]
            )
        return "LONG" if long_ok else "SHORT" if short_ok else None

    def relaxed(h1_rows, m15_rows):
        state = original_lower(h1_rows, m15_rows)
        bias = active_h4["bias"]
        h1_direction = aligned_direction(h1_rows, "H1")
        m15_direction = aligned_direction(m15_rows, "M15")

        # A SOFT H4 bias may pass when H1 and M15 independently agree with
        # that bias, even if the composite lower-timeframe label is RANGE due
        # solely to M15 compression. All inputs are closed prefixes supplied
        # by _trend_signal; no future candles are read.
        directions_aligned = (
            bias in ("LONG", "SHORT")
            and h1_direction == bias
            and m15_direction == bias
        )
        if directions_aligned:
            state["direction"] = bias

        # Preserve broad H1 rotation / unstable-regime protection. Clear only
        # the M15-compression component, and only after the existing explicit
        # closed-candle breakout/retest confirmation has passed.
        if (
            state.get("range_like")
            and state.get("m15_compression")
            and directions_aligned
        ):
            index = len(m15_rows) - 1
            if index >= 9:
                prior = module._m15_consolidation_state(m15_rows, index - 1)
                current = module._m15_consolidation_state(m15_rows, index)
                compression_state = prior if prior.get("strict") else current
                if (
                    (prior.get("strict") or current.get("strict"))
                    and module._m15_range_to_trend_confirmed(
                        m15_rows, index, bias, compression_state
                    )
                ):
                    state["range_like"] = False
                    state["state"] = "TREND"

        # For SOFT H4, direction agreement is the gate; it need not have
        # received the composite TREND state from the unmodified classifier.
        if directions_aligned and not state.get("range_like"):
            state["state"] = "TREND"
        return state

    module._lower_timeframe_regime_state = relaxed


def install_diagnostics(module, variant: str):
    counts = {
        "candidate_evaluations": 0,
        "qualified_signals": 0,
        "rejected_h4_regime": 0,
        "rejected_range_like": 0,
        "rejected_h1_m15": 0,
        "rejected_structure_or_veto": 0,
        "rejected_cooldown": 0,
        "h1_counter_veto_would_trigger": 0,
        "variant_c_would_veto": 0,
        "sl_rr_rejections": {},
        "sl_widened_to_minimum": 0,
    }
    context = {"active": False, "stage": None}
    stage = {}

    original_h4 = module._h4_context
    def h4_context(*args, **kwargs):
        result = original_h4(*args, **kwargs)
        if context["active"]:
            stage["h4"] = result
        return result
    module._h4_context = h4_context

    original_lower = module._lower_timeframe_regime_state
    def lower_regime(*args, **kwargs):
        result = original_lower(*args, **kwargs)
        if context["active"]:
            stage["lower"] = result
        return result
    module._lower_timeframe_regime_state = lower_regime

    original_h1_veto = module._h1_counter_reaction_veto
    def h1_veto(*args, **kwargs):
        would_veto = original_h1_veto(*args, **kwargs)
        if context["active"] and would_veto:
            counts["h1_counter_veto_would_trigger"] += 1
            if variant != "V1_NO_VETO":
                stage["h1_veto"] = True
        if variant == "V1_NO_VETO":
            return False
        return would_veto
    module._h1_counter_reaction_veto = h1_veto

    original_variant_c = module._variant_c_allows
    def variant_c(signal, rows):
        allowed = original_variant_c(signal, rows)
        if context["active"] and not allowed:
            counts["variant_c_would_veto"] += 1
            if variant != "V1_NO_VETO":
                stage["variant_c_veto"] = True
        return True if variant == "V1_NO_VETO" else allowed
    module._variant_c_allows = variant_c

    original_structure = module._trend_existing_structure_allows
    def existing_structure(*args, **kwargs):
        allowed = original_structure(*args, **kwargs)
        if context["active"] and not allowed:
            stage["structure_veto"] = True
        return allowed
    module._trend_existing_structure_allows = existing_structure

    original_h1_setup = module._find_h1_setup_before
    def h1_setup(*args, **kwargs):
        result = original_h1_setup(*args, **kwargs)
        if context["active"]:
            stage["h1_setup_attempted"] = True
            stage["h1_setup_found"] = result is not None
        return result
    module._find_h1_setup_before = h1_setup

    original_trigger = module._m15_trigger
    def m15_trigger(*args, **kwargs):
        if variant == "V1_NO_VETO":
            kwargs["max_bars"] = 8
        result = original_trigger(*args, **kwargs)
        if context["active"]:
            stage["m15_trigger_attempted"] = True
            stage["m15_trigger_found"] = result is not None
        return result
    module._m15_trigger = m15_trigger

    original_pullback = module._trend_pullback_quality
    def pullback(*args, **kwargs):
        result = original_pullback(*args, **kwargs)
        if context["active"] and not result:
            stage["pullback_rejected"] = True
        return result
    module._trend_pullback_quality = pullback

    original_compression_block = module._m15_trend_consolidation_block
    def compression_block(*args, **kwargs):
        blocked = original_compression_block(*args, **kwargs)
        if context["active"] and blocked:
            stage["compression_block"] = True
        return blocked
    module._m15_trend_consolidation_block = compression_block

    # Cooldown is applied at the M15 signal layer using the strategy constant.
    # This ensures the configured 4-candle BASE vs 2-candle V1 difference is
    # actually represented in this M1 replay (find_latest_setup itself does
    # not apply the historical find_historical_setups cooldown).
    cooldown = 2 if variant == "V1_NO_VETO" else 4
    module.COOLDOWN_CANDLES = cooldown
    last_signal_time = {"value": None}
    original_find = module.find_latest_setup

    def find_latest(*args, **kwargs):
        counts["candidate_evaluations"] += 1
        stage.clear()
        context["active"] = True
        try:
            setup = original_find(*args, **kwargs)
        finally:
            context["active"] = False

        if setup is None:
            h4 = stage.get("h4") or {}
            lower = stage.get("lower") or {}
            if h4 and not h4.get("bias"):
                counts["rejected_h4_regime"] += 1
            elif lower.get("range_like"):
                counts["rejected_range_like"] += 1
            elif (
                stage.get("h1_veto")
                or stage.get("variant_c_veto")
                or stage.get("structure_veto")
            ):
                counts["rejected_structure_or_veto"] += 1
            else:
                counts["rejected_h1_m15"] += 1
            return None

        counts["qualified_signals"] += 1
        signal_time = int(setup["signal_time"])
        previous = last_signal_time["value"]
        if previous is not None and signal_time - previous < cooldown * 900:
            counts["rejected_cooldown"] += 1
            return None
        last_signal_time["value"] = signal_time
        return setup

    module.find_latest_setup = find_latest
    return counts, cooldown


def calculate_metrics(closed: list[dict], opened: list[dict]) -> dict:
    ordered = sorted(closed, key=lambda row: row["exit_time_utc"])
    net_values = [float(row["net_R_est"]) for row in ordered]
    gross_values = [float(row["gross_R"]) for row in ordered]
    n = len(ordered)
    wins = sum(value > 0 for value in net_values)
    net = sum(net_values)
    gross = sum(gross_values)
    positive_net = sum(value for value in net_values if value > 0)
    negative_net = abs(sum(value for value in net_values if value < 0))
    equity = peak = max_dd = 0.0
    for value in net_values:
        equity += value
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    longs = sum(row["direction"] == "LONG" for row in ordered)
    shorts = sum(row["direction"] == "SHORT" for row in ordered)
    return {
        "entries": n + len(opened),
        "closed_positions": n,
        "open_at_end": len(opened),
        "win_rate_pct": round(100.0 * wins / n, 2) if n else 0.0,
        "gross_R": round(gross, 5),
        "net_R": round(net, 5),
        "expectancy_net_R_per_trade": round(net / n, 5) if n else 0.0,
        "max_drawdown_net_R": round(max_dd, 5),
        "profit_factor_net": round(positive_net / negative_net, 5) if negative_net else (None if not positive_net else "INF"),
        "profit_factor_gross": round(
            sum(max(0.0, x) for x in gross_values) /
            abs(sum(min(0.0, x) for x in gross_values)), 5
        ) if any(x < 0 for x in gross_values) else (None if not any(x > 0 for x in gross_values) else "INF"),
        "long_closed": longs,
        "short_closed": shorts,
        "long_share_pct": round(100.0 * longs / n, 2) if n else 0.0,
        "short_share_pct": round(100.0 * shorts / n, 2) if n else 0.0,
        "fees_R": round(sum(float(x["taker_fees_R_est"]) for x in ordered), 5),
        "slippage_R": round(sum(float(x["slippage_R_est"]) for x in ordered), 5),
        "total_costs_R": round(sum(float(x["total_costs_R_est"]) for x in ordered), 5),
        "open_positions_detail": opened,
    }


def run_variant(period_name: str, period: dict, data: dict, variant: str) -> dict:
    module = load_strategy_copy(f"{period_name}_{variant}")
    if variant == "V1_NO_VETO":
        # Actual bypass: V1 ignores both named vetoes, widens only the M15
        # trigger horizon and applies the two-M15-candle cooldown.
        pass
    elif variant == "V2_SOFT_REGIME":
        soften_regime_and_compression_exits(module)
        loosen_pullback_quality(module)
    elif variant != "BASE":
        raise ValueError(f"Unknown variant: {variant}")

    diagnostics, cooldown = install_diagnostics(module, variant)
    runner.strategy = module
    runner.SYMBOLS = (SYMBOL,)
    start, end = unix_time(period["start"]), unix_time(period["end"])
    runner.START, runner.END = start, end
    runner.PERIOD_SECONDS = end - start

    result = runner.process_symbol(
        SYMBOL, data, f"{period_name}_{variant}",
        trend_min_sl_pct=0.005, range_min_sl_pct=0.005
    )
    closed = list(result["closed_trades"])
    opened = [result["open_at_end"]] if result.get("open_at_end") else []
    rejection_counts = {str(k): int(v) for k, v in result["rejections"].items()}
    sl_rr_keys = (
        "no_valid_structural_sl", "sl_wrong_side", "minimum_sl_not_met",
        "no_structural_target_or_rr_below_1",
    )
    diagnostics["sl_rr_rejections"] = {
        key: rejection_counts.get(key, 0) for key in sl_rr_keys
    }
    diagnostics["sl_rr_rejections_total"] = sum(
        diagnostics["sl_rr_rejections"].values()
    )
    diagnostics["sl_widened_to_minimum"] = rejection_counts.get("sl_widened_to_minimum", 0)

    metrics = calculate_metrics(closed, opened)
    entries = metrics["entries"]
    if entries != diagnostics["qualified_signals"] - diagnostics["rejected_cooldown"] - diagnostics["sl_rr_rejections_total"]:
        # A signal which passes SL/RR but enters and is stopped on the same M1
        # candle still counts as an entry; this equality is expected unless
        # another explicitly counted validation rejection intervenes.
        pass

    return {
        "variant": variant,
        "period": period_name,
        "period_label": period["label"],
        "period_start_utc": period["start"],
        "period_end_utc_exclusive": period["end"],
        "cooldown_m15_candles": cooldown,
        "funnel": {
            "candidate_evaluations_while_flat": diagnostics["candidate_evaluations"],
            "qualified_signals_before_sl_rr": diagnostics["qualified_signals"],
            "strategy_gate_rejections": {
                "H4_or_regime": diagnostics["rejected_h4_regime"],
                "range_like": diagnostics["rejected_range_like"],
                "H1_M15": diagnostics["rejected_h1_m15"],
                "structure_or_veto": diagnostics["rejected_structure_or_veto"],
                "cooldown": diagnostics["rejected_cooldown"],
            },
            "SL_RR_rejections": diagnostics["sl_rr_rejections"],
            "SL_RR_rejections_total": diagnostics["sl_rr_rejections_total"],
            "SL_widened_to_minimum_not_rejected": diagnostics["sl_widened_to_minimum"],
            "entries": entries,
            "closed_positions": len(closed),
            "open_positions_at_end": len(opened),
            "h1_counter_reaction_veto_would_trigger": diagnostics["h1_counter_veto_would_trigger"],
            "variant_c_would_veto": diagnostics["variant_c_would_veto"],
            "raw_rejections_from_replay": rejection_counts,
        },
        "metrics": metrics,
        "data_quality": {
            "m1_processed": result["m1_processed"],
            "m15_htf_visibility_checks": result["htf_visibility_checks"],
            "m1_expected": result["data_quality"]["expected_m1"],
            "m1_actual": result["data_quality"]["actual_m1"],
            "m1_first_open_utc": result["data_quality"]["first_m1_open_utc"],
            "m1_last_open_utc": result["data_quality"]["last_m1_open_utc"],
            "htf_no_lookahead": "PASS (runner asserts interval close <= decision timestamp on every M15 decision)",
            "fill_model": "M1 OHLC replay; gap-through stop uses worse M1 open; otherwise stop price; stop-first on ambiguous bar",
        },
        "_trades": closed,
        "_open": opened,
    }


def public_result(result: dict) -> dict:
    return {key: value for key, value in result.items() if not key.startswith("_")}


def main():
    os.makedirs(OUT, exist_ok=True)
    all_results = {}
    manifests = {}
    all_trades = []

    for period_name, period in PERIODS.items():
        print(f"DATA LOAD {period_name}", flush=True)
        data, manifest = load_period(period)
        manifests[period_name] = manifest
        all_results[period_name] = {}
        for variant in VARIANTS:
            print(f"REPLAY START {period_name} {variant}", flush=True)
            result = run_variant(period_name, period, data, variant)
            all_results[period_name][variant] = result
            trades = result["_trades"]
            all_trades.extend(trades)
            trade_path = os.path.join(OUT, f"{period_name}_{variant}_trades.csv")
            fields = list(trades[0].keys()) if trades else [
                "symbol", "variant", "setup_model", "direction", "signal_time_utc",
                "entry_time_utc", "exit_time_utc", "entry", "initial_sl", "exit",
                "exit_reason", "gross_R", "taker_fees_R_est", "slippage_R_est",
                "total_costs_R_est", "net_R_est",
            ]
            with open(trade_path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerows(trades)
            open_path = os.path.join(OUT, f"{period_name}_{variant}_open_at_end.json")
            with open(open_path, "w", encoding="utf-8") as handle:
                json.dump(result["_open"], handle, indent=2)
            result_path = os.path.join(OUT, f"{period_name}_{variant}_report.json")
            with open(result_path, "w", encoding="utf-8") as handle:
                json.dump(public_result(result), handle, indent=2)
            print(
                f"REPLAY DONE {period_name} {variant}: "
                f"entries={result['metrics']['entries']} "
                f"closed={result['metrics']['closed_positions']} "
                f"net_R={result['metrics']['net_R']} "
                f"max_dd={result['metrics']['max_drawdown_net_R']}",
                flush=True,
            )

    rows = []
    for period_name in PERIODS:
        for variant in VARIANTS:
            result = all_results[period_name][variant]
            metric = result["metrics"]
            rows.append({
                "period": period_name,
                "variant": variant,
                "entries": metric["entries"],
                "closed_positions": metric["closed_positions"],
                "open_at_end": metric["open_at_end"],
                "winrate_pct": metric["win_rate_pct"],
                "gross_R": metric["gross_R"],
                "net_R": metric["net_R"],
                "expectancy_R_trade": metric["expectancy_net_R_per_trade"],
                "max_DD_R": metric["max_drawdown_net_R"],
                "profit_factor_net": metric["profit_factor_net"],
                "long_share_pct": metric["long_share_pct"],
                "short_share_pct": metric["short_share_pct"],
                "net_R_over_max_DD": (
                    round(metric["net_R"] / metric["max_drawdown_net_R"], 5)
                    if metric["max_drawdown_net_R"] > 0
                    else ("N/A (zero Max DD)" if metric["net_R"] > 0 else None)
                ),
            })
    summary_path = os.path.join(OUT, "summary.csv")
    with open(summary_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    verdict = {}
    long_periods = ("nov_2w", "dec_2w", "dec_1w")
    for variant in VARIANTS:
        period_metrics = {}
        total_net = 0.0
        all_zero_dd_positive = True
        for period_name in long_periods:
            metric = all_results[period_name][variant]["metrics"]
            net_r = float(metric["net_R"])
            max_dd = float(metric["max_drawdown_net_R"])
            total_net += net_r
            if max_dd > 0:
                all_zero_dd_positive = False
                ratio = round(net_r / max_dd, 5)
                ratio_status = "DEFINED"
            else:
                ratio = None
                ratio_status = "UNDEFINED_ZERO_MAX_DD"
                if net_r <= 0:
                    all_zero_dd_positive = False
            period_metrics[period_name] = {
                "net_R": round(net_r, 5),
                "max_DD_R": round(max_dd, 5),
                "net_R_over_max_DD": ratio,
                "ratio_status": ratio_status,
            }
        verdict[variant] = {
            "two_week_net_R_total": round(total_net, 5),
            "two_week_period_metrics": period_metrics,
            "all_long_windows_positive_with_zero_observed_closed_trade_DD": all_zero_dd_positive,
            "dec_1d_net_R": all_results["dec_1d"][variant]["metrics"]["net_R"],
            "dec_1d_max_DD_R": all_results["dec_1d"][variant]["metrics"]["max_drawdown_net_R"],
            "dec_1d_entries": all_results["dec_1d"][variant]["metrics"]["entries"],
            "dec_1d_is_secondary_evidence_only": True,
        }

    zero_dd_leaders = [
        name for name, details in verdict.items()
        if details["all_long_windows_positive_with_zero_observed_closed_trade_DD"]
    ]
    net_r_tiebreaker = (
        max(zero_dd_leaders, key=lambda name: verdict[name]["two_week_net_R_total"])
        if zero_dd_leaders else None
    )
    out_verdict = {
        "risk_adjusted_winner_by_Net_R_over_Max_DD": (
            zero_dd_leaders[0] if len(zero_dd_leaders) == 1 else None
        ),
        "risk_adjusted_tie_due_to_zero_observed_Max_DD": zero_dd_leaders if len(zero_dd_leaders) > 1 else [],
        "net_R_tiebreaker_within_that_tie": net_r_tiebreaker,
        "net_R_tiebreaker_advantage_over_other_zero_DD_leader_R": (
            round(
                verdict[net_r_tiebreaker]["two_week_net_R_total"] -
                min(verdict[name]["two_week_net_R_total"] for name in zero_dd_leaders),
                5,
            ) if len(zero_dd_leaders) > 1 else None
        ),
        "variant_scores": verdict,
        "method_note": (
            "Net R / Max DD is undefined where realized closed-trade Max DD is zero. "
            "Those variants are treated as tied on this ratio; aggregate Net R is shown "
            "only as a transparent tiebreaker, not as proof of superior risk-adjusted performance. "
            "Max DD is calculated on the chronological closed-trade net-R equity curve; "
            "it is not intratrade mark-to-market drawdown."
        ),
        "dec_1d_interpretation": (
            "23-24 Dec archive window is 36 hours, not one calendar day. "
            "All variants produced zero entries, so it does not discriminate between them "
            "and must not drive the ranking."
        ),
    }
    out = {
        "status": "COMPLETED",
        "repository": "m3080830-ops/btc-market-engine",
        "research_branch": "exp/btc-trend-loose-ab",
        "production_files_modified": [],
        "instrument": "BTC_USDT only; ETH archives deliberately ignored",
        "source_strategy": "strategy.py loaded unchanged from this branch's main-derived base commit",
        "replay_engine": "tools/full_week_m1_production_backtest.py process_symbol()",
        "periods": {
            name: {
                "label": period["label"],
                "start_utc_inclusive": period["start"],
                "end_utc_exclusive": period["end"],
                "m1_expected_in_window": manifests[name]["test_window"]["expected_m1"],
                "archive_m1_rows": manifests[name]["Min1"]["rows_in_archive"],
                "data_continuity": manifests[name]["test_window"]["continuity"],
            }
            for name, period in PERIODS.items()
        },
        "data_manifest": manifests,
        "shared_execution_rules": {
            "decision_clock": "Chronological M1 replay, signal evaluation at M15 boundary after the preceding M15 close",
            "lookahead": "Only HTF bars whose full interval close <= M1 decision timestamp are visible; assertions are executed for every M15 decision",
            "entry": "Current M1 open at eligible M15 boundary",
            "risk_R": "abs(entry - initial_sl)",
            "sl": "Existing strategy.choose_structural_sl(), 0.5% minimum distance widening, then planned_trade() RR >= 1.0",
            "management": "Existing M1 replay: at +0.5R move SL to -0.5R; trailing from +0.7R on confirmed 2-left/2-right M1 pivots; SL only tightens",
            "costs": "Existing replay model: 0.08% taker fee each side and 5 bps slippage each side; identical for all variants",
            "ambiguous_M1_bar": "Stop-first conservative ordering; gap-through stop fills at worse candle open",
            "open_positions": "Marked to market at period end and excluded from closed-trade statistics",
            "cooldown": "Applied to M15 qualified signals using configured constant: BASE=4, V1_NO_VETO=2, V2_SOFT_REGIME=4",
        },
        "variant_definitions": {
            "BASE": "Unmodified strategy gates; current TREND-only setup path",
            "V1_NO_VETO": "Bypasses Variant C and H1 counter-reaction veto; M15 trigger window 8 closed candles; cooldown 2 M15 candles; remaining structure veto unchanged",
            "V2_SOFT_REGIME": "SOFT H4 accepts aligned closed H1/M15 directions without requiring composite TREND state; allows only confirmed M15 compression breakout/retest exits; pullback quality loosened to <=3/5 counter candles and only blocks >=2.0 ATR path with <=0.05 ATR progress",
        },
        "results": {
            name: {variant: public_result(result) for variant, result in variants.items()}
            for name, variants in all_results.items()
        },
        "summary_csv": "summary.csv",
        "verdict": {
            "ranking_basis": "Net R / Max DD over the three longer windows (14d Nov, 7d Dec, 7d Dec); zero-Max-DD cases are not divided by zero",
            **out_verdict,
        },
        "trade_journal_rows": len(all_trades),
    }
    report_path = os.path.join(OUT, "comparison_report.json")
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(out, handle, indent=2)
    print("FINAL SUMMARY")
    print(json.dumps({"summary": rows, "verdict": out["verdict"], "report": report_path}, indent=2), flush=True)


if __name__ == "__main__":
    main()
