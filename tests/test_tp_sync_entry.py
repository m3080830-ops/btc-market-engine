import unittest
from unittest.mock import patch

import strategy


class M1EntryAndStructuralRRTests(unittest.TestCase):
    def candle(self, ts, high, low):
        return {"time": ts, "open": 100.0, "high": high, "low": low, "close": 100.0}

    def test_entry_mode_is_first_m1_open_not_next_m15_open(self):
        setup = {"signal_time": 30 * 900, "direction": "LONG"}
        m1 = [
            self.candle(30 * 900 + 900, 102.0, 99.0),
            self.candle(30 * 900 + 960, 103.0, 100.0),
        ]
        entry = strategy.build_entry(setup, m1)
        self.assertEqual(entry["entry_mode"], "FIRST_M1_OPEN_AFTER_M15_CLOSE")
        self.assertEqual(entry["time"], 30 * 900 + 900)

    def test_planned_rr_uses_m15_structure_and_never_synthesizes_target(self):
        rows = [self.candle(i * 900, 101.0, 99.0) for i in range(32)]
        with patch.object(strategy, "_confirmed_pivots", return_value=[]):
            plan = strategy.planned_trade(
                [], rows, {"direction": "LONG", "signal_time": 30 * 900},
                100.0, 90.0
            )
        self.assertIsNone(plan)

    def test_live_target_is_not_part_of_strategy_entry_object(self):
        setup = {"signal_time": 30 * 900, "direction": "LONG"}
        entry = strategy.build_entry(setup, [
            self.candle(30 * 900 + 900, 102.0, 99.0)
        ])
        self.assertNotIn("target", entry)
        self.assertNotIn("planned_target", entry)


if __name__ == "__main__":
    unittest.main()
