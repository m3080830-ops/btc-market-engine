import unittest
from unittest.mock import patch

import strategy
from tools import h4_h1_m1_m5_management_experiment as experiment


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


class H1ContinuationTests(unittest.TestCase):
    def test_h1_continuation_breakout_is_long_short_symmetric(self):
        rows = candles(70, 3600, drift=0.05)
        prior_close = rows[-1]["close"]
        rows[-1] = {
            "time": rows[-1]["time"],
            "open": prior_close + 0.05,
            "close": prior_close + 0.6,
            "high": prior_close + 0.7,
            "low": prior_close - 0.05,
        }
        long_result = strategy._h1_continuation_reaction(rows, "LONG")
        short_result = strategy._h1_continuation_reaction(mirror(rows), "SHORT")
        self.assertIsNotNone(long_result)
        self.assertIsNotNone(short_result)
        self.assertEqual(long_result["level_type"], short_result["level_type"])
        self.assertEqual(long_result["pa"], short_result["pa"])

    def test_h1_continuation_requires_closed_signal_candle(self):
        rows = candles(70, 3600, drift=0.3)
        decision = rows[-1]["time"] + 3600
        with patch.object(strategy, "_h4_context", return_value={
            "regime": "TREND", "bias": "LONG", "strength": "STRONG"
        }), patch.object(strategy, "_h1_structure_confirms", return_value=True), \
             patch.object(strategy, "_h1_counter_reaction_veto", return_value=False), \
             patch.object(strategy, "_h1_reaction", return_value=None), \
             patch.object(strategy, "_h1_continuation_reaction", return_value={
                 "signal_time": rows[-1]["time"], "direction": "LONG",
                 "price": rows[-1]["close"], "level": rows[-2]["high"],
                 "pa": ["IMPULSE"],
             }), patch.object(strategy, "_d1_ema50_conflict", return_value=False):
            result = strategy.find_latest_setup_h1([], rows, [], [], as_of_ts=decision)
            self.assertIsNotNone(result)
            self.assertEqual(result["signal_timeframe_seconds"], 3600)
            self.assertIsNone(strategy.find_latest_setup_h1(
                [], rows, [], [], as_of_ts=decision - 60
            ))


