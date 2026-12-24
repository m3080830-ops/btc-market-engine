#!/usr/bin/env python3
"""Explain why production TREND-only produced no setup during the M1 window."""
from __future__ import annotations

import csv
import glob
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import strategy

START = 1798020000
END = 1798149600
SYMBOLS = ("BTC_USDT", "ETH_USDT")
STEPS = {"Min15": 900, "Min60": 3600, "Hour4": 14400, "Day1": 86400}


def iso(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def locate_dir():
    matches = glob.glob(
        os.path.join(ROOT, "backtest-output", "**", "BTC_USDT_Min1.csv"),
        recursive=True,
    )
    if not matches:
        matches = glob.glob(
            os.path.join(ROOT, "backtest-input", "**", "BTC_USDT_Min1.csv"),
            recursive=True,
        )
    if not matches:
        raise RuntimeError("MEXC replay candle CSVs not found")
    return os.path.dirname(matches[0])


def read_rows(path):
    with open(path, newline="") as f:
        out = []
        for row in csv.DictReader(f):
            out.append({
                "time": int(float(row["time"])),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "vol": float(row.get("vol") or 0),
            })
        return out


def continuation_failure(h1c, m15c, d1c, direction):
    """Return the first failed condition in _trend_continuation_signal order."""
    if direction not in ("LONG", "SHORT") or len(h1c) < 60 or len(m15c) < 120:
        return "continuation_insufficient_history"
    state = strategy._lower_timeframe_regime_state(h1c, m15c)
    if state.get("state") != "TREND" or state.get("direction") != direction:
        return "continuation_lower_regime_not_aligned_trend"
    e9, e18, e50, e100, av = strategy._ema_state(m15c)
    i = len(m15c) - 1
    candle = m15c[i]
    atr_value = float(av[i])
    if atr_value <= 0:
        return "continuation_invalid_atr"
    zone_low, zone_high = min(e9[i], e18[i]), max(e9[i], e18[i])
    touched = (
        float(candle["low"]) <= zone_high + 0.20 * atr_value
        and float(candle["high"]) >= zone_low - 0.20 * atr_value
    )
    if not touched:
        return "continuation_no_ema9_18_retest"
    if not strategy._m15_fast_ema_confirms(candle, direction, e9[i], e18[i]):
        return "continuation_ema9_18_close_not_confirmed"
    if abs(float(candle["close"]) - float(e18[i])) > 0.65 * atr_value:
        return "continuation_close_too_far_from_ema18"
    if not strategy._trend_pullback_quality(m15c, i, direction, atr_value):
        return "continuation_pullback_quality_failed"
    pa = strategy.price_action(candle, m15c[:-1], direction)
    opposite = "SHORT" if direction == "LONG" else "LONG"
    opposite_pa = strategy.price_action(candle, m15c[:-1], opposite)
    if not (pa.get("ok") and pa.get("signals")):
        return "continuation_no_directional_price_action"
    if opposite_pa.get("ok") and opposite_pa.get("signals"):
        return "continuation_opposite_price_action"
    swing = strategy._trend_swing_structure_allows(h1c, m15c, direction)
    if not swing["h1"]["ok"]:
        return "continuation_h1_swing_" + str(swing["h1"].get("reason", "failed"))
    if swing["m15"].get("opposes", False):
        return "continuation_m15_swing_" + str(swing["m15"].get("reason", "opposes"))
    if strategy._d1_ema50_conflict(
        d1c, direction, float(candle["close"]), int(candle["time"]), rows_are_closed=True
    ):
        return "continuation_d1_ema50_conflict"
    return "continuation_signal_expected"


def diagnose(symbol, folder):
    data = {}
    for tf in ("Min15", "Min60", "Hour4", "Day1"):
        data[tf] = read_rows(os.path.join(folder, f"{symbol}_{tf}.csv"))

    top = Counter()
    continuations = Counter()
    stage = Counter()
    examples = {}

    for t in range(START, END, 900):
        h4c = strategy._closed_at(data["Hour4"], STEPS["Hour4"], t)
        h1c = strategy._closed_at(data["Min60"], STEPS["Min60"], t)
        m15c = strategy._closed_at(data["Min15"], STEPS["Min15"], t)
        d1c = strategy._closed_at(data["Day1"], STEPS["Day1"], t)

        if len(m15c) < 120:
            top["insufficient_m15_history"] += 1
            continue
        h4 = strategy._h4_context(h4c, rows_are_closed=True)
        if h4.get("bias") is None:
            top["h4_no_directional_bias"] += 1
            continue
        direction = h4["bias"]

        lower = strategy._lower_timeframe_regime_state(h1c, m15c)
        if lower.get("range_like"):
            top["lower_timeframe_range_like"] += 1
            continue
        if h4.get("strength") == "SOFT" and not (
            lower.get("state") == "TREND" and lower.get("direction") == direction
        ):
            top["soft_h4_bias_not_confirmed_by_h1_m15"] += 1
            continue
        if strategy._h1_counter_reaction_veto(h1c, direction):
            top["h1_counter_reaction_veto"] += 1
            continue
        if len(m15c) < 110:
            top["insufficient_m15_trigger_history"] += 1
            continue

        h1_setup = strategy._find_h1_setup_before(
            h1c, m15c[-1]["time"], direction, rows_are_closed=True
        )
        signal = None
        if h1_setup:
            stage["h1_reaction_setup_found"] += 1
            level_type = h1_setup.get("level_type")
            if level_type == "EMA9_18":
                anchor_low = min(h1_setup["ema9"], h1_setup["ema18"])
                anchor_high = max(h1_setup["ema9"], h1_setup["ema18"])
            elif level_type == "EMA50":
                anchor_low = anchor_high = h1_setup["ema50"]
            else:
                level = h1_setup.get("level")
                if level is None:
                    top["h1_setup_missing_level"] += 1
                    continue
                anchor_low = anchor_high = level
            trigger = strategy._m15_trigger(
                m15c, direction, h1_setup["signal_time"],
                anchor_low=anchor_low, anchor_high=anchor_high, max_bars=4
            )
            if trigger:
                stage["primary_m15_trigger_found"] += 1
                if strategy._d1_ema50_conflict(
                    d1c, direction, trigger["price"], trigger["signal_time"],
                    rows_are_closed=True
                ):
                    top["primary_d1_ema50_conflict"] += 1
                    continue
                trigger["model"] = "TREND_H4_H1_M15"
                signal = trigger
            else:
                stage["h1_setup_without_m15_trigger"] += 1
        else:
            stage["no_h1_reaction_setup_use_continuation"] += 1

        if signal is None:
            reason = continuation_failure(h1c, m15c, d1c, direction)
            continuations[reason] += 1
            if reason == "continuation_signal_expected":
                signal = strategy._trend_continuation_signal(
                    h1c, m15c, direction, d1c, rows_are_closed=True
                )

        if signal is None:
            top["no_signal_after_primary_and_continuation"] += 1
            continue

        if not strategy._variant_c_allows(signal, m15c):
            top["variant_c_m15_structure_veto"] += 1
            examples.setdefault("variant_c_m15_structure_veto", []).append({
                "decision_utc": iso(t),
                "direction": direction,
                "model": signal.get("model"),
            })
            continue
        if not strategy._trend_existing_structure_allows(signal, h1c, m15c):
            top["existing_trend_h1_or_m15_structure_veto"] += 1
            examples.setdefault("existing_trend_h1_or_m15_structure_veto", []).append({
                "decision_utc": strategy._timestamp_to_iso(t),
                "direction": direction,
                "model": signal.get("model"),
            })
            continue
        top["valid_trend_setup"] += 1
        examples.setdefault("valid_trend_setup", []).append({
            "decision_utc": strategy._timestamp_to_iso(t),
            "direction": direction,
            "model": signal.get("model"),
        })

    return {
        "m15_decision_boundaries": (END - START) // 900,
        "top_level_outcomes": dict(top),
        "continuation_first_failure": dict(continuations),
        "intermediate_stages": dict(stage),
        "examples": examples,
        "total_terminal_outcomes": sum(top.values()),
    }


def main():
    folder = locate_dir()
    report = {
        "source_commit": "210a5f8f7c2fa4b3d1e36f665186b3998d0b4ec3",
        "period_start_utc": "2026-12-23T10:00:00+00:00",
        "period_end_utc_exclusive": "2026-12-24T22:00:00+00:00",
        "diagnostics_by_symbol": {
            symbol: diagnose(symbol, folder) for symbol in SYMBOLS
        },
    }
    outdir = os.path.join(ROOT, "backtest-output", "m1-window-20261223-24")
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "no_setup_diagnostics.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
