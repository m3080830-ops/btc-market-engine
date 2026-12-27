import unittest

import strategy
from strategy_test_fixtures import detect_pattern, pattern_fixture


class M15BodyCrossTests(unittest.TestCase):
    def test_short_body_cross_uses_open_and_close_not_wick(self):
        candle = {"open": 102.0, "high": 105.0, "low": 98.0, "close": 102.0}
        self.assertFalse(strategy._body_crosses(candle, 100.0, "SHORT"))
        candle["close"] = 99.0
        self.assertTrue(strategy._body_crosses(candle, 100.0, "SHORT"))

    def test_long_body_cross_is_mirror_of_short(self):
        short = {"open": 102.0, "high": 103.0, "low": 98.0, "close": 99.0}
        long = {"open": 98.0, "high": 102.0, "low": 97.0, "close": 101.0}
        self.assertTrue(strategy._body_crosses(short, 100.0, "SHORT"))
        self.assertTrue(strategy._body_crosses(long, 100.0, "LONG"))

    def test_first_break_can_complete_over_two_closed_m15_candles(self):
        fixture = pattern_fixture("SHORT")
        events = strategy._cross_events(
            fixture["rows"], fixture["ema9"], fixture["ema18"], "SHORT"
        )
        self.assertIn({"start": 6, "end": 7, "first_line": "EMA9"}, events)

    def test_reclaim_can_complete_over_two_closed_m15_candles(self):
        fixture = pattern_fixture("SHORT")
        events = strategy._cross_events(
            fixture["rows"], fixture["ema9"], fixture["ema18"], "LONG"
        )
        self.assertIn({"start": 9, "end": 10, "first_line": "EMA18"}, events)

    def test_wick_piercing_both_emas_does_not_create_body_cross(self):
        candle = {"open": 102.0, "high": 103.0, "low": 98.0, "close": 101.5}
        self.assertFalse(strategy._body_crosses(candle, 101.0, "SHORT"))
        self.assertFalse(strategy._body_crosses(candle, 100.0, "SHORT"))


if __name__ == "__main__":
    unittest.main()
