import unittest
from unittest.mock import patch

import strategy


def make_rows(count, step, trend=False, start=0):
    rows = []
    for i in range(count):
        close = 100.0 + (i * 0.35 if trend else 0.0)
        rows.append({
            "time": start + i * step,
            "open": close - 0.1,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
        })
    return rows


class LowerTimeframeRegimeTests(unittest.TestCase):
    def test_flat_h1_m15_is_classified_as_range(self):
        state = strategy._lower_timeframe_regime_state(
            make_rows(80, 3600), make_rows(120, 900)
        )
        self.assertEqual(state["state"], "RANGE")
        self.assertTrue(state["range_like"])

    def test_aligned_rising_h1_m15_is_classified_as_trend(self):
        state = strategy._lower_timeframe_regime_state(
            make_rows(80, 3600, trend=True),
            make_rows(120, 900, trend=True),
        )
        self.assertEqual(state["state"], "TREND")
        self.assertEqual(state["direction"], "LONG")

    def test_soft_h4_bias_is_not_enough_when_lower_timeframes_transition(self):
        with patch.object(strategy, "_h4_context", return_value={
            "regime": "BIAS", "bias": "LONG", "strength": "SOFT"
        }), patch.object(strategy, "_lower_timeframe_regime_state", return_value={
            "state": "TRANSITION", "direction": None, "range_like": False
        }):
            signal = strategy._trend_signal([], [], [], rows_are_closed=True)
        self.assertIsNone(signal)

    def test_soft_h4_bias_is_not_enough_when_lower_timeframes_are_range(self):
        with patch.object(strategy, "_h4_context", return_value={
            "regime": "BIAS", "bias": "SHORT", "strength": "SOFT"
        }), patch.object(strategy, "_lower_timeframe_regime_state", return_value={
            "state": "RANGE", "direction": None, "range_like": True
        }):
            signal = strategy._trend_signal([], [], [], rows_are_closed=True)
        self.assertIsNone(signal)


class StructuralStopTests(unittest.TestCase):
    def setUp(self):
        self.m15 = make_rows(25, 900)
        self.signal_time = self.m15[-1]["time"]

    def setup(self, model="TREND_H4_H1_M15", direction="LONG"):
        return {
            "direction": direction,
            "price": 100.0,
            "signal_time": self.signal_time,
            "model": model,
            "h1_level": 97.5 if direction == "LONG" else 102.5,
        }

    def test_signal_candle_is_included_when_fully_closed_at_decision_boundary(self):
        with patch.object(strategy, "_swing_levels", return_value=([97.5], [])):
            sl = strategy.choose_structural_sl(
                [], self.m15, self.setup(), symbol="BTC_USDT"
            )
        self.assertIsNotNone(sl)
        self.assertLess(sl, 97.5)

    def test_future_candles_do_not_change_structural_sl(self):
        future = self.m15 + [{
            "time": self.signal_time + 900,
            "open": 100.0, "high": 150.0, "low": 50.0, "close": 100.0,
        }]
        with patch.object(strategy, "_swing_levels", return_value=([97.5], [])):
            original = strategy.choose_structural_sl(
                [], self.m15, self.setup(), symbol="BTC_USDT"
            )
            with_future = strategy.choose_structural_sl(
                [], future, self.setup(), symbol="BTC_USDT"
            )
        self.assertEqual(original, with_future)

    def test_btc_and_eth_use_identical_structural_sl_rules(self):
        with patch.object(strategy, "_swing_levels", return_value=([97.5], [])):
            trend_btc = strategy.choose_structural_sl(
                [], self.m15, self.setup("TREND_H4_H1_M15"), symbol="BTC_USDT"
            )
            range_btc = strategy.choose_structural_sl(
                [], self.m15, self.setup("RANGE_SUPPORT_PA"), symbol="BTC_USDT"
            )
            trend_eth = strategy.choose_structural_sl(
                [], self.m15, self.setup("TREND_H4_H1_M15"), symbol="ETH_USDT"
            )
        self.assertLess(range_btc, trend_btc)
        self.assertAlmostEqual(trend_eth, trend_btc)

    def test_short_stop_is_above_entry_and_structural_resistance(self):
        with patch.object(strategy, "_swing_levels", return_value=([], [102.5])):
            sl = strategy.choose_structural_sl(
                [], self.m15, self.setup(direction="SHORT"), symbol="ETH_USDT"
            )
        self.assertIsNotNone(sl)
        self.assertGreater(sl, 102.5)
        self.assertGreater(sl, 100.0)


if __name__ == "__main__":
    unittest.main()
