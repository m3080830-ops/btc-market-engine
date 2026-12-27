import unittest

import strategy


class SymmetricPivotStopTests(unittest.TestCase):
    def test_long_short_sl_formula_is_mirror_symmetric(self):
        long_setup = {
            "direction": "LONG", "price": 100.0,
            "correction_pivot_price": 97.0,
            "correction_pivot_range": 2.0,
        }
        short_setup = {
            "direction": "SHORT", "price": 100.0,
            "correction_pivot_price": 103.0,
            "correction_pivot_range": 2.0,
        }
        long_sl = strategy.choose_structural_sl([], [], long_setup, "BTC_USDT", 100.0)
        short_sl = strategy.choose_structural_sl([], [], short_setup, "BTC_USDT", 100.0)
        self.assertAlmostEqual(100.0 - long_sl, short_sl - 100.0)
        self.assertAlmostEqual(long_sl, 96.8)
        self.assertAlmostEqual(short_sl, 103.2)

    def test_rr_is_distance_from_actual_entry_to_initial_stop(self):
        for direction, pivot, expected in (("LONG", 97.0, 96.8), ("SHORT", 103.0, 103.2)):
            setup = {
                "direction": direction, "price": 100.0,
                "correction_pivot_price": pivot,
                "correction_pivot_range": 2.0,
            }
            stop = strategy.choose_structural_sl([], [], setup, "ETH_USDT", 100.0)
            self.assertAlmostEqual(stop, expected)
            self.assertAlmostEqual(abs(100.0 - stop), abs(expected - 100.0))


if __name__ == "__main__":
    unittest.main()
