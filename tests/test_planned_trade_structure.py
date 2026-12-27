import unittest
from unittest.mock import patch

import strategy
from strategy_test_fixtures import UnreadableRows


class PlannedM15TargetTests(unittest.TestCase):
    def candles(self, count=32):
        return [
            {"time": i * 900, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.0}
            for i in range(count)
        ]

    def test_long_uses_nearest_confirmed_m15_pivot_that_reaches_one_r(self):
        pivots = [
            {"price": 108.0, "time": 10 * 900},
            {"price": 112.0, "time": 12 * 900},
            {"price": 130.0, "time": 15 * 900},
        ]
        with patch.object(strategy, "_confirmed_pivots", return_value=pivots):
            plan = strategy.planned_trade(
                UnreadableRows(), self.candles(),
                {"direction": "LONG", "signal_time": 30 * 900},
                100.0, 90.0
            )
        self.assertEqual(plan["target"], 112.0)
        self.assertEqual(plan["target_tf"], "M15")
        self.assertAlmostEqual(plan["rr"], 1.2)

    def test_short_uses_nearest_confirmed_m15_support_that_reaches_one_r(self):
        pivots = [
            {"price": 92.0, "time": 10 * 900},
            {"price": 88.0, "time": 12 * 900},
            {"price": 70.0, "time": 15 * 900},
        ]
        with patch.object(strategy, "_confirmed_pivots", return_value=pivots):
            plan = strategy.planned_trade(
                UnreadableRows(), self.candles(),
                {"direction": "SHORT", "signal_time": 30 * 900},
                100.0, 110.0
            )
        self.assertEqual(plan["target"], 88.0)
        self.assertEqual(plan["target_tf"], "M15")
        self.assertAlmostEqual(plan["rr"], 1.2)

    def test_no_confirmed_m15_level_at_one_r_rejects_setup(self):
        with patch.object(strategy, "_confirmed_pivots", return_value=[
            {"price": 108.0, "time": 10 * 900}
        ]):
            plan = strategy.planned_trade(
                UnreadableRows(), self.candles(),
                {"direction": "LONG", "signal_time": 30 * 900},
                100.0, 90.0
            )
        self.assertIsNone(plan)

    def test_zero_risk_and_invalid_direction_are_rejected(self):
        self.assertIsNone(strategy.planned_trade(
            [], self.candles(), {"direction": "LONG", "signal_time": 30 * 900},
            100.0, 100.0
        ))
        self.assertIsNone(strategy.planned_trade(
            [], self.candles(), {"direction": "SIDEWAYS", "signal_time": 30 * 900},
            100.0, 90.0
        ))


if __name__ == "__main__":
    unittest.main()
