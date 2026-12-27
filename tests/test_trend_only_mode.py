import unittest
from unittest.mock import patch

import strategy
from strategy_test_fixtures import detect_pattern, pattern_fixture


class M15DoubleBreakOnlyTests(unittest.TestCase):
    def test_only_new_double_break_model_is_produced(self):
        for direction in ("LONG", "SHORT"):
            setup = detect_pattern(pattern_fixture(direction))[0]
            self.assertEqual(setup["model"], "EMA9_EMA18_M15_DOUBLE_BREAK")
            self.assertNotIn("RANGE", setup["model"])

    def test_no_setup_when_any_required_phase_is_missing(self):
        fixture = pattern_fixture("SHORT")
        fixture["rows"][10]["open"] = 102.0
        fixture["rows"][10]["close"] = 102.0
        self.assertEqual(detect_pattern(fixture), [])

    def test_strategy_exports_one_minimum_rr_source(self):
        self.assertEqual(strategy.MIN_RR, 1.0)


if __name__ == "__main__":
    unittest.main()
