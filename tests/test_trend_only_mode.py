import unittest
from unittest.mock import patch

import strategy


def candles(count, step, start=0):
    return [
        {
            "time": start + i * step,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
        }
        for i in range(count)
    ]


class TrendOnlyModeTests(unittest.TestCase):
    def setUp(self):
        self.h4 = candles(160, 14400)
        self.h1 = candles(160, 3600)
        self.m15 = candles(140, 900)
        self.as_of = self.m15[-1]["time"] + 900

    def test_latest_setup_never_falls_back_to_range(self):
        with patch.object(strategy, "_trend_signal", return_value=None), \
             patch.object(strategy, "_range_signal") as range_signal:
            result = strategy.find_latest_setup(
                self.h4, self.h1, self.m15, [], as_of_ts=self.as_of
            )
        self.assertIsNone(result)
        range_signal.assert_not_called()

    def test_historical_replay_never_evaluates_or_emits_range(self):
        with patch.object(strategy, "_trend_signal", return_value=None), \
             patch.object(strategy, "_range_signal") as range_signal:
            result = strategy.find_historical_setups(
                self.h4, self.h1, self.m15, []
            )
        self.assertEqual(result, [])
        range_signal.assert_not_called()

    def test_latest_setup_rejects_non_trend_model_even_if_returned_by_signal(self):
        non_trend = {
            "model": "RANGE_SUPPORT_PA",
            "direction": "LONG",
            "signal_time": self.m15[-1]["time"],
        }
        with patch.object(strategy, "_trend_signal", return_value=non_trend), \
             patch.object(strategy, "_variant_c_allows", return_value=True), \
             patch.object(strategy, "_trend_existing_structure_allows", return_value=True):
            result = strategy.find_latest_setup(
                self.h4, self.h1, self.m15, [], as_of_ts=self.as_of
            )
        self.assertIsNone(result)

    def test_historical_replay_rejects_non_trend_model(self):
        non_trend = {
            "model": "RANGE_RESISTANCE_PA",
            "direction": "SHORT",
            "signal_time": self.m15[119]["time"],
        }
        with patch.object(strategy, "_trend_signal", return_value=non_trend), \
             patch.object(strategy, "_variant_c_allows", return_value=True), \
             patch.object(strategy, "_trend_existing_structure_allows", return_value=True), \
             patch.object(strategy, "_range_signal") as range_signal:
            result = strategy.find_historical_setups(
                self.h4, self.h1, self.m15, []
            )
        self.assertEqual(result, [])
        range_signal.assert_not_called()

    def test_valid_trend_setup_remains_available(self):
        trend = {
            "model": "TREND_H4_H1_M15",
            "direction": "LONG",
            "signal_time": self.m15[-1]["time"],
        }
        with patch.object(strategy, "_trend_signal", return_value=trend), \
             patch.object(strategy, "_variant_c_allows", return_value=True), \
             patch.object(strategy, "_trend_existing_structure_allows", return_value=True):
            result = strategy.find_latest_setup(
                self.h4, self.h1, self.m15, [], as_of_ts=self.as_of
            )
        self.assertEqual(result, trend)


if __name__ == "__main__":
    unittest.main()
