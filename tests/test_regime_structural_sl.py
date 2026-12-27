import unittest

import strategy


class CorrectionPivotStopTests(unittest.TestCase):
    def test_long_stop_is_ten_percent_of_pivot_candle_range_below_hl(self):
        setup = {
            "direction": "LONG", "price": 100.0,
            "correction_pivot_price": 99.0,
            "correction_pivot_range": 2.0,
        }
        stop = strategy.choose_structural_sl([], [], setup, "BTC_USDT", entry_price=100.0)
        self.assertAlmostEqual(stop, 98.8)

    def test_short_stop_is_ten_percent_of_pivot_candle_range_above_lh(self):
        setup = {
            "direction": "SHORT", "price": 100.0,
            "correction_pivot_price": 101.0,
            "correction_pivot_range": 2.0,
        }
        stop = strategy.choose_structural_sl([], [], setup, "ETH_USDT", entry_price=100.0)
        self.assertAlmostEqual(stop, 101.2)

    def test_minimum_half_percent_is_kept_for_btc_and_eth(self):
        for symbol in ("BTC_USDT", "ETH_USDT"):
            with self.subTest(symbol=symbol):
                long_setup = {
                    "direction": "LONG", "price": 100.0,
                    "correction_pivot_price": 99.9,
                    "correction_pivot_range": 0.2,
                }
                short_setup = {
                    "direction": "SHORT", "price": 100.0,
                    "correction_pivot_price": 100.1,
                    "correction_pivot_range": 0.2,
                }
                long_sl = strategy.choose_structural_sl(
                    [], [], long_setup, symbol, entry_price=100.0
                )
                short_sl = strategy.choose_structural_sl(
                    [], [], short_setup, symbol, entry_price=100.0
                )
                self.assertAlmostEqual(long_sl, 99.5)
                self.assertAlmostEqual(short_sl, 100.5)

    def test_invalid_or_wrong_side_pivot_is_rejected(self):
        self.assertIsNone(strategy.choose_structural_sl(
            [], [], {"direction": "LONG", "price": 100.0,
                     "correction_pivot_price": 101.0,
                     "correction_pivot_range": 1.0},
            "BTC_USDT", entry_price=100.0
        ))


if __name__ == "__main__":
    unittest.main()
