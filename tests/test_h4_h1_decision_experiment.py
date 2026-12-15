import unittest
from unittest.mock import patch
import strategy


def candles(count, step, start=0, base=100.0, drift=0.2):
    rows = []
    for i in range(count):
        close = base + drift * i
        op = close - drift * 0.25
        rows.append({
            "time": start + i * step,
            "open": op,
            "high": max(op, close) + 0.4,
            "low": min(op, close) - 0.4,
            "close": close,
        })
    return rows


def mirror(rows, axis=300.0):
    return [{
        **row,
        "open": axis - row["open"],
        "close": axis - row["close"],
        "high": axis - row["low"],
        "low": axis - row["high"],
    } for row in rows]


class H4H1DecisionTests(unittest.TestCase):
    def test_h1_structure_confirmation_is_long_short_symmetric(self):
        rising = candles(70, 3600, drift=0.25)
        falling = mirror(rising)
        self.assertEqual(
            strategy._h1_structure_confirms(rising, "LONG"),
            strategy._h1_structure_confirms(falling, "SHORT"),
        )

    def test_h1_signal_uses_only_closed_h1_candles(self):
        h1 = candles(62, 3600, drift=0.2)
        decision_time = h1[-1]["time"] + 3600
        h4 = candles(130, 14400, drift=0.5)
        with patch.object(strategy, "_h4_context", return_value={
            "regime": "TREND", "bias": "LONG", "strength": "STRONG"
        }), patch.object(strategy, "_h1_structure_confirms", return_value=True), \
             patch.object(strategy, "_h1_counter_reaction_veto", return_value=False), \
             patch.object(strategy, "_h1_reaction", side_effect=lambda rows, direction: {
                 "signal_time": rows[-1]["time"], "direction": direction,
                 "price": rows[-1]["close"], "pa": ["IMPULSE"],
                 "level": rows[-1]["close"] - 0.5,
             }), patch.object(strategy, "_d1_ema50_conflict", return_value=False):
            result = strategy.find_latest_setup_h1(h4, h1, [], [], as_of_ts=decision_time)
            self.assertIsNotNone(result)
            self.assertEqual(result["signal_time"], h1[-1]["time"])
            self.assertEqual(result["signal_timeframe_seconds"], 3600)

            future = dict(h1[-1])
            future["time"] = decision_time
            future["close"] = 1e9
            with_future = h1 + [future]
            result_with_future = strategy.find_latest_setup_h1(
                h4, with_future, [], [], as_of_ts=decision_time
            )
            self.assertEqual(result, result_with_future)

            # A minute before the H1 boundary cannot emit a signal for that bar.
            self.assertIsNone(strategy.find_latest_setup_h1(
                h4, with_future, [], [], as_of_ts=decision_time - 60
            ))

    def test_build_entry_h1_uses_first_m1_open_after_h1_close(self):
        setup = {"signal_time": 3600, "signal_timeframe_seconds": 3600,
                 "model": "TREND_H4_H1"}
        rows = [
            {"time": 7199, "open": 100.0},
            {"time": 7200, "open": 101.25},
            {"time": 7260, "open": 102.0},
        ]
        entry = strategy.build_entry(setup, rows)
        self.assertEqual(entry, {
            "time": 7200, "price": 101.25, "entry_mode": "NEXT_BAR_OPEN"
        })

    def test_planned_trade_h1_boundary_includes_only_completed_levels(self):
        setup = {"signal_time": 36000, "signal_timeframe_seconds": 3600,
                 "direction": "LONG"}
        m15 = candles(48, 900)
        h1 = candles(12, 3600)
        seen = []

        def levels(rows, lookback=50):
            seen.append([row["time"] for row in rows])
            return [], [102.0]

        with patch.object(strategy, "_swing_levels", side_effect=levels):
            plan = strategy.planned_trade(h1, m15, setup, 100.0, 99.0)
        self.assertIsNotNone(plan)
        self.assertTrue(all(max(times) < 39600 for times in seen))
        self.assertEqual(plan["rr"], 2.0)

    def test_choose_structural_sl_uses_h1_close_boundary(self):
        setup = {"signal_time": 36000, "signal_timeframe_seconds": 3600,
                 "direction": "LONG", "price": 100.0, "model": "TREND_H4_H1"}
        m15 = candles(48, 900, drift=0.01)
        h1 = candles(12, 3600, drift=0.1)
        original = strategy._closed_at
        cutoffs = []

        def capture(rows, timeframe_seconds, as_of_ts):
            cutoffs.append((timeframe_seconds, as_of_ts))
            return original(rows, timeframe_seconds, as_of_ts)

        with patch.object(strategy, "_closed_at", side_effect=capture), \
             patch.object(strategy, "_atr", return_value=[1.0] * 24), \
             patch.object(strategy, "_swing_levels", return_value=([98.5], [])):
            strategy.choose_structural_sl(h1, m15, setup, symbol="BTC_USDT")
        self.assertIn((900, 39600), cutoffs)
        self.assertIn((3600, 39600), cutoffs)


if __name__ == "__main__":
    unittest.main()
