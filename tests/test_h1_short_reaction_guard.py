import unittest
from unittest.mock import patch

import strategy
from strategy_test_fixtures import UnreadableRows, detect_pattern, pattern_fixture


class HigherTimeframeRemovalTests(unittest.TestCase):
    def test_strategy_ignores_all_higher_timeframe_arguments(self):
        fixture = pattern_fixture("SHORT")
        def ema_for_period(_values, period):
            return fixture["ema9"] if period == 9 else fixture["ema18"]
        def pivots_for_side(_rows, side):
            return fixture["high_pivots"] if side == "high" else fixture["low_pivots"]
        with patch.object(strategy, "_ema", side_effect=ema_for_period), patch.object(
            strategy, "_confirmed_pivots", side_effect=pivots_for_side
        ):
            setup = strategy.find_latest_setup(
                UnreadableRows(), UnreadableRows(), fixture["rows"],
                UnreadableRows(), as_of_ts=31 * 900 + 900
            )
        self.assertIsNotNone(setup)
        self.assertEqual(setup["direction"], "SHORT")
        self.assertEqual(setup["model"], "EMA9_EMA18_M15_DOUBLE_BREAK")

    def test_neutral_or_opposing_h1_cannot_veto_m15_setup(self):
        setup = detect_pattern(pattern_fixture("LONG"))[0]
        self.assertEqual(setup["direction"], "LONG")
        self.assertNotIn("h1_bias", setup)
        self.assertNotIn("h4_bias", setup)
        self.assertNotIn("d1_bias", setup)


if __name__ == "__main__":
    unittest.main()
