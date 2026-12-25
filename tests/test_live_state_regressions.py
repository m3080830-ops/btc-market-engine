import os
import tempfile
import unittest
from unittest.mock import Mock

import main


class LiveStateRegressionTests(unittest.TestCase):
    def candle(self, timestamp, *, high=101.0, low=99.0, close=100.0):
        return {
            "time": timestamp,
            "open": 100.0,
            "high": high,
            "low": low,
            "close": close,
        }

    def test_r_value_sign_is_mirrored_for_long_and_short(self):
        self.assertAlmostEqual(main.r_value("LONG", 100.0, 90.0, 110.0), 1.0)
        self.assertAlmostEqual(main.r_value("LONG", 100.0, 90.0, 95.0), -0.5)
        self.assertAlmostEqual(main.r_value("SHORT", 100.0, 110.0, 90.0), 1.0)
        self.assertAlmostEqual(main.r_value("SHORT", 100.0, 110.0, 105.0), -0.5)

    def test_sl_trailing_is_monotonic_and_r_is_not_capped_below_one(self):
        entry = {"time": 60, "price": 100.0}
        m15 = []
        long_rows = [
            self.candle(60, high=112.0, low=99.0, close=110.0),
            self.candle(120, high=112.0, low=104.0, close=110.0),
            self.candle(180, high=112.0, low=105.0, close=110.0),
            self.candle(240, high=109.0, low=105.0, close=108.0),
        ]
        short_rows = [
            self.candle(60, high=101.0, low=88.0, close=90.0),
            self.candle(120, high=96.0, low=91.0, close=92.0),
            self.candle(180, high=95.0, low=91.0, close=92.0),
            self.candle(240, high=95.0, low=91.0, close=92.0),
        ]
        long_result = main.simulate_position(
            long_rows, m15, {"direction": "LONG"}, entry, 90.0
        )
        short_result = main.simulate_position(
            short_rows, m15, {"direction": "SHORT"}, entry, 110.0
        )
        self.assertGreater(long_result["max_r"], 1.0)
        self.assertGreater(short_result["max_r"], 1.0)
        self.assertGreaterEqual(long_result["sl"], 90.0)
        self.assertLessEqual(short_result["sl"], 110.0)
        self.assertGreater(long_result["sl"], 90.0)
        self.assertLess(short_result["sl"], 110.0)

    def test_m1_time_gaps_do_not_bypass_two_right_candle_confirmation(self):
        rows = [
            self.candle(60, high=101.0, low=99.0),
            self.candle(120, high=101.0, low=98.0),
            self.candle(180, high=101.0, low=95.0),
            self.candle(600, high=102.0, low=98.0),
            self.candle(900, high=103.0, low=99.0),
            self.candle(960, high=104.0, low=100.0),
        ]
        # The final row is treated as the still-forming candle by closed().
        before_second_right = main.confirmed_m1_swings(rows[:5])
        after_second_right = main.confirmed_m1_swings(rows)
        self.assertNotIn({"confirmed_at": 600, "price": 95.0}, before_second_right[0])
        self.assertIn({"confirmed_at": 900, "price": 95.0}, after_second_right[0])
        self.assertEqual(main.M1_SWING_RIGHT, 2)

    def _run_live_stop_update(self, update_result):
        handle, db_path = tempfile.mkstemp(suffix=".sqlite")
        os.close(handle)
        previous_db = main.DB_FILE
        try:
            main.DB_FILE = db_path
            main.init_db()
            setup_time = 1_800_000_000
            executor = Mock()
            executor.sync_positions.return_value = [{"positionId": "position-1"}]
            executor.open_trades.return_value = [{
                "setup_time": setup_time,
                "position_id": "position-1",
                "direction": "LONG",
                "entry_price": 100.0,
                "entry_time": 60,
                "initial_sl": 90.0,
                "current_sl": 90.0,
                "status": "OPEN",
                "max_r": 0.0,
                "min_r": 0.0,
                "trail_r": None,
                "last_m1_candle": None,
            }]
            if isinstance(update_result, BaseException):
                executor.update_stop.side_effect = update_result
            else:
                executor.update_stop.return_value = update_result

            # First M1 candle is closed and reaches +0.6R; the second is
            # the forming candle and is excluded by main.closed().
            rows = [
                self.candle(60, high=106.0, low=99.0, close=105.0),
                self.candle(120, high=105.0, low=100.0, close=104.0),
            ]
            main.manage_open_positions("BTC_USDT", rows, [], executor)
            with main.db_conn() as conn:
                row = conn.execute(
                    "SELECT position_sl, trail_time, trail_price FROM setups "
                    "WHERE symbol=? AND setup_time=?",
                    ("BTC_USDT", setup_time),
                ).fetchone()
            return executor, dict(row)
        finally:
            main.DB_FILE = previous_db
            try:
                os.unlink(db_path)
            except FileNotFoundError:
                pass

    def test_live_update_stop_true_persists_confirmed_trail(self):
        executor, row = self._run_live_stop_update(True)
        executor.update_stop.assert_called_once()
        self.assertGreater(row["position_sl"], 90.0)
        self.assertIsNotNone(row["trail_time"])
        self.assertEqual(row["trail_price"], row["position_sl"])

    def test_live_update_stop_false_does_not_persist_trail_time_or_price(self):
        executor, row = self._run_live_stop_update(False)
        executor.update_stop.assert_called_once()
        self.assertEqual(row["position_sl"], 90.0)
        self.assertIsNone(row["trail_time"])
        self.assertIsNone(row["trail_price"])

    def test_live_update_stop_exception_does_not_persist_trail_time_or_price(self):
        executor, row = self._run_live_stop_update(RuntimeError("exchange unavailable"))
        executor.update_stop.assert_called_once()
        self.assertEqual(row["position_sl"], 90.0)
        self.assertIsNone(row["trail_time"])
        self.assertIsNone(row["trail_price"])


if __name__ == "__main__":
    unittest.main()
