import unittest

import main
import strategy


class CorrectionPivotStopTests(unittest.TestCase):
    def test_paper_and_live_share_one_minimum_stop_distance_map(self):
        from mexc_futures_live import MIN_STOP_DISTANCE_PCT_BY_SYMBOL
        self.assertIs(main.MIN_STOP_DISTANCE_PCT_BY_SYMBOL, MIN_STOP_DISTANCE_PCT_BY_SYMBOL)
        self.assertEqual(MIN_STOP_DISTANCE_PCT_BY_SYMBOL, {
            "BTC_USDT": 0.005, "ETH_USDT": 0.005,
        })

    def test_long_stop_is_exactly_ten_percent_of_pivot_range_below_hl(self):
        setup={"direction":"LONG","price":100.0,
               "correction_pivot_price":99.0,"correction_pivot_range":2.0}
        self.assertAlmostEqual(
            strategy.choose_structural_sl([],[],setup,"BTC_USDT",100.0),98.8)

    def test_short_stop_is_exactly_ten_percent_of_pivot_range_above_lh(self):
        setup={"direction":"SHORT","price":100.0,
               "correction_pivot_price":101.0,"correction_pivot_range":2.0}
        self.assertAlmostEqual(
            strategy.choose_structural_sl([],[],setup,"ETH_USDT",100.0),101.2)

    def test_minimum_half_percent_rejects_too_close_pivot_stop_without_moving_it(self):
        for symbol in ("BTC_USDT","ETH_USDT"):
            long={"direction":"LONG","price":100.0,
                  "correction_pivot_price":99.9,"correction_pivot_range":0.2}
            short={"direction":"SHORT","price":100.0,
                   "correction_pivot_price":100.1,"correction_pivot_range":0.2}
            long_sl=strategy.choose_structural_sl([],[],long,symbol,100.0)
            short_sl=strategy.choose_structural_sl([],[],short,symbol,100.0)
            self.assertAlmostEqual(long_sl,99.88)
            self.assertAlmostEqual(short_sl,100.12)
            self.assertFalse(main.passes_minimum_stop_distance(symbol,100.0,long_sl))
            self.assertFalse(main.passes_minimum_stop_distance(symbol,100.0,short_sl))

    def test_exact_half_percent_is_accepted_by_the_separate_minimum_guard(self):
        for symbol in ("BTC_USDT","ETH_USDT"):
            long={"direction":"LONG","price":100.0,
                  "correction_pivot_price":99.7,"correction_pivot_range":2.0}
            short={"direction":"SHORT","price":100.0,
                   "correction_pivot_price":100.3,"correction_pivot_range":2.0}
            long_sl=strategy.choose_structural_sl([],[],long,symbol,100.0)
            short_sl=strategy.choose_structural_sl([],[],short,symbol,100.0)
            self.assertAlmostEqual(long_sl,99.5)
            self.assertAlmostEqual(short_sl,100.5)
            self.assertTrue(main.passes_minimum_stop_distance(symbol,100.0,long_sl))
            self.assertTrue(main.passes_minimum_stop_distance(symbol,100.0,short_sl))

    def test_wrong_side_pivot_stop_is_rejected_relative_to_actual_entry(self):
        long={"direction":"LONG","price":100.0,
              "correction_pivot_price":101.0,"correction_pivot_range":1.0}
        short={"direction":"SHORT","price":100.0,
               "correction_pivot_price":99.0,"correction_pivot_range":1.0}
        self.assertIsNone(strategy.choose_structural_sl([],[],long,"BTC_USDT",100.0))
        self.assertIsNone(strategy.choose_structural_sl([],[],short,"BTC_USDT",100.0))


if __name__=="__main__":
    unittest.main()
