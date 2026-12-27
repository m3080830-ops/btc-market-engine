import unittest

from strategy_test_fixtures import detect_pattern, pattern_fixture


class ConfirmedM15StructureTests(unittest.TestCase):
    def test_short_correction_is_lower_high(self):
        setup=detect_pattern(pattern_fixture("SHORT"))[0]
        self.assertLess(setup["correction_pivot_price"],setup["reference_pivot_price"])
        self.assertIn("LH",setup["pa"])

    def test_long_correction_is_higher_low(self):
        setup=detect_pattern(pattern_fixture("LONG"))[0]
        self.assertGreater(setup["correction_pivot_price"],setup["reference_pivot_price"])
        self.assertIn("HL",setup["pa"])

    def test_correction_is_confirmed_before_second_break(self):
        for direction in ("LONG","SHORT"):
            setup=detect_pattern(pattern_fixture(direction))[0]
            self.assertLessEqual(
                setup["correction_pivot_confirmed_time"],
                setup["second_break_start_time"])


if __name__=="__main__":
    unittest.main()