class M5ManagementTests(unittest.TestCase):
    def setUp(self):
        self.original_end = experiment.runner.END
        self.original_constants = (
            experiment.runner.SL_PROTECT_ACTIVATION_R,
            experiment.runner.TRAIL_ACTIVATION_R,
        )
        experiment.runner.SL_PROTECT_ACTIVATION_R = 99.0
        experiment.runner.TRAIL_ACTIVATION_R = 99.0

    def tearDown(self):
        experiment.runner.END = self.original_end
        (experiment.runner.SL_PROTECT_ACTIVATION_R,
         experiment.runner.TRAIL_ACTIVATION_R) = self.original_constants

    def _trade(self, direction="LONG", entry=100.0, sl=99.0):
        return {
            "symbol": "BTC_USDT",
            "setup_model": "TREND_H4_H1",
            "min_sl_pct_applied": 0.005,
            "direction": direction,
            "signal_time_utc": experiment.runner.iso(3600),
            "entry_time_utc": experiment.runner.iso(3600),
            "entry": entry,
            "initial_sl": sl,
            "planned_target_R": 1.5,
        }

    def test_m5_aggregation_requires_five_contiguous_closed_m1_bars(self):
        rows = candles(5, 60, start=3600)
        aggregate = experiment.aggregate_m1_to_m5(rows)
        self.assertEqual(len(aggregate), 1)
        self.assertEqual(aggregate[0]["time"], 3600)
        self.assertEqual(aggregate[0]["open"], rows[0]["open"])
        self.assertEqual(aggregate[0]["close"], rows[-1]["close"])
        self.assertEqual(len(experiment.aggregate_m1_to_m5(rows[:4])), 0)

    def test_m5_stop_is_effective_only_after_complete_five_minute_bar(self):
        rows = [
            {"time": 3600, "open": 100.0, "high": 100.2, "low": 98.8, "close": 99.5},
            {"time": 3660, "open": 99.5, "high": 99.8, "low": 99.1, "close": 99.4},
            {"time": 3720, "open": 99.4, "high": 99.7, "low": 99.2, "close": 99.5},
            {"time": 3780, "open": 99.5, "high": 99.8, "low": 99.3, "close": 99.6},
            {"time": 3840, "open": 99.6, "high": 99.9, "low": 99.4, "close": 99.7},
        ]
        experiment.runner.END = 3900
        trade = self._trade()
        m1 = experiment.replay_fixed_entry(trade, rows, 60)
        m5 = experiment.replay_fixed_entry(trade, rows, 300)
        self.assertEqual(m1["exit_time_utc"], experiment.runner.iso(3660))
        self.assertEqual(m5["exit_time_utc"], experiment.runner.iso(3900))
        self.assertEqual(m1["exit_reason"], "SL")
        self.assertEqual(m5["exit_reason"], "SL")

    def test_m5_does_not_consume_incomplete_trailing_bar_at_period_end(self):
        rows = [
            {"time": 3600, "open": 100.0, "high": 100.2, "low": 99.5, "close": 100.0},
            {"time": 3660, "open": 100.0, "high": 100.2, "low": 99.5, "close": 100.0},
            {"time": 3720, "open": 100.0, "high": 100.2, "low": 99.5, "close": 100.0},
            {"time": 3780, "open": 100.0, "high": 100.2, "low": 99.5, "close": 100.0},
        ]
        experiment.runner.END = 3840
        self.assertIsNone(experiment.replay_fixed_entry(self._trade(), rows, 300))

    def test_trailing_updates_only_at_the_selected_completed_bar_boundary(self):
        experiment.runner.SL_PROTECT_ACTIVATION_R = 0.5
        experiment.runner.TRAIL_ACTIVATION_R = 0.7
        long_position = {
            "direction": "LONG", "entry": 100.0, "initial_sl": 99.0,
            "active_sl": 99.0, "max_R": 0.0, "min_R": 0.0,
            "trail_time": None, "trail_price": None,
        }
        short_position = {
            "direction": "SHORT", "entry": 100.0, "initial_sl": 101.0,
            "active_sl": 101.0, "max_R": 0.0, "min_R": 0.0,
            "trail_time": None, "trail_price": None,
        }
        long_bar = {
            "time": 3600, "open": 100.0, "high": 101.1,
            "low": 99.5, "close": 100.5,
        }
        short_bar = {
            "time": 3600, "open": 100.0, "high": 100.5,
            "low": 98.9, "close": 99.5,
        }
        long_pivots = [{"confirmed_at": 3540, "price": 99.8}]
        short_pivots = [{"confirmed_at": 3540, "price": 100.2}]

        experiment.update_position_after_management_bar(
            long_position, long_bar, long_pivots, [], 60
        )
        experiment.update_position_after_management_bar(
            short_position, short_bar, [], short_pivots, 60
        )
        self.assertAlmostEqual(long_position["active_sl"], 99.8)
        self.assertAlmostEqual(short_position["active_sl"], 100.2)
        self.assertEqual(long_position["trail_time"], 3660)
        self.assertEqual(short_position["trail_time"], 3660)

        long_position["active_sl"] = 99.0
        long_position["max_R"] = 0.0
        long_position["trail_time"] = None
        short_position["active_sl"] = 101.0
        short_position["max_R"] = 0.0
        short_position["trail_time"] = None
        long_m5_pivots = [{"confirmed_at": 3300, "price": 99.8}]
        short_m5_pivots = [{"confirmed_at": 3300, "price": 100.2}]
        experiment.update_position_after_management_bar(
            long_position, long_bar, long_m5_pivots, [], 300
        )
        experiment.update_position_after_management_bar(
            short_position, short_bar, [], short_m5_pivots, 300
        )
        self.assertAlmostEqual(long_position["active_sl"], 99.8)
        self.assertAlmostEqual(short_position["active_sl"], 100.2)
        self.assertEqual(long_position["trail_time"], 3900)
        self.assertEqual(short_position["trail_time"], 3900)

    def test_m5_stop_logic_is_mirrored_for_long_and_short(self):
        long_rows = [
            {"time": 3600, "open": 100.0, "high": 100.2, "low": 98.8, "close": 99.5},
            {"time": 3660, "open": 99.5, "high": 99.8, "low": 99.1, "close": 99.4},
            {"time": 3720, "open": 99.4, "high": 99.7, "low": 99.2, "close": 99.5},
            {"time": 3780, "open": 99.5, "high": 99.8, "low": 99.3, "close": 99.6},
            {"time": 3840, "open": 99.6, "high": 99.9, "low": 99.4, "close": 99.7},
        ]
        short_rows = mirror(long_rows, axis=200.0)
        experiment.runner.END = 3900
        long_result = experiment.replay_fixed_entry(self._trade("LONG", 100.0, 99.0), long_rows, 300)
        short_result = experiment.replay_fixed_entry(self._trade("SHORT", 100.0, 101.0), short_rows, 300)
        self.assertEqual(long_result["exit_reason"], short_result["exit_reason"])
        self.assertAlmostEqual(long_result["gross_R"], short_result["gross_R"], places=8)


if __name__ == "__main__":
    unittest.main()
