import inspect
import unittest
from unittest.mock import patch

import strategy


class LogicLooseningRegressionTests(unittest.TestCase):
    @staticmethod
    def candle(time, open_, high, low, close):
        return {"time": time, "open": open_, "high": high, "low": low, "close": close}

    def test_h1_counter_reaction_still_blocks_extreme_symmetric_wicks(self):
        bullish_defence = self.candle(0, 100, 103, 90, 102)
        bearish_rejection = self.candle(0, 102, 110, 97, 98)
        self.assertTrue(strategy._h1_counter_reaction_veto([bullish_defence], "SHORT"))
        self.assertTrue(strategy._h1_counter_reaction_veto([bearish_rejection], "LONG"))

    def test_h1_counter_reaction_allows_moderate_wick(self):
        moderate = self.candle(0, 100, 103, 97.6, 101)
        self.assertFalse(strategy._h1_counter_reaction_veto([moderate], "SHORT"))
        self.assertFalse(strategy._h1_counter_reaction_veto([moderate], "LONG"))

    def test_m15_trigger_window_can_reach_six_closed_candles(self):
        rows = [self.candle(i * 900, 100, 102, 98, 101) for i in range(126)]
        rows[-2] = self.candle(124 * 900, 100, 101, 98, 99)
        e9, e18, av = [100.0] * len(rows), [100.5] * len(rows), [1.0] * len(rows)
        with patch.object(strategy, "_ema_state", return_value=(e9, e18, e9, e18, av)), \
             patch.object(strategy, "_trend_pullback_quality", return_value=True), \
             patch.object(strategy, "price_action", side_effect=lambda candle, prev, direction: {"ok": direction == "SHORT", "signals": ["TEST"] if direction == "SHORT" else []}):
            result = strategy._m15_trigger(rows, "SHORT", after_time=(119 * 900) - 3600,
                                           max_bars=6, trend_mode=True)
        self.assertIsNotNone(result)
        # Six M15 candles close after the H1 boundary; the seventh is outside the window.
        self.assertEqual(result["signal_time"], rows[-2]["time"])

    def test_extreme_ema18_extension_limit_is_unchanged(self):
        rows = [self.candle(i * 900, 100, 101, 99, 100) for i in range(120)]
        rows[-1] = self.candle(119 * 900, 102, 103, 101, 102)
        e9, e18, av = [100.0] * len(rows), [100.0] * len(rows), [1.0] * len(rows)
        with patch.object(strategy, "_lower_timeframe_regime_state", return_value={"state": "TREND", "direction": "LONG"}), \
             patch.object(strategy, "_ema_state", return_value=(e9, e18, e9, e18, av)):
            self.assertIsNone(strategy._trend_continuation_signal(rows[:60], rows, "LONG"))

    def test_trend_trigger_does_not_apply_duplicate_consolidation_veto(self):
        rows = [self.candle(i * 900, 100, 102, 98, 101) for i in range(126)]
        # The six-candle window ends at the close of index 124; index 125
        # closes one M15 interval later and must not be used.
        rows[-2] = self.candle(124 * 900, 100, 101, 98, 99)
        e9, e18, av = [100.0] * len(rows), [100.5] * len(rows), [1.0] * len(rows)
        with patch.object(strategy, "_ema_state", return_value=(e9, e18, e9, e18, av)), \
             patch.object(strategy, "_trend_pullback_quality", return_value=True), \
             patch.object(strategy, "_m15_trend_consolidation_block", side_effect=AssertionError("duplicate veto called")), \
             patch.object(strategy, "price_action", side_effect=lambda candle, prev, direction: {\n                 "ok": direction == "SHORT",\n                 "signals": ["TEST"] if direction == "SHORT" else [],\n             }):
            result = strategy._m15_trigger(rows, "SHORT", after_time=(119 * 900) - 3600,
                                           max_bars=6, trend_mode=True)
        self.assertIsNotNone(result)

    def test_d1_ema50_is_not_called_as_a_hard_veto_in_trend_paths(self):
        self.assertNotIn("_d1_ema50_conflict", inspect.getsource(strategy._trend_signal))
        self.assertNotIn("_d1_ema50_conflict", inspect.getsource(strategy._trend_continuation_signal))


if __name__ == "__main__":
    unittest.main()
