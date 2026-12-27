import unittest
from unittest.mock import patch

import strategy
from strategy_test_fixtures import detect_pattern, pattern_fixture


class M15M1NoLookaheadTests(unittest.TestCase):
    def _latest(self, fixture, boundary):
        def ema_for_period(_values, period):
            return fixture["ema9"] if period == 9 else fixture["ema18"]
        def pivots_for_side(_rows, side):
            return fixture["high_pivots"] if side == "high" else fixture["low_pivots"]
        with patch.object(strategy, "_ema", side_effect=ema_for_period), patch.object(
            strategy, "_confirmed_pivots", side_effect=pivots_for_side
        ):
            return strategy.find_latest_setup([], [], fixture["rows"], [], as_of_ts=boundary)

    def test_latest_setup_is_invisible_before_signal_candle_closes(self):
        fixture = pattern_fixture("SHORT")
        self.assertIsNone(self._latest(fixture, 16 * 900 + 899))

    def test_latest_setup_appears_at_closed_m15_boundary(self):
        fixture = pattern_fixture("SHORT")
        result = self._latest(fixture, 16 * 900 + 900)
        self.assertIsNotNone(result)
        self.assertEqual(result["signal_time"], 16 * 900)

    def test_future_candle_does_not_change_setup_at_earlier_boundary(self):
        fixture = pattern_fixture("LONG")
        baseline = self._latest(fixture, 16 * 900 + 900)
        extra = dict(fixture["rows"][-1])
        extra["time"] += 900
        extra.update(open=1.0, high=999.0, low=0.1, close=1.0)
        extended = dict(fixture)
        extended["rows"] = fixture["rows"] + [extra]
        after = self._latest(extended, 16 * 900 + 900)
        self.assertEqual(baseline, after)

    def test_entry_is_first_m1_open_at_or_after_signal_close(self):
        setup = {"signal_time": 16 * 900, "direction": "SHORT"}
        m1 = [
            {"time": 16 * 900 + 900, "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5},
            {"time": 16 * 900 + 960, "open": 99.5, "high": 100.0, "low": 99.0, "close": 99.8},
        ]
        entry = strategy.build_entry(setup, m1)
        self.assertEqual(entry["time"], 16 * 900 + 900)
        self.assertEqual(entry["price"], 99.0)

    def test_entry_rejects_missing_m1_intervals_instead_of_chasing_late(self):
        setup = {"signal_time": 16 * 900, "direction": "SHORT"}
        m1 = [{
            "time": 16 * 900 + 1020,
            "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5,
        }]
        self.assertIsNone(strategy.build_entry(setup, m1))


if __name__ == "__main__":
    unittest.main()
