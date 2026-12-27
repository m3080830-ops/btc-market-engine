import unittest

import main


class ConfirmedM1TrailingTests(unittest.TestCase):
    def candles(self):
        rows = []
        lows = [99.0, 98.0, 97.0, 90.0, 96.0, 95.0, 94.0]
        highs = [101.0, 102.0, 103.0, 104.0, 103.0, 102.0, 101.0]
        for i, (low, high) in enumerate(zip(lows, highs)):
            rows.append({
                "time": i * 60,
                "open": 100.0,
                "high": high,
                "low": low,
                "close": 100.0,
                "vol": 1.0,
            })
        return rows

    def test_swing_is_not_confirmed_at_open_of_second_right_candle(self):
        lows, highs = main.confirmed_m1_swings(self.candles())
        pivot = next(item for item in lows if item["price"] == 90.0)
        # Pivot candle is index 3. Second right candle is index 5 and closes
        # at timestamp 6*60, not at its opening timestamp 5*60.
        self.assertEqual(pivot["confirmed_at"], 6 * 60)
        self.assertGreater(pivot["confirmed_at"], 5 * 60)
        self.assertEqual(main.M1_SWING_LEFT, 2)
        self.assertEqual(main.M1_SWING_RIGHT, 2)

    def test_last_forming_candle_is_not_used_to_confirm_swing(self):
        rows = self.candles()
        # The last row is treated as the currently forming candle and excluded.
        rows[-1]["low"] = 1.0
        lows, _ = main.confirmed_m1_swings(rows)
        pivot = next(item for item in lows if item["price"] == 90.0)
        self.assertEqual(pivot["confirmed_at"], 6 * 60)

    def test_protection_and_trailing_activation_thresholds_remain_distinct(self):
        self.assertEqual(main.SL_PROTECT_ACTIVATION_R, 0.5)
        self.assertEqual(main.SL_PROTECT_LOCK_R, -0.5)
        self.assertEqual(main.TRAIL_ACTIVATION_R, 0.7)


if __name__ == "__main__":
    unittest.main()
