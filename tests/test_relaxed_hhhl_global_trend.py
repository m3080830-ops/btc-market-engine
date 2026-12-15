import unittest
from unittest.mock import patch

import strategy


def candles(count=140, step=900, start=0, base=100.0):
    return [
        {"time": start + i * step, "open": base, "high": base + 1.0,
         "low": base - 1.0, "close": base}
        for i in range(count)
    ]


def mirror(rows, axis=200.0):
    return [{
        **row,
        "open": axis - row["open"],
        "close": axis - row["close"],
        "high": axis - row["low"],
        "low": axis - row["high"],
    } for row in rows]


class DualTimeframeSwingStructureTests(unittest.TestCase):
    def setUp(self):
        strategy.TREND_SWING_FILTER_DIAGNOSTICS = {
            "candidate_signals": 0,
            "passed_h1_filter": 0,
            "passed_m15_filter": 0,
            "passed_both_filters": 0,
            "rejected_h1_filter": 0,
            "rejected_m15_filter": 0,
            "rejected_swing_filter": 0,
            "seen_signal_keys": set(),
            "passed_h1_keys": set(),
            "passed_m15_keys": set(),
            "passed_both_keys": set(),
            "rejected_h1_keys": set(),
            "rejected_m15_keys": set(),
            "rejected_any_keys": set(),
            "rejection_reasons": {},
            "passed_m15_aligned": 0,
            "passed_m15_neutral": 0,
        }
        strategy.TREND_EXISTING_FILTER_DIAGNOSTICS = {
            "candidate_signals": 0, "passed_h1_filter": 0, "passed_m15_filter": 0,
            "passed_both_filters": 0, "rejected_h1_filter": 0,
            "rejected_m15_filter": 0, "rejected_swing_filter": 0,
            "rejection_reasons": {},
            "passed_m15_aligned": 0,
            "passed_m15_neutral": 0,
            "passed_h1_aligned": 0,
            "passed_h1_neutral": 0,
        }

    def test_swing_structure_is_exactly_mirrored_for_long_and_short(self):
        rows = candles(40, step=3600)
        long_levels = {
            "high": [(20, 110.0), (30, 112.0)],
            "low": [(21, 100.0), (31, 102.0)],
        }
        short_levels = {
            "high": [(20, 112.0), (30, 110.0)],
            "low": [(21, 102.0), (31, 100.0)],
        }
        with patch.object(strategy, "_atr", return_value=[10.0] * len(rows)):
            with patch.object(strategy, "_confirmed_structure_swings",
                               side_effect=lambda r, side: long_levels[side]):
                self.assertTrue(strategy._swing_structure_state(rows, "LONG")["ok"])
            with patch.object(strategy, "_confirmed_structure_swings",
                               side_effect=lambda r, side: short_levels[side]):
                self.assertTrue(strategy._swing_structure_state(rows, "SHORT")["ok"])

    def test_m15_micro_swing_noise_is_rejected_with_shared_atr_threshold(self):
        rows = candles(50, step=900)
        levels = {
            "high": [(30, 110.0), (40, 110.2)],
            "low": [(31, 100.0), (41, 100.4)],
        }
        with patch.object(strategy, "_atr", return_value=[10.0] * len(rows)), \
             patch.object(strategy, "_confirmed_structure_swings",
                          side_effect=lambda r, side: levels[side]):
            state = strategy._swing_structure_state(rows, "LONG")
        self.assertFalse(state["ok"])
        self.assertEqual(state["reason"], "neutral_or_micro_swing")
        self.assertAlmostEqual(state["threshold"], 0.5)

    def test_dual_filter_requires_both_h1_and_m15_directional_structure(self):
        h1, m15 = candles(80, 3600), candles(140, 900)
        good = {"ok": True, "reason": "confirmed"}
        bad = {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"}
        with patch.object(strategy, "_swing_structure_state",
                          side_effect=[good, bad]):
            result = strategy._trend_swing_structure_allows(h1, m15, "LONG")
        self.assertFalse(result["ok"])
        self.assertTrue(result["h1"]["ok"])
        self.assertFalse(result["m15"]["ok"])

    def test_confirmed_pivot_requires_two_closed_right_hand_candles(self):
        rows = candles(10, step=900)
        rows[5] = {**rows[5], "high": 120.0}
        rows[6] = {**rows[6], "high": 110.0}
        rows[7] = {**rows[7], "high": 109.0}
        before_confirmation = strategy._confirmed_structure_swings(rows[:7], "high")
        after_confirmation = strategy._confirmed_structure_swings(rows[:8], "high")
        self.assertNotIn((5, 120.0), before_confirmation)
        self.assertIn((5, 120.0), after_confirmation)

    def test_future_unclosed_h1_and_m15_candles_do_not_change_structure(self):
        for step in (3600, 900):
            rows = candles(50, step=step)
            as_of = rows[-1]["time"] + step
            future = rows + [{
                "time": as_of, "open": 100.0, "high": 150.0,
                "low": 50.0, "close": 100.0,
            }]
            closed_before = strategy._closed_at(rows, step, as_of)
            closed_after = strategy._closed_at(future, step, as_of)
            self.assertEqual(closed_before, closed_after)
            self.assertEqual(
                strategy._confirmed_structure_swings(closed_before, "high"),
                strategy._confirmed_structure_swings(closed_after, "high"),
            )
            self.assertEqual(
                strategy._confirmed_structure_swings(closed_before, "low"),
                strategy._confirmed_structure_swings(closed_after, "low"),
            )

    def test_continuation_setup_is_mirrored_and_requires_both_swing_filters(self):
        h1 = candles(80, step=3600)
        for direction in ("LONG", "SHORT"):
            m15 = candles(140, step=900)
            if direction == "LONG":
                m15[-1] = {
                    "time": m15[-1]["time"], "open": 99.8, "high": 101.2,
                    "low": 99.7, "close": 100.5,
                }
            else:
                m15[-1] = {
                    "time": m15[-1]["time"], "open": 100.2, "high": 100.3,
                    "low": 98.8, "close": 99.5,
                }
            indicators = (
                [100.0] * len(m15), [100.0] * len(m15),
                [100.0] * len(m15), [100.0] * len(m15),
                [1.0] * len(m15),
            )
            swing_ok = {
                "ok": True,
                "h1": {"ok": True, "reason": "confirmed"},
                "m15": {"ok": True, "reason": "confirmed"},
            }
            with patch.object(strategy, "_lower_timeframe_regime_state", return_value={
                "state": "TREND", "direction": direction
            }), patch.object(strategy, "_ema_state", return_value=indicators), \
                 patch.object(strategy, "_m15_fast_ema_confirms", return_value=True), \
                 patch.object(strategy, "_trend_pullback_quality", return_value=True), \
                 patch.object(strategy, "price_action", side_effect=[
                     {"ok": True, "signals": ["REJECTION"]},
                     {"ok": False, "signals": []},
                 ]), patch.object(strategy, "_trend_swing_structure_allows", return_value=swing_ok), \
                 patch.object(strategy, "_d1_ema50_conflict", return_value=False):
                setup = strategy._trend_continuation_signal(h1, m15, direction, [])
            self.assertIsNotNone(setup, direction)
            self.assertEqual(setup["model"], "TREND_H4_H1_M15_SWING_CONTINUATION")
            self.assertEqual(setup["direction"], direction)

    def test_failed_m15_swing_filter_rejects_candidate_and_counts_diagnostics(self):
        h1 = candles(80, step=3600)
        m15 = candles(140, step=900)
        m15[-1] = {
            "time": m15[-1]["time"], "open": 99.8, "high": 101.2,
            "low": 99.7, "close": 100.5,
        }
        indicators = (
            [100.0] * len(m15), [100.0] * len(m15),
            [100.0] * len(m15), [100.0] * len(m15),
            [1.0] * len(m15),
        )
        swing_bad = {
            "ok": False,
            "h1": {"ok": True, "reason": "confirmed"},
            "m15": {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"},
        }
        with patch.object(strategy, "_lower_timeframe_regime_state", return_value={
            "state": "TREND", "direction": "LONG"
        }), patch.object(strategy, "_ema_state", return_value=indicators), \
             patch.object(strategy, "_m15_fast_ema_confirms", return_value=True), \
             patch.object(strategy, "_trend_pullback_quality", return_value=True), \
             patch.object(strategy, "price_action", side_effect=[
                 {"ok": True, "signals": ["REJECTION"]},
                 {"ok": False, "signals": []},
             ]), patch.object(strategy, "_trend_swing_structure_allows", return_value=swing_bad):
            setup = strategy._trend_continuation_signal(h1, m15, "LONG", [])
        self.assertIsNone(setup)
        diag = strategy.TREND_SWING_FILTER_DIAGNOSTICS
        self.assertEqual(diag["candidate_signals"], 1)
        self.assertEqual(diag["passed_h1_filter"], 1)
        self.assertEqual(diag["passed_m15_filter"], 0)
        self.assertEqual(diag["rejected_m15_filter"], 1)
        self.assertEqual(diag["rejected_swing_filter"], 1)

    def test_both_failed_timeframes_are_counted_but_candidate_rejected_once(self):
        h1 = candles(80, step=3600)
        m15 = candles(140, step=900)
        m15[-1] = {
            "time": m15[-1]["time"], "open": 99.8, "high": 101.2,
            "low": 99.7, "close": 100.5,
        }
        indicators = (
            [100.0] * len(m15), [100.0] * len(m15),
            [100.0] * len(m15), [100.0] * len(m15),
            [1.0] * len(m15),
        )
        swing_bad = {
            "ok": False,
            "h1": {"ok": False, "reason": "micro"},
            "m15": {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"},
        }
        with patch.object(strategy, "_lower_timeframe_regime_state", return_value={
            "state": "TREND", "direction": "LONG"
        }), patch.object(strategy, "_ema_state", return_value=indicators), \
             patch.object(strategy, "_m15_fast_ema_confirms", return_value=True), \
             patch.object(strategy, "_trend_pullback_quality", return_value=True), \
             patch.object(strategy, "price_action", side_effect=[
                 {"ok": True, "signals": ["REJECTION"]},
                 {"ok": False, "signals": []},
             ]), patch.object(strategy, "_trend_swing_structure_allows", return_value=swing_bad):
            setup = strategy._trend_continuation_signal(h1, m15, "LONG", [])
        self.assertIsNone(setup)
        diag = strategy.TREND_SWING_FILTER_DIAGNOSTICS
        self.assertEqual(diag["rejected_h1_filter"], 1)
        self.assertEqual(diag["rejected_m15_filter"], 1)
        self.assertEqual(diag["rejected_swing_filter"], 1)

    def test_continuation_setup_integrates_structural_sl_planned_trade_and_build_entry(self):
        rows = candles(30, step=900)
        signal_time = rows[-1]["time"]
        next_bar = {
            "time": signal_time + 900, "open": 100.2,
            "high": 101.0, "low": 99.5, "close": 100.5,
        }
        rows_with_next = rows + [next_bar]
        for direction in ("LONG", "SHORT"):
            setup = {
                "direction": direction, "price": 100.0,
                "signal_time": signal_time,
                "model": "TREND_H4_H1_M15_SWING_CONTINUATION",
            }
            levels = ([96.0], [106.0]) if direction == "LONG" else ([94.0], [104.0])
            with patch.object(strategy, "_swing_levels", return_value=levels):
                sl = strategy.choose_structural_sl([], rows_with_next, setup, symbol="BTC_USDT")
                self.assertIsNotNone(sl, direction)
                plan = strategy.planned_trade([], rows_with_next, setup, 100.0, sl)
            self.assertIsNotNone(plan, direction)
            self.assertGreaterEqual(plan["rr"], strategy.MIN_RR)
            self.assertAlmostEqual(
                plan["rr"], abs(plan["target"] - 100.0) / abs(100.0 - sl)
            )
            entry = strategy.build_entry(setup, rows_with_next)
            self.assertEqual(entry["time"], signal_time + 900)
            self.assertAlmostEqual(entry["price"], 100.2)


    def test_pivot_age_is_measured_from_confirmation_not_pivot_center(self):
        rows = candles(58, step=3600)
        levels = {
            "high": [(20, 110.0), (30, 112.0)],
            "low": [(21, 100.0), (31, 102.0)],
        }
        with patch.object(strategy, "_atr", return_value=[10.0] * len(rows)), \
             patch.object(strategy, "_confirmed_structure_swings",
                          side_effect=lambda r, side: levels[side]):
            at_limit = strategy._swing_structure_state(rows, "LONG")
            one_too_old = strategy._swing_structure_state(rows + [dict(rows[-1], time=rows[-1]["time"]+3600)], "LONG")
        self.assertTrue(at_limit["ok"])
        self.assertEqual(at_limit["pivot_age"], 24)
        self.assertFalse(one_too_old["ok"])
        self.assertEqual(one_too_old["reason"], "stale_structure")

    def test_relaxed_structure_gate_is_applied_to_legacy_trend_entries(self):
        signal = {"model": "TREND_H4_H1_M15", "direction": "LONG"}
        good = {"ok": True, "h1": {"ok": True, "reason": "confirmed"},
                "m15": {"ok": True, "reason": "confirmed"}}
        with patch.object(strategy, "_trend_swing_structure_allows", return_value=good):
            self.assertTrue(strategy._trend_existing_structure_allows(signal, candles(80, 3600), candles(140, 900)))
        diag = strategy.TREND_EXISTING_FILTER_DIAGNOSTICS
        self.assertEqual(diag["candidate_signals"], 1)
        self.assertEqual(diag["passed_both_filters"], 1)

    def test_neutral_m15_pullback_is_allowed_when_h1_structure_is_aligned(self):
        h1 = candles(80, step=3600)
        m15 = candles(140, step=900)
        aligned = {"ok": True, "opposes": False, "reason": "confirmed_directional_structure"}
        neutral = {"ok": False, "opposes": False, "reason": "neutral_or_micro_swing"}
        with patch.object(strategy, "_swing_structure_state", side_effect=[aligned, neutral]):
            state = strategy._trend_swing_structure_allows(h1, m15, "SHORT")
        self.assertTrue(state["ok"])
        self.assertTrue(state["h1"]["ok"])
        self.assertFalse(state["m15"]["ok"])
        self.assertFalse(state["m15"]["opposes"])

    def test_confirmed_opposing_m15_structure_still_vetoes(self):
        h1 = candles(80, step=3600)
        m15 = candles(140, step=900)
        aligned = {"ok": True, "opposes": False, "reason": "confirmed_directional_structure"}
        opposing = {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"}
        with patch.object(strategy, "_swing_structure_state", side_effect=[aligned, opposing]):
            state = strategy._trend_swing_structure_allows(h1, m15, "LONG")
        self.assertFalse(state["ok"])
        self.assertTrue(state["m15"]["opposes"])



    def test_neutral_h1_and_m15_structure_pass_legacy_trend_gate(self):
        signal = {"model": "TREND_H4_H1_M15", "direction": "LONG"}
        neutral_h1 = {"ok": False, "opposes": False, "reason": "neutral_or_micro_swing"}
        neutral_m15 = {"ok": False, "opposes": False, "reason": "neutral_or_micro_swing"}
        state = {"ok": False, "h1": neutral_h1, "m15": neutral_m15}
        with patch.object(strategy, "_trend_swing_structure_allows", return_value=state):
            self.assertTrue(strategy._trend_existing_structure_allows(signal, candles(80, 3600), candles(140, 900)))
        diag = strategy.TREND_EXISTING_FILTER_DIAGNOSTICS
        self.assertEqual(diag["passed_both_filters"], 1)
        self.assertEqual(diag["passed_h1_neutral"], 1)
        self.assertEqual(diag["passed_m15_neutral"], 1)

    def test_confirmed_opposing_h1_structure_vetoes_legacy_trend_gate(self):
        signal = {"model": "TREND_H4_H1_M15", "direction": "SHORT"}
        opposing_h1 = {"ok": False, "opposes": True, "reason": "opposing_confirmed_structure"}
        neutral_m15 = {"ok": False, "opposes": False, "reason": "neutral_or_micro_swing"}
        state = {"ok": False, "h1": opposing_h1, "m15": neutral_m15}
        with patch.object(strategy, "_trend_swing_structure_allows", return_value=state):
            self.assertFalse(strategy._trend_existing_structure_allows(signal, candles(80, 3600), candles(140, 900)))
        diag = strategy.TREND_EXISTING_FILTER_DIAGNOSTICS
        self.assertEqual(diag["rejected_h1_filter"], 1)
        self.assertEqual(diag["rejected_swing_filter"], 1)



if __name__ == "__main__":
    unittest.main()
