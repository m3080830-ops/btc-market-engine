import unittest
from unittest.mock import patch

import strategy


def candles(count=30, step=900, base=100.0):
    return [
        {"time": i * step, "open": base, "high": base + 1.0,
         "low": base - 1.0, "close": base}
        for i in range(count)
    ]


class SymmetryAndLookaheadTests(unittest.TestCase):
    def test_fast_ema_gap_is_exactly_mirrored(self):
        long_candle = {"open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0}
        short_candle = {"open": 100.0, "high": 101.0, "low": 98.0, "close": 99.0}
        self.assertTrue(strategy._m15_fast_ema_confirms(long_candle, "LONG", 100.2, 100.0))
        self.assertTrue(strategy._m15_fast_ema_confirms(short_candle, "SHORT", 99.8, 100.0))
        self.assertFalse(strategy._m15_fast_ema_confirms(long_candle, "LONG", 100.01, 100.0))
        self.assertFalse(strategy._m15_fast_ema_confirms(short_candle, "SHORT", 99.99, 100.0))

    def test_m15_trigger_rejects_intertwined_fast_emas_for_both_directions(self):
        for direction in ("LONG", "SHORT"):
            rows = candles(6)
            rows[-1]["close"] = 101.0 if direction == "LONG" else 99.0
            e9 = [100.0] * 6
            e18 = [100.0] * 6
            with patch.object(strategy, "_ema_state", return_value=(
                e9, e18, [100.0] * 6, [100.0] * 6, [1.0] * 6
            )), patch.object(strategy, "price_action", return_value={"ok": True, "signals": ["TEST"]}):
                trigger = strategy._m15_trigger(rows, direction, 0, max_bars=4)
            self.assertIsNone(trigger, direction)

    def test_structural_sl_future_rows_do_not_change_either_direction(self):
        rows = candles(25)
        for direction in ("LONG", "SHORT"):
            setup = {
                "direction": direction, "price": 100.0, "signal_time": rows[-1]["time"],
                "model": "TREND_H4_H1_M15",
                "h1_level": 97.0 if direction == "LONG" else 103.0,
            }
            future = rows + [{
                "time": rows[-1]["time"] + 900, "open": 100.0,
                "high": 150.0, "low": 50.0, "close": 100.0,
            }]
            with patch.object(strategy, "_swing_levels", return_value=(
                ([97.0], []) if direction == "LONG" else ([], [103.0])
            )):
                before = strategy.choose_structural_sl([], rows, setup, "BTC_USDT")
                after = strategy.choose_structural_sl([], future, setup, "BTC_USDT")
            self.assertEqual(before, after)
            self.assertIsNotNone(before)

    def test_structural_sl_and_planned_trade_enforce_one_r_symmetrically(self):
        rows = candles(30)
        # Supply a confirmed target beyond 1R and verify the stop distance
        # used by planned_trade is exactly the entry-to-initial-SL distance.
        for direction in ("LONG", "SHORT"):
            setup = {
                "direction": direction, "price": 100.0, "signal_time": rows[-1]["time"],
                "model": "TREND_H4_H1_M15",
            }
            sl = 99.0 if direction == "LONG" else 101.0
            target_rows = rows + [
                {"time": rows[-1]["time"] + 900, "open": 100.0,
                 "high": 103.0 if direction == "LONG" else 101.0,
                 "low": 99.0 if direction == "LONG" else 97.0, "close": 100.0}
            ]
            swings = (([], [102.0]), ([98.0], []))
            with patch.object(strategy, "_swing_levels", side_effect=swings):
                plan = strategy.planned_trade([], target_rows, setup, 100.0, sl)
            self.assertIsNotNone(plan, direction)
            self.assertGreaterEqual(plan["rr"], strategy.MIN_RR)
            self.assertAlmostEqual(plan["rr"], abs(plan["target"] - 100.0) / abs(100.0 - sl))


if __name__ == "__main__":
    unittest.main()
