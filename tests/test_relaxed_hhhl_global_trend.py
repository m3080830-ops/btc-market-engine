import unittest

from strategy_test_fixtures import detect_pattern, pattern_fixture


class ConfirmedM15StructureTests(unittest.TestCase):
    def test_short_requires_lower_correction_high_than_reference_peak(self):
        setup = detect_pattern(pattern_fixture("SHORT"))[0]
        self.assertLess(
            setup["correction_pivot_price"], setup["reference_pivot_price"]
        )
        self.assertIn("LH", setup["pa"])

    def test_long_requires_higher_correction_low_than_reference_trough(self):
        setup = detect_pattern(pattern_fixture("LONG"))[0]
        self.assertGreater(
            setup["correction_pivot_price"], setup["reference_pivot_price"]
        )
        self.assertIn("HL", setup["pa"])

    def test_correction_pivot_is_confirmed_before_second_break_starts(self):
        for direction in ("LONG", "SHORT"):
            setup = detect_pattern(pattern_fixture(direction))[0]
            self.assertLess(
                setup["correction_pivot_confirmed_time"],
                setup["second_break_start_time"] + 900,
            )
            self.assertLessEqual(
                setup["correction_pivot_time"],
                setup["correction_pivot_confirmed_time"],
            )


if __name__ == "__main__":
    unittest.main()
