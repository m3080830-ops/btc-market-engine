import unittest

from strategy_test_fixtures import detect_pattern, pattern_fixture


class RemovedLegacySwingFilterTests(unittest.TestCase):
    def test_both_directions_pass_their_m15_pattern_without_variant_c_veto(self):
        for direction in ("LONG","SHORT"):
            with self.subTest(direction=direction):
                setup=detect_pattern(pattern_fixture(direction))
                self.assertEqual(len(setup),1)
                self.assertEqual(setup[0]["direction"],direction)

    def test_signal_is_the_second_break_completion(self):
        for direction in ("LONG","SHORT"):
            setup=detect_pattern(pattern_fixture(direction))[0]
            self.assertEqual(setup["signal_time"],30*900)
            self.assertEqual(setup["pa"][-1],"SECOND_BREAK")


if __name__=="__main__":
    unittest.main()
