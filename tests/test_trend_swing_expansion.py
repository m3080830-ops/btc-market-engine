import unittest
from unittest.mock import patch

import strategy


def flat_rows(count=120, step=900):
    return [
        {"time": i * step, "open": 100.0, "high": 101.0,
         "low": 99.0, "close": 100.0}
        for i in range(count)
    ]


class TrendSwingExpansionTests(unittest.TestCase):
    def setUp(self):
        strategy.TREND_SWING_DIAGNOSTICS = {
            "candidate_signals": 0,
            "passed_swing_filter": 0,
            "rejected_swing_filter": 0,
            "seen_signal_keys": set(),
        }

    def test_h1_swing_filter_is_exactly_mirrored_for_long_and_short(self):
        rows = flat_rows(40, step=3600)
        high_map = {
            "high": [(10, 100.0), (20, 102.0)],
            "low": [(11, 90.0), (21, 92.0)],
        }
        low_map = {
            "high": [(10, 102.0), (20, 100.0)],
            "low": [(11, 92.0), (21, 90.0)],
        }
        with patch.object(strategy, "_atr", return_value=[10.0] * len(rows)):
            with patch.object(strategy, "_confirmed_structure_swings",
                               side_effect=lambda r, side: high_map[side]):
                self.assertTrue(strategy._trend_swing_structure_allows(rows, "LONG"))
            with patch.object(strategy, "_confirmed_structure_swings",
                               side_effect=lambda r, side: low_map[side]):
                self.assertTrue(strategy._trend_swing_structure_allows(rows, "SHORT"))

    def test_swing_noise_below_shared_atr_threshold_is_rejected(self):
        rows = flat_rows(40, step=3600)
        levels = {
            "high": [(10, 100.0), (20, 101.0)],
            "low": [(11, 90.0), (21, 92.0)],
        }
        with patch.object(strategy, "_atr", return_value=[10.0] * len(rows)), \
             patch.object(strategy, "_confirmed_structure_swings",
                          side_effect=lambda r, side: levels[side]):
            self.assertFalse(strategy._trend_swing_structure_allows(rows, "LONG"))

    def test_future_h1_candles_cannot_change_structure_at_same_close_boundary(self):
        rows = flat_rows(40, step=3600)
        as_of = rows[-1]["time"] + 3600
        future = rows + [{
            "time": as_of, "open": 100.0, "high": 150.0,
            "low": 50.0, "close": 100.0,
        }]
        before = strategy._closed_at(rows, 3600, as_of)
        after = strategy._closed_at(future, 3600, as_of)
        self.assertEqual(before, after)
        # With identical closed prefixes, the structure decision is identical.
        self.assertEqual(
            strategy._trend_swing_structure_allows(before, "LONG"),
            strategy._trend_swing_structure_allows(after, "LONG"),
        )

    def test_continuation_setup_is_mirrored_and_preserves_trend_model(self):
        h1 = flat_rows(80, step=3600)
        for direction in ("LONG", "SHORT"):
            m15 = flat_rows(120)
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
            with patch.object(strategy, "_lower_timeframe_regime_state", return_value={
                "state": "TREND", "direction": direction
            }), patch.object(strategy, "_ema_state", return_value=indicators), \
                 patch.object(strategy, "_m15_fast_ema_confirms", return_value=True), \
                 patch.object(strategy, "_trend_pullback_quality", return_value=True), \
                 patch.object(strategy, "price_action", side_effect=[
                     {"ok": True, "signals": ["REJECTION"]},
                     {"ok": False, "signals": []},
                 ]), patch.object(strategy, "_trend_swing_structure_allows", return_value=True), \
                 patch.object(strategy, "_d1_ema50_conflict", return_value=False):
                setup = strategy._trend_continuation_signal(h1, m15, direction, [])
            self.assertIsNotNone(setup, direction)
            self.assertEqual(setup["model"], "TREND_H4_H1_M15_CONTINUATION")
            self.assertEqual(setup["direction"], direction)

    def test_continuation_model_uses_existing_structural_sl_and_planned_trade(self):
        rows = flat_rows(30)
        for direction in ("LONG", "SHORT"):
            setup = {
                "direction": direction,
                "price": 100.0,
                "signal_time": rows[-1]["time"],
                "model": "TREND_H4_H1_M15_CONTINUATION",
            }
            levels = ([96.0], [106.0]) if direction == "LONG" else ([94.0], [104.0])
            with patch.object(strategy, "_swing_levels", return_value=levels):
                sl = strategy.choose_structural_sl([], rows, setup, symbol="BTC_USDT")
                self.assertIsNotNone(sl, direction)
                plan = strategy.planned_trade([], rows, setup, 100.0, sl)
            self.assertIsNotNone(plan, direction)
            self.assertGreaterEqual(plan["rr"], strategy.MIN_RR)
            self.assertAlmostEqual(
                plan["rr"], abs(plan["target"] - 100.0) / abs(100.0 - sl)
            )



if __name__ == "__main__":
    unittest.main()
