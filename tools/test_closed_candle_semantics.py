import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import strategy


def candle(ts, open_=100.0, high=101.0, low=99.0, close=100.0):
    return {
        "time": int(ts),
        "open": float(open_),
        "high": float(high),
        "low": float(low),
        "close": float(close),
        "vol": 1.0,
    }


class ClosedCandleSemanticsTests(unittest.TestCase):
    def test_latest_closed_m15_candle_is_kept_by_trigger(self):
        # H1 bar opened at 10:00 and is actionable only after 11:00.
        signal_candle = candle(11 * 3600)
        with patch.object(
            strategy, "_ema_state",
            return_value=([100.0], [100.0], [100.0], [100.0], [1.0]),
        ), patch.object(
            strategy, "price_action",
            return_value={"ok": False, "signals": []},
        ):
            result = strategy._m15_trigger_closed(
                [signal_candle], "LONG", 10 * 3600,
                max_bars=4,
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["signal_time"], signal_candle["time"])

        # Live-compatible wrapper receives one unfinished tail row and must
        # retain the immediately preceding, fully closed signal candle.
        live_result = strategy._m15_trigger(
            [signal_candle, candle(11 * 3600 + 900)],
            "LONG", 10 * 3600, max_bars=4,
        )
        self.assertIsNotNone(live_result)
        self.assertEqual(live_result["signal_time"], signal_candle["time"])

    def test_existing_four_bar_timer_boundary_is_unchanged(self):
        # The existing timer accepts the fourth M15 close after H1 confirms,
        # and expires at the fifth. This test preserves, rather than adds,
        # the strategy's existing max_bars=4 setting.
        accepted = candle(11 * 3600 + 3 * 900)
        expired = candle(11 * 3600 + 4 * 900)

        def evaluate(row):
            with patch.object(
                strategy, "_ema_state",
                return_value=([100.0], [100.0], [100.0], [100.0], [1.0]),
            ), patch.object(
                strategy, "price_action",
                return_value={"ok": False, "signals": []},
            ):
                return strategy._m15_trigger_closed(
                    [row], "LONG", 10 * 3600, max_bars=4
                )

        self.assertIsNotNone(evaluate(accepted))
        self.assertIsNone(evaluate(expired))

    def test_h1_finder_uses_latest_already_closed_reaction_candle(self):
        h1_rows = [candle(i * 3600) for i in range(61)]
        latest_time = h1_rows[-1]["time"]

        def reaction(prefix, direction):
            if prefix[-1]["time"] == latest_time:
                return {
                    "signal_time": latest_time,
                    "direction": direction,
                    "level": 100.0,
                    "pa": ["TEST"],
                }
            return None

        with patch.object(strategy, "_h1_reaction_closed", side_effect=reaction):
            result = strategy._find_h1_setup_before_closed(
                h1_rows, latest_time, "LONG"
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["signal_time"], latest_time)

    def test_live_wrapper_removes_only_the_unfinished_tail_once(self):
        h4 = [candle(0), candle(4 * 3600)]
        h1 = [candle(0), candle(3600)]
        m15_closed = [candle(i * 900) for i in range(120)]
        m15 = m15_closed + [candle(120 * 900)]
        d1 = [candle(0), candle(86400)]
        captured = {}

        def trend(h4_rows, h1_rows, m15_rows, d1_rows):
            captured.update({
                "h4": h4_rows,
                "h1": h1_rows,
                "m15": m15_rows,
                "d1": d1_rows,
            })
            return None

        with patch.object(strategy, "_trend_signal_closed", side_effect=trend), \
             patch.object(strategy, "_range_signal_closed", return_value=None):
            strategy.find_latest_setup(h4, h1, m15, d1)

        self.assertEqual(len(captured["h4"]), 1)
        self.assertEqual(len(captured["h1"]), 1)
        self.assertEqual(len(captured["m15"]), 120)
        self.assertEqual(len(captured["d1"]), 1)
        self.assertEqual(captured["m15"][-1]["time"], m15_closed[-1]["time"])

    def test_closed_api_does_not_remove_last_confirmed_m15(self):
        h4 = [candle(0)]
        h1 = [candle(0)]
        m15 = [candle(i * 900) for i in range(120)]
        captured = {}

        def trend(h4_rows, h1_rows, m15_rows, d1_rows):
            captured["m15"] = m15_rows
            return None

        with patch.object(strategy, "_trend_signal_closed", side_effect=trend), \
             patch.object(strategy, "_range_signal_closed", return_value=None):
            strategy.find_latest_setup_closed(h4, h1, m15, [])

        self.assertEqual(len(captured["m15"]), 120)
        self.assertEqual(captured["m15"][-1]["time"], m15[-1]["time"])


if __name__ == "__main__":
    unittest.main()
