import unittest
from unittest.mock import patch

import strategy
from strategy_test_fixtures import pattern_fixture


class M15M1NoLookaheadTests(unittest.TestCase):
    def latest(self,fixture,boundary):
        def ema_for_period(_values,period):
            return fixture["ema9"] if period==9 else fixture["ema18"]
        def pivots_for_side(_rows,side):
            return fixture["high_pivots"] if side=="high" else fixture["low_pivots"]
        with patch.object(strategy,"_ema",side_effect=ema_for_period), patch.object(
            strategy,"_confirmed_pivots",side_effect=pivots_for_side):
            return strategy.find_latest_setup([],[],fixture["rows"],[],as_of_ts=boundary)

    def test_signal_is_invisible_before_m15_candle_closes(self):
        self.assertIsNone(self.latest(pattern_fixture("SHORT"),31*900+899))

    def test_signal_appears_at_m15_close_boundary(self):
        setup=self.latest(pattern_fixture("SHORT"),31*900+900)
        self.assertIsNotNone(setup)
        self.assertEqual(setup["signal_time"],31*900)

    def test_future_candle_does_not_change_earlier_signal(self):
        f=pattern_fixture("LONG")
        baseline=self.latest(f,31*900+900)
        extra=dict(f["rows"][-1])
        extra.update(time=32*900,open=1.0,high=999.0,low=0.1,close=1.0)
        extended=dict(f)
        extended["rows"]=f["rows"]+[extra]
        self.assertEqual(baseline,self.latest(extended,31*900+900))

    def test_m1_entry_uses_first_open_at_or_after_signal_close(self):
        entry=strategy.build_entry(
            {"signal_time":31*900,"direction":"SHORT"},
            [{"time":31*900+900,"open":99.0,"high":100.0,"low":98.0,"close":99.5}]
        )
        self.assertEqual(entry["time"],31*900+900)
        self.assertEqual(entry["price"],99.0)

    def test_entry_fails_closed_when_m1_data_gap_exceeds_one_interval(self):
        self.assertIsNone(strategy.build_entry(
            {"signal_time":31*900,"direction":"SHORT"},
            [{"time":31*900+1020,"open":99.0,"high":100.0,"low":98.0,"close":99.5}]
        ))


    def test_m15_pivot_is_available_only_after_two_right_candles_are_closed(self):
        rows = [
            {"time": i * 900, "open": 100.0, "high": high,
             "low": low, "close": 100.0}
            for i, (high, low) in enumerate([
                (100.0, 98.0), (103.0, 97.0), (110.0, 96.0),
                (104.0, 95.0), (102.0, 94.0),
            ])
        ]
        self.assertEqual(strategy._confirmed_pivots(rows[:4], "high"), [])
        pivots = strategy._confirmed_pivots(rows[:5], "high")
        pivot = next(item for item in pivots if item["price"] == 110.0)
        self.assertEqual(pivot["index"], 2)
        self.assertEqual(pivot["confirmed_index"], 4)
        self.assertEqual(pivot["confirmed_time"], 5 * 900)

if __name__=="__main__":
    unittest.main()
