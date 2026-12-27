import unittest

import strategy


class CorrectionPivotStopTests(unittest.TestCase):
    def test_long_stop_is_ten_percent_of_pivot_range_below_hl(self):
        setup={"direction":"LONG","price":100.0,
               "correction_pivot_price":99.0,"correction_pivot_range":2.0}
        self.assertAlmostEqual(
            strategy.choose_structural_sl([],[],setup,"BTC_USDT",100.0),98.8)

    def test_short_stop_is_ten_percent_of_pivot_range_above_lh(self):
        setup={"direction":"SHORT","price":100.0,
               "correction_pivot_price":101.0,"correction_pivot_range":2.0}
        self.assertAlmostEqual(
            strategy.choose_structural_sl([],[],setup,"ETH_USDT",100.0),101.2)

    def test_btc_and_eth_minimum_stop_distance_is_half_percent(self):
        for symbol in ("BTC_USDT","ETH_USDT"):
            long={"direction":"LONG","price":100.0,
                  "correction_pivot_price":99.9,"correction_pivot_range":0.2}
            short={"direction":"SHORT","price":100.0,
                   "correction_pivot_price":100.1,"correction_pivot_range":0.2}
            self.assertAlmostEqual(
                strategy.choose_structural_sl([],[],long,symbol,100.0),99.5)
            self.assertAlmostEqual(
                strategy.choose_structural_sl([],[],short,symbol,100.0),100.5)

    def test_wrong_side_pivot_is_rejected(self):
        setup={"direction":"LONG","price":100.0,
               "correction_pivot_price":101.0,"correction_pivot_range":1.0}
        self.assertIsNone(strategy.choose_structural_sl([],[],setup,"BTC_USDT",100.0))


if __name__=="__main__":
    unittest.main()
