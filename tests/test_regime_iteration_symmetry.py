import unittest

import strategy
from strategy_test_fixtures import detect_pattern, pattern_fixture


class SymmetryAndSlopeTests(unittest.TestCase):
    def test_short_and_long_patterns_are_mirrored(self):
        short = detect_pattern(pattern_fixture("SHORT"))
        long = detect_pattern(pattern_fixture("LONG"))
        self.assertEqual(len(short), 1)
        self.assertEqual(len(long), 1)
        self.assertEqual(short[0]["direction"], "SHORT")
        self.assertEqual(long[0]["direction"], "LONG")
        self.assertEqual(short[0]["signal_time"], long[0]["signal_time"])

    def test_flat_ema_slope_is_allowed_in_both_directions(self):
        self.assertEqual(len(detect_pattern(pattern_fixture("SHORT", True))), 1)
        self.assertEqual(len(detect_pattern(pattern_fixture("LONG", True))), 1)

    def test_adverse_ema_slope_rejects_both_directions(self):
        self.assertEqual(detect_pattern(pattern_fixture("SHORT", False)), [])
        self.assertEqual(detect_pattern(pattern_fixture("LONG", False)), [])

    def test_ema9_ema18_crossing_is_strictly_body_based(self):
        candle = {"open": 105.0, "high": 110.0, "low": 90.0, "close": 99.0}
        self.assertTrue(strategy._body_crosses(candle, 100.0, "SHORT"))
        candle["close"] = 101.0
        self.assertFalse(strategy._body_crosses(candle, 100.0, "SHORT"))


if __name__ == "__main__":
    unittest.main()
